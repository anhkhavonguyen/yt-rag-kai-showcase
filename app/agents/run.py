"""
One question's limits, counts and clock. Every request and tool call of the agents goes through here.

Loads neither LangGraph nor MCP, so the web app can check and show the limits at any time.
"""

import json
import logging
import time
from collections import Counter
from contextlib import contextmanager
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

from ..core import observability
from ..services.llm import catalog, registry
from ..services.llm.base import (
    ERROR,
    GenerateOptions,
    Generation,
    Message,
    NoRetries,
    ProviderFailure,
    count_attempts,
    current_gate,
    use_gate,
)
from ..services.pipeline_config import DEFAULT_MODEL, PipelineConfig
from .state import MAX_DRAFTS, Finding

logger = logging.getLogger(__name__)

MAX_QUESTION_CHARS = 500
MAX_FURTHER_CALLS = 3                        # after the first search, each time the Researcher works
MAX_TOOL_CALLS = 1 + 2 * MAX_FURTHER_CALLS
MAX_AGENT_REQUESTS = 4                       # Researcher and Reviewer, twice each
MAX_ANSWER_REQUESTS = MAX_DRAFTS             # without retries after a temporary failure
MAX_EVIDENCE = 8
RETRY_BEFORE_S = 45.0                        # a rejected draft isn't retried after this long


class AgentsRefused(ValueError):
    """A question can't be asked with these settings. The message is for the owner."""


def choose_models(settings, model: str = DEFAULT_MODEL) -> Tuple[catalog.ModelSpec, catalog.ModelSpec]:
    """(the answering model, the agents' model). Raises AgentsRefused; makes no request."""
    try:
        listed, agents = catalog.models(settings), catalog.agent_model(settings)
    except catalog.CatalogError as exc:
        raise AgentsRefused(str(exc)) from None
    if model not in listed:
        raise AgentsRefused("This model isn't in the model list")
    for name, spec in (("AGENT_MODEL", agents), ("The answering model", listed[model])):
        if reason := catalog.unavailable_reason(spec, settings):
            raise AgentsRefused(f"{name}: {spec.key} {catalog.explain(reason, spec)}")
    return listed[model], agents


class AgentRun:
    """What one question has used so far, and the only way its agents reach models and tools."""

    def __init__(self, config: PipelineConfig, answer_spec, agent_spec, toolbox, rag):
        self.config, self.answer_spec, self.agent_spec = config, answer_spec, agent_spec
        self.toolbox, self.rag = toolbox, rag
        self.steps: List[Dict[str, Any]] = []
        self.requests: Counter = Counter()  # by model ID, retries included
        self.answer_requests = 0
        self.model_retries = 0
        self.tool_failures = 0
        self._agent_requests = 0
        self._tool_calls = 0
        self._called: set = set()
        self._paced = 0.0
        self._started = time.monotonic()

    def elapsed(self) -> float:
        """Seconds since the question arrived, without waiting for an evaluation run's pace."""
        return time.monotonic() - self._started - self._paced

    @contextmanager
    def step(self, agent: str) -> Iterator[Tuple[Dict[str, Any], Any]]:
        """One agent's turn, as (its entry in the response, its span)."""
        entry: Dict[str, Any] = {"agent": agent, "duration_ms": 0}
        self.steps.append(entry)
        started = time.monotonic()
        with observability.agent(agent) as span:
            try:
                yield entry, span
            finally:
                entry["duration_ms"] = round((time.monotonic() - started) * 1000)

    # --- Models ------------------------------------------------------------------------------

    async def write_draft(self, question: str, evidence: List[Finding], guidance: Sequence[str]) -> str:
        """A draft by the answering model, asked like for a single-agent answer. Raises ProviderFailure."""
        await self._pace()
        choice = {} if self.answer_spec.key == DEFAULT_MODEL else {"model": self.answer_spec.key}
        with count_attempts() as attempts:
            try:
                return await self.rag.chat_service.generate_answer(question, evidence, guidance=guidance, **choice)
            finally:
                self.answer_requests += self._count(self.answer_spec, attempts.sent)

    async def ask_agent_model(self, messages: List[Message], options: GenerateOptions) -> Generation:
        """A reply of the agents' model, which is never asked twice. Raises ProviderFailure."""
        if self._agent_requests >= MAX_AGENT_REQUESTS:
            raise ProviderFailure(ERROR, "RequestLimit")
        self._agent_requests += 1
        await self._pace()
        with count_attempts() as attempts, use_gate(NoRetries()):
            try:
                return await registry.get_model(self.agent_spec.key).generate(messages, options)
            finally:
                self._count(self.agent_spec, attempts.sent)

    async def _pace(self) -> None:
        started = time.monotonic()
        await current_gate().pace()
        self._paced += time.monotonic() - started

    def _count(self, spec, sent: int) -> int:
        sent = max(sent, 1)
        self.requests[spec.model] += sent
        self.model_retries += sent - 1
        return sent

    # --- Tools ---------------------------------------------------------------------------------

    async def use_tool(self, step: Dict[str, Any], name: str, arguments: Dict[str, Any]) -> Optional[List[Finding]]:
        """The passages a tool returns, or None when it failed. A repeated call isn't made and returns none."""
        call = name, json.dumps(self.toolbox.with_defaults(name, arguments), sort_keys=True)
        if call in self._called or self._tool_calls >= MAX_TOOL_CALLS:
            return []
        self._called.add(call)
        self._tool_calls += 1
        entry = {"name": name, "asked_for": str(arguments.get("query") or arguments.get("document_id")), "results": None}
        step["tool_calls"].append(entry)
        findings = await self.toolbox.call(name, arguments)
        if findings is None:
            self.tool_failures += 1
        else:
            entry["results"] = len(findings)
        return findings
