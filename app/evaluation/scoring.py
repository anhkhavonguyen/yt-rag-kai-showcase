"""
Scoring rules, request estimates and daily budgets for evaluation runs.

Pure functions with no I/O and no DeepEval import, so the API, the dashboard
summaries, the estimates and most tests never load the library.
Design: openspec/changes/deepeval-ai-evaluation/design.md, Decisions 5 to 7.
"""

from dataclasses import dataclass, field
from datetime import datetime
from statistics import mean
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence
from zoneinfo import ZoneInfo

from ..core.config import EVAL_METRIC_LABELS
from ..services.answer_checks import document_id

METRIC_LABELS = EVAL_METRIC_LABELS
# Metrics that compare the passages with the expected answer: answerable cases only.
CONTEXT_METRICS = frozenset({"contextual_recall", "contextual_precision"})
# Judge requests per metric: (reasons off, reasons on). Pinned by tests/test_deepeval_contract.py.
JUDGE_CALLS: Dict[str, tuple] = {
    "faithfulness": (3, 4),
    "contextual_recall": (1, 2),
    "answer_relevancy": (2, 3),
    "contextual_precision": (1, 2),
}
# Gemini's daily quotas reset at midnight Pacific time.
QUOTA_TIME_ZONE = ZoneInfo("America/Los_Angeles")

EVALUATED, NOT_EVALUATED, ERROR = "evaluated", "not_evaluated", "error"
COMPLETED, PARTIAL = "completed", "partial"

_NOT_GENERATED_REASONS = {
    "extractive": "model unavailable (extractive answer)",
    "no_results": "no passages retrieved",
    "error": "retrieval failed",
}
# Why a chat model gave no answer, by the kind of its failure (app/services/llm/base.py).
_FAILURE_REASONS = {
    "not_configured": "the model isn't set up, or its key was refused",
    "busy": "the model was busy",
    "quota": "the model's daily quota was used up",
    "timeout": "the model reached its time limit",
    "unavailable": "the model was unavailable",
    "error": "the model gave no usable answer",
}


# --- Metrics and the pass rule ------------------------------------------------------


def applicable_metrics(answerable: bool, enabled: Sequence[str]) -> List[str]:
    """Enabled metrics that apply to a case, in display order."""
    return [
        label for label in METRIC_LABELS
        if label in enabled and (answerable or label not in CONTEXT_METRICS)
    ]


def expected_document_hit(expected_documents: Sequence[str], passages: Sequence[Mapping[str, Any]]) -> Optional[bool]:
    """Whether any passage given to the model belongs to an expected document.

    None for cases without expected documents (questions the profile can't answer).
    """
    if not expected_documents:
        return None
    wanted = set(expected_documents)
    return any(document_id(passage.get("chunk_id", "")) in wanted for passage in passages)


@dataclass(frozen=True)
class CaseScore:
    status: str
    passed: bool
    failed_metrics: List[str] = field(default_factory=list)
    reason: Optional[str] = None


def score_case(answer_mode: str, scores: Mapping[str, Mapping[str, Any]], applicable: Sequence[str],
               failure: Optional[str] = None) -> CaseScore:
    """Status and pass/fail of one case.

    `scores` maps each applicable metric to {score, threshold, passed, reason}
    or {error}. A case passes only when its answer was generated and every
    applicable metric scored at or above its threshold. `failure` is the kind of
    failure that left the case without an answer.
    """
    if answer_mode == "extractive" and failure in _FAILURE_REASONS:
        return CaseScore(status=NOT_EVALUATED, passed=False, reason=f"{failure}: {_FAILURE_REASONS[failure]}")
    if answer_mode != "generated":
        reason = _NOT_GENERATED_REASONS.get(answer_mode, f"answer mode {answer_mode}")
        return CaseScore(status=NOT_EVALUATED, passed=False, reason=reason)
    errors = [label for label in applicable if "error" in scores.get(label, {"error": "missing"})]
    if errors:
        label = errors[0]
        error_type = scores.get(label, {}).get("error", "missing")
        return CaseScore(status=ERROR, passed=False, reason=f"metric {label} failed ({error_type})")
    failed = [label for label in applicable if scores[label]["score"] < scores[label]["threshold"]]
    reason = f"below threshold: {', '.join(failed)}" if failed else None
    return CaseScore(status=EVALUATED, passed=not failed, failed_metrics=failed, reason=reason)


def metric_entry(score: float, threshold: float, reason: Optional[str] = None) -> Dict[str, Any]:
    """One metric's stored result."""
    return {"score": score, "threshold": threshold, "passed": score >= threshold, "reason": reason}


# --- Run summary and status ---------------------------------------------------------


def summarize(
    results: Sequence[Mapping[str, Any]],
    selected: int,
    enabled: Sequence[str],
    thresholds: Mapping[str, float],
    duration_s: Optional[float] = None,
) -> Dict[str, Any]:
    """The run's summary from its stored results.

    Each result has status, passed, answerable, expected_document_hit and
    scores. Metric means cover evaluated cases where the metric applies; the
    overall score is the unweighted mean of the metric means that exist.
    """
    evaluated = [r for r in results if r["status"] == EVALUATED]
    metrics: Dict[str, Any] = {}
    for label in METRIC_LABELS:
        if label not in enabled:
            continue
        values = [
            r["scores"][label]["score"] for r in evaluated
            if isinstance(r["scores"].get(label), Mapping) and "score" in r["scores"][label]
        ]
        if values:
            value = mean(values)
            metrics[label] = {
                "mean": round(value, 4),
                "threshold": thresholds[label],
                "met": value >= thresholds[label],
                "count": len(values),
            }
    passed = sum(1 for r in results if r["passed"])
    hits = [r["expected_document_hit"] for r in evaluated if r.get("answerable") and r.get("expected_document_hit") is not None]
    return {
        "metrics": metrics,
        "overall": round(mean(m["mean"] for m in metrics.values()), 4) if metrics else None,
        "counts": {
            "selected": selected,
            "evaluated": len(evaluated),
            "passed": passed,
            "failed": selected - passed,
            "not_evaluated": selected - len(evaluated),
        },
        "expected_document_hit_rate": round(sum(hits) / len(hits), 4) if hits else None,
        "duration_s": round(duration_s, 1) if duration_s is not None else None,
    }


def run_status(summary: Mapping[str, Any]) -> str:
    """`completed` when every selected case was evaluated, else `partial`."""
    counts = summary["counts"]
    return COMPLETED if counts["evaluated"] == counts["selected"] else PARTIAL


# --- Estimates and budgets ----------------------------------------------------------


@dataclass(frozen=True)
class Estimate:
    requests: Dict[str, int]   # per model; chat and judge add up when they're the same model
    by_role: Dict[str, int]    # {"chat", "embedding", "judge"}
    total: int
    minutes: float

    def to_dict(self) -> Dict[str, Any]:
        return {"requests": dict(self.requests), "by_role": dict(self.by_role), "total": self.total, "minutes": self.minutes}


def judge_requests(answerable: bool, enabled: Sequence[str], include_reason: bool) -> int:
    """Judge requests for one case with a generated answer."""
    return sum(JUDGE_CALLS[label][1 if include_reason else 0] for label in applicable_metrics(answerable, enabled))


def estimate(
    cases: Iterable[Any],
    enabled: Sequence[str],
    include_reason: bool,
    chat_model: str,
    embed_model: str,
    judge_model: str,
    interval_s: float,
) -> Estimate:
    """Requests a run makes, per quota (a Gemini model's name) and in total, and its minimum duration.

    Each case makes 1 embedding and 1 chat request, plus the judge requests of
    its applicable metrics. Minutes are total requests × interval / 60.
    """
    cases = list(cases)
    judge = sum(judge_requests(case.answerable, enabled, include_reason) for case in cases)
    by_role = {"chat": len(cases), "embedding": len(cases), "judge": judge}
    requests: Dict[str, int] = {}
    for model, count in ((chat_model, by_role["chat"]), (embed_model, by_role["embedding"]), (judge_model, judge)):
        requests[model] = requests.get(model, 0) + count
    total = sum(by_role.values())
    return Estimate(requests=requests, by_role=by_role, total=total, minutes=round(total * interval_s / 60, 1))


def add_estimates(estimates: Iterable[Estimate], interval_s: float) -> Estimate:
    """One estimate for several runs in a row."""
    requests: Dict[str, int] = {}
    by_role = {"chat": 0, "embedding": 0, "judge": 0}
    for one in estimates:
        for total, part in ((requests, one.requests), (by_role, one.by_role)):
            for name, count in part.items():
                total[name] = total.get(name, 0) + count
    total = sum(by_role.values())
    return Estimate(requests=requests, by_role=by_role, total=total, minutes=round(total * interval_s / 60, 1))


class BudgetError(ValueError):
    """A run would go over, or has no, daily budget for a model it calls."""


def check_budget(
    used: Mapping[str, int],
    needed: Mapping[str, int],
    budgets: Mapping[str, int],
    models: Iterable[str],
    notes: Optional[Mapping[str, str]] = None,
) -> None:
    """Refuse a run that a daily budget doesn't allow. Raises BudgetError.

    `models` are the quotas of the chat and judge models (see quotas.py);
    embedding requests aren't budgeted. `notes` explain a number of `used`.
    """
    for model in dict.fromkeys(models):
        if model not in budgets:
            raise BudgetError(f"no daily budget for {model}; add it to EVAL_DAILY_BUDGETS")
        already, wanted, limit = used.get(model, 0), needed.get(model, 0), budgets[model]
        if already + wanted > limit:
            note = f" ({notes[model]})" if notes and model in notes else ""
            raise BudgetError(f"{model}: {already} used today + {wanted} needed > budget {limit}{note}")


def budget_status(used: Mapping[str, int], budgets: Mapping[str, int]) -> Dict[str, Dict[str, int]]:
    """Each budgeted model's requests used in the quota day and its limit."""
    return {model: {"used": used.get(model, 0), "limit": limit} for model, limit in budgets.items()}


def quota_day_start(now: datetime) -> datetime:
    """The last midnight in Pacific time at or before `now` (an aware datetime)."""
    local = now.astimezone(QUOTA_TIME_ZONE)
    return local.replace(hour=0, minute=0, second=0, microsecond=0)
