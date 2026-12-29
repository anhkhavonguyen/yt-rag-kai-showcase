"""
Asks chat models over OpenAI's protocol: options, retries, failure kinds, spans and token counts.

The SDK's own retries are off, so every attempt is seen, traced and counted. A
provider with extra request fields subclasses `OpenAICompatibleProvider`.
Design: openspec/changes/add-llm-providers/design.md, Decisions 4 to 6.
"""

import asyncio
import logging
import time
from dataclasses import dataclass, replace
from email.utils import parsedate_to_datetime
from typing import Any, Dict, Iterator, List, Mapping, Optional, Tuple
from weakref import WeakKeyDictionary

from openai import AsyncOpenAI
from pydantic import BaseModel, ValidationError

from ...core import observability, usage
from .base import (
    BUSY,
    ERROR,
    NOT_CONFIGURED,
    QUOTA,
    TIMEOUT,
    UNAVAILABLE,
    GenerateOptions,
    Generation,
    Message,
    ProviderFailure,
    ToolCall,
    current_gate,
    report_attempts,
)
from .catalog import ModelSpec

logger = logging.getLogger(__name__)

# Seconds before a retry when the provider names none, and the longest wait it may ask for.
DEFAULT_WAIT_S = 20.0
MAX_WAIT_S = 60.0


# --- What went wrong -------------------------------------------------------------------------


@dataclass(frozen=True)
class Failure:
    """One failed attempt. `wait` is when another could work, in seconds; None means it wouldn't."""

    kind: str
    error_type: str
    http_status: Optional[int] = None
    wait: Optional[float] = None

    def exception(self) -> ProviderFailure:
        return ProviderFailure(self.kind, self.error_type, self.http_status)


def _fields(value: Any) -> Iterator[Tuple[str, Any]]:
    """Every (key, value) pair in nested JSON data."""
    if isinstance(value, Mapping):
        for key, item in value.items():
            yield str(key), item
            yield from _fields(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _fields(item)


def _headers(exc: BaseException) -> Dict[str, str]:
    """The response's headers by lowercase name. OpenRouter repeats its limits in the error body."""
    found: Dict[str, str] = {}
    for key, value in _fields(getattr(exc, "body", None)):
        if key == "headers" and isinstance(value, Mapping):
            found.update({str(name).lower(): str(text) for name, text in value.items()})
    headers = getattr(getattr(exc, "response", None), "headers", None) or {}
    found.update({str(name).lower(): str(text) for name, text in headers.items()})
    return found


def _number(text: Optional[str]) -> Optional[float]:
    try:
        return float(text) if text else None
    except ValueError:
        return None


def requested_wait(exc: BaseException, now: float) -> Optional[float]:
    """Seconds the provider asks to wait: from Retry-After, else from X-RateLimit-Reset. None if neither says."""
    headers = _headers(exc)
    after = headers.get("retry-after")
    wait = _number(after)
    if wait is None and after:
        try:
            wait = parsedate_to_datetime(after).timestamp() - now
        except (TypeError, ValueError):
            wait = None
    if wait is None:
        reset = _number(headers.get("x-ratelimit-reset"))
        if reset is not None:
            # A moment in milliseconds (OpenRouter) or seconds since 1970, else a duration.
            wait = reset / 1000 - now if reset >= 1e11 else reset - now if reset >= 1e9 else reset
    return None if wait is None else max(wait, 0.0)


def _names_a_daily_limit(exc: BaseException) -> bool:
    """Whether Gemini's error details name a limit per day. They have no header for it."""
    return any(key == "quotaId" and "PerDay" in str(value) for key, value in _fields(getattr(exc, "body", None)))


def classify(exc: BaseException, now: Optional[float] = None, status: Optional[int] = None) -> Failure:
    """The kind of a failed request, and whether trying again could help. Reads no message text."""
    names = {cls.__name__ for cls in type(exc).__mro__}  # the OpenAI and Anthropic SDKs use the same names
    status = status or observability.http_status_of(exc)
    wait = requested_wait(exc, time.time() if now is None else now)
    if status == 429 and (_names_a_daily_limit(exc) or (wait or 0) > MAX_WAIT_S):
        return Failure(QUOTA, type(exc).__name__, status)
    retry_in = DEFAULT_WAIT_S if wait is None else wait
    if "APITimeoutError" in names or isinstance(exc, TimeoutError) or status == 408:
        kind, retry_in = TIMEOUT, None
    elif status == 401:
        kind, retry_in = NOT_CONFIGURED, None
    elif status == 402:
        kind, retry_in = QUOTA, None
    elif status == 429:
        kind = BUSY
    elif status in (502, 503) or "APIConnectionError" in names:
        kind = UNAVAILABLE
        retry_in = retry_in if retry_in <= MAX_WAIT_S else None
    elif status == 404:
        kind, retry_in = UNAVAILABLE, None
    else:
        kind, retry_in = ERROR, None
    return Failure(kind, type(exc).__name__, status, retry_in)


class _ReplyError(Exception):
    """A response with HTTP 200 that reports an error instead of an answer."""

    def __init__(self, body: Any):
        super().__init__("error in the reply")  # never the provider's text
        self.body = body


class _Failed(Exception):
    """Carries a Failure out of an attempt."""

    def __init__(self, failure: Failure):
        super().__init__(failure.kind)
        self.failure = failure


# --- Reading a reply -------------------------------------------------------------------------


def _reported_error(response: Any) -> Any:
    """The error a gateway put into a successful response, or None."""
    choices = getattr(response, "choices", None) or []
    return getattr(response, "error", None) or (getattr(choices[0], "error", None) if choices else None)


def _json_text(content: str) -> str:
    """The JSON object in a reply, without code fences or surrounding text."""
    start, end = content.find("{"), content.rfind("}")
    return content[start:end + 1] if start != -1 and end > start else content


def _tool_calls(message: Any) -> Tuple[ToolCall, ...]:
    return tuple(ToolCall(call.id, call.function.name, call.function.arguments)
                 for call in getattr(message, "tool_calls", None) or ())


def token_metrics(input_tokens: Optional[int], output_tokens: Optional[int]) -> Dict[str, int]:
    """Token counts as span metrics; a count that isn't reported is left out."""
    metrics = {name: count for name, count in (("input_tokens", input_tokens), ("output_tokens", output_tokens))
               if count is not None}
    if len(metrics) == 2:
        metrics["total_tokens"] = input_tokens + output_tokens
    return metrics


# --- Asking ------------------------------------------------------------------------------------

# One client per event loop, because its connections belong to the loop they were opened in.
_clients: "WeakKeyDictionary[asyncio.AbstractEventLoop, Dict[Tuple[str, str], AsyncOpenAI]]" = WeakKeyDictionary()


def _client(base_url: str, api_key: str) -> AsyncOpenAI:
    clients = _clients.setdefault(asyncio.get_running_loop(), {})
    if (base_url, api_key) not in clients:
        clients[base_url, api_key] = AsyncOpenAI(base_url=base_url, api_key=api_key, max_retries=0)
    return clients[base_url, api_key]


class OpenAICompatibleProvider:
    """One provider's endpoint and key. `temperature` is used by models that don't set their own."""

    def __init__(self, base_url: str, api_key: str, temperature: float):
        self._base_url = base_url
        self._api_key = api_key
        self._temperature = temperature

    def extra_body(self, spec: ModelSpec) -> Dict[str, Any]:
        """Request fields that only this provider knows."""
        return {} if spec.reasoning is None else {
            "reasoning_effort": "none" if spec.reasoning == "off" else spec.reasoning}

    def _request(self, spec: ModelSpec, messages: List[Message], options: GenerateOptions) -> Dict[str, Any]:
        """The request, using only what the entry says the model supports."""
        request: Dict[str, Any] = dict(
            model=spec.model, messages=messages,
            temperature=self._temperature if spec.temperature is None else spec.temperature,
            max_tokens=spec.max_output_tokens)
        if options.tools:
            if not spec.tools:
                raise ProviderFailure(ERROR, "ToolsNotSupported")
            request["tools"] = list(options.tools)
        if options.reply is not None:
            if spec.json_replies == "none":
                raise ProviderFailure(ERROR, "JsonNotSupported")
            request["response_format"] = {"type": "json_object"} if spec.json_replies == "object" else {
                "type": "json_schema",
                "json_schema": {"name": options.reply.__name__, "schema": options.reply.model_json_schema()}}
        extra = self.extra_body(spec)
        if extra:
            request["extra_body"] = extra
        return request

    def _read(self, response: Any, options: GenerateOptions) -> Tuple[str, Tuple[ToolCall, ...], Optional[BaseModel]]:
        """(text, tool calls, checked reply) of a response that has something to use."""
        message = response.choices[0].message
        text, calls = getattr(message, "content", None) or "", _tool_calls(message)
        if calls:
            return text, calls, None
        if not text.strip():  # also when reasoning used up all output tokens
            raise _Failed(Failure(ERROR, "EmptyAnswer"))
        if options.reply is None:
            return text, calls, None
        try:
            return text, calls, options.reply.model_validate_json(_json_text(text))
        except ValidationError:
            raise _Failed(Failure(ERROR, "InvalidReply")) from None

    async def _attempt(self, spec: ModelSpec, request: Dict[str, Any], options: GenerateOptions,
                       number: int) -> Generation:
        """One request: one LLM span and one usage record, whether it succeeds or not."""
        with observability.llm("chat_completion", model=spec.model, provider=spec.provider) as span:
            span.record(input=request["messages"], metadata={
                "model_key": spec.key, "temperature": request["temperature"], "max_tokens": request["max_tokens"],
                "attempt": number, **({"host": spec.host} if spec.host else {}),
                **({"reasoning": spec.reasoning} if spec.reasoning else {})})
            counted = False
            try:
                response = await asyncio.wait_for(
                    _client(self._base_url, self._api_key).chat.completions.create(**request), spec.timeout_seconds)
                error = _reported_error(response)
                if error:
                    code = error.get("code") if isinstance(error, Mapping) else getattr(error, "code", None)
                    raise _Failed(replace(classify(_ReplyError(error), status=code if isinstance(code, int) else None),
                                          error_type="ErrorInReply"))
                usage.record(usage.ANSWER, spec.model, response)
                counted = True
                input_tokens, output_tokens = usage.token_counts(usage.ANSWER, getattr(response, "usage", None))
                served, finish = getattr(response, "model", None), getattr(response.choices[0], "finish_reason", None)
                span.record(metrics=token_metrics(input_tokens, output_tokens),
                            metadata={"served_model": served, "finish_reason": finish})
                text, calls, data = self._read(response, options)
            except Exception as exc:
                failure = exc.failure if isinstance(exc, _Failed) else classify(exc)
                if not counted:
                    usage.record_failure(usage.ANSWER, spec.model)
                span.record(metadata={"failure": failure.kind})
                span.fail(failure.error_type, failure.http_status)
                raise _Failed(failure) from None
            span.record(output=[{"role": "assistant", "content": text}])
            return Generation(
                text=text, provider=spec.provider, model=spec.model, served_model=served, latency_ms=0,
                input_tokens=input_tokens, output_tokens=output_tokens, finish_reason=finish, attempts=number,
                data=data, tool_calls=calls)

    async def generate(self, spec: ModelSpec, messages: List[Message],
                       options: GenerateOptions = GenerateOptions()) -> Generation:
        """The model's reply, after at most one polite retry. Raises ProviderFailure."""
        request = self._request(spec, messages, options)
        gate = current_gate()
        spent = 0.0
        number = 0
        while True:
            number += 1
            report_attempts(1)
            started = time.monotonic()
            try:
                generation = await self._attempt(spec, request, options, number)
                return replace(generation, latency_ms=round((spent + time.monotonic() - started) * 1000))
            except _Failed as failed:
                failure = failed.failure
            spent += time.monotonic() - started
            if failure.wait is None or number > spec.max_retries or not gate.allow_retry(spec.quota):
                logger.error("Chat model %s failed: %s", spec.key, failure.exception())
                raise failure.exception()
            logger.warning("Chat model %s failed: %s; retrying in %.0f s", spec.key, failure.exception(), failure.wait)
            waiting = time.monotonic()
            await asyncio.sleep(failure.wait)
            gate.add_wait(time.monotonic() - waiting)
            await gate.pace()
