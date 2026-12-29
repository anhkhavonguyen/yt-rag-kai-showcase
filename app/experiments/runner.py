"""
Runs an experiment's batches: checks, controlled variables, and the runs themselves.

A batch is one ordinary evaluation run per configuration on the same cases, made
by app/evaluation/runner.py. This module decides whether a batch may start,
freezes what must stay constant, and starts the runs one after another. What
didn't finish stays pending for the next batch.
Design: openspec/changes/ai-experiment-lab/design.md, Decisions 3, 4 and 7.
"""

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Dict, List, Mapping, Optional

from ..evaluation import quotas, runner as evaluation
from ..evaluation.dataset import Dataset, DatasetError, EvalCase, content_hash, load_dataset
from ..evaluation.judge import RequestPacer
from ..evaluation.scoring import BudgetError, budget_status
from ..evaluation.store import utc_now
from ..services.llm import catalog, openrouter
from .parameters import MODEL
from .planner import BatchPlan, Models, PlannedRun, evaluated_results, plan_batch

logger = logging.getLogger(__name__)

DRAFT, ACTIVE, COMPLETED = "draft", "active", "completed"
STORAGE_HINT = "Experiment storage isn't set up: run sql/experiment_schema.sql in Supabase"
_NOT_INSTALLED = "not installed"

# What must stay the same between batches, and how a refusal names it. Metrics
# and thresholds are frozen too, but every run takes them from the experiment.
# An experiment that compares models also freezes `models`, how each is asked.
CONTROLLED = {
    "chat_model": "chat model",
    "embed_model": "embedding model",
    "judge_model": "judge model",
    "temperature": "temperature",
    "prompt_version": "system prompt",
    "deepeval_version": "DeepEval version",
    "dataset_version": "evaluation dataset",
    "kb_fingerprint": "knowledge base",
}


class ExperimentNotFound(evaluation.PreflightError):
    status = 404


class NothingPending(evaluation.PreflightError):
    status = 409


class ControlledVariableChanged(evaluation.PreflightError):
    status = 409


class ExperimentChanged(evaluation.PreflightError):
    status = 409


@dataclass(frozen=True)
class Lab:
    """What running an experiment needs. The web app and the CLI each build one."""

    experiments: Any  # ExperimentStore
    evaluations: Any  # EvaluationStore
    rag: Any
    settings: Any


@dataclass(frozen=True)
class PreparedBatch:
    """A batch that may start: every check passed, and no model request made."""

    experiment: Dict[str, Any]
    dataset: Dataset
    plan: BatchPlan
    controlled: Dict[str, Any]
    budget: Dict[str, Dict[str, int]]
    budget_resets: Dict[str, str] = field(default_factory=dict)

    def describe(self) -> Dict[str, Any]:
        return {**self.plan.to_dict(), "budget": self.budget, "budget_resets": self.budget_resets}


# --- Models ---------------------------------------------------------------------------------


_NOT_LISTED = "no longer in the model list"


def model_key(configuration: Mapping[str, Any]) -> str:
    """The configuration's model. One without a choice uses the configured chat model."""
    return configuration["params"].get(MODEL, catalog.DEFAULT)


def compares_models(experiment: Mapping[str, Any]) -> bool:
    return any(MODEL in configuration["params"] for configuration in experiment["configurations"])


def _model_lines(experiment: Mapping[str, Any], config: Mapping[str, Any], settings) -> Dict[str, str]:
    """{configuration key: its provider, model ID, host and request settings, in one line}."""
    try:
        listed = catalog.models(settings)
    except catalog.CatalogError as exc:
        raise evaluation.ModelRefused(f"The model list is set wrongly: {exc}") from None
    configured = listed[catalog.DEFAULT]
    listed[catalog.DEFAULT] = configured.model_copy(update={"model": config["chat_model"]})
    entries = {c["key"]: listed.get(model_key(c)) for c in experiment["configurations"]}
    return {key: catalog.settings_line(entry, config["temperature"]) if entry else _NOT_LISTED
            for key, entry in entries.items()}


async def _check_models(models: Mapping[str, catalog.ModelSpec]) -> None:
    """Refuse a model that OpenRouter withdrew, moved or began to charge for. Costs nothing.

    `models` are those the batch still needs, by configuration key.
    """
    listed = {key: spec for key, spec in models.items() if spec.provider == catalog.OPENROUTER}
    try:
        problems = await asyncio.gather(*(openrouter.model_problem(spec) for spec in listed.values()))
    except openrouter.CheckFailed as failed:
        raise evaluation.ProviderUnreachable(f"OpenRouter can't be reached ({failed}), so its models can't be checked. "
                                             "Nothing was sent; try again later") from None
    for (key, spec), problem in zip(listed.items(), problems):
        if problem:
            raise evaluation.ModelRefused(f"The model of configuration {key}, {spec.label}, can't be used: {problem}")


# --- Controlled variables ---------------------------------------------------------------


def experiment_cases(experiment: Mapping[str, Any], dataset: Dataset) -> List[EvalCase]:
    """The experiment's cases that the dataset still has, in the experiment's order."""
    by_id = {case.id: case for case in dataset.cases}
    return [by_id[case_id] for case_id in experiment["case_ids"] if case_id in by_id]


def changed_variables(frozen: Mapping[str, Any], current: Mapping[str, Any]) -> List[str]:
    """Each controlled variable that differs from the first batch, with both values."""
    changed = []
    for key, name in CONTROLLED.items():
        # A server without DeepEval can plan a batch but never runs one.
        if key == "deepeval_version" and current[key] == _NOT_INSTALLED:
            continue
        if current[key] != frozen.get(key):
            changed.append(f"{name} (was {frozen.get(key)}, now {current[key]})")
    models = current.get("models") or {}
    for key, line in (frozen.get("models") or {}).items():
        if models.get(key) != line:
            changed.append(f"model of configuration {key} (was {line}, now {models.get(key)})")
    return changed


def _controlled(experiment: Mapping[str, Any], dataset: Dataset, config: Mapping[str, Any], settings) -> Dict[str, Any]:
    """The current values. A run's own dataset version covers only its batch, so this uses all the cases."""
    frozen = experiment.get("controlled") or {}
    values = {key: config[key] for key in CONTROLLED if key != "dataset_version"}
    return {
        **values,
        "dataset_version": content_hash(experiment_cases(experiment, dataset)),
        "metrics": list(experiment["metrics"]),
        "thresholds": frozen.get("thresholds") or settings.eval_thresholds(experiment["metrics"]),
        **({"models": _model_lines(experiment, config, settings)} if compares_models(experiment) else {}),
    }


def _refuse_changes(experiment: Mapping[str, Any], current: Mapping[str, Any]) -> None:
    if not experiment.get("controlled"):
        return
    changed = changed_variables(experiment["controlled"], current)
    if changed:
        raise ControlledVariableChanged(
            f"Changed since the first batch: {'; '.join(changed)}. New results wouldn't be comparable with the "
            "stored ones. Restore it, or start a new experiment.")


# --- Preparing a batch --------------------------------------------------------------------


def find_experiment(lab: Lab, experiment_id: str) -> Dict[str, Any]:
    if not lab.experiments.ready():
        raise evaluation.StorageUnavailable(STORAGE_HINT)
    experiment = lab.experiments.get(experiment_id)
    if experiment is None:
        raise ExperimentNotFound("No such experiment")
    return experiment


async def prepare_batch(lab: Lab, experiment_id: str, *, max_cases: Optional[int] = None, dry_run: bool = False,
                        include_reason: bool = False, now: Optional[datetime] = None,
                        dataset: Optional[Dataset] = None) -> PreparedBatch:
    """Plan the next batch, or raise PreflightError. Makes no model request and stores nothing.

    A dry run needs no DeepEval and may be made while a run is active. With
    `include_reason` the judge also explains each score.
    """
    now = now or utc_now()
    if not dry_run and not evaluation.deepeval_metrics.deepeval_installed():
        raise evaluation.LibraryUnavailable("Batches can't run on this server; use python -m app.experiments")
    experiment = find_experiment(lab, experiment_id)
    try:
        dataset = dataset or load_dataset()
    except DatasetError as exc:
        raise evaluation.DatasetInvalid(f"The evaluation dataset is invalid: {exc}") from None
    lab.evaluations.mark_stale_interrupted(now)
    if not dry_run and lab.evaluations.active_run(now):
        raise evaluation.RunActive("Another evaluation run is active")

    runs = lab.experiments.runs(experiment_id)
    results = lab.experiments.results([run["id"] for run in runs])
    keys = [configuration["key"] for configuration in experiment["configurations"]]
    evaluated = evaluated_results(keys, runs, results)
    if all(case_id in done for done in evaluated.values() for case_id in experiment["case_ids"]):
        raise NothingPending("Every case has been evaluated under every configuration")

    snapshot = evaluation.pipeline_snapshot(lab.rag, lab.settings, await lab.rag.db.list_chunk_texts())
    controlled = _controlled(experiment, dataset, snapshot, lab.settings)
    _refuse_changes(experiment, controlled)
    cases = experiment_cases(experiment, dataset)
    if len(cases) < len(experiment["case_ids"]):  # only a draft gets here: a started one was refused above
        missing = sorted(set(experiment["case_ids"]) - {case.id for case in cases})
        raise ExperimentChanged(f"The evaluation dataset no longer has {', '.join(missing)}. "
                                "Edit the experiment to choose its cases again.")

    needed = {c["key"]: evaluation.usable_model(model_key(c), lab.settings, snapshot["chat_model"])
              for c in experiment["configurations"]
              if any(case.id not in evaluated[c["key"]] for case in cases)}
    await _check_models(needed)

    involved = list(dict.fromkeys([*(spec.quota for spec in needed.values()), snapshot["judge_model"]]))
    budgets = quotas.budgets(lab.settings, involved)
    try:
        usage = await quotas.current_usage(lab.evaluations, now, involved, budgets, lab.settings)
        plan = plan_batch(
            cases, evaluated, number=max((run["experiment_batch"] for run in runs), default=0) + 1,
            metrics=experiment["metrics"],
            models=Models(snapshot["chat_model"], snapshot["embed_model"], snapshot["judge_model"],
                          {key: spec.quota for key, spec in needed.items()}),
            used=usage.used, budgets=budgets, interval_s=lab.settings.eval_request_interval_seconds, now=now,
            max_cases=max_cases, include_reason=include_reason, notes=usage.notes)
    except quotas.CountUnknown as exc:
        raise evaluation.ProviderUnreachable(str(exc)) from None
    except BudgetError as exc:
        raise evaluation.BudgetRefused(str(exc)) from None
    return PreparedBatch(experiment, dataset, plan, controlled, budget_status(usage.used, budgets),
                         quotas.resets(budgets, now))


# --- Running a batch ------------------------------------------------------------------------


class Batch:
    """The runs of one prepared batch. `begin()` checks and creates the first; `run()` does the rest.

    The shape EvaluationManager.start_sequence() expects.
    """

    def __init__(self, lab: Lab, prepared: PreparedBatch, *, trigger: str,
                 backend: Optional[evaluation.MetricBackend] = None):
        self.lab, self.prepared, self.trigger, self.backend = lab, prepared, trigger, backend
        self.run_id: Optional[str] = None
        self.run_ids: List[str] = []
        self.stopped: Optional[str] = None  # why the batch ended before its last run
        self._first: Optional[evaluation.PreparedRun] = None
        # One pacer for the whole batch, so the gap between requests also holds between runs.
        self._pacer = RequestPacer(lab.settings.eval_request_interval_seconds)

    async def _check(self, planned: PlannedRun) -> evaluation.PreparedRun:
        """The evaluation's own pre-flight for one run, then the controlled variables again."""
        experiment, controlled = self.prepared.experiment, self.prepared.controlled
        [configuration] = [c for c in experiment["configurations"] if c["key"] == planned.configuration_key]
        request = evaluation.RunRequest(
            **configuration["params"], case_ids=planned.case_ids,
            include_reason=self.prepared.plan.include_reason,
            metrics=experiment["metrics"], thresholds=controlled["thresholds"],
            note=f"Experiment {experiment['number']:03d}, configuration {planned.configuration_key}, "
                 f"batch {self.prepared.plan.number}",
            experiment=evaluation.ExperimentLink(experiment["id"], planned.configuration_key,
                                                 self.prepared.plan.number))
        run = await evaluation.preflight(request, store=self.lab.evaluations, rag=self.lab.rag,
                                         settings=self.lab.settings, trigger=self.trigger,
                                         dataset=self.prepared.dataset)
        _refuse_changes({**experiment, "controlled": controlled},
                        _controlled(experiment, self.prepared.dataset, run.config, self.lab.settings))
        return run

    def _create(self, run: evaluation.PreparedRun) -> None:
        self.lab.evaluations.create_run(run.row())
        self.run_id = run.id
        self.run_ids.append(run.id)

    async def begin(self) -> "Batch":
        """Freeze the controlled variables if this is the first batch, and create its first run."""
        self._first = await self._check(self.prepared.plan.runs[0])
        experiment = self.prepared.experiment
        if experiment["status"] == DRAFT:
            frozen = {"status": ACTIVE, "controlled": self.prepared.controlled, "started_at": utc_now().isoformat()}
            if not self.lab.experiments.update_draft(experiment["id"], frozen):
                raise ExperimentChanged("The experiment was started or deleted meanwhile; reload it")
        self._create(self._first)
        logger.info("Experiment %s, batch %s started: %s cases", experiment["number"], self.prepared.plan.number,
                    len(self.prepared.plan.case_ids))
        return self

    async def run(self, track: Callable[[Optional[str]], None] = lambda run_id: None) -> str:
        """Execute every run in turn. Returns `completed`, or why not: `partial` or `failed`."""
        outcome = COMPLETED
        try:
            for position, planned in enumerate(self.prepared.plan.runs):
                if position == 0:
                    prepared = self._first
                else:
                    track(None)
                    prepared = await self._check(planned)
                    self._create(prepared)
                    track(prepared.id)
                status = await evaluation.execute(prepared, store=self.lab.evaluations, rag=self.lab.rag,
                                                  settings=self.lab.settings, backend=self.backend, pacer=self._pacer)
                if status != "completed":
                    outcome = "failed" if status == "failed" else "partial"
                    self.stopped = self._stop_reason(prepared.id, status)
                    if self.stopped:
                        break
            self._complete_if_finished()
        except evaluation.PreflightError as exc:
            outcome, self.stopped = "partial", str(exc)
        except Exception as exc:
            outcome, self.stopped = "failed", type(exc).__name__
        if self.stopped:
            logger.warning("Experiment %s, batch %s stopped early: %s", self.prepared.experiment["number"],
                           self.prepared.plan.number, self.stopped)
        return outcome

    def _stop_reason(self, run_id: str, status: str) -> Optional[str]:
        """Why the run ended early; None when it only has cases that a later batch can retry."""
        [run] = [run for run in self.lab.experiments.runs(self.prepared.experiment["id"]) if run["id"] == run_id]
        return (run.get("summary") or {}).get("stop_reason") or ("the run failed" if status == "failed" else None)

    def _complete_if_finished(self) -> None:
        experiment = self.prepared.experiment
        runs = self.lab.experiments.runs(experiment["id"])
        evaluated = evaluated_results([c["key"] for c in experiment["configurations"]], runs,
                                      self.lab.experiments.results([run["id"] for run in runs]))
        if all(case_id in done for done in evaluated.values() for case_id in experiment["case_ids"]):
            self.lab.experiments.update(experiment["id"],
                                        {"status": COMPLETED, "completed_at": utc_now().isoformat()})
