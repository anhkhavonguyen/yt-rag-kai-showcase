"""Scoring rules, estimates, budgets and the quota day (app/evaluation/scoring.py)."""

import subprocess
import sys
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app.evaluation import scoring
from app.evaluation.dataset import SMOKE_TAG, load_dataset

DEFAULT = ("faithfulness", "contextual_recall")
ALL_FOUR = ("faithfulness", "contextual_recall", "answer_relevancy", "contextual_precision")
THRESHOLDS = {"faithfulness": 0.8, "contextual_recall": 0.7, "answer_relevancy": 0.7, "contextual_precision": 0.7}
MODELS = dict(chat_model="gemini-3.5-flash", embed_model="gemini-embedding-2", judge_model="gemini-3.5-flash-lite")


def entry(label, score):
    return scoring.metric_entry(score, THRESHOLDS[label])


# --- Applicability and the pass rule ------------------------------------------------


def test_unanswerable_cases_skip_the_context_metrics():
    assert scoring.applicable_metrics(True, DEFAULT) == ["faithfulness", "contextual_recall"]
    assert scoring.applicable_metrics(False, DEFAULT) == ["faithfulness"]
    assert scoring.applicable_metrics(False, ALL_FOUR) == ["faithfulness", "answer_relevancy"]


def test_one_metric_under_threshold_fails_and_is_named():
    scores = {"faithfulness": entry("faithfulness", 0.75), "contextual_recall": entry("contextual_recall", 0.9)}

    result = scoring.score_case("generated", scores, list(DEFAULT))

    assert result.status == "evaluated"
    assert result.passed is False
    assert result.failed_metrics == ["faithfulness"]
    assert "faithfulness" in result.reason


def test_scores_exactly_at_threshold_pass():
    scores = {"faithfulness": entry("faithfulness", 0.8), "contextual_recall": entry("contextual_recall", 0.7)}

    result = scoring.score_case("generated", scores, list(DEFAULT))

    assert result.passed is True
    assert result.failed_metrics == []


@pytest.mark.parametrize("mode", ["extractive", "no_results", "error"])
def test_answers_not_generated_are_not_evaluated(mode):
    result = scoring.score_case(mode, {}, list(DEFAULT))

    assert result.status == "not_evaluated"
    assert result.passed is False
    assert result.reason


def test_a_metric_error_makes_the_case_an_error():
    scores = {"faithfulness": {"error": "JudgeUnavailableError"}, "contextual_recall": entry("contextual_recall", 1.0)}

    result = scoring.score_case("generated", scores, list(DEFAULT))

    assert result.status == "error"
    assert result.passed is False
    assert "JudgeUnavailableError" in result.reason


def test_expected_document_hit():
    passages = [{"chunk_id": "kai_overview_v1#1"}, {"chunk_id": "kai_dxc_v1#1"}]

    assert scoring.expected_document_hit(["kai_dxc_v1"], passages) is True
    assert scoring.expected_document_hit(["kai_ai_focus_v1"], passages) is False
    assert scoring.expected_document_hit([], passages) is None


# --- Summary and run status ---------------------------------------------------------


def result_row(status, passed, faith=None, recall=None, answerable=True, hit=True):
    scores = {}
    if faith is not None:
        scores["faithfulness"] = entry("faithfulness", faith)
    if answerable and recall is not None:
        scores["contextual_recall"] = entry("contextual_recall", recall)
    elif not answerable:
        scores["contextual_recall"] = {"applicable": False}
    return {"status": status, "passed": passed, "scores": scores, "answerable": answerable,
            "expected_document_hit": hit if answerable else None}


def test_summary_counts_match_the_spec():
    rows = (
        [result_row("evaluated", True, 0.9, 0.9) for _ in range(22)]
        + [result_row("evaluated", False, 0.5, 0.9) for _ in range(6)]
        + [result_row("not_evaluated", False) for _ in range(2)]
    )

    summary = scoring.summarize(rows, selected=30, enabled=DEFAULT, thresholds=THRESHOLDS)

    assert summary["counts"] == {"selected": 30, "evaluated": 28, "passed": 22, "failed": 8, "not_evaluated": 2}


def test_unanswerable_cases_are_left_out_of_the_recall_mean():
    rows = [result_row("evaluated", True, 1.0, 0.6), result_row("evaluated", True, 0.8, answerable=False)]

    summary = scoring.summarize(rows, selected=2, enabled=DEFAULT, thresholds=THRESHOLDS)

    assert summary["metrics"]["faithfulness"]["mean"] == 0.9
    assert summary["metrics"]["contextual_recall"] == {"mean": 0.6, "threshold": 0.7, "met": False, "count": 1}


def test_overall_is_the_mean_of_the_metric_means():
    rows = [result_row("evaluated", True, 1.0, 0.6), result_row("evaluated", True, 0.8, 0.8)]

    summary = scoring.summarize(rows, selected=2, enabled=DEFAULT, thresholds=THRESHOLDS, duration_s=12.34)

    assert summary["metrics"]["faithfulness"]["mean"] == 0.9
    assert summary["metrics"]["contextual_recall"]["mean"] == 0.7
    assert summary["overall"] == 0.8
    assert summary["duration_s"] == 12.3


def test_hit_rate_covers_evaluated_answerable_cases():
    rows = [result_row("evaluated", True, 1.0, 1.0, hit=True), result_row("evaluated", False, 1.0, 0.2, hit=False),
            result_row("not_evaluated", False, hit=False)]

    summary = scoring.summarize(rows, selected=3, enabled=DEFAULT, thresholds=THRESHOLDS)

    assert summary["expected_document_hit_rate"] == 0.5


def test_no_evaluated_cases_has_no_overall():
    summary = scoring.summarize([result_row("not_evaluated", False)], selected=1, enabled=DEFAULT, thresholds=THRESHOLDS)

    assert summary["metrics"] == {}
    assert summary["overall"] is None


def test_completed_versus_partial():
    full = scoring.summarize([result_row("evaluated", True, 1, 1)], selected=1, enabled=DEFAULT, thresholds=THRESHOLDS)
    part = scoring.summarize([result_row("evaluated", True, 1, 1), result_row("not_evaluated", False)],
                             selected=2, enabled=DEFAULT, thresholds=THRESHOLDS)

    assert scoring.run_status(full) == "completed"
    assert scoring.run_status(part) == "partial"


# --- Estimates (D7's table) ---------------------------------------------------------


def cases(answerable: int, unanswerable: int):
    return [SimpleNamespace(answerable=True)] * answerable + [SimpleNamespace(answerable=False)] * unanswerable


def est(case_list, enabled=DEFAULT, reasons=False, interval=6.0, **models):
    return scoring.estimate(case_list, enabled, reasons, interval_s=interval, **{**MODELS, **models})


def test_one_answerable_case():
    assert est(cases(1, 0)).total == 6
    assert est(cases(1, 0), reasons=True).total == 8


def test_smoke_subset():
    smoke = [c for c in load_dataset().cases if SMOKE_TAG in c.tags]
    off, on = est(smoke), est(smoke, reasons=True)

    assert off.by_role == {"chat": 6, "embedding": 6, "judge": 23}
    assert off.total == 35
    assert on.by_role["judge"] == 34
    assert on.total == 46


def test_full_dataset():
    full = load_dataset().cases
    off, on = est(full), est(full, reasons=True)

    assert off.requests == {"gemini-3.5-flash": 31, "gemini-embedding-2": 31, "gemini-3.5-flash-lite": 120}
    assert off.total == 182
    assert off.minutes == 18.2
    assert on.by_role["judge"] == 178
    assert on.total == 240


def test_all_four_metrics():
    full = cases(27, 4)

    assert est(full, enabled=ALL_FOUR).total == 271
    assert est(full, enabled=ALL_FOUR, reasons=True).total == 387


def test_chat_and_judge_on_the_same_model_add_up():
    result = est(cases(27, 4), judge_model="gemini-3.5-flash-lite", chat_model="gemini-3.5-flash-lite")

    assert result.requests == {"gemini-3.5-flash-lite": 151, "gemini-embedding-2": 31}


# --- Budgets ------------------------------------------------------------------------


def test_over_budget_is_refused_with_all_three_numbers():
    with pytest.raises(scoring.BudgetError) as error:
        scoring.check_budget({"gemini-3.5-flash": 8}, {"gemini-3.5-flash": 6}, {"gemini-3.5-flash": 10},
                             ["gemini-3.5-flash"])

    message = str(error.value)
    assert "gemini-3.5-flash" in message
    assert "8 used" in message and "6 needed" in message and "budget 10" in message


def test_within_budget_passes():
    scoring.check_budget({"m": 4}, {"m": 6}, {"m": 10}, ["m"])


def test_model_without_a_budget_is_refused():
    with pytest.raises(scoring.BudgetError, match="no daily budget for judge-x"):
        scoring.check_budget({}, {"judge-x": 4}, {"gemini-3.5-flash": 10}, ["gemini-3.5-flash", "judge-x"])


def test_same_model_for_chat_and_judge_is_checked_on_the_sum():
    needed = est(cases(27, 4), chat_model="gemini-3.5-flash-lite").requests

    with pytest.raises(scoring.BudgetError, match="151 needed"):
        scoring.check_budget({}, needed, {"gemini-3.5-flash-lite": 150}, ["gemini-3.5-flash-lite"])


def test_budget_status_lists_each_budgeted_model():
    status = scoring.budget_status({"gemini-3.5-flash": 6}, {"gemini-3.5-flash": 10, "gemini-3.5-flash-lite": 400})

    assert status == {"gemini-3.5-flash": {"used": 6, "limit": 10}, "gemini-3.5-flash-lite": {"used": 0, "limit": 400}}


# --- The quota day ------------------------------------------------------------------


@pytest.mark.parametrize("now, midnight_utc", [
    # Ordinary summer date: 20:00 PDT on June 30 -> midnight June 30 PDT.
    ("2026-07-01T03:00:00+00:00", "2026-06-30T07:00:00+00:00"),
    # DST starts on 2026-03-08: midnight that day is still PST (UTC-8).
    ("2026-03-08T12:00:00+00:00", "2026-03-08T08:00:00+00:00"),
    ("2026-03-09T12:00:00+00:00", "2026-03-09T07:00:00+00:00"),
    # DST ends on 2026-11-01: midnight that day is still PDT (UTC-7).
    ("2026-11-01T12:00:00+00:00", "2026-11-01T07:00:00+00:00"),
    ("2026-11-02T12:00:00+00:00", "2026-11-02T08:00:00+00:00"),
    # Just after midnight Pacific.
    ("2026-12-17T08:00:01+00:00", "2026-12-17T08:00:00+00:00"),
])
def test_quota_day_starts_at_midnight_pacific(now, midnight_utc):
    start = scoring.quota_day_start(datetime.fromisoformat(now))

    assert start.astimezone(timezone.utc) == datetime.fromisoformat(midnight_utc)


def test_scoring_does_not_import_deepeval():
    code = "import app.evaluation.scoring, sys; print('deepeval' in sys.modules)"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True,
                         env={**__import__("os").environ})
    assert out.stdout.strip() == "False"
