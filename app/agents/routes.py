"""
The Agents page and its API (admin only).

`create_router` gets the access checks from app/main.py, which avoids a circular
import. Loads neither LangGraph nor MCP; the first question does.
Design: openspec/changes/agentic-rag-langgraph-mcp/design.md, Decision 12.
"""

import logging
from typing import Any, Callable, Dict

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import ValidationError

from ..core.observability import error_label
from ..models.requests import AgentQuestionRequest
from ..services.llm import catalog
from ..services.pipeline_config import PipelineConfig
from .run import (
    MAX_AGENT_REQUESTS,
    MAX_ANSWER_REQUESTS,
    MAX_QUESTION_CHARS,
    AgentsRefused,
    choose_models,
)
from .service import answer_with_agents

logger = logging.getLogger(__name__)

PAGE = "/admin/agents"
API = "/admin/api/agents"
_NO_STORE = {"Cache-Control": "no-store"}


def _refused(status: int, detail: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"detail": detail})


def _overview(settings) -> Dict[str, Any]:
    """What the page shows before a question. Raises AgentsRefused when the agents can't work at all."""
    _, agents = choose_models(settings)
    models = []
    for spec in catalog.models(settings).values():
        reason = catalog.unavailable_reason(spec, settings)
        models.append({
            "key": spec.key, "label": spec.label, "available": reason is None,
            "reason": catalog.explain(reason, spec) if reason else None,
            "most_requests": MAX_ANSWER_REQUESTS, "most_retries": MAX_ANSWER_REQUESTS * spec.max_retries,
        })
    return {"models": models, "agent_model": {"label": agents.label, "most_requests": MAX_AGENT_REQUESTS},
            "max_question_chars": MAX_QUESTION_CHARS}


def create_router(*, settings, signed_in: Callable[[Request], bool], require_read: Callable,
                  require_write: Callable) -> APIRouter:
    router = APIRouter(include_in_schema=False)
    answering = False

    @router.get(PAGE)
    async def agents_page(request: Request):
        """The page for the signed-in admin, else 303 to the sign-in page. Never cached."""
        if signed_in(request):
            return FileResponse("static/admin-agents.html", headers=_NO_STORE)
        return RedirectResponse("/admin/login", status_code=303, headers=_NO_STORE)

    @router.get(API, dependencies=[Depends(require_read)])
    async def overview():
        """The models to choose from, the most requests one question can make, and whether one is being answered."""
        try:
            return {**_overview(settings), "busy": answering}
        except AgentsRefused as refused:
            return _refused(409, str(refused))

    @router.post(API + "/answer", dependencies=[Depends(require_write)])
    async def answer(request: Request):
        """Answer {"question", "model"?} with the agents.

        400 invalid body or a model that can't be used, never repeating what was sent;
        403 in production without SEED_TOKEN; 409 while another question is being answered.
        """
        nonlocal answering
        if settings.environment == "production" and not settings.seed_token:
            return _refused(403, "Set SEED_TOKEN to use the agents in production")
        try:
            asked = AgentQuestionRequest.model_validate_json(await request.body())
        except ValidationError:
            return _refused(400, f"Send a question of 1 to {MAX_QUESTION_CHARS} characters, and optionally a model")
        if answering:
            return _refused(409, "The agents are answering another question. Please try again shortly.")
        answering = True
        try:
            return (await answer_with_agents(asked.question, PipelineConfig(model=asked.model), settings=settings)).response
        except AgentsRefused as refused:
            return _refused(400, str(refused))
        except Exception as exc:
            logger.error("The agents failed: %s", error_label(exc))
            return _refused(500, f"The agents failed unexpectedly ({type(exc).__name__}). The server log may say more.")
        finally:
            answering = False

    return router
