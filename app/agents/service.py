"""
Answers one question with the three agents.

    outcome = await answer_with_agents("What can Kai do?", PipelineConfig(model="gemma-4-31b"))

The result is an AnswerOutcome like a single-agent one, whose response also has
`review`, `retried`, `steps` and `requests`.
"""

import asyncio
import importlib
import logging
import time
from typing import Any, Dict, Optional

from ..core import observability
from ..core.config import get_settings
from ..services.pipeline_config import PipelineConfig
from ..services.rag import NO_RESULTS_TEXT, RETRIEVAL_ERROR_TEXT, AnswerOutcome, Written, rag_service
from .run import AgentRun, choose_models

logger = logging.getLogger(__name__)

_STATUS = {"approve": "approved", "rewrite": "rejected", "research": "rejected", "unreviewed": "unreviewed"}


async def answer_with_agents(
    question: str, config: Optional[PipelineConfig] = None, *, rag=rag_service, settings=None, server=None
) -> AnswerOutcome:
    """The agents' answer. Raises AgentsRefused, before any request, when a model can't be used.

    `server` is the MCP server to use instead of a new one, for tests.
    """
    config = config or PipelineConfig()
    answer_spec, agent_spec = choose_models(settings or get_settings(), config.model)
    started = time.time()
    # LangGraph and MCP take seconds to load on a small server, so in a thread the first time.
    graph = await asyncio.to_thread(importlib.import_module, "app.agents.graph")

    with observability.workflow("answer_question_agents") as span:
        span.record(input=question, metadata={"top_k": config.top_k})
        state, run = await graph.run_agents(
            question, lambda toolbox: AgentRun(config, answer_spec, agent_spec, toolbox, rag), server)
        response = _response(rag, run, state, started)
        if span.recording:
            first = state["evidence"][0]["similarity"] if state["evidence"] else None
            rag.check_answer(span, response, first)
        _describe(span, run, response)
    return AnswerOutcome(response=response, passages=rag.passages_of(state["evidence"]))


def _response(rag, run: AgentRun, state, started: float) -> Dict[str, Any]:
    """The response of `/answer`, plus how the agents got there."""
    evidence, draft, review = state["evidence"], state["draft"], state["review"]
    ids = [found["chunk_id"] for found in evidence]
    failed = next((step["failure"] for step in reversed(run.steps)
                   if step["agent"] == "answerer" and "failure" in step), None)
    written = Written(draft, run.answer_spec.key, run.answer_requests, failure=failed)
    if state["stopped"] == "error":
        response = rag.build_response(started, RETRIEVAL_ERROR_TEXT, [], [], "error")
    elif state["stopped"] == "no_results":
        response = rag.build_response(started, NO_RESULTS_TEXT, [], [], "no_results")
    elif draft is None:
        response = rag.build_response(started, rag.extractive_answer(evidence), ids, ids, "extractive", evidence,
                                      written)
    else:
        response = rag.build_response(started, draft, rag.extract_citations(draft, evidence), ids, "generated",
                                      evidence, written)
    return {
        **response,
        # A second draft that couldn't be written leaves the first one, as it was reviewed.
        "review": {"status": _STATUS[review["verdict"]] if review else None,
                   "reasons": review["reasons"] if review else []},
        "retried": len(run.steps) > 3,  # each agent works once without a retry
        "steps": run.steps,
        "requests": dict(run.requests),
    }


def _describe(span, run: AgentRun, response: Dict[str, Any]) -> None:
    """The outcome on the trace's root span and in one log line, without any text of the question."""
    debug, status = response["debug"], response["review"]["status"] or "none"
    retried = "true" if response["retried"] else "false"
    span.record(
        output=response["text"],
        metadata={"answer_mode": debug["answer_mode"], "citations": response["citations"],
                  "latency_ms": debug["latency_ms"], "model_key": run.answer_spec.key,
                  "provider": run.answer_spec.provider, "agent_model": run.agent_spec.key,
                  "model_retries": run.model_retries, "tool_failures": run.tool_failures},
        tags={"answer_mode": debug["answer_mode"], "review_status": status, "retried": retried},
    )
    trace_id = observability.current_trace_id()
    logger.info("Agents finished: mode=%s review=%s retried=%s model=%s latency=%sms citations=%s%s",
                debug["answer_mode"], status, retried, run.answer_spec.model, debug["latency_ms"],
                len(response["citations"]), f" trace_id={trace_id}" if trace_id else "")
