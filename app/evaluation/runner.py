"""
Evaluation runs: pre-flight checks, the configuration snapshot and the case loop.

Pre-flight finds every problem that blocks a run before any model request. The
case loop answers each question through the same pipeline as /answer
(`RAGService.answer_with_passages`), judges generated answers on the enabled
metrics, stores each result as it goes and stops early when a budget, a rate
limit or an unavailable model says to.
Design: openspec/changes/deepeval-ai-evaluation/design.md, Decisions 6, 7, 9, 12.
"""

import asyncio
import hashlib
import json
import logging
import os
import subprocess
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from importlib import metadata
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

from ..core import observability, usage
from ..data.default_documents import DEFAULT_DOCUMENTS
from ..services.answer_checks import document_id
from ..services.chunker import chunker
from ..services.llm import catalog
from ..services.llm.base import QUOTA, use_gate
from ..services.pipeline_config import DEFAULT_MAX_CONTEXT_BLOCKS, DEFAULT_MODEL, DEFAULT_TOP_K, PipelineConfig
from . import metrics as deepeval_metrics
from . import quotas
from .dataset import Dataset, DatasetError, EvalCase, SelectionError, load_dataset, select
from .judge import BudgetReached, JudgeRateLimited, RequestPacer, RunBudget, RunGate, create_judge
from .scoring import (
    EVALUATED,
    NOT_EVALUATED,
    BudgetError,
    Estimate,
    applicable_metrics,
    budget_status,
    check_budget,
    estimate,
    expected_document_hit,
    run_status,
    score_case,
    summarize,
)
from .store import utc_now

logger = logging.getLogger(__name__)

TOP_K_MIN, TOP_K_MAX = 1, 20
CONTEXT_BLOCKS_MIN, CONTEXT_BLOCKS_MAX = 1, 20
STOP_AFTER_UNEVALUATED = 3
CLI_HINT = "Runs are off on this server; run python -m app.evaluation"


# --- Refusals -------------------------------------------------------------------------


class PreflightError(Exception):
    """A run can't start. `status` is the HTTP status the API answers with."""

    status = 409


class SelectionRefused(PreflightError):
    status = 400


class DatasetInvalid(PreflightError):
    status = 409


class LibraryUnavailable(PreflightError):
    status = 503


class StorageUnavailable(PreflightError):
    status = 503


class RunActive(PreflightError):
    status = 409


class KnowledgeBaseMismatch(PreflightError):
    status = 409


class BudgetRefused(PreflightError):
    status = 409


class ModelRefused(PreflightError):
    status = 409


class ProviderUnreachable(PreflightError):
    status = 503


# --- Requests and prepared runs ----------------------------------------------------------


@dataclass(frozen=True)
class ExperimentLink:
    """The experiment a run belongs to (app/experiments/)."""

    experiment_id: str
    configuration_key: str
    batch: int


@dataclass
class RunRequest:
    """What to run. None means the default.

    Only experiments set the last five: ordinary runs use the metrics,
    thresholds and chat model from the settings, and the context limit of
    `/answer`. `model` is a key of the model list.
    """

    case_ids: Optional[List[str]] = None
    tags: Optional[List[str]] = None
    limit: Optional[int] = None
    top_k: Optional[int] = None
    include_reason: Optional[bool] = None
    note: Optional[str] = None
    max_context_blocks: Optional[int] = None
    model: Optional[str] = None
    metrics: Optional[Sequence[str]] = None
    thresholds: Optional[Mapping[str, float]] = None
    experiment: Optional[ExperimentLink] = None


@dataclass
class PreparedRun:
    """A run that passed pre-flight: what it will evaluate and how."""

    id: str
    trigger: str
    dataset: Dataset
    cases: List[EvalCase]
    selection: Dict[str, Any]
    top_k: int
    include_reason: bool
    enabled: tuple
    thresholds: Dict[str, float]
    estimate: Estimate
    used_today: Dict[str, int]
    budgets: Dict[str, int]
    config: Dict[str, Any]
    note: Optional[str] = None
    budget: Dict[str, Dict[str, int]] = field(default_factory=dict)
    max_context_blocks: int = DEFAULT_MAX_CONTEXT_BLOCKS
    experiment: Optional[ExperimentLink] = None
    model: str = DEFAULT_MODEL
    chat_quota: str = ""  # what the answers' requests are counted under

    @property
    def pipeline(self) -> PipelineConfig:
        return PipelineConfig(top_k=self.top_k, max_context_blocks=self.max_context_blocks, model=self.model)

    @property
    def dataset_version(self) -> str:
        from .dataset import content_hash
        return content_hash(self.cases)

    def row(self) -> Dict[str, Any]:
        """The eval_runs row created when the run starts.

        The experiment columns are named only for an experiment's run, so ordinary
        runs work before sql/experiment_schema.sql has added them.
        """
        link = {} if self.experiment is None else {
            "experiment_id": self.experiment.experiment_id,
            "configuration_key": self.experiment.configuration_key,
            "experiment_batch": self.experiment.batch,
        }
        return {
            **link,
            "id": self.id,
            "status": "running",
            "trigger": self.trigger,
            "note": self.note,
            "dataset_name": self.dataset.name,
            "dataset_version": self.dataset_version,
            "selection": self.selection,
            "case_ids": [case.id for case in self.cases],
            "config": self.config,
            "thresholds": self.thresholds,
            "requests": {},
            "started_at": utc_now().isoformat(),
            "heartbeat_at": utc_now().isoformat(),
        }

    def describe(self) -> Dict[str, Any]:
        """The dry-run answer: what would run, what it costs, and the day's budgets."""
        return {
            "case_ids": [case.id for case in self.cases],
            "case_count": len(self.cases),
            "answered_by": self.config["answer_model"]["label"],
            "estimate": self.estimate.to_dict(),
            "budget": self.budget,
        }


# --- Configuration snapshot ------------------------------------------------------------------


def prompt_version() -> str:
    """First 8 hex digits of SHA-256 over the chat system prompt."""
    from ..services.chat import SYSTEM_PROMPT

    return hashlib.sha256(SYSTEM_PROMPT.encode("utf-8")).hexdigest()[:8]


def kb_fingerprint(chunks: Sequence[Mapping[str, Any]]) -> str:
    """First 12 hex digits of SHA-256 over the sorted (chunk_id, text) pairs."""
    pairs = sorted((chunk.get("chunk_id", ""), chunk.get("text", "")) for chunk in chunks)
    canonical = json.dumps(pairs, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:12]


def default_kb_fingerprint() -> str:
    """The fingerprint of a knowledge base seeded with the default documents."""
    return kb_fingerprint(chunker.chunk_documents(DEFAULT_DOCUMENTS))


def current_commit() -> str:
    """The deployed or checked-out commit: Render's, else git's (with -dirty), else "unknown"."""
    render_commit = os.environ.get("RENDER_GIT_COMMIT", "").strip()
    if render_commit:
        return render_commit[:7]
    try:
        commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True,
                                timeout=5, check=True).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], capture_output=True,
                               text=True, timeout=5, check=True).stdout.strip()
        return f"{commit}-dirty" if dirty else commit
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def deepeval_version() -> str:
    try:
        return metadata.version("deepeval")
    except metadata.PackageNotFoundError:
        return "not installed"


def pipeline_snapshot(rag, settings, chunks: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """The part of a run's `config` that its request can't change: models, prompt, code and knowledge base."""
    fingerprint = kb_fingerprint(chunks)
    return {
        "chat_model": getattr(rag.chat_service, "model", None) or settings.openai_chat_model,
        "embed_model": settings.openai_embed_model,
        "judge_model": settings.eval_judge_model,
        "temperature": settings.temperature,
        "prompt_version": prompt_version(),
        "deepeval_version": deepeval_version(),
        "commit": current_commit(),
        "kb_fingerprint": fingerprint,
        "kb_chunks": len(chunks),
        "kb_matches_defaults": fingerprint == default_kb_fingerprint(),
    }


def usable_model(key: str, settings, configured: Optional[str] = None) -> catalog.ModelSpec:
    """The entry of a model that can be asked. Raises ModelRefused. Makes no request.

    `configured` is the chat model the pipeline really has, for the entry `default`.
    """
    try:
        listed = catalog.models(settings)
    except catalog.CatalogError as exc:
        raise ModelRefused(f"The model list is set wrongly: {exc}") from None
    spec = listed.get(key)
    if spec is None:
        raise ModelRefused(f"The model {key} isn't in the model list: {', '.join(listed)}")
    reason = catalog.unavailable_reason(spec, settings)
    if reason:
        raise ModelRefused(f"The model {key} can't be used: it {catalog.explain(reason, spec)}")
    return spec.model_copy(update={"model": configured}) if key == DEFAULT_MODEL and configured else spec


def answering_model(request: RunRequest, settings) -> str:
    """The key of the model that answers a run, checked. Raises ModelRefused. Makes no request.

    EVAL_CHAT_MODEL is for ordinary runs only: an experiment's configuration
    without a model of its own means the configured chat model.
    """
    if request.model or request.experiment:
        key = request.model or DEFAULT_MODEL
        usable_model(key, settings)
        return key
    try:
        usable_model(settings.eval_chat_model, settings)
    except ModelRefused as refused:
        raise ModelRefused(f"EVAL_CHAT_MODEL can't be used. {refused}") from None
    return settings.eval_chat_model


# --- Pre-flight ---------------------------------------------------------------------------------


async def preflight(request: RunRequest, *, store, rag, settings, trigger: str,
                    require_library: bool = True, check_active: bool = True,
                    now: Optional[datetime] = None, dataset: Optional[Dataset] = None) -> PreparedRun:
    """Every check that can block a run, before any model request. Raises PreflightError.

    A dry run passes `require_library=False, check_active=False`: it needs only
    the selection, storage, the knowledge base and the budgets.
    """
    now = now or utc_now()
    try:
        dataset = dataset or load_dataset()
    except DatasetError as exc:
        raise DatasetInvalid(f"The evaluation dataset is invalid: {exc}") from None
    try:
        cases = select(dataset, request.case_ids, request.tags, request.limit)
    except SelectionError as exc:
        raise SelectionRefused(str(exc)) from None
    top_k = request.top_k if request.top_k is not None else DEFAULT_TOP_K
    if not TOP_K_MIN <= top_k <= TOP_K_MAX:
        raise SelectionRefused(f"top_k must be between {TOP_K_MIN} and {TOP_K_MAX}")
    max_context_blocks = (request.max_context_blocks if request.max_context_blocks is not None
                          else DEFAULT_MAX_CONTEXT_BLOCKS)
    if not CONTEXT_BLOCKS_MIN <= max_context_blocks <= CONTEXT_BLOCKS_MAX:
        raise SelectionRefused(f"the context limit must be between {CONTEXT_BLOCKS_MIN} and {CONTEXT_BLOCKS_MAX}")

    model_key = answering_model(request, settings)

    if require_library and not deepeval_metrics.deepeval_installed():
        raise LibraryUnavailable(CLI_HINT)
    if not store.ready():
        raise StorageUnavailable("Evaluation storage isn't set up: run sql/eval_schema.sql in Supabase")
    store.mark_stale_interrupted(now)
    if check_active and store.active_run(now):
        raise RunActive("Another evaluation run is active")

    chunks = await rag.db.list_chunk_texts()
    present = {document_id(chunk["chunk_id"]) for chunk in chunks}
    missing = sorted({doc for case in cases for doc in case.expected_documents if doc not in present})
    if missing:
        raise KnowledgeBaseMismatch(f"The knowledge base has no chunk of: {', '.join(missing)}. Seed it first.")

    include_reason = settings.eval_include_reason if request.include_reason is None else request.include_reason
    enabled = tuple(request.metrics) if request.metrics else settings.eval_metric_labels
    thresholds = dict(request.thresholds) if request.thresholds else settings.eval_thresholds(enabled)
    snapshot = pipeline_snapshot(rag, settings, chunks)
    model = usable_model(model_key, settings, snapshot["chat_model"])
    run_estimate = estimate(cases, enabled, include_reason, model.quota, settings.openai_embed_model,
                            settings.eval_judge_model, settings.eval_request_interval_seconds)
    involved = list(dict.fromkeys([model.quota, settings.eval_judge_model]))
    budgets = quotas.budgets(settings, involved)
    try:
        usage_today = await quotas.current_usage(store, now, involved, budgets, settings)
        check_budget(usage_today.used, run_estimate.requests, budgets, involved, usage_today.notes)
    except quotas.CountUnknown as exc:
        raise ProviderUnreachable(str(exc)) from None
    except BudgetError as exc:
        raise BudgetRefused(str(exc)) from None
    used = usage_today.used

    config = {
        **snapshot,
        # The model that answers. `chat_model` above stays the configured one.
        "answer_model": catalog.record(model, settings.temperature),
        "top_k": top_k,
        "max_context_blocks": max_context_blocks,
        "metrics": list(enabled),
        "include_reason": include_reason,
        "request_interval_s": settings.eval_request_interval_seconds,
        "budgets": budgets,
    }
    selection = {"case_ids": request.case_ids, "tags": request.tags, "limit": request.limit}
    return PreparedRun(
        id=str(uuid.uuid4()), trigger=trigger, dataset=dataset, cases=cases, selection=selection,
        top_k=top_k, include_reason=include_reason, enabled=tuple(enabled),
        thresholds=thresholds, estimate=run_estimate, used_today=used, budgets=budgets,
        config=config, note=request.note, budget=budget_status(used, budgets),
        max_context_blocks=max_context_blocks, experiment=request.experiment,
        model=model.key, chat_quota=model.quota,
    )


# --- The metric backend (DeepEval, or a fake in tests) ------------------------------------------


@dataclass
class MetricBackend:
    load: Callable[[], Any]
    judge: Callable[..., Any]
    build_metrics: Callable[..., Dict[str, Any]]
    build_test_case: Callable[..., Any]
    measure: Callable[..., Any]


def deepeval_backend() -> MetricBackend:
    return MetricBackend(
        load=deepeval_metrics.load_deepeval,
        judge=create_judge,
        build_metrics=deepeval_metrics.build_metrics,
        build_test_case=deepeval_metrics.build_test_case,
        measure=deepeval_metrics.measure,
    )


# --- The case loop ----------------------------------------------------------------------------------


def _case_snapshot(case: EvalCase, position: int) -> Dict[str, Any]:
    return {
        "case_id": case.id,
        "position": position,
        "question": case.question,
        "expected_answer": case.expected_answer,
        "expected_documents": list(case.expected_documents),
        "answerable": case.answerable,
        "tags": list(case.tags),
    }


def _not_evaluated(case: EvalCase, position: int, reason: str, enabled: Sequence[str]) -> Dict[str, Any]:
    return {
        **_case_snapshot(case, position),
        "answer": None, "answer_mode": None, "citations": [], "passages": [],
        "expected_document_hit": None,
        "scores": {label: {"applicable": False} for label in enabled
                   if label not in applicable_metrics(case.answerable, enabled)},
        "status": NOT_EVALUATED, "passed": False, "reason": reason,
        "latency_ms": None, "judge_ms": None, "usage": {},
    }


def _experiment_tags(link: Optional[ExperimentLink]) -> Dict[str, str]:
    if link is None:
        return {}
    return {"experiment_id": link.experiment_id, "experiment_configuration": link.configuration_key}


class _Stop(Exception):
    """Ends the case loop: a budget reached or a persistent rate limit."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


async def _evaluate_case(prepared: PreparedRun, case: EvalCase, position: int, *, store, rag, judge,
                         backend: MetricBackend, pacer: RequestPacer, budget: RunBudget) -> Dict[str, Any]:
    """One case: answer it through the pipeline, judge it if generated, return its result.

    Raises _Stop, with the case's partial result attached, when the run must end.
    """
    enabled = prepared.enabled
    try:
        budget.reserve(prepared.chat_quota)
    except BudgetReached as exc:
        raise _Stop(f"stopped early: daily budget reached for {exc.model}") from None
    await pacer.acquire()
    with usage.collect() as used, observability.workflow("evaluation_case") as root:
        root.record(
            input=case.question,
            metadata={"eval_run_id": prepared.id, "eval_case_id": case.id},
            tags={"source": "evaluation", "eval_run_id": prepared.id, "eval_case_id": case.id,
                  "dataset_version": prepared.dataset_version, **_experiment_tags(prepared.experiment)},
        )
        budget.record(prepared.config["embed_model"])
        with use_gate(RunGate(budget, pacer)) as gate:
            outcome = await rag.answer_with_passages(case.question, config=prepared.pipeline)
        response = outcome.response
        mode = response["debug"]["answer_mode"]
        failure = response["debug"].get("failure")
        if mode in ("no_results", "error"):
            budget.release(prepared.chat_quota)  # the pipeline stopped before calling the chat model
        store.heartbeat(prepared.id, budget.counts)

        applicable = applicable_metrics(case.answerable, enabled)
        scores: Dict[str, Any] = {label: {"applicable": False} for label in enabled if label not in applicable}
        judge_ms = None
        stop_reason = None
        if failure == QUOTA:
            stop_reason = f"stopped early: daily quota used up for {prepared.chat_quota}"
        if mode == "generated":
            started = time.monotonic()
            with observability.task("judge"):
                built = backend.build_metrics(case, judge, enabled, prepared.thresholds, prepared.include_reason)
                test_case = backend.build_test_case(case, response["text"], outcome.passages)
                for label, metric in built.items():
                    try:
                        scores.update(await backend.measure({label: metric}, test_case))
                    except BudgetReached as exc:
                        stop_reason = f"stopped early: daily budget reached for {exc.model}"
                    except JudgeRateLimited:
                        stop_reason = "stopped early: judge rate-limited"
                    store.heartbeat(prepared.id, budget.counts)
                    if stop_reason:
                        break
            judge_ms = int((time.monotonic() - started) * 1000)

        if stop_reason:
            scored_status, passed, reason = NOT_EVALUATED, False, stop_reason
        else:
            scored = score_case(mode, scores, applicable, failure)
            scored_status, passed, reason = scored.status, scored.passed, scored.reason
        hit = expected_document_hit(case.expected_documents, outcome.passages) if case.answerable else None
        latency_ms = response["debug"].get("latency_ms")
        result = {
            **_case_snapshot(case, position),
            "answer": response["text"],
            "answer_mode": mode,
            "citations": list(response["citations"]),
            "passages": outcome.passages,
            "expected_document_hit": hit,
            "scores": scores,
            "status": scored_status,
            "passed": passed,
            "reason": reason,
            # Without the time spent waiting before a retry, which isn't the model's.
            "latency_ms": None if latency_ms is None else max(latency_ms - gate.waited_ms, 0),
            "judge_ms": judge_ms,
            "usage": used.to_dict(),
        }

        root.record(
            output=response["text"],
            metadata={"answer_mode": mode, "status": scored_status, "passed": passed,
                      "thresholds": {label: prepared.thresholds[label] for label in applicable}},
        )
        for label in applicable:
            entry = scores.get(label, {})
            if "score" in entry:
                root.evaluate(label, entry["score"], assessment="pass" if entry["passed"] else "fail")
        if hit is not None:
            root.evaluate("expected_document_hit", hit, assessment="pass" if hit else "fail")

    if stop_reason:
        stop = _Stop(stop_reason)
        stop.result = result
        raise stop
    return result


async def execute(prepared: PreparedRun, *, store, rag, settings, backend: Optional[MetricBackend] = None,
                  pacer: Optional[RequestPacer] = None, budget: Optional[RunBudget] = None) -> str:
    """Evaluate the run's cases in order and finish the run. Returns its final status.

    Each result is stored as soon as it is ready. Cancellation (shutdown, Ctrl-C
    in the CLI) marks the run `interrupted`; an unexpected error marks it
    `failed`, recorded by error type only.
    """
    backend = backend or deepeval_backend()
    pacer = pacer or RequestPacer(settings.eval_request_interval_seconds)
    budget = budget or RunBudget(prepared.budgets, prepared.used_today)
    results: List[Dict[str, Any]] = []
    started = time.monotonic()
    stop_reason: Optional[str] = None

    def summary() -> Dict[str, Any]:
        data = summarize(results, len(prepared.cases), prepared.enabled, prepared.thresholds,
                         time.monotonic() - started)
        data["stop_reason"] = stop_reason
        return data

    try:
        await asyncio.to_thread(backend.load)
        judge = backend.judge(settings, pacer, budget)
        unevaluated_in_a_row = 0
        for position, case in enumerate(prepared.cases):
            if stop_reason:
                result = _not_evaluated(case, position, stop_reason, prepared.enabled)
            else:
                try:
                    result = await _evaluate_case(prepared, case, position, store=store, rag=rag, judge=judge,
                                                  backend=backend, pacer=pacer, budget=budget)
                except _Stop as stop:
                    stop_reason = stop.reason
                    result = getattr(stop, "result", None) or _not_evaluated(case, position, stop.reason,
                                                                              prepared.enabled)
                if not stop_reason:
                    unevaluated_in_a_row = 0 if result["status"] == EVALUATED else unevaluated_in_a_row + 1
                    if unevaluated_in_a_row >= STOP_AFTER_UNEVALUATED:
                        stop_reason = (f"stopped early: model unavailable on {STOP_AFTER_UNEVALUATED} "
                                       "consecutive cases")
            store.add_result(prepared.id, result, budget.counts)
            results.append(result)

        final = summary()
        status = run_status(final)
        store.finish_run(prepared.id, status, final, budget.counts)
        logger.info("Evaluation run %s finished: %s", prepared.id, status)
        return status
    except asyncio.CancelledError:
        _finish_safely(store, prepared.id, "interrupted", summary(), budget.counts, "Cancelled")
        raise
    except KeyboardInterrupt:
        _finish_safely(store, prepared.id, "interrupted", summary(), budget.counts, "KeyboardInterrupt")
        raise
    except Exception as exc:
        logger.error("Evaluation run %s failed: %s", prepared.id, type(exc).__name__)
        _finish_safely(store, prepared.id, "failed", summary(), budget.counts, type(exc).__name__)
        return "failed"
    finally:
        try:
            observability.flush()
        except Exception as exc:
            logger.warning("Could not send pending traces: %s", type(exc).__name__)


def _finish_safely(store, run_id, status, summary, requests, error) -> None:
    try:
        store.finish_run(run_id, status, summary, requests, error=error)
    except Exception as exc:
        logger.error("Could not record the end of evaluation run %s: %s", run_id, type(exc).__name__)
