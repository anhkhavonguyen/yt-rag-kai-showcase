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


# --- Several models, each with its own quota --------------------------------------------------------

FLASH, LITE, FREE = "gemini-3.5-flash", "gemini-3.5-flash-lite", "openrouter:free"
BUDGETS = {FLASH: 10, LITE: 400, FREE: 45}
TEMPLATE = {"A": FLASH, "B": LITE, "C": FREE, "D": FREE}


def plan_models(answering, cases=SMOKE, done=None, used=None, **overrides):
    evaluated = {key: dict.fromkeys((done or {}).get(key, ()), {}) for key in answering}
    options = dict(number=1, metrics=METRIC_LABELS, models=Models(FLASH, "embed", LITE, answering), used=used or {},
                   budgets=BUDGETS, interval_s=6, now=NOW)
    return plan_batch(cases, evaluated, **{**options, **overrides})


def test_the_scarcest_quota_decides_how_many_cases_fit():
    batch = plan_models({"A": FLASH, "B": FREE, "C": FREE}, CASES, budgets={**BUDGETS, LITE: 10**6})

    assert len(batch.case_ids) == 10
    assert batch.estimate.requests[FLASH] == 10 and batch.estimate.requests[FREE] == 20
    assert batch.estimate.by_role["chat"] == batch.estimate.requests["embed"] == 30

    scarce = plan_models({"A": FLASH, "B": FREE, "C": FREE}, CASES, used={FREE: 38})
    assert len(scarce.case_ids) == 3  # 7 left for two configurations


def test_the_answers_of_the_judge_model_and_its_scores_share_a_quota():
    batch = plan_models({"A": FLASH, "B": LITE}, SMOKE[:1])

    assert batch.estimate.requests == {FLASH: 1, "embed": 2, LITE: 1 + 2 * 7}
    with pytest.raises(BudgetError, match=f"{LITE}: 386 used today \\+ 15 needed > budget 400"):
        plan_models({"A": FLASH, "B": LITE}, SMOKE[:1], used={LITE: 386})


def test_a_used_up_openrouter_quota_is_named_with_the_next_midnight_utc():
    with pytest.raises(BudgetError) as refusal:
        plan_models(TEMPLATE, used={FREE: 45}, notes={FREE: "OpenRouter counts 50 of 50 used, so 0 are left"})

    assert f"{FREE}: 45 used today + 2 needed > budget 45 (OpenRouter counts 50 of 50 used" in str(refusal.value)
    assert "resets at 2026-12-29 00:00 UTC" in str(refusal.value)


def test_with_two_used_up_quotas_both_are_named_and_the_later_reset():
    with pytest.raises(BudgetError) as refusal:
        plan_models(TEMPLATE, used={FREE: 45, FLASH: 10})

    assert f"{FLASH}: 10 used" in str(refusal.value) and f"{FREE}: 45 used" in str(refusal.value)
    assert "resets at 2026-12-29 08:00 UTC" in str(refusal.value)


def test_a_finished_configurations_quota_no_longer_matters():
    done = {"A": [case.id for case in SMOKE]}

    batch = plan_models({"A": FLASH, "B": FREE}, done=done, used={FLASH: 10}, budgets={LITE: 400, FREE: 45})

    assert [run.configuration_key for run in batch.runs] == ["B"] and len(batch.case_ids) == 6


def test_reasons_cost_one_more_judge_request_for_each_metric():
    answerable = [case for case in CASES if case.answerable][:5]
    options = dict(cases=answerable, used={}, budgets={"chat": 100, "judge": 1000})

    without, with_reasons = plan(**options), plan(**options, include_reason=True)

    assert (without.estimate.by_role["judge"], with_reasons.estimate.by_role["judge"]) == (105, 165)
    assert without.to_dict()["include_reason"] is False and with_reasons.to_dict()["include_reason"] is True
    assert with_reasons.case_ids == without.case_ids


# The table in openspec/changes/add-llm-providers/design.md, Decision 8, and in the README:
# models, cases, (Flash, Flash-Lite answers, OpenRouter, judge, judge with reasons), days, minutes, minutes with reasons.
COMPARISONS = [
    ({"A": FLASH, "B": LITE}, SMOKE, (6, 6, 0, 80, 124), 1, 10, 15),
    (TEMPLATE, SMOKE, (6, 6, 12, 160, 248), 1, 21, 30),
    (TEMPLATE, CASES, (31, 31, 62, 836, 1300), 4, 108, 155),
    ({"C": FREE, "D": FREE}, CASES, (0, 0, 62, 418, 650), 2, 54, 77),
]


@pytest.mark.parametrize("reasons", [False, True])
@pytest.mark.parametrize("answering, cases, requests, days, minutes, minutes_with_reasons", COMPARISONS)
def test_a_model_comparison_takes_the_documented_requests_and_days(answering, cases, requests, days, minutes,
                                                                   minutes_with_reasons, reasons):
    done, batches = {key: [] for key in answering}, []
    while (batch := plan_models(answering, cases, done, number=len(batches) + 1, include_reason=reasons)) is not None:
        batches.append(batch)
        for run in batch.runs:
            done[run.configuration_key].extend(run.case_ids)

    flash, lite, free, judge, judge_with_reasons = requests
    judged = judge_with_reasons if reasons else judge
    total = {}
    for batch in batches:
        for quota, count in batch.estimate.requests.items():
            total[quota] = total.get(quota, 0) + count
    assert (total.get(FLASH, 0), total[LITE], total.get(FREE, 0)) == (flash, lite + judged, free)
    assert sum(batch.estimate.by_role["judge"] for batch in batches) == judged
    assert len(batches) == days
    assert round(sum(batch.estimate.minutes for batch in batches)) == (minutes_with_reasons if reasons else minutes)


def test_the_readme_shows_the_same_comparisons():
    readme = (Path(__file__).resolve().parent.parent / "README.md").read_text(encoding="utf-8")
    section = readme.split("### Compare chat models")[1].split("\n### ")[0]
    names = {FLASH: ["Flash"], LITE: ["Flash-Lite"]}
    rows = []
    for answering, cases, (flash, lite, free, judge, with_reasons), days, minutes, longer in COMPARISONS:
        models = ", ".join([name for quota in answering.values() for name in names.get(quota, [])]
                           + ["Gemma, Nemotron"] * (FREE in answering.values()))
        subset = "`smoke` (6)" if cases is SMOKE else "All 31"
        rows.append(f"| {models} | {subset} | {flash} | {lite} | {free} | {judge} ({with_reasons}) "
                    f"| {days} | {minutes} ({longer}) |")
    assert [line for line in section.splitlines() if re.match(r"\| .*\d+ \|$", line) or "(" in line and line[0] == "|"] == rows
    assert f"at most {BUDGETS[FREE]}" in section and f"Flash with {BUDGETS[FLASH]} requests a day" in section
