# Copyright 2024
# Directory: yt-rag/app/main.py

"""
FastAPI application for RAG (Retrieval-Augmented Generation) backend.
Provides endpoints for document seeding and question answering with citations.
"""

import hmac
import logging
import time
import uuid
from contextlib import asynccontextmanager
from typing import Optional
from urllib.parse import urlsplit
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, RedirectResponse, Response, JSONResponse
from pydantic import ValidationError

from .agents.routes import create_router as create_agents_router
from .core import admin_session, observability
from .core.config import get_settings
from .core.database import db
from .models.requests import SeedRequest, AnswerRequest, EvaluationRunRequest
from .models.responses import SeedResponse, AnswerResponse, HealthResponse
from .services.llm.registry import announce_fallback, visitor_fallback
from .services.rag import rag_service
from .data.default_documents import DEFAULT_DOCUMENTS
# AI Evaluation (admin only). None of these import DeepEval; a run does, in the background.
from .evaluation import quotas, runner as evaluation_runner
from .evaluation.dataset import DatasetError, load_dataset
from .evaluation.manager import manager as evaluation_manager
from .evaluation.metrics import deepeval_installed
from .evaluation.scoring import budget_status
from .evaluation.store import EvaluationStore, effective_status, utc_now
from .experiments.routes import create_router as create_experiments_router
from .experiments.runner import Lab
from .experiments.store import ExperimentStore

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

settings = get_settings()

_seed_bearer = HTTPBearer(auto_error=False)

# Admin pages and their redirects are never cached, so signing out or a session
# ending always shows in the browser.
_NO_STORE = {"Cache-Control": "no-store"}


def _is_seed_token(provided: str, expected: str) -> bool:
    """Whether `provided` is the admin token, compared as UTF-8 bytes in constant time."""
    try:
        provided_bytes = provided.encode()
    except UnicodeEncodeError:  # e.g. a lone surrogate from a JSON body: never the token
        return False
    return hmac.compare_digest(provided_bytes, expected.encode())


def _has_admin_session(request: Request, token: str) -> bool:
    """Whether the request carries a valid admin session cookie for `token`."""
    value = request.cookies.get(admin_session.COOKIE_NAME)
    return admin_session.is_valid(value, token, time.time())


def admin_signed_in(request: Request) -> bool:
    """Whether the request may use the admin page.

    True when no token is configured (local development), or when the request
    carries a valid admin session for SEED_TOKEN.
    """
    token = settings.seed_token
    if not token:
        return True
    return _has_admin_session(request, token)


def _origin_is_this_site(request: Request) -> bool:
    """Whether the request's Origin names the host the request was sent to.

    Hosts are compared, not schemes: behind the hosting proxy the app sees http
    while browsers send https. A missing Origin or "Origin: null" doesn't match.
    """
    origin = request.headers.get("origin")
    host = request.headers.get("host")
    if not origin or not host:
        return False
    try:
        origin_host = urlsplit(origin).netloc
    except ValueError:  # e.g. a malformed IPv6 address
        return False
    return bool(origin_host) and origin_host == host


async def require_seed_access(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_seed_bearer),
) -> None:
    """Reject /seed requests from anyone but the admin, when SEED_TOKEN is configured.

    The admin is a request with "Authorization: Bearer <SEED_TOKEN>", or one from
    the signed-in admin page: a valid session cookie, sent from this site.
    """
    expected = settings.seed_token
    if not expected:
        return  # no token configured: /seed stays open (local development)
    provided = credentials.credentials if credentials else ""
    if _is_seed_token(provided, expected):
        return
    if _origin_is_this_site(request) and _has_admin_session(request, expected):
        return
    raise HTTPException(
        status_code=401,
        detail="Missing or invalid admin token",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def require_admin_read(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_seed_bearer),
) -> None:
    """Let only the admin read evaluation runs, when SEED_TOKEN is configured.

    Accepts the bearer token or a valid session cookie, with no Origin check:
    browsers send no Origin on same-origin GETs, the SameSite=Strict cookie never
    comes from another site, and these GETs change nothing.
    """
    expected = settings.seed_token
    if not expected:
        return
    provided = credentials.credentials if credentials else ""
    if _is_seed_token(provided, expected) or _has_admin_session(request, expected):
        return
    raise HTTPException(
        status_code=401,
        detail="Missing or invalid admin token",
        headers={"WWW-Authenticate": "Bearer"},
    )


def warn_if_seed_unprotected() -> None:
    """Log a warning when a production deployment leaves /seed open."""
    if settings.environment == "production" and not settings.seed_token:
        logger.warning("SEED_TOKEN is not set: anyone can overwrite the knowledge base via POST /seed")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan events."""
    # Startup
    logger.info("Starting RAG API application")
    # First, so the rest of startup can be traced. Never raises: on any problem
    # tracing stays off with one warning.
    observability.setup(settings)
    warn_if_seed_unprotected()
    # Stops the start when the model list or the fallback for visitors is set wrongly.
    announce_fallback(settings)

    try:
        # Initialize database connection
        await db.connect()
        
        # Check database schema
        await db.initialize_schema()
        
        logger.info("Application startup completed successfully")
        
    except Exception as e:
        logger.error(f"Application startup failed: {observability.error_label(e)}")
        raise
    
    yield
    
    # Shutdown
    logger.info("Shutting down RAG API application")
    # A dashboard evaluation still running is cancelled and marked interrupted.
    await evaluation_manager.shutdown()
    await db.disconnect()
    # Send traces still buffered, e.g. when the free instance spins down.
    try:
        observability.flush()
    except Exception as e:
        logger.warning(f"Could not send pending traces at shutdown: {type(e).__name__}")


# Create FastAPI application
app = FastAPI(
    title="RAG AI Agent Backend",
    description="A minimal, production-ready FastAPI backend demonstrating Retrieval-Augmented Generation (RAG) with vector similarity search.",
    version="1.0.0",
    lifespan=lifespan
)

# Configure CORS for frontend integration
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",  # NextJS default
        "http://localhost:3001",  # Alternative port
        "https://yt-rag.vercel.app",  # Production frontend
        "*"  # Allow all for development (remove in production)
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Mount static files for the chat interface
app.mount("/static", StaticFiles(directory="static"), name="static")


@app.get("/chat", tags=["General"])
async def chat_interface():
    """Serve the chat interface."""
    return FileResponse("static/chat.html")


@app.get("/admin", include_in_schema=False)
async def admin_interface(request: Request):
    """Serve the knowledge base admin page to the signed-in admin.

    Without a valid admin session (when SEED_TOKEN is configured) this answers 303
    to the sign-in page /admin/login. Neither answer is cached.
    """
    if admin_signed_in(request):
        return FileResponse("static/admin.html", headers=_NO_STORE)
    return RedirectResponse("/admin/login", status_code=303, headers=_NO_STORE)


@app.get("/admin/login", include_in_schema=False)
async def admin_login_page(request: Request):
    """Serve the admin sign-in page, or send a signed-in admin on to /admin.

    With no token configured there is nothing to sign in to, so this also answers
    303 to /admin. Neither answer is cached.
    """
    if admin_signed_in(request):
        return RedirectResponse("/admin", status_code=303, headers=_NO_STORE)
    return FileResponse("static/admin-login.html", headers=_NO_STORE)


@app.post("/admin/login", include_in_schema=False)
async def admin_sign_in(request: Request):
    """Start an admin session for the body {"token": "<SEED_TOKEN>"}.

    204 with the session cookie on the right token; 401 on anything else, with no
    cookie. The body is read by hand, so a bad body is a 401 and never echoed back
    (a pydantic body would answer 422 with the input). With no token configured,
    answers 204 without a cookie: the admin page is open anyway.
    """
    expected = settings.seed_token
    if not expected:
        return Response(status_code=204)
    try:
        body = await request.json()
    except ValueError:  # not JSON, or not UTF-8
        body = None
    provided = body.get("token") if isinstance(body, dict) else None
    if not isinstance(provided, str) or not _is_seed_token(provided, expected):
        logger.warning("Admin sign-in failed")  # never the body or the token
        return JSONResponse(status_code=401, content={"detail": "Admin token rejected"})
    response = Response(status_code=204)
    response.set_cookie(
        admin_session.COOKIE_NAME,
        admin_session.issue(expected, time.time()),
        max_age=admin_session.SESSION_SECONDS,
        path="/",
        secure=settings.environment == "production",
        httponly=True,
        samesite="strict",
    )
    return response


@app.get("/admin/evaluation", include_in_schema=False)
async def evaluation_page(request: Request):
    """Serve the AI Evaluation page to the signed-in admin, else 303 to /admin/login. Never cached."""
    if admin_signed_in(request):
        return FileResponse("static/admin-evaluation.html", headers=_NO_STORE)
    return RedirectResponse("/admin/login", status_code=303, headers=_NO_STORE)


# --- AI Evaluation API (admin only; app/evaluation/, README "AI Evaluation") ---------

evaluation_store = EvaluationStore(db)
_STORAGE_MISSING = "Evaluation storage isn't set up: run sql/eval_schema.sql in Supabase"
_SELECTION_INVALID = "The selection is invalid: an unknown case ID or tag, or no cases selected"


def _evaluation_error(exc: evaluation_runner.PreflightError) -> JSONResponse:
    """A refused run as {detail}, by its status. Selection errors never echo the request."""
    detail = _SELECTION_INVALID if isinstance(exc, evaluation_runner.SelectionRefused) else str(exc)
    return JSONResponse(status_code=exc.status, content={"detail": detail})


@app.post("/admin/api/evaluations", include_in_schema=False, dependencies=[Depends(require_seed_access)])
async def start_evaluation(request: Request):
    """Estimate a run (dry_run, 200) or start one in the background (202).

    400 invalid body or selection, never echoed; 403 in production without
    SEED_TOKEN; 409 a run active, the knowledge base missing expected documents,
    or a daily budget exceeded; 503 storage missing, or DeepEval not on this server.
    """
    if settings.environment == "production" and not settings.seed_token:
        return JSONResponse(status_code=403, content={"detail": "Set SEED_TOKEN to run evaluations in production"})
    raw = await request.body()
    try:
        payload = EvaluationRunRequest.model_validate_json(raw) if raw.strip() else EvaluationRunRequest()
    except (ValidationError, ValueError) as exc:
        fields = sorted({str(e["loc"][0]) for e in exc.errors() if e.get("loc")}) if isinstance(exc, ValidationError) else []
        detail = f"Invalid request: {', '.join(fields)}" if fields else "Invalid request body"
        return JSONResponse(status_code=400, content={"detail": detail})

    run_request = evaluation_runner.RunRequest(
        case_ids=payload.case_ids, tags=payload.tags, limit=payload.limit, top_k=payload.top_k,
        include_reason=payload.include_reason, note=payload.note,
    )
    try:
        if payload.dry_run:
            prepared = await evaluation_runner.preflight(
                run_request, store=evaluation_store, rag=rag_service, settings=settings, trigger="admin",
                require_library=False, check_active=False,
            )
            return prepared.describe()
        prepared = await evaluation_manager.start(run_request, store=evaluation_store, rag=rag_service,
                                                  settings=settings)
    except evaluation_runner.PreflightError as exc:
        return _evaluation_error(exc)
    return JSONResponse(status_code=202, content={
        "run_id": prepared.id,
        "status": "running",
        "case_count": len(prepared.cases),
        "estimate": prepared.estimate.to_dict(),
    })


@app.get("/admin/api/evaluations", include_in_schema=False, dependencies=[Depends(require_admin_read)])
async def list_evaluations(request: Request):
    """Runs newest first (20 by default, at most 100), the active run and its progress,
    the dataset summary, whether this server can start runs, and today's budget use."""
    try:
        limit = int(request.query_params.get("limit", "20"))
    except ValueError:
        limit = 20
    limit = max(1, min(limit, 100))
    if not evaluation_store.ready():
        return JSONResponse(status_code=503, content={"detail": _STORAGE_MISSING})
    now = utc_now()
    runs = []
    for run in evaluation_store.list_runs(limit):
        runs.append({**run, "status": effective_status(run, now)})
    active = evaluation_store.active_run(now)
    try:
        dataset = load_dataset().summary()
    except DatasetError:
        dataset = None
    # OpenRouter's free models have a budget once its key is set. The page shows the
    # application's own count; a run's checks also ask OpenRouter for its count.
    shared = quotas.shown(settings)
    used = quotas.used_today(evaluation_store, now, shared)
    return {
        "runs": runs,
        "active_run_id": active["id"] if active else None,
        "active_progress": (
            {"done": evaluation_store.results_count(active["id"]), "total": len(active.get("case_ids") or [])}
            if active else None
        ),
        "dataset": dataset,
        "runs_enabled": deepeval_installed(),
        "budget": budget_status(used, quotas.budgets(settings, shared)),
        "defaults": {
            "metrics": list(settings.eval_metric_labels),
            "thresholds": settings.eval_thresholds(),
            "include_reason": settings.eval_include_reason,
            "chat_model": settings.openai_chat_model,
            "judge_model": settings.eval_judge_model,
        },
    }


@app.get("/admin/api/evaluations/{run_id}", include_in_schema=False, dependencies=[Depends(require_admin_read)])
async def get_evaluation(run_id: str):
    """A run with every stored result in selection order; 404 when unknown or malformed."""
    try:
        run_uuid = str(uuid.UUID(run_id))
    except ValueError:
        return JSONResponse(status_code=404, content={"detail": "Evaluation run not found"})
    if not evaluation_store.ready():
        return JSONResponse(status_code=503, content={"detail": _STORAGE_MISSING})
    run = evaluation_store.get_run(run_uuid)
    if run is None:
        return JSONResponse(status_code=404, content={"detail": "Evaluation run not found"})
    return {**run, "status": effective_status(run, utc_now())}


# --- Agents (admin only; app/agents/, README "Agents") ---------------------------------

app.include_router(create_agents_router(
    settings=settings,
    signed_in=admin_signed_in,
    require_read=require_admin_read,
    require_write=require_seed_access,
))


# --- AI Experiment Lab (admin only; app/experiments/, README "AI Experiment Lab") ------

experiment_store = ExperimentStore(db)
app.include_router(create_experiments_router(
    get_lab=lambda: Lab(experiment_store, evaluation_store, rag_service, settings),
    get_manager=lambda: evaluation_manager,
    signed_in=admin_signed_in,
    require_read=require_admin_read,
    require_write=require_seed_access,
))


@app.post("/admin/logout", include_in_schema=False)
async def admin_sign_out():
    """End the admin session in this browser by deleting its cookie (204 either way)."""
    response = Response(status_code=204)
    response.delete_cookie(
        admin_session.COOKIE_NAME,
        path="/",
        secure=settings.environment == "production",
        httponly=True,
        samesite="strict",
    )
    return response


@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    """Handle favicon requests to prevent 404 errors."""
    return Response(status_code=204)  # No Content


@app.get("/", tags=["General"])
async def root():
    """Root endpoint with API information."""
    return {
        "message": "Welcome to RAG AI Agent Backend",
        "version": "1.0.0",
        "docs": "/docs",
        "endpoints": {
            "health": "/healthz",
            "seed": "/seed",
            "answer": "/answer",
            "documents": "/documents",
            "greet": "/greet/{name}"
        }
    }


@app.get("/greet/{name}", tags=["General"])
async def greet(name: str):
    """
    Greet endpoint that returns a personalized greeting.
    
    Args:
        name (str): Name of the person to greet
        
    Returns:
        Personalized greeting message
    """
    return {"message": f"Hello, {name}! I think you are great!"}


@app.get("/healthz", response_model=HealthResponse, tags=["Health"])
async def health_check():
    """Health check endpoint with database connectivity test."""
    try:
        # Test database connection
        db_healthy = await db.health_check()
        
        return HealthResponse(
            status="ok" if db_healthy else "degraded",
            database_connected=db_healthy
        )
        
    except Exception as e:
        logger.error(f"Health check failed: {observability.error_label(e)}")
        raise HTTPException(
            status_code=503,
            detail=f"Service unavailable: {observability.error_label(e)}"
        )


@app.get("/documents", tags=["General"])
async def get_documents():
    """
    Get the default documents used for seeding the knowledge base.
    
    Returns:
        List of default documents with their chunk_id, source, and text
    """
    return {"documents": DEFAULT_DOCUMENTS}


@app.post(
    "/seed",
    response_model=SeedResponse,
    tags=["RAG"],
    dependencies=[Depends(require_seed_access)],
)
async def seed_documents(request: SeedRequest = SeedRequest()):
    """
    Replace the knowledge base with documents.

    If no documents are provided (or an empty list), seeds the default profile documents.
    Documents are chunked, embedded, and stored in the vector database; after
    they're saved, every chunk this seed didn't include is deleted. The response
    reports both counts.
    When SEED_TOKEN is set, requires "Authorization: Bearer <SEED_TOKEN>", or the
    signed-in admin session sent from this site (the admin page).
    """
    try:
        logger.info("Starting document seeding process")
        
        # Convert request documents to the format expected by RAG service
        documents = None
        if request.docs:
            documents = [
                {
                    'chunk_id': doc.chunk_id,
                    'source': doc.source,
                    'text': doc.text
                }
                for doc in request.docs
            ]
        
        # Process documents through RAG pipeline
        result = await rag_service.seed_documents(documents)

        logger.info(f"Seeding completed: {result.inserted} chunks inserted, {result.removed} removed")

        return SeedResponse(inserted=result.inserted, removed=result.removed)
        
    except Exception as e:
        logger.error(f"Seeding failed: {observability.error_label(e)}")
        raise HTTPException(
            status_code=500,
            detail=f"Failed to seed documents: {observability.error_label(e)}"
        )


@app.post("/answer", response_model=AnswerResponse, tags=["RAG"])
async def answer_question(request: AnswerRequest):
    """
    Answer a question using RAG (Retrieval-Augmented Generation).
    
    Pipeline:
    1. Embed the query
    2. Vector similarity search to find relevant chunks
    3. Generate answer using LLM with context
    4. Return answer with citations and debug info
    """
    try:
        # The length only: what visitors ask never reaches the log.
        logger.info(f"Processing query of {len(request.query)} characters")
        
        # Process query through RAG pipeline. Only here may another model answer
        # when the configured one can't.
        with visitor_fallback(settings):
            result = await rag_service.answer_query(
                query=request.query,
                top_k=request.top_k
            )
        
        # Convert to response model
        response = AnswerResponse(
            text=result['text'],
            citations=result['citations'],
            sources=result.get('sources', []),
            debug={
                'top_doc_ids': result['debug']['top_doc_ids'],
                'latency_ms': result['debug']['latency_ms'],
                'answer_mode': result['debug']['answer_mode'],
            }
        )

        # rag_service logs one "Answer finished" line per question, with its trace ID.
        return response
        
    except Exception as e:
        logger.error(f"Query processing failed: {observability.error_label(e)}")
        raise HTTPException(
            status_code=500,
            detail=f"Failed to process query: {observability.error_label(e)}"
        )


# Error handlers
@app.exception_handler(404)
async def not_found_handler(request, exc):
    """Handle 404 errors."""
    return JSONResponse(
        status_code=404,
        content={
            "error": "Not Found",
            "detail": "The requested endpoint does not exist",
            "available_endpoints": ["/", "/healthz", "/seed", "/answer", "/docs"]
        }
    )


@app.exception_handler(500)
async def internal_error_handler(request, exc):
    """Handle 500 errors."""
    logger.error(f"Internal server error: {observability.error_label(exc)}")
    return JSONResponse(
        status_code=500,
        content={
            "error": "Internal Server Error",
            "detail": "An unexpected error occurred. Please check the logs."
        }
    )


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "app.main:app",
        host="0.0.0.0",
        port=8000,
        reload=True,
        log_level="info"
    )
