"""
Model use of one evaluated case: tokens, and the model that served each request.

Services report each provider response here:

    usage.record("answer", self.model, response)

`record` does nothing unless a collector is active, so visitors' questions are
never counted. Evaluation runs activate one around each case:

    with usage.collect() as used:
        ...
    used.to_dict()

The collector is shared by the asyncio tasks started inside the block, because
they copy the context. Recording never raises.
Design: openspec/changes/ai-experiment-lab/design.md, Decision 6.
"""

import logging
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Dict, Iterator, List, Optional, Tuple

logger = logging.getLogger(__name__)

ANSWER, EMBEDDING, JUDGE = "answer", "embedding", "judge"


def _count(value: Any) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _first_count(usage: Any, *names: str) -> Optional[int]:
    return next((count for count in (_count(getattr(usage, name, None)) for name in names) if count is not None), None)


def token_counts(role: str, usage: Any) -> Tuple[Optional[int], Optional[int]]:
    """(input, output) tokens from a provider's usage object; None for a count it doesn't report.

    Reasoning tokens are billed as output. Gemini's OpenAI-compatible endpoint is
    reported to leave them out of `completion_tokens` but not out of
    `total_tokens`, so output is whichever reading is larger.
    """
    used_in = _first_count(usage, "prompt_tokens", "input_tokens")
    if role == EMBEDDING:
        return used_in, (0 if used_in is not None else None)
    used_out = _first_count(usage, "completion_tokens", "output_tokens")
    total = _count(getattr(usage, "total_tokens", None))
    if total is not None and used_in is not None and total >= used_in:
        used_out = max(used_out or 0, total - used_in)
    return used_in, used_out


class UsageCollector:
    """Adds up the responses recorded in one `collect()` block, by role and model."""

    def __init__(self):
        self._entries: Dict[Tuple[str, str, Optional[str]], Dict[str, Any]] = {}

    def add(self, role: str, model: str, served_model: Optional[str],
            input_tokens: Optional[int], output_tokens: Optional[int]) -> None:
        entry = self._entries.get((role, model, served_model))
        if entry is None:
            self._entries[(role, model, served_model)] = {
                "model": model, "served_model": served_model, "requests": 1,
                "input_tokens": input_tokens, "output_tokens": output_tokens,
            }
            return
        entry["requests"] += 1
        for key, value in (("input_tokens", input_tokens), ("output_tokens", output_tokens)):
            # One unreported count makes the sum unknown: a partial sum would look like a real one.
            entry[key] = None if entry[key] is None or value is None else entry[key] + value

    def to_dict(self) -> Dict[str, List[Dict[str, Any]]]:
        """{role: [{model, served_model, requests, input_tokens, output_tokens}]}, roles used only."""
        roles: Dict[str, List[Dict[str, Any]]] = {}
        for (role, _, _), entry in self._entries.items():
            roles.setdefault(role, []).append(dict(entry))
        return roles


_collector: ContextVar[Optional[UsageCollector]] = ContextVar("usage_collector", default=None)


@contextmanager
def collect() -> Iterator[UsageCollector]:
    """Collect the model use of everything that runs inside the block."""
    collector = UsageCollector()
    token = _collector.set(collector)
    try:
        yield collector
    finally:
        _collector.reset(token)


def record(role: str, model: str, response: Any) -> None:
    """Count one provider response. Does nothing without an active collector, and never raises."""
    collector = _collector.get()
    if collector is None:
        return
    try:
        served = getattr(response, "model", None)
        served = served if isinstance(served, str) and served else None
        collector.add(role, model, served, *token_counts(role, getattr(response, "usage", None)))
    except Exception as exc:
        logger.warning("Could not record model use: %s", type(exc).__name__)


def record_failure(role: str, model: str) -> None:
    """Count one request that brought no response. Providers charge no tokens for those."""
    collector = _collector.get()
    if collector is not None:
        collector.add(role, model, None, 0, 0)
