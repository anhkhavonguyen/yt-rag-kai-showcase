"""
The judge: every judge request goes through here.

`JudgeClient` owns the daily budget, pacing, the one-minute rate-limit retry,
tracing and error sanitizing. `GeminiJudge` is DeepEval's view of it, a
`DeepEvalBaseLLM` subclass built on first use, so importing this module (for
the pacer or the budget) never imports DeepEval.
Design: openspec/changes/deepeval-ai-evaluation/design.md, Decisions 4 and 7.
"""

import asyncio
import logging
import time
from typing import Any, Callable, Dict, Mapping, Optional, Tuple, Type

from openai import AsyncOpenAI, OpenAI
from pydantic import BaseModel, ValidationError

from ..core import observability, usage
from ..core.config import DEFAULT_OPENAI_BASE_URL
from ..services.llm.base import RequestGate

logger = logging.getLogger(__name__)

# Seconds to wait after a 429 before the one retry. Per-minute limits clear in
# that time; a daily limit doesn't, and the second 429 stops the run.
RATE_LIMIT_WAIT_S = 60.0


class JudgeUnavailableError(Exception):
    """A judge request failed. Carries the error type and HTTP status only, never provider text."""

    def __init__(self, error_type: str, http_status: Optional[int] = None):
        self.error_type = error_type
        self.http_status = http_status
        status = f", HTTP {http_status}" if http_status else ""
        super().__init__(f"Judge request failed ({error_type}{status})")


class JudgeRateLimited(Exception):
    """The judge was rate-limited twice in a row on the same request; the run stops."""

    def __init__(self, model: str):
        self.model = model
        super().__init__(f"judge rate-limited on {model}")


class BudgetReached(Exception):
    """The next request would pass the model's daily budget; the run stops."""

    def __init__(self, model: str):
        self.model = model
        super().__init__(f"daily budget reached for {model}")


class _RateLimited(Exception):
    """A single 429, before the retry decision."""


class _SchemaRejected(Exception):
    """The endpoint answered 400 to a structured-output request."""


class RequestPacer:
    """Keeps the starts of a run's model requests at least `interval` seconds apart."""

    def __init__(self, interval: float, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], Any] = asyncio.sleep):
        self.interval = interval
        self._clock = clock
        self._sleep = sleep
        self._last: Optional[float] = None
        self._lock = asyncio.Lock()

    def _wait(self) -> float:
        if self.interval <= 0 or self._last is None:
            return 0.0
        return self._last + self.interval - self._clock()

    async def acquire(self) -> float:
        """Wait for the next start. Returns the seconds it took."""
        asked = self._clock()
        async with self._lock:
            wait = self._wait()
            if wait > 0:
                await self._sleep(wait)
            self._last = self._clock()
        return self._last - asked

    def acquire_blocking(self, sleep: Callable[[float], Any] = time.sleep) -> None:
        """The same, for the sync path DeepEval uses only outside async mode."""
        wait = self._wait()
        if wait > 0:
            sleep(wait)
        self._last = self._clock()


class RunBudget:
    """Counts a run's requests per model against the day's remaining budgets."""

    def __init__(self, limits: Mapping[str, int], used_today: Optional[Mapping[str, int]] = None):
        self.limits = dict(limits)
        self.used_today = dict(used_today or {})
        self.counts: Dict[str, int] = {}

    def remaining(self, model: str) -> Optional[int]:
        if model not in self.limits:
            return None
        return self.limits[model] - self.used_today.get(model, 0) - self.counts.get(model, 0)

    def reserve(self, model: str) -> None:
        """Count one budgeted request; raise BudgetReached if it would pass the budget."""
        remaining = self.remaining(model)
        if remaining is None or remaining < 1:
            raise BudgetReached(model)
        self.counts[model] = self.counts.get(model, 0) + 1

    def record(self, model: str) -> None:
        """Count one request that isn't budgeted (embeddings)."""
        self.counts[model] = self.counts.get(model, 0) + 1

    def release(self, model: str) -> None:
        """Give back a reserved request that was never sent."""
        if self.counts.get(model, 0) > 0:
            self.counts[model] -= 1


class RunGate(RequestGate):
    """Connects a chat model's further requests with the run's budget and pace.

    A case's first chat request is reserved and paced by the runner.
    """

    def __init__(self, budget: RunBudget, pacer: RequestPacer):
        super().__init__()
        self._budget = budget
        self._pacer = pacer

    def allow_retry(self, quota: str) -> bool:
        try:
            self._budget.reserve(quota)
        except BudgetReached:
            return False
        return True

    def give_back(self, quota: str) -> None:
        self._budget.release(quota)

    async def pace(self) -> None:
        self.add_wait(await self._pacer.acquire())


def create_clients(settings) -> Tuple[AsyncOpenAI, OpenAI]:
    """Judge clients on the app's OpenAI-compatible endpoint and key. The SDK never retries."""
    options = dict(
        base_url=settings.openai_base_url or DEFAULT_OPENAI_BASE_URL,
        api_key=settings.openai_api_key,
        timeout=settings.openai_timeout_seconds,
        max_retries=0,
    )
    return AsyncOpenAI(**options), OpenAI(**options)


def _json_text(content: str) -> str:
    """The JSON object in a reply, without code fences or surrounding text."""
    start, end = content.find("{"), content.rfind("}")
    return content[start:end + 1] if start != -1 and end > start else content


def _token_metrics(usage) -> Dict[str, int]:
    metrics: Dict[str, int] = {}
    input_tokens = getattr(usage, "prompt_tokens", None)
    output_tokens = getattr(usage, "completion_tokens", None)
    if isinstance(input_tokens, int):
        metrics["input_tokens"] = input_tokens
    if isinstance(output_tokens, int):
        metrics["output_tokens"] = output_tokens
    if len(metrics) == 2:
        metrics["total_tokens"] = input_tokens + output_tokens
    return metrics


class JudgeClient:
    """Sends judge prompts to the judge model, within the run's budget and pace."""

    def __init__(self, settings, pacer: RequestPacer, budget: RunBudget, *,
                 clients: Optional[Tuple[Any, Any]] = None,
                 sleep: Callable[[float], Any] = asyncio.sleep,
                 blocking_sleep: Callable[[float], Any] = time.sleep,
                 rate_limit_wait: float = RATE_LIMIT_WAIT_S):
        self.model = settings.eval_judge_model
        self.provider = observability.provider_label(settings.openai_base_url, "openai")
        self.pacer = pacer
        self.budget = budget
        self._settings = settings
        self._clients = clients
        self._sleep = sleep
        self._blocking_sleep = blocking_sleep
        self.rate_limit_wait = rate_limit_wait

    def _client(self, sync: bool):
        if self._clients is None:
            self._clients = create_clients(self._settings)
        return self._clients[1 if sync else 0]

    def _request_options(self, prompt: str, schema: Optional[Type[BaseModel]], json_mode: bool) -> Dict[str, Any]:
        options: Dict[str, Any] = dict(
            model=self.model,
            messages=[{"role": "user", "content": prompt}],
            temperature=0,
        )
        if schema is not None:
            if json_mode:
                options["response_format"] = {"type": "json_object"}
            else:
                options["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {"name": schema.__name__, "schema": schema.model_json_schema()},
                }
        return options

    @staticmethod
    def _format_name(schema, json_mode: bool) -> str:
        return "text" if schema is None else ("json_object" if json_mode else "json_schema")

    def _raise_for(self, exc: Exception, span, schema, json_mode: bool):
        status = observability.http_status_of(exc)
        span.fail(type(exc).__name__, status)
        if status == 429:
            raise _RateLimited() from None
        if status == 400 and schema is not None and not json_mode:
            raise _SchemaRejected() from None
        logger.error("Judge request failed: %s%s", type(exc).__name__, f" (HTTP {status})" if status else "")
        raise JudgeUnavailableError(type(exc).__name__, status) from None

    def _result(self, response, span, schema):
        usage.record(usage.JUDGE, self.model, response)
        try:
            content = response.choices[0].message.content
        except (AttributeError, IndexError, TypeError):
            content = None
        span.record(output=[{"role": "assistant", "content": content or ""}],
                    metrics=_token_metrics(getattr(response, "usage", None)))
        if not content or not content.strip():
            span.fail("EmptyResponse")
            raise JudgeUnavailableError("EmptyResponse")
        if schema is None:
            return content
        try:
            return schema.model_validate_json(_json_text(content))
        except ValidationError:
            span.fail("InvalidJSON")
            raise JudgeUnavailableError("InvalidJSON") from None

    async def _send(self, prompt, schema, json_mode):
        self.budget.reserve(self.model)
        await self.pacer.acquire()
        with observability.llm("judge", model=self.model, provider=self.provider) as span:
            span.record(input=[{"role": "user", "content": prompt}],
                        metadata={"temperature": 0, "response_format": self._format_name(schema, json_mode)})
            try:
                response = await self._client(sync=False).chat.completions.create(
                    **self._request_options(prompt, schema, json_mode))
            except Exception as exc:
                self._raise_for(exc, span, schema, json_mode)
            return self._result(response, span, schema)

    def _send_blocking(self, prompt, schema, json_mode):
        self.budget.reserve(self.model)
        self.pacer.acquire_blocking(self._blocking_sleep)
        with observability.llm("judge", model=self.model, provider=self.provider) as span:
            span.record(input=[{"role": "user", "content": prompt}],
                        metadata={"temperature": 0, "response_format": self._format_name(schema, json_mode)})
            try:
                response = self._client(sync=True).chat.completions.create(
                    **self._request_options(prompt, schema, json_mode))
            except Exception as exc:
                self._raise_for(exc, span, schema, json_mode)
            return self._result(response, span, schema)

    async def _generate_once(self, prompt, schema):
        try:
            return await self._send(prompt, schema, json_mode=False)
        except _SchemaRejected:
            return await self._send(prompt, schema, json_mode=True)

    async def a_generate(self, prompt: str, schema: Optional[Type[BaseModel]] = None):
        """The judge's reply: a validated `schema` instance, or text without a schema."""
        try:
            return await self._generate_once(prompt, schema)
        except _RateLimited:
            logger.warning("Judge rate-limited (HTTP 429); retrying once in %.0f s", self.rate_limit_wait)
        await self._sleep(self.rate_limit_wait)
        try:
            return await self._generate_once(prompt, schema)
        except _RateLimited:
            raise JudgeRateLimited(self.model) from None

    def generate(self, prompt: str, schema: Optional[Type[BaseModel]] = None):
        """Sync counterpart of `a_generate`. DeepEval calls it only outside async mode."""
        def once():
            try:
                return self._send_blocking(prompt, schema, json_mode=False)
            except _SchemaRejected:
                return self._send_blocking(prompt, schema, json_mode=True)

        try:
            return once()
        except _RateLimited:
            logger.warning("Judge rate-limited (HTTP 429); retrying once in %.0f s", self.rate_limit_wait)
        self._blocking_sleep(self.rate_limit_wait)
        try:
            return once()
        except _RateLimited:
            raise JudgeRateLimited(self.model) from None


_gemini_judge_class = None


def gemini_judge_class():
    """`GeminiJudge(DeepEvalBaseLLM)`, built on first use so DeepEval loads only for a run."""
    global _gemini_judge_class
    if _gemini_judge_class is None:
        from .metrics import load_deepeval

        base = load_deepeval().models.DeepEvalBaseLLM

        class GeminiJudge(base):
            """DeepEval's judge model; every request goes through `JudgeClient`."""

            def __init__(self, client: JudgeClient):
                self.client = client
                super().__init__(model=client.model)

            def load_model(self, *args, **kwargs):
                return self.client

            def get_model_name(self, *args, **kwargs) -> str:
                return self.client.model

            def generate(self, prompt, schema=None, **kwargs):
                try:
                    return self.client.generate(prompt, schema)
                except TypeError:
                    # DeepEval retries without the schema on TypeError; never let one escape.
                    raise JudgeUnavailableError("TypeError") from None

            async def a_generate(self, prompt, schema=None, **kwargs):
                try:
                    return await self.client.a_generate(prompt, schema)
                except TypeError:
                    raise JudgeUnavailableError("TypeError") from None

        _gemini_judge_class = GeminiJudge
    return _gemini_judge_class


def create_judge(settings, pacer: RequestPacer, budget: RunBudget, **client_options):
    """The judge for one run, as a DeepEval model. Imports DeepEval."""
    return gemini_judge_class()(JudgeClient(settings, pacer, budget, **client_options))
