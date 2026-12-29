"""
Chooses the next batch: which cases to run under which configurations today.

Pure rules, no I/O. A batch runs the same cases under every configuration that
still lacks them, so a comparison is always between answers of the same days,
and takes only as many cases as the daily request budgets leave room for.
Design: openspec/changes/ai-experiment-lab/design.md, Decision 4.
"""

from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from ..evaluation.dataset import EvalCase
from ..evaluation.scoring import (
    EVALUATED,
    BudgetError,
    Estimate,
    check_budget,
    estimate,
    judge_requests,
    quota_day_start,
)

# A metric's reason costs one more judge request and doesn't change its score.
INCLUDE_REASON = False


@dataclass(frozen=True)
class Models:
    chat: str
    embedding: str
    judge: str


@dataclass(frozen=True)
class PlannedRun:
    configuration_key: str
    case_ids: List[str]


@dataclass(frozen=True)
class BatchPlan:
    number: int
    runs: List[PlannedRun]   # in running order
    case_ids: List[str]
    estimate: Estimate
    cases_left: int          # still unfinished after this batch, if all of it succeeds

    def to_dict(self) -> Dict[str, Any]:
        return {
            "batch": self.number,
            "case_ids": self.case_ids,
            "case_count": len(self.case_ids),
            "runs": [{"configuration_key": run.configuration_key, "case_ids": run.case_ids} for run in self.runs],
            "estimate": self.estimate.to_dict(),
            "cases_left": self.cases_left,
        }


def evaluated_results(keys: Sequence[str], runs: Sequence[Mapping[str, Any]],
                      results: Sequence[Mapping[str, Any]]) -> Dict[str, Dict[str, Mapping[str, Any]]]:
    """{configuration key: {case ID: its evaluated result}}. The oldest one counts."""
    configuration = {run["id"]: run["configuration_key"] for run in runs}
    evaluated: Dict[str, Dict[str, Mapping[str, Any]]] = {key: {} for key in keys}
    for result in results:
        key = configuration.get(result["run_id"])
        if result["status"] == EVALUATED and key in evaluated:
            evaluated[key].setdefault(result["case_id"], result)
    return evaluated


def pending_configurations(case_id: str, evaluated: Mapping[str, Mapping[str, Any]]) -> List[str]:
    """Configurations without an evaluated result for this case."""
    return [key for key, done in evaluated.items() if case_id not in done]


def quota_reset(now: datetime) -> datetime:
    """The next midnight in Pacific time, in UTC."""
    return (quota_day_start(now) + timedelta(days=1)).astimezone(timezone.utc)


def _rotated(keys: Sequence[str], batch: int) -> List[str]:
    """Each batch starts with the next configuration, so a budget never always cuts off the same one."""
    first = (batch - 1) % len(keys)
    return [*keys[first:], *keys[:first]]


def plan_batch(cases: Sequence[EvalCase], evaluated: Mapping[str, Mapping[str, Any]], *, number: int,
               metrics: Sequence[str], models: Models, used: Mapping[str, int], budgets: Mapping[str, int],
               interval_s: float, now: datetime, max_cases: Optional[int] = None) -> Optional[BatchPlan]:
    """The next batch, or None when nothing is pending. Raises BudgetError when no case fits today.

    `cases` are the experiment's, in dataset order; `evaluated` has an entry for
    every configuration, in display order.
    """
    pending = {case.id: pending_configurations(case.id, evaluated) for case in cases}
    waiting = [case for case in cases if pending[case.id]]
    if not waiting:
        return None
    # Cases that only some configurations have finished can't be compared yet: finish them first.
    waiting.sort(key=lambda case: len(pending[case.id]) == len(evaluated))

    def needs(case: EvalCase) -> Counter:
        runs = len(pending[case.id])
        needed = Counter({models.chat: runs})
        needed[models.judge] += runs * judge_requests(case.answerable, metrics, INCLUDE_REASON)
        return needed

    budgeted: Tuple[str, ...] = tuple(dict.fromkeys((models.chat, models.judge)))
    check_budget({}, {}, budgets, budgeted)  # names a model that has no budget at all
    chosen: List[EvalCase] = []
    needed: Counter = Counter()
    for case in waiting[:max_cases]:
        total = needed + needs(case)
        if any(used.get(model, 0) + total[model] > budgets[model] for model in budgeted):
            break
        chosen.append(case)
        needed = total
    if not chosen:
        try:
            check_budget(used, needs(waiting[0]), budgets, budgeted)
        except BudgetError as exc:
            raise BudgetError(f"Not enough of today's request budget for one case: {exc}. The quota day resets at "
                              f"{quota_reset(now):%Y-%m-%d %H:%M} UTC.") from None

    runs = [PlannedRun(key, [case.id for case in chosen if key in pending[case.id]])
            for key in _rotated(list(evaluated), number)]
    runs = [run for run in runs if run.case_ids]
    by_id = {case.id: case for case in chosen}
    return BatchPlan(
        number=number, runs=runs, case_ids=[case.id for case in chosen],
        estimate=estimate([by_id[case_id] for run in runs for case_id in run.case_ids], metrics, INCLUDE_REASON,
                          models.chat, models.embedding, models.judge, interval_s),
        cases_left=len(waiting) - len(chosen),
    )
