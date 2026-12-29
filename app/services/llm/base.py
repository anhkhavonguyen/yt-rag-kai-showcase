"""
What every chat model has in common: a request's options, its result, its failures
and the gate it passes.

Nothing here knows a provider or a model name.
Design: openspec/changes/add-llm-providers/design.md, Decisions 1, 5 and 6.
"""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Dict, Iterator, List, Optional, Protocol, Sequence, Tuple, Type

from pydantic import BaseModel

Message = Dict[str, Any]

# The kinds of failure. A caller decides by kind, never by a provider's text.
NOT_CONFIGURED = "not_configured"  # no usable key, or the model isn't available
BUSY = "busy"                      # a short rate limit: works again within a minute
QUOTA = "quota"                    # the day's requests or the credits are used up
TIMEOUT = "timeout"                # the time limit was reached
UNAVAILABLE = "unavailable"        # the provider, host or model can't be reached
ERROR = "error"                    # anything else, including a reply without a usable text
FAILURE_KINDS = (NOT_CONFIGURED, BUSY, QUOTA, TIMEOUT, UNAVAILABLE, ERROR)


class ProviderFailure(RuntimeError):
    """A chat model gave no usable reply.

    Carries the kind, the error type and the HTTP status only. Provider messages
    can echo request or account details, so they never get in here.
    """

    def __init__(self, kind: str, error_type: str, http_status: Optional[int] = None):
        if kind not in FAILURE_KINDS:
            raise ValueError(f"unknown failure kind {kind!r}")
        self.kind = kind
        self.error_type = error_type
        self.http_status = http_status
        status = f", HTTP {http_status}" if http_status else ""
        super().__init__(f"{kind} ({error_type}{status})")


@dataclass(frozen=True)
class ToolCall:
    """A tool the model asks for. `arguments` is the model's JSON text, not yet checked."""

    id: str
    name: str
    arguments: str


@dataclass(frozen=True)
class GenerateOptions:
    """What a caller wants beyond a text. The model's entry says what it supports.

    `reply` asks for JSON that fits this model; `tools` are function schemas in
    OpenAI's format.
    """

    reply: Optional[Type[BaseModel]] = None
    tools: Sequence[Dict[str, Any]] = ()


@dataclass(frozen=True)
class Generation:
    """A model's reply, in the same shape for every provider. None means "not reported"."""

    text: str
    provider: str
    model: str                       # the model ID that was requested
    served_model: Optional[str]      # the model the provider says it used
    latency_ms: int                  # all attempts, without the waiting between them
    input_tokens: Optional[int]
    output_tokens: Optional[int]
    finish_reason: Optional[str]
    attempts: int = 1
    data: Optional[BaseModel] = None  # the checked reply, when GenerateOptions.reply was set
    tool_calls: Tuple[ToolCall, ...] = ()


class ChatModel(Protocol):
    """A chat model that can be asked. Raises ProviderFailure when it gives no usable reply."""

    async def generate(self, messages: List[Message], options: GenerateOptions = GenerateOptions()) -> Generation: ...


# --- The gate ---------------------------------------------------------------------------


class RequestGate:
    """What a caller wants to decide or know about requests made on its behalf.

    A model's first request is the caller's own decision. Before each further one
    the provider asks `allow_retry`, and it reports what it spent waiting. This one
    allows everything and paces nothing; an evaluation run brings its own.
    """

    def __init__(self) -> None:
        self.waited_ms = 0

    def allow_retry(self, quota: str) -> bool:
        """Whether one more request may be made on this quota. True reserves it."""
        return True

    def give_back(self, quota: str) -> None:
        """A reserved request wasn't needed."""

    async def pace(self) -> None:
        """Wait until the next request may start."""

    def add_wait(self, seconds: float) -> None:
        """Time spent waiting, which isn't the model's latency."""
        self.waited_ms += round(max(seconds, 0) * 1000)


class NoRetries(RequestGate):
    """Every model is asked once, for a caller who can't wait."""

    def allow_retry(self, quota: str) -> bool:
        return False


_gate: ContextVar[Optional[RequestGate]] = ContextVar("llm_request_gate", default=None)


def current_gate() -> RequestGate:
    """The gate of the surrounding `use_gate` block, else one that allows everything."""
    return _gate.get() or RequestGate()


@contextmanager
def use_gate(gate: RequestGate) -> Iterator[RequestGate]:
    """Every model request made inside the block passes this gate."""
    token = _gate.set(gate)
    try:
        yield gate
    finally:
        _gate.reset(token)


# --- Attempts -----------------------------------------------------------------------------


@dataclass
class Attempts:
    """How many requests were sent inside a `count_attempts` block, failed ones included."""

    sent: int = 0

    @property
    def retries(self) -> int:
        return max(self.sent - 1, 0)


_attempts: ContextVar[Optional[Attempts]] = ContextVar("llm_attempts", default=None)


@contextmanager
def count_attempts() -> Iterator[Attempts]:
    """Count the model requests made inside the block, whether they succeed or fail."""
    attempts = Attempts()
    token = _attempts.set(attempts)
    try:
        yield attempts
    finally:
        _attempts.reset(token)


def report_attempts(sent: int) -> None:
    """Called by a provider for the requests it sent."""
    attempts = _attempts.get()
    if attempts is not None:
        attempts.sent += sent
