"""
The list of chat models: the only place that names them.

The built-in entries are below. LLM_MODELS, a JSON object in the environment,
adds entries or changes fields of these. `default` is always the chat model of
the existing settings, so there is only one way to change what visitors get.

An entry names a provider, never an address, so a key can only be sent to the
provider it belongs to. Nothing here makes a request.
Design: openspec/changes/add-llm-providers/design.md, Decisions 2, 3 and 7.
"""

import re
from dataclasses import dataclass
from typing import Any, Dict, Literal, Mapping, Optional

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from ...core import observability
from ...core.config import DEFAULT_EVAL_MODEL_PRICES

DEFAULT = "default"
OPENROUTER, GOOGLE = "openrouter", "google"
# OpenRouter limits free requests per account, so all its free models share one quota.
OPENROUTER_FREE_QUOTA = "openrouter:free"

_KEY = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_MODEL_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@-]{0,127}$")


class CatalogError(ValueError):
    """The model list in the settings can't be used. Names the entry and the field, never a value."""


# --- Providers --------------------------------------------------------------------------


@dataclass(frozen=True)
class Provider:
    """Where a provider's models are asked, and which setting holds its key."""

    name: str
    label: str
    key_setting: str
    base_url: Optional[str] = None  # None: OPENAI_BASE_URL, when it is this provider's


PROVIDERS: Dict[str, Provider] = {
    OPENROUTER: Provider(OPENROUTER, "OpenRouter", "openrouter_api_key", "https://openrouter.ai/api/v1"),
    GOOGLE: Provider(GOOGLE, "Google Gemini", "openai_api_key"),
}
_LABELS = {**{name: provider.label for name, provider in PROVIDERS.items()},
           "openai": "OpenAI", "anthropic": "Anthropic", "custom": "OPENAI_BASE_URL"}


def provider_name(name: str) -> str:
    """A provider's name for people."""
    return _LABELS.get(name, name)


def quota_of(provider: str, model: str) -> str:
    """The name a model's requests are counted under: its ID, or one name for all free OpenRouter models.

    OpenRouter's names have a prefix, because its days end at another time.
    """
    if provider != OPENROUTER:
        return model
    return OPENROUTER_FREE_QUOTA if model.endswith(":free") else f"{OPENROUTER}:{model}"


# --- Entries -----------------------------------------------------------------------------


class Price(BaseModel):
    """A list price in USD per million tokens."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    input: float = Field(ge=0)
    output: float = Field(ge=0)


class ModelSpec(BaseModel):
    """One chat model: who serves it, how it is asked, and what it supports."""

    model_config = ConfigDict(extra="forbid", frozen=True, protected_namespaces=())

    key: str
    label: str = Field(min_length=1, max_length=80)
    provider: str
    model: str
    # The host OpenRouter must use, by its slug. Without one, results of the same
    # model could come from different hosts.
    host: Optional[str] = Field(default=None, pattern=r"^[a-z0-9][a-z0-9./-]{0,63}$")
    temperature: Optional[float] = Field(default=None, ge=0, le=2)  # None: the application's
    max_output_tokens: int = Field(default=1000, ge=1, le=100_000)
    timeout_seconds: float = Field(default=60, gt=0, le=600)
    max_retries: int = Field(default=1, ge=0, le=1)
    # "off" asks for none, a level asks for that much; None sends nothing, so the provider decides.
    reasoning: Optional[Literal["off", "low", "medium", "high"]] = None
    # What the model guarantees: a reply that fits a schema, a JSON object, or neither.
    json_replies: Literal["schema", "object", "none"] = Field(default="none", alias="json")
    tools: bool = False
    price: Optional[Price] = None  # for estimates; of the paid version when the model is free

    @property
    def free(self) -> bool:
        """Whether OpenRouter serves this ID without charge."""
        return self.provider == OPENROUTER and self.model.endswith(":free")

    @property
    def quota(self) -> str:
        """The name its requests are counted under."""
        return quota_of(self.provider, self.model)


class _Entry(ModelSpec):
    """A ModelSpec as an owner may write it, with the rules for a listed model."""

    @model_validator(mode="after")
    def _one_specific_model(self) -> "_Entry":
        if self.provider not in PROVIDERS:
            raise ValueError(f"provider: must be one of {', '.join(PROVIDERS)}")
        # "~vendor/name" and "openrouter/..." let OpenRouter choose; "latest" changes over time.
        if (self.model.startswith(("~", "openrouter/")) or "latest" in self.model.lower()
                or not _MODEL_ID.match(self.model) or "://" in self.model):
            raise ValueError("model: needs the exact ID of one specific model, not a router, "
                             "a \"latest\" name or an address")
        if self.provider == OPENROUTER and "/" not in self.model:
            raise ValueError("model: an OpenRouter ID has the form vendor/name")
        return self


def _entry(key: str, fields: Mapping[str, Any]) -> ModelSpec:
    if not _KEY.match(key):
        raise CatalogError("LLM_MODELS: a key needs 1 to 64 lowercase letters, digits, dots, - or _")
    if "key" in fields:
        raise CatalogError(f"LLM_MODELS, entry {key}: key: the entry's name is its key")
    try:
        return _Entry(key=key, **{"label": key, **fields})
    except ValidationError as exc:
        problems = []
        for error in exc.errors(include_input=False, include_url=False):
            field = ".".join(str(part) for part in error["loc"])
            message = error["msg"].removeprefix("Value error, ")
            problems.append(f"{field}: {message}" if field else message)
        raise CatalogError(f"LLM_MODELS, entry {key}: {'; '.join(problems)}") from None


# Checked on 2026-12-29 through OpenRouter's public model list. Free models come
# and go: `python -m app.services.llm list --check` tells whether these still exist.
_BUILT_IN: Dict[str, Dict[str, Any]] = {
    "gemini-3.5-flash-lite": dict(
        label="Gemini 3.5 Flash-Lite", provider=GOOGLE, model="gemini-3.5-flash-lite",
        timeout_seconds=20, max_retries=0, json="schema", tools=True,
        price=DEFAULT_EVAL_MODEL_PRICES["gemini-3.5-flash-lite"],
    ),
    "gemma-4-31b": dict(
        label="Gemma 4 31B (OpenRouter, free)", provider=OPENROUTER,
        model="google/gemma-4-31b-it:free", host="google-ai-studio",
        reasoning="off", json="object", tools=True, price={"input": 0.045, "output": 0.075},
    ),
    "nemotron-3.5-super-vl": dict(
        label="Nemotron 3.5 Super VL (OpenRouter, free)", provider=OPENROUTER,
        model="nvidia/nemotron-3.5-super-vl:free", host="nvidia",
        reasoning="off", json="schema", tools=True, price={"input": 0.15, "output": 0.47},
    ),
    # No free version exists. To use one, the owner buys credits, sets
    # OPENROUTER_ALLOW_PAID and names a host in LLM_MODELS.
    "llama-4-scout": dict(
        label="Llama 4 Scout (OpenRouter)", provider=OPENROUTER, model="meta-llama/llama-4-scout",
        json="schema", tools=True, price={"input": 0.10, "output": 0.30},
    ),
    "qwen4-35b-a3b": dict(
        label="Qwen4 35B A3B (OpenRouter)", provider=OPENROUTER, model="qwen/qwen4-35b-a3b",
        reasoning="off", json="schema", tools=True, price={"input": 0.02, "output": 0.15},
    ),
}


def default_model(settings) -> ModelSpec:
    """The configured chat model as an entry. It is asked through ChatService, as before, for a text only."""
    anthropic = settings.ai_provider == "anthropic"
    model = settings.anthropic_chat_model if anthropic else settings.openai_chat_model
    return ModelSpec.model_construct(
        key=DEFAULT, label=f"{model} (configured)", model=model, host=None,
        provider=observability.provider_label(settings.openai_base_url, settings.ai_provider),
        temperature=None, max_output_tokens=1000, timeout_seconds=settings.openai_timeout_seconds,
        max_retries=settings.openai_max_retries, reasoning=None, json_replies="none", tools=False, price=None,
    )


def models(settings) -> Dict[str, ModelSpec]:
    """Every model by key, `default` first. Raises CatalogError for an invalid LLM_MODELS."""
    configured: Mapping[str, Mapping[str, Any]] = settings.llm_models
    if DEFAULT in configured:
        raise CatalogError(f"LLM_MODELS, entry {DEFAULT}: is always the configured chat model; "
                           "change OPENAI_CHAT_MODEL instead")
    listed = {DEFAULT: default_model(settings)}
    for key in dict.fromkeys([*_BUILT_IN, *configured]):
        listed[key] = _entry(key, {**_BUILT_IN.get(key, {}), **configured.get(key, {})})
    return listed


def agent_model(settings) -> ModelSpec:
    """The entry AGENT_MODEL names. Raises CatalogError for an unknown one or one without tools or JSON."""
    key = settings.agent_model.strip()
    spec = models(settings).get(key)
    if spec is None:
        raise CatalogError(f"AGENT_MODEL: {key} isn't in the model list")
    if not spec.tools:
        raise CatalogError(f"AGENT_MODEL: {key} doesn't support tools, which the agents need")
    if spec.json_replies == "none":
        raise CatalogError(f"AGENT_MODEL: {key} doesn't support JSON replies, which the agents need")
    return spec


def list_prices(settings) -> Dict[str, Dict[str, float]]:
    """{model ID: USD per million tokens}. A free model has the price of its paid version.

    EVAL_MODEL_PRICES comes first.
    """
    return {**{spec.model: dict(spec.price) for spec in models(settings).values() if spec.price},
            **settings.eval_model_prices}


# --- Availability ---------------------------------------------------------------------------

NEEDS_KEY, NEEDS_CREDITS, NEEDS_HOST, OTHER_ENDPOINT = "needs_key", "needs_credits", "needs_host", "other_endpoint"
REASONS: Dict[str, str] = {
    NEEDS_KEY: "needs a key: set {setting}",
    NEEDS_CREDITS: "needs credits: this model isn't free, and paid models aren't allowed",
    NEEDS_HOST: "needs a host: name one in LLM_MODELS, so that every request goes to the same place",
    OTHER_ENDPOINT: "needs the Gemini API: OPENAI_BASE_URL points to another provider",
}


def unavailable_reason(spec: ModelSpec, settings) -> Optional[str]:
    """Why a model can't be used, as one of the names above; None when it can."""
    if spec.key == DEFAULT:
        return None
    if spec.provider == GOOGLE and observability.provider_label(settings.openai_base_url) != GOOGLE:
        return OTHER_ENDPOINT
    if not (getattr(settings, PROVIDERS[spec.provider].key_setting) or "").strip():
        return NEEDS_KEY
    if spec.provider == OPENROUTER:
        if not spec.free and not settings.openrouter_allow_paid:
            return NEEDS_CREDITS
        if not spec.host:
            return NEEDS_HOST
    return None


def explain(reason: str, spec: ModelSpec) -> str:
    """A reason of `unavailable_reason` for people."""
    provider = PROVIDERS.get(spec.provider)
    return REASONS[reason].format(setting=provider.key_setting.upper() if provider else "")


def record(spec: ModelSpec, temperature: float) -> Dict[str, Any]:
    """How a model is asked, as data to store with a run. `temperature` is the application's."""
    return {
        "key": spec.key, "label": spec.label, "provider": spec.provider, "model": spec.model, "host": spec.host,
        "temperature": spec.temperature if spec.temperature is not None else temperature,
        "max_output_tokens": spec.max_output_tokens, "timeout_seconds": spec.timeout_seconds,
        "max_retries": spec.max_retries, "reasoning": spec.reasoning,
    }


def settings_line(spec: ModelSpec, temperature: float) -> str:
    """How a model is asked, on one line: for a run's record and the lab's controlled variables."""
    return ", ".join([
        f"{provider_name(spec.provider)} {spec.model}",
        *([f"host {spec.host}"] if spec.host else []),
        f"temperature {spec.temperature if spec.temperature is not None else temperature:g}",
        f"at most {spec.max_output_tokens} output tokens",
        f"time limit {spec.timeout_seconds:g} s",
        f"{spec.max_retries} {'retry' if spec.max_retries == 1 else 'retries'}",
        f"reasoning {spec.reasoning or 'by default'}",
    ])
