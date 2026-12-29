"""
The AI Experiment Lab's page and API (admin only).

`create_router` gets the access checks and services from app/main.py, which
avoids a circular import. Services are looked up on each request. Every refusal
is `{"detail"}` with the status of its PreflightError.
Design: openspec/changes/ai-experiment-lab/design.md, Decision 9.
"""

import uuid
from functools import wraps
from typing import Any, Callable, Dict, Type, TypeVar

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, ValidationError

from ..evaluation import quotas, runner as evaluation
from ..evaluation.dataset import Dataset, DatasetError, load_dataset
from ..evaluation.scoring import METRIC_LABELS, budget_status
from ..evaluation.store import utc_now
from ..models.requests import ExperimentBatchRequest, ExperimentChanges, ExperimentRequest
from .definition import DefinitionError, build, clean_texts
from .parameters import all_parameters, all_templates, model_parameter, published
from .planner import quota_reset
from .report import case_report, history, report
from .runner import DRAFT, STORAGE_HINT, Batch, ExperimentChanged, ExperimentNotFound, Lab, find_experiment, prepare_batch

PAGE = "/admin/experiments"
API = "/admin/api/experiments"
_NO_STORE = {"Cache-Control": "no-store"}
_DEFINITION_FIELDS = ("selection", "metrics", "configurations", "baseline_key")
_STARTED = ("This experiment has already started, so its cases, metrics and configurations can't change. "
            "Start a new experiment instead.")

Body = TypeVar("Body", bound=BaseModel)


class InvalidRequest(evaluation.PreflightError):
    status = 400


def _parse(raw: bytes, model: Type[Body]) -> Body:
    """The request body as `model`. Errors name its fields and never echo what was sent."""
    try:
        return model.model_validate_json(raw if raw.strip() else b"{}")
    except ValidationError as exc:
        sent = {str(error["loc"][0]) for error in exc.errors() if error.get("loc")}
        known = sorted(sent & set(model.model_fields))
        if known:
            raise InvalidRequest(f"Invalid or missing: {', '.join(known)}") from None
        raise InvalidRequest("Unknown field in the request" if sent else "The request isn't valid JSON") from None


def _refusals_as_json(handler):
    @wraps(handler)
    async def wrapped(*args, **kwargs):
        try:
            return await handler(*args, **kwargs)
        except evaluation.PreflightError as exc:
            return JSONResponse(status_code=exc.status, content={"detail": str(exc)})
        except DefinitionError as exc:
            return JSONResponse(status_code=400, content={"detail": str(exc)})
    return wrapped


def _dataset() -> Dataset:
    try:
        return load_dataset()
    except DatasetError as exc:
        raise evaluation.DatasetInvalid(f"The evaluation dataset is invalid: {exc}") from None


def create_router(*, get_lab: Callable[[], Lab], get_manager: Callable[[], Any], signed_in: Callable[[Request], bool],
                  require_read: Callable, require_write: Callable) -> APIRouter:
    router = APIRouter(include_in_schema=False)

    async def not_open_in_production() -> None:
        settings = get_lab().settings
        if settings.environment == "production" and not settings.seed_token:
            raise HTTPException(status_code=403, detail="Set SEED_TOKEN to use the experiment lab in production")

    read = [Depends(require_read)]
    write = [Depends(require_write), Depends(not_open_in_production)]

    def find(lab: Lab, experiment_id: str) -> Dict[str, Any]:
        try:
            return find_experiment(lab, str(uuid.UUID(experiment_id)))
        except ValueError:
            raise ExperimentNotFound("No such experiment") from None

    @router.get(PAGE)
    async def experiments_page(request: Request):
        """The lab's page for the signed-in admin, else 303 to the sign-in page. Never cached."""
        if signed_in(request):
            return FileResponse("static/admin-experiments.html", headers=_NO_STORE)
        return RedirectResponse("/admin/login", status_code=303, headers=_NO_STORE)

    @router.get(API, dependencies=read)
    @_refusals_as_json
    async def list_experiments():
        """The history, and everything the create form and the "Continue" button need."""
        lab = get_lab()
        if not lab.experiments.ready():
            raise evaluation.StorageUnavailable(STORAGE_HINT)
        now = utc_now()
        dataset = _dataset()
        active = lab.evaluations.active_run(now)
        settings = lab.settings
        shared = quotas.shown(settings)
        budgets = quotas.budgets(settings, shared)
        return {
            "experiments": history(lab.experiments.list()),
            "parameters": published(),  # the whole numbers
            "choices": [model_parameter(settings).to_dict()],  # the parameters with named values
            "templates": all_templates(settings),
            "metrics": list(METRIC_LABELS),
            "dataset": {**dataset.summary(), "cases": [
                {"id": case.id, "question": case.question, "tags": list(case.tags)} for case in dataset.cases]},
            "runs_enabled": evaluation.deepeval_metrics.deepeval_installed(),
            # Between two runs of a batch no run is active, but the batch is.
            "busy": active is not None or get_manager().is_running(),
            "active_run": {
                "id": active["id"], "experiment_id": active.get("experiment_id"),
                "configuration_key": active.get("configuration_key"), "batch": active.get("experiment_batch"),
                "done": lab.evaluations.results_count(active["id"]), "total": len(active.get("case_ids") or []),
            } if active else None,
            "budget": budget_status(quotas.used_today(lab.evaluations, now, shared), budgets),
            "budget_resets": quotas.resets(budgets, now),
            "budget_resets_at": quota_reset(now).isoformat(),
        }

    @router.post(API, dependencies=write)
    @_refusals_as_json
    async def create_experiment(request: Request):
        """Store a draft (201). Makes no model request."""
        payload = _parse(await request.body(), ExperimentRequest)
        lab, dataset = get_lab(), _dataset()
        definition = build(payload.model_dump(), dataset, all_parameters(lab.settings))
        if not lab.experiments.ready():
            raise evaluation.StorageUnavailable(STORAGE_HINT)
        created = lab.experiments.create({"id": str(uuid.uuid4()), **definition})
        return JSONResponse(status_code=201, content=report(lab, created, dataset))

    @router.get(API + "/{experiment_id}", dependencies=read)
    @_refusals_as_json
    async def get_experiment(experiment_id: str):
        """Definition, progress, comparison and runs, without answer or passage texts."""
        lab = get_lab()
        return report(lab, find(lab, experiment_id), _dataset())

    @router.patch(API + "/{experiment_id}", dependencies=write)
    @_refusals_as_json
    async def change_experiment(experiment_id: str, request: Request):
        """Edit a draft. After the first batch, only its texts and whether it's archived."""
        changes = _parse(await request.body(), ExperimentChanges).model_dump(exclude_unset=True)
        lab, dataset = get_lab(), _dataset()
        experiment = find(lab, experiment_id)
        values = clean_texts(changes)
        if "archived" in changes:
            values["archived_at"] = utc_now().isoformat() if changes["archived"] else None
        if any(field in changes for field in _DEFINITION_FIELDS):
            if experiment["status"] != DRAFT:
                raise ExperimentChanged(_STARTED)
            values.update(build({**experiment, **changes}, dataset, all_parameters(lab.settings)))
            if not lab.experiments.update_draft(experiment["id"], values):
                raise ExperimentChanged(_STARTED)
        elif values:
            lab.experiments.update(experiment["id"], values)
        return report(lab, {**experiment, **values}, dataset)

    @router.delete(API + "/{experiment_id}", dependencies=write)
    @_refusals_as_json
    async def delete_experiment(experiment_id: str):
        """Delete a draft (204)."""
        lab = get_lab()
        if not lab.experiments.delete_draft(find(lab, experiment_id)["id"]):
            raise ExperimentChanged("This experiment has already started, so it can't be deleted. Archive it instead.")
        return Response(status_code=204)

    @router.post(API + "/{experiment_id}/batches", dependencies=write)
    @_refusals_as_json
    async def start_batch(experiment_id: str, request: Request):
        """Plan the next batch (dry_run, 200) or start it in the background (202)."""
        payload = _parse(await request.body(), ExperimentBatchRequest)
        lab = get_lab()
        experiment_id = find(lab, experiment_id)["id"]
        options = {"max_cases": payload.max_cases, "include_reason": payload.include_reason}
        if payload.dry_run:
            return (await prepare_batch(lab, experiment_id, **options, dry_run=True)).describe()

        async def begin() -> Batch:
            prepared = await prepare_batch(lab, experiment_id, **options)
            return await Batch(lab, prepared, trigger="admin").begin()

        batch = await get_manager().start_sequence(begin, store=lab.evaluations)
        return JSONResponse(status_code=202, content={"run_id": batch.run_id, **batch.prepared.describe()})

    @router.get(API + "/{experiment_id}/cases/{case_id}", dependencies=read)
    @_refusals_as_json
    async def get_case(experiment_id: str, case_id: str):
        """One case in full under every configuration: answers, passages, scores, latency and tokens."""
        lab = get_lab()
        experiment = find(lab, experiment_id)
        if case_id not in experiment["case_ids"]:
            raise ExperimentNotFound("No such case in this experiment")
        return case_report(lab, experiment, case_id)

    return router
