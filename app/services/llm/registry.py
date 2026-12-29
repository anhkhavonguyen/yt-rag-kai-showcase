"""
Turns a model's key into something that can be asked, and holds the fallback for visitors.

Design: openspec/changes/add-llm-providers/design.md, Decisions 1, 2 and 11.
"""

import logging
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Dict, Iterator, List, Optional, Tuple

from ...core.config import get_settings
from .base import (
    ERROR,
    NOT_CONFIGURED,
    ChatModel,
    GenerateOptions,
    Generation,
    Message,
    NoRetries,
    ProviderFailure,
    RequestGate,
    use_gate,
)
from .catalog import (
    DEFAULT,
    GOOGLE,
    OPENROUTER,
    PROVIDERS,
    CatalogError,
    ModelSpec,
    explain,
    models,
    unavailable_reason,
)
from .openai_compatible import OpenAICompatibleProvider
from .openrouter import OpenRouterProvider


logger = logging.getLogger(__name__)

# No further model is asked for a visitor's question after this many seconds.
VISITOR_WAIT_S = 40.0


class UnknownModel(ValueError):
    """A key that isn't in the model list."""

    def __init__(self, key: str):
        self.key = key
        super().__init__(f"unknown model {key}; see `python -m app.services.llm list`")


def find(key: str, settings=None) -> ModelSpec:
    """A model's entry. Raises UnknownModel."""
    listed = models(settings or get_settings())
    if key not in listed:
        raise UnknownModel(key)
    return listed[key]


class _Listed:
    """A model of the list, bound to its provider."""

    def __init__(self, spec: ModelSpec, provider: OpenAICompatibleProvider):
        self.spec = spec
        self._provider = provider

    async def generate(self, messages: List[Message], options: GenerateOptions = GenerateOptions()) -> Generation:
        return await self._provider.generate(self.spec, messages, options)


class _Configured:
    """The configured chat model, asked through ChatService as for visitors. It gives texts only."""

    def __init__(self, spec: ModelSpec):
        self.spec = spec

    async def generate(self, messages: List[Message], options: GenerateOptions = GenerateOptions()) -> Generation:
        if options.tools:
            raise ProviderFailure(ERROR, "ToolsNotSupported")
        if options.reply is not None:
            raise ProviderFailure(ERROR, "JsonNotSupported")
        from ..chat import chat_service  # imports this package, so not at the top

        return await chat_service.complete(messages)


def get_model(key: str, settings=None) -> ChatModel:
    """The model with this key, ready to be asked. Makes no request.

    Raises UnknownModel, or ProviderFailure when the model isn't available.
    """
    settings = settings or get_settings()
    spec = find(key, settings)
    if key == DEFAULT:
        return _Configured(spec)
    reason: Optional[str] = unavailable_reason(spec, settings)
    if reason:
        raise ProviderFailure(NOT_CONFIGURED, reason)
    provider = PROVIDERS[spec.provider]
    asks = {OPENROUTER: OpenRouterProvider, GOOGLE: OpenAICompatibleProvider}[spec.provider]
    return _Listed(spec, asks(
        base_url=provider.base_url or settings.openai_base_url,
        api_key=getattr(settings, provider.key_setting).strip(), temperature=settings.temperature))


# --- The fallback for visitors --------------------------------------------------------------------


def _fallback(settings) -> Tuple[Tuple[str, ...], Dict[str, str]]:
    """(usable keys in order, {skipped key: why}) of CHAT_FALLBACK_MODELS. Raises CatalogError."""
    given = settings.chat_fallback_models.strip()
    keys = [] if given.lower() == "off" else [key.strip() for key in given.split(",") if key.strip()]
    listed = models(settings)
    configured = listed[DEFAULT]
    usable, skipped = [], {}
    for key in dict.fromkeys(keys):
        if key not in listed:
            raise CatalogError(f"CHAT_FALLBACK_MODELS: unknown model {key}; the list has {', '.join(listed)}")
        spec = listed[key]
        # Anyone can send questions to the public chat, so this holds even when paid models are allowed.
        if spec.provider == OPENROUTER and key != DEFAULT and not spec.free:
            raise CatalogError(f"CHAT_FALLBACK_MODELS: {key} costs money, and a fallback has to be free")
        reason = unavailable_reason(spec, settings)
        if (spec.provider, spec.model) == (configured.provider, configured.model):
            skipped[key] = "it is the configured chat model"
        elif reason:
            skipped[key] = explain(reason, spec)
        else:
            usable.append(key)
    return tuple(usable), skipped


def announce_fallback(settings=None) -> Tuple[str, ...]:
    """Check the model list and the fallback at the application's start, and log what applies.

    Raises CatalogError, so that a mistake in the settings stops the start
    instead of showing up when a visitor needs the fallback.
    """
    usable, skipped = _fallback(settings or get_settings())
    for key, reason in skipped.items():
        logger.warning("Fallback model %s for visitors is skipped: %s", key, reason)
    logger.info("Fallback for visitors: %s", ", ".join(usable) or "none")
    return usable


# None outside a visitor's question; inside one, the fallback models, which may be none.
_visitor: ContextVar[Optional[Tuple[str, ...]]] = ContextVar("llm_visitor_fallback", default=None)


@contextmanager
def visitor_fallback(settings=None) -> Iterator[Tuple[str, ...]]:
    """Answer the visitor's question inside this block, with the fallback models if needed.

    Only `/answer` uses it. Everything else, such as evaluation, must get the
    model it names or a failure. While a fallback model is there, no model is
    asked twice, because the next one answers sooner.
    """
    usable, _ = _fallback(settings or get_settings())
    token = _visitor.set(usable)
    try:
        with use_gate(NoRetries() if usable else RequestGate()):
            yield usable
    finally:
        _visitor.reset(token)


def serving_visitor() -> bool:
    """Whether a visitor's question is being answered."""
    return _visitor.get() is not None


def fallback_models() -> Tuple[str, ...]:
    """The models to ask after the configured one: none unless a visitor's question is being answered."""
    return _visitor.get() or ()
