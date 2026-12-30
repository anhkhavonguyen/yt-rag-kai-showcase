"""The Answerer: writes the draft, with the same rules and settings as a single-agent answer."""

from typing import Any, Dict

from langgraph.runtime import Runtime

from ..services.llm.base import ProviderFailure
from .run import AgentRun
from .state import State


async def answerer(state: State, runtime: Runtime[AgentRun]) -> Dict[str, Any]:
    run = runtime.context
    with run.step("answerer") as (step, span):
        span.record(input=state["question"], metadata={"model_key": run.answer_spec.key})
        reasons = state["review"]["reasons"] if state["review"] else ()
        try:
            draft = await run.write_draft(state["question"], state["evidence"], reasons)
        except ProviderFailure as failed:
            step["failure"] = failed.kind
            span.record(metadata={"failure": failed.kind})
            return {"stopped": "model_failed"}
        span.record(output=draft)
        return {"draft": draft, "drafts": state["drafts"] + 1}
