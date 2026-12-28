"""Comparison rules: common cases, margins, verdicts, tokens, cost and provenance."""

import pytest

from app.core.config import DEFAULT_EVAL_DAILY_BUDGETS, Settings
from app.experiments import comparison
from app.experiments.comparison import compare, compare_case, verdict

PRICES = {"chat": {"input": 1.5, "output": 7.5}, "embed": {"input": 0.2, "output": 0.0},
          "judge": {"input": 0.3, "output": 2.5}}
METRICS = ["faithfulness", "contextual_recall"]


def entry(model, tokens_in, tokens_out, served=None, requests=1):
    return {"model": model, "served_model": served, "requests": requests, "input_tokens": tokens_in,
            "output_tokens": tokens_out}


def usage(tokens_in=1000, tokens_out=100, embedding=10, served=None):
    return {"answer": [entry("chat", tokens_in, tokens_out, served)], "embedding": [entry("embed", embedding, 0)],
            "judge": [entry("judge", 5000, 1000, requests=4)]}


def result(case_id, faithfulness=0.9, recall=0.9, passages=("p1",), passed=None, **fields):
    scores = {"faithfulness": {"score": faithfulness}, "contextual_recall": {"score": recall}}
    return {"case_id": case_id, "status": "evaluated", "answerable": True, "scores": scores,
            "passed": min(faithfulness, recall) >= 0.7 if passed is None else passed, "expected_document_hit": True,
            "latency_ms": 1000, "judge_ms": 4000, "usage": usage(), "passage_ids": list(passages), **fields}


def experiment(cases, keys="AB", metrics=METRICS):
    return {"case_ids": [f"c{i}" for i in range(cases)], "metrics": metrics, "baseline_key": "A",
            "configurations": [{"key": key, "label": key, "params": {"top_k": 4 + 2 * i, "max_context_blocks": 4 + 2 * i}}
                               for i, key in enumerate(keys)],
            "controlled": {"thresholds": dict.fromkeys(metrics, 0.7)}}


def compared(results_by_key, cases=20, prices=PRICES, **runs):
    """compare() over one run per configuration. Each value is a function of the case number, giving a result."""
    run_rows = [{"id": f"run-{key}", "configuration_key": key, "trigger": "admin", "config": {"commit": "abc"},
                 **runs.get(key, {})} for key in results_by_key]
    results = [{**row, "run_id": f"run-{key}"} for key, make in results_by_key.items()
               for row in (make(i) for i in range(cases)) if row]
    return compare(experiment(cases, "".join(results_by_key)), run_rows, results, prices)


def row(comparison_, key):
    return next(item for item in comparison_["configurations"] if item["key"] == key)


# --- Common cases and margins ------------------------------------------------------------


def test_means_cover_common_cases_only():
    # B lacks c5, where A scored 0: A's mean must not suffer for a case B never answered.
    found = compared({"A": lambda i: result(f"c{i}", 0.0 if i == 5 else 0.8),
                      "B": lambda i: None if i == 5 else result(f"c{i}", 0.8)}, cases=6)

    assert (found["cases_compared"], found["cases_selected"]) == (5, 6)
    assert row(found, "A")["metrics"]["faithfulness"]["mean"] == 0.8
    assert (row(found, "A")["completed_cases"], row(found, "B")["completed_cases"]) == (6, 5)


@pytest.mark.parametrize("score, delta, change", [
    (0.8499, 0.0499, "no clear change"), (0.85, 0.05, "improved"), (0.92, 0.12, "improved"),
    (0.7501, -0.0499, "no clear change"), (0.75, -0.05, "regressed"), (0.8, 0.0, "no clear change"),
])
def test_metric_changes_are_classified_at_the_margin(score, delta, change):
    # 0.85 - 0.80 is 0.04999999999999993 in floating point.
    found = compared({"A": lambda i: result(f"c{i}", 0.8), "B": lambda i: result(f"c{i}", score)})

    metric = row(found, "B")["metrics"]["faithfulness"]
    assert (metric["delta"], metric["change"]) == (pytest.approx(delta), change)
    assert "delta" not in row(found, "A")["metrics"]["faithfulness"]


@pytest.mark.parametrize("faithfulness, recall, change", [
    (0.79, 0.7, "unchanged"), (0.8, 0.7, "improved"), (0.7, 0.6, "deteriorated"), (0.61, 0.7, "unchanged"),
    (0.8, 0.6, "mixed"),
])
def test_case_changes_are_classified_at_the_margin(faithfulness, recall, change):
    assert compare_case(result("c", faithfulness, recall), result("c", 0.7, 0.7))["change"] == change


def test_a_case_whose_precision_falls_is_deteriorated():
    before, after = result("c"), result("c")
    before["scores"]["contextual_precision"] = {"score": 1.0}
    after["scores"]["contextual_precision"] = {"score": 0.6}

    case = compare_case(after, before)

    assert case["change"] == "deteriorated" and case["deltas"]["contextual_precision"] == -0.4


def test_newly_passing_and_failing_cases_are_marked():
    assert compare_case(result("c", 0.7), result("c", 0.69))["passing"] == "newly passing"
    assert compare_case(result("c", 0.69), result("c", 0.7))["passing"] == "newly failing"
    assert compare_case(result("c"), result("c"))["passing"] is None


def test_a_metric_that_does_not_apply_is_left_out():
    unanswerable = result("c")
    unanswerable["scores"]["contextual_recall"] = {"applicable": False}

    assert compare_case(unanswerable, unanswerable)["deltas"] == {"faithfulness": 0.0}


# --- Verdicts ------------------------------------------------------------------------------


@pytest.mark.parametrize("compared_cases, changes, passing, failing, differ, expected", [
    (14, {"m": "improved"}, 5, 0, 14, "not enough data"),
    (15, {"m": "improved"}, 0, 0, 0, "no real difference"),
    (15, {"m": "improved"}, 0, 0, 1, "better"),
    (15, {"m": "improved"}, 1, 1, 9, "better"),
    (15, {"m": "improved"}, 0, 1, 9, "mixed"),
    (15, {"m": "regressed"}, 3, 0, 9, "worse"),
    (15, {"m": "no clear change"}, 0, 0, 9, "no clear difference"),
    (15, {"m": "no clear change"}, 0, 4, 9, "no clear difference"),
    (15, {"m": "improved", "n": "regressed"}, 9, 0, 9, "mixed"),
])
def test_the_first_verdict_rule_that_applies_wins(compared_cases, changes, passing, failing, differ, expected):
    name, reasons = verdict(compared_cases, changes, passing, failing, differ)

    assert name == expected and reasons


def test_a_trade_off_names_both_metrics():
    _, reasons = verdict(31, {"contextual_recall": "improved", "contextual_precision": "regressed"}, 0, 0, 31)

    assert "improved: contextual_recall" in reasons and "regressed: contextual_precision" in reasons


def test_the_same_passages_everywhere_mean_no_real_difference():
    found = compared({"A": lambda i: result(f"c{i}", 0.7), "B": lambda i: result(f"c{i}", 0.9)})

    assert row(found, "B")["verdict"]["key"] == "no real difference"
    assert row(found, "B")["verdict"]["passages_differ"] == 0
    assert "chance" in row(found, "B")["verdict"]["reasons"][0]
    assert found["leading"] is None


def test_the_same_passages_are_no_objection_when_more_than_the_context_was_varied():
    # A later prompt or model experiment gives the same passages on purpose.
    assert verdict(20, {"m": "improved"}, 0, 0, 0, context_only=False)[0] == "better"


def test_a_smoke_sized_experiment_gets_no_verdict_but_still_shows_differences():
    found = compared({"A": lambda i: result(f"c{i}", 0.7),
                      "B": lambda i: result(f"c{i}", 0.9, passages=("p1", "p2"))}, cases=6)

    assert row(found, "B")["verdict"]["key"] == "not enough data"
    assert row(found, "B")["metrics"]["faithfulness"]["delta"] == 0.2


def test_the_highest_overall_better_candidate_leads():
    found = compared({"A": lambda i: result(f"c{i}", 0.7, 0.7),
                      "B": lambda i: result(f"c{i}", 0.8, 0.7, ("p1", "p2")),
                      "C": lambda i: result(f"c{i}", 0.9, 0.7, ("p1", "p2", "p3"))})

    assert [row(found, key)["verdict"]["key"] for key in "BC"] == ["better", "better"]
    assert found["leading"] == "C"


@pytest.mark.parametrize("b_tokens, c_tokens, leading", [(900, 800, "C"), (800, 900, "B")])
def test_a_tie_is_broken_by_fewer_answer_tokens(b_tokens, c_tokens, leading):
    def make(tokens):
        return lambda i: result(f"c{i}", 0.9, passages=("p1", "p2"), usage=usage(tokens_in=tokens))

    found = compared({"A": lambda i: result(f"c{i}", 0.7), "B": make(b_tokens), "C": make(c_tokens)})

    assert found["leading"] == leading


def test_a_mixed_candidate_never_leads():
    found = compared({"A": lambda i: result(f"c{i}", 0.7, 0.9),
                      "B": lambda i: result(f"c{i}", 1.0, 0.8, ("p1", "p2"))})

    assert row(found, "B")["verdict"]["key"] == "mixed" and found["leading"] is None


def test_passages_given_are_averaged():
    found = compared({"A": lambda i: result(f"c{i}", passages=range(4)), "B": lambda i: result(f"c{i}", passages=range(6))})

    assert [row(found, key)["passages_mean"] for key in "AB"] == [4, 6]


# --- Latency, tokens and cost ----------------------------------------------------------------


def test_latency_shows_mean_and_median():
    found = compared({"A": lambda i: result(f"c{i}", latency_ms=1000),
                      "B": lambda i: result(f"c{i}", latency_ms=[1000, 1200, 8000][i])}, cases=3)

    latency = row(found, "B")["latency_ms"]
    assert (latency["mean"], latency["median"]) == (3400, 1200)
    assert latency["delta"] == {"mean": 2400, "median": 200}


def test_tokens_are_compared_with_the_baseline():
    found = compared({"A": lambda i: result(f"c{i}", usage=usage(1100)), "B": lambda i: result(f"c{i}", usage=usage(2000))})

    assert row(found, "B")["answer_tokens"]["input"] == 2000
    assert row(found, "B")["answer_tokens"]["delta"]["input"] == 900


def test_unreported_tokens_are_never_zero():
    found = compared({"A": lambda i: result(f"c{i}"),
                      "B": lambda i: result(f"c{i}", usage=usage(None, None) if i % 2 else {})})

    for key in "AB":
        assert row(found, key)["answer_tokens"]["input"] is None
        assert row(found, key)["answer_cost"]["per_1000_usd"] is None
    assert row(found, "B")["answer_tokens"]["delta"]["input"] is None


def test_token_means_cover_cases_that_every_configuration_reported():
    # A's one huge answer has no counterpart in B, so it must not count.
    found = compared({"A": lambda i: result(f"c{i}", usage=usage(9000 if i == 0 else 1000)),
                      "B": lambda i: result(f"c{i}", usage=usage(None if i == 0 else 1000))}, cases=4)

    assert found["cases_with_answer_tokens"] == 3
    assert row(found, "A")["answer_tokens"]["input"] == 1000


def test_answer_cost_matches_a_hand_calculation_and_excludes_judging():
    # Chat: 2,000 x 1.50 + 300 x 7.50 = 5,250. Embedding: 20 x 0.20 = 4. Together 5,254 millionths
    # of a dollar per answer, so $5.254 per 1,000 answers.
    found = compared({key: lambda i: result(f"c{i}", usage=usage(2000, 300, 20)) for key in "AB"})

    cost = row(found, "A")["answer_cost"]
    assert cost["per_1000_usd"] == pytest.approx(5.254) and cost["embedding_included"] is True
    # Judging: 40 results x (5,000 x 0.30 + 1,000 x 2.50) = 40 x 4,000 = 160,000 millionths.
    assert found["judging_total"]["usd"] == pytest.approx(0.16)
    assert found["judging_total"]["requests"] == 160


def test_a_missing_price_is_named_and_tokens_still_show():
    found = compared({key: lambda i: result(f"c{i}") for key in "AB"}, prices={"embed": PRICES["embed"]})

    assert row(found, "A")["answer_cost"] == {"per_1000_usd": None, "unpriced": ["chat"], "embedding_included": True}
    assert row(found, "A")["answer_tokens"]["input"] == 1000
    assert found["judging_total"]["usd"] is None and found["judging_total"]["unpriced"] == ["judge"]


def test_the_served_models_price_comes_before_the_configured_one():
    served = {**PRICES, "chat-new": {"input": 3.0, "output": 15.0}}
    results = {key: lambda i: result(f"c{i}", usage=usage(1000, 0, 0, served="chat-new")) for key in "AB"}

    assert row(compared(results, prices=served), "A")["answer_cost"]["per_1000_usd"] == pytest.approx(3.0)
    assert row(compared(results), "A")["answer_cost"]["per_1000_usd"] == pytest.approx(1.5)


def test_an_unreported_embedding_is_said_not_priced_as_zero():
    found = compared({key: lambda i: result(f"c{i}", usage=usage(1000, 100, None)) for key in "AB"})

    cost = row(found, "A")["answer_cost"]
    assert cost["embedding_included"] is False
    assert cost["per_1000_usd"] == pytest.approx(2.25)


def test_an_experiment_without_results_compares_nothing():
    found = compare({**experiment(3), "controlled": None}, [], [], PRICES)

    assert found["cases_compared"] == 0 and found["cases"] == [] and found["leading"] is None
    assert row(found, "B")["verdict"]["key"] == "not enough data"
    assert row(found, "A")["passages_mean"] is None


# --- Provenance ---------------------------------------------------------------------------------


def run(commit="abc", trigger="admin"):
    return {"trigger": trigger, "config": {"commit": commit}}


def test_consistent_runs_give_no_warning():
    served = [{"usage": usage(served="chat")}, {"usage": usage(served=None)}, {"usage": {}}]

    assert comparison.provenance_warnings([run(), run()], served) == []


def test_differing_commits_triggers_and_served_models_are_each_reported():
    results = [{"usage": usage(served="gemini-3.6-flash")}, {"usage": usage(served="gemini-4-flash")}]

    commits, triggers, models = comparison.provenance_warnings([run("abc"), run("def", "cli")], results)

    assert "abc, def" in commits
    assert "command line" in triggers and "latencies" in triggers
    assert "Answers" in models and "gemini-3.6-flash, gemini-4-flash" in models


# --- Prices ---------------------------------------------------------------------------------------


def test_default_prices_cover_the_default_models(monkeypatch):
    settings = Settings(_env_file=None)

    assert set(DEFAULT_EVAL_DAILY_BUDGETS) <= set(settings.eval_model_prices)
    assert "gemini-embedding-2" in settings.eval_model_prices


@pytest.mark.parametrize("value", ['{"m": {"input": 1}}', '{"m": {"input": -1, "output": 1}}',
                                   '{"m": {"input": 1, "output": 1, "cached": 1}}'])
def test_incomplete_or_negative_prices_are_refused(monkeypatch, value):
    monkeypatch.setenv("EVAL_MODEL_PRICES", value)

    with pytest.raises(ValueError):
        Settings(_env_file=None)
