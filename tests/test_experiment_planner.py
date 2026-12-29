"""Batch planning: what fits the day's budgets, what comes first, and in which order."""

import re
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.core.config import DEFAULT_EVAL_MODEL_PRICES

from app.evaluation.dataset import load_dataset
from app.evaluation.scoring import METRIC_LABELS, BudgetError
from app.experiments import comparison
from app.experiments.planner import Models, evaluated_results, plan_batch, quota_reset

CASES = list(load_dataset().cases)
SMOKE = [case for case in CASES if "smoke" in case.tags]
MODELS = Models("chat", "embed", "judge")
NOW = datetime(2026, 12, 28, 20, 0, tzinfo=timezone.utc)


def plan(cases=SMOKE, done=None, chat_left=10, judge_left=400, **overrides):
    evaluated = {key: dict.fromkeys((done or {}).get(key, ()), {}) for key in "ABC"}
    options = dict(number=1, metrics=METRIC_LABELS, models=MODELS, used={"chat": 10 - chat_left, "judge": 400 - judge_left},
                   budgets={"chat": 10, "judge": 400}, interval_s=6, now=NOW)
    return plan_batch(cases, evaluated, **{**options, **overrides})


def ids(cases):
    return [case.id for case in cases]


def test_ten_chat_requests_fit_three_cases_under_three_configurations():
    batch = plan()

    assert batch.case_ids == ids(SMOKE[:3])
    assert [(run.configuration_key, run.case_ids) for run in batch.runs] == [
        (key, ids(SMOKE[:3])) for key in "ABC"]
    assert batch.estimate.by_role["chat"] == 9 and batch.estimate.by_role["embedding"] == 9
    assert batch.cases_left == 3


def test_four_chat_requests_fit_one_case():
    batch = plan(chat_left=4)

    assert batch.case_ids == ids(SMOKE[:1])
    assert batch.estimate.by_role["chat"] == 3


def test_two_chat_requests_fit_nothing_and_the_refusal_says_when_to_come_back():
    with pytest.raises(BudgetError) as refusal:
        plan(chat_left=2)

    message = str(refusal.value)
    assert "chat: 8 used today + 3 needed > budget 10" in message
    assert "resets at 2026-12-29 08:00 UTC" in message


def test_the_quota_day_resets_at_midnight_pacific_in_summer_too():
    assert quota_reset(NOW) == datetime(2026, 12, 29, 8, 0, tzinfo=timezone.utc)
    assert quota_reset(datetime(2026, 7, 1, 6, 59, tzinfo=timezone.utc)) == datetime(2026, 7, 1, 7, tzinfo=timezone.utc)


def test_the_judge_budget_limits_the_batch_too():
    # Three configurations of an answerable case cost 21 judge requests.
    assert SMOKE[0].answerable and SMOKE[1].answerable
    assert len(plan(judge_left=42).case_ids) == 2
    assert len(plan(judge_left=41).case_ids) == 1
    with pytest.raises(BudgetError, match="judge"):
        plan(judge_left=20)


def test_one_model_as_chat_and_judge_shares_one_budget():
    same = Models("one", "embed", "one")

    assert len(plan(models=same, used={}, budgets={"one": 24}).case_ids) == 1  # 3 chat + 21 judge
    with pytest.raises(BudgetError):
        plan(models=same, used={}, budgets={"one": 23})


def test_a_model_without_a_budget_is_named():
    with pytest.raises(BudgetError, match="no daily budget for judge"):
        plan(budgets={"chat": 10})


def test_the_owners_cap_limits_the_batch():
    assert len(plan(max_cases=1).case_ids) == 1
    assert len(plan(max_cases=99).case_ids) == 3


def test_a_partly_done_case_comes_first_and_only_where_it_is_missing():
    last = SMOKE[-1].id

    batch = plan(done={"A": [last]})

    assert batch.case_ids[0] == last
    runs = {run.configuration_key: run.case_ids for run in batch.runs}
    assert last not in runs["A"]
    assert runs["B"][0] == runs["C"][0] == last
    # 2 chat requests for the partly done case leave room for 2 more cases.
    assert batch.estimate.by_role["chat"] == 8 and len(batch.case_ids) == 3


def test_a_configuration_with_nothing_pending_gets_no_run():
    batch = plan(cases=SMOKE[:1], done={"A": [SMOKE[0].id]})

    assert [run.configuration_key for run in batch.runs] == ["B", "C"]


def test_only_evaluated_results_count_as_done():
    runs = [{"id": "r1", "configuration_key": "A"}, {"id": "r2", "configuration_key": "A"}]
    results = [
        {"run_id": "r1", "case_id": "one", "status": "not_evaluated"},
        {"run_id": "r1", "case_id": "two", "status": "error"},
        {"run_id": "r1", "case_id": "three", "status": "evaluated", "n": 1},
        {"run_id": "r2", "case_id": "three", "status": "evaluated", "n": 2},
    ]

    evaluated = evaluated_results(["A", "B"], runs, results)

    assert set(evaluated["A"]) == {"three"} and evaluated["B"] == {}
    assert evaluated["A"]["three"]["n"] == 1  # the oldest counts


def test_nothing_pending_gives_no_plan():
    assert plan(cases=SMOKE[:1], done={key: [SMOKE[0].id] for key in "ABC"}) is None


def test_the_order_of_configurations_rotates():
    orders = ["".join(run.configuration_key for run in plan(number=number).runs) for number in (1, 2, 3, 4)]

    assert orders == ["ABC", "BCA", "CAB", "ABC"]


@pytest.mark.parametrize("cases, days, judge", [(SMOKE, 2, 120), (CASES, 11, 627)])
def test_an_experiment_takes_the_documented_number_of_days(cases, days, judge):
    done = {key: [] for key in "ABC"}
    batches = []
    while (batch := plan(cases=cases, done=done, number=len(batches) + 1)) is not None:
        batches.append(batch)
        for run in batch.runs:
            assert not set(run.case_ids) & set(done[run.configuration_key])  # never twice
            done[run.configuration_key].extend(run.case_ids)

    assert len(batches) == days
    assert sum(batch.estimate.by_role["judge"] for batch in batches) == judge
    assert sum(batch.estimate.by_role["chat"] for batch in batches) == 3 * len(cases)


def test_the_readme_states_the_numbers_of_the_code():
    readme = (Path(__file__).resolve().parent.parent / "README.md").read_text(encoding="utf-8")
    section = readme.split("## 🔬 AI Experiment Lab")[1].split("\n## ")[0]
    unlimited = {"chat": 10**6, "judge": 10**6}

    for label, cases, days in (("One answerable case", SMOKE[:1], 1), ("`smoke` (6 cases)", SMOKE, 2),
                               ("All 31 cases", CASES, 11)):
        cost = plan(cases=cases, used={}, budgets=unlimited).estimate
        roles = " | ".join(str(cost.by_role[role]) for role in ("chat", "embedding", "judge"))
        assert f"| {label} | {cost.total} | {roles} | {days} |" in section
    assert f"at least {comparison.METRIC_MARGIN:.2f}, otherwise *no clear change*" in section
    assert f"at least {comparison.CASE_MARGIN:.2f}, otherwise *unchanged*" in section
    assert f"Fewer than {comparison.MIN_CASES_FOR_VERDICT} compared cases" in section
    for model, price in DEFAULT_EVAL_MODEL_PRICES.items():
        [row] = [line for line in section.splitlines() if re.match(rf"\| .*`{model}`", line)]
        assert [float(cell) for cell in row.strip("| ").split(" | ")[1:]] == [price["input"], price["output"]]
