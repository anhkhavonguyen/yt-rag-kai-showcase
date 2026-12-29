"""
What the page and the CLI show about an experiment, read from stored runs and results.

Design: openspec/changes/ai-experiment-lab/design.md, Decision 9.
"""

from datetime import datetime
from typing import Any, Dict, List, Mapping, Optional, Sequence

from ..evaluation.dataset import Dataset
from ..evaluation.store import effective_status, utc_now
from .comparison import compare, provenance_warnings, served_models
from .definition import design_warnings
from .planner import evaluated_results, pending_configurations
from .runner import COMPLETED, DRAFT, Lab

_HISTORY_FIELDS = ("id", "number", "name", "status", "configurations", "baseline_key", "metrics", "conclusion",
                   "created_at", "started_at", "completed_at", "archived_at")
_RUN_FIELDS = ("chat_model", "embed_model", "judge_model", "prompt_version", "deepeval_version", "commit",
               "kb_fingerprint", "top_k", "max_context_blocks")


def history(experiments: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    return [{**{field: row.get(field) for field in _HISTORY_FIELDS}, "case_count": len(row["case_ids"])}
            for row in experiments]


def _run(run: Mapping[str, Any], results: Sequence[Mapping[str, Any]], now: datetime) -> Dict[str, Any]:
    """One run's provenance: what it used, where, when, and what it cost in requests."""
    summary = run.get("summary") or {}
    return {
        "id": run["id"],
        "configuration_key": run["configuration_key"],
        "batch": run["experiment_batch"],
        "status": effective_status(run, now),
        "trigger": run["trigger"],
        "dataset_version": run.get("dataset_version"),
        "case_count": len(run.get("case_ids") or []),
        "results": len(results),
        **{field: run["config"].get(field) for field in _RUN_FIELDS},
        "served_models": served_models(results),
        "started_at": run["started_at"],
        "finished_at": run.get("finished_at"),
        "duration_s": summary.get("duration_s"),
        "requests": run.get("requests") or {},
        "stop_reason": summary.get("stop_reason") or run.get("error"),
    }


def report(lab: Lab, experiment: Mapping[str, Any], dataset: Optional[Dataset] = None,
           now: Optional[datetime] = None) -> Dict[str, Any]:
    """An experiment with its progress, warnings, comparison and runs. No answer or passage texts."""
    now = now or utc_now()
    runs = lab.experiments.runs(experiment["id"])
    results = lab.experiments.results([run["id"] for run in runs])
    by_run: Dict[str, List[Mapping[str, Any]]] = {}
    for result in results:
        by_run.setdefault(result["run_id"], []).append(result)

    evaluated = evaluated_results([c["key"] for c in experiment["configurations"]], runs, results)
    unfinished = [case_id for case_id in experiment["case_ids"] if pending_configurations(case_id, evaluated)]
    # A server stopped between the last result and the status update leaves "active" behind.
    status = experiment["status"] if unfinished or experiment["status"] == DRAFT else COMPLETED
    questions = {case.id: case.question for case in dataset.cases} if dataset else {}
    return {
        "experiment": {**experiment, "status": status},
        "cases_total": len(experiment["case_ids"]),
        "cases_unfinished": len(unfinished),
        "questions": {case_id: questions[case_id] for case_id in experiment["case_ids"] if case_id in questions},
        "design_warnings": design_warnings(experiment["configurations"]),
        "warnings": provenance_warnings(runs, results),
        "comparison": compare(experiment, runs, results, lab.settings.eval_model_prices) if runs else None,
        "runs": [_run(run, by_run.get(run["id"], []), now) for run in runs],
    }


def case_report(lab: Lab, experiment: Mapping[str, Any], case_id: str) -> Dict[str, Any]:
    """One case in full under every configuration: the counted result, else the latest attempt."""
    runs = lab.experiments.runs(experiment["id"])
    results = lab.experiments.case_results([run["id"] for run in runs], case_id)
    keys = [configuration["key"] for configuration in experiment["configurations"]]
    evaluated = evaluated_results(keys, runs, results)
    configuration_of = {run["id"]: run["configuration_key"] for run in runs}
    latest = {configuration_of[result["run_id"]]: result for result in results}
    return {
        "case_id": case_id,
        "configurations": [
            {**configuration, "is_baseline": configuration["key"] == experiment["baseline_key"],
             "result": evaluated[configuration["key"]].get(case_id) or latest.get(configuration["key"])}
            for configuration in experiment["configurations"]
        ],
    }
