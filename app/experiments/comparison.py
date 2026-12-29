"""
Compares an experiment's configurations with its baseline.

Pure rules, no I/O. Everything is computed when it is read, from stored results,
so no conclusion can go stale. The rules and margins are fixed here, before any
result exists; the page and the CLI only show what `compare` returns.
Design: openspec/changes/ai-experiment-lab/design.md, Decisions 6 and 8.
"""

from statistics import mean, median
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from ..core.usage import ANSWER, EMBEDDING, JUDGE
from ..evaluation.scoring import EVALUATED, summarize
from .parameters import BY_KEY
from .planner import evaluated_results

# The judge and the chat model both vary a little between identical runs, so
# smaller differences are read as noise. Starting points: correct them with the
# calibration in openspec/changes/deepeval-ai-evaluation/tasks.md, 9.3.
METRIC_MARGIN = 0.05  # on a metric's mean
CASE_MARGIN = 0.10    # on one case's score
# About half the dataset. With fewer cases, one of them can move a mean past the margin.
MIN_CASES_FOR_VERDICT = 15

IMPROVED, REGRESSED, NO_CLEAR_CHANGE = "improved", "regressed", "no clear change"
DETERIORATED, MIXED, UNCHANGED = "deteriorated", "mixed", "unchanged"
NEWLY_PASSING, NEWLY_FAILING = "newly passing", "newly failing"

NOT_ENOUGH_DATA, NO_REAL_DIFFERENCE, BETTER, WORSE, NO_CLEAR_DIFFERENCE = (
    "not enough data", "no real difference", "better", "worse", "no clear difference")

Result = Mapping[str, Any]


def _difference(value: Optional[float], baseline: Optional[float], digits: int = 4) -> Optional[float]:
    return None if value is None or baseline is None else round(value - baseline, digits)


def _classify(delta: Optional[float], margin: float) -> str:
    # `delta` is rounded to 4 decimals, so 0.85 - 0.80 counts as 0.05.
    if delta is not None and delta >= margin:
        return IMPROVED
    if delta is not None and delta <= -margin:
        return REGRESSED
    return NO_CLEAR_CHANGE


# --- Cases --------------------------------------------------------------------------


def _scores(result: Result) -> Dict[str, float]:
    return {label: entry["score"] for label, entry in result["scores"].items() if "score" in entry}


def compare_case(result: Result, baseline: Result) -> Dict[str, Any]:
    """How one case changed against the baseline."""
    before = _scores(baseline)
    deltas = {label: _difference(score, before[label]) for label, score in _scores(result).items() if label in before}
    kinds = {_classify(delta, CASE_MARGIN) for delta in deltas.values()}
    if {IMPROVED, REGRESSED} <= kinds:
        change = MIXED
    elif IMPROVED in kinds:
        change = IMPROVED
    else:
        change = DETERIORATED if REGRESSED in kinds else UNCHANGED
    passing = None
    if result["passed"] != baseline["passed"]:
        passing = NEWLY_PASSING if result["passed"] else NEWLY_FAILING
    return {"change": change, "passing": passing, "deltas": deltas}


# --- Tokens and cost -----------------------------------------------------------------


def _tokens(result: Result, role: str) -> Optional[Tuple[int, int]]:
    """(input, output) tokens of a role in one case; None when nothing was, or not everything was, reported."""
    entries = (result.get("usage") or {}).get(role) or []
    counts = [(entry["input_tokens"], entry["output_tokens"]) for entry in entries]
    if not counts or any(count is None for pair in counts for count in pair):
        return None
    return sum(pair[0] for pair in counts), sum(pair[1] for pair in counts)


def answer_tokens(result: Result) -> Optional[Tuple[int, int]]:
    return _tokens(result, ANSWER)


def _entries(results: Sequence[Result], role: str) -> List[Mapping[str, Any]]:
    return [entry for result in results for entry in (result.get("usage") or {}).get(role) or []]


def _price(entry: Mapping[str, Any], prices: Mapping[str, Mapping[str, float]]) -> Optional[Mapping[str, float]]:
    """The served model's price, else the configured model's."""
    return prices.get(entry.get("served_model") or "") or prices.get(entry["model"])


def _cost(entries: Sequence[Mapping[str, Any]], prices: Mapping[str, Mapping[str, float]]) -> Dict[str, Any]:
    """{"usd", "unpriced", "unreported"}: no amount unless every entry has its tokens and a price."""
    unpriced = sorted({entry["model"] for entry in entries if _price(entry, prices) is None})
    unreported = any(entry["input_tokens"] is None or entry["output_tokens"] is None for entry in entries)
    usd = None
    if entries and not unpriced and not unreported:
        usd = sum(entry["input_tokens"] * _price(entry, prices)["input"]
                  + entry["output_tokens"] * _price(entry, prices)["output"] for entry in entries) / 1_000_000
    return {"usd": usd, "unpriced": unpriced, "unreported": unreported}


def _mean(values: Sequence[float], digits: int = 1) -> Optional[float]:
    return round(mean(values), digits) if values else None


def _reported_everywhere(common: Sequence[str], evaluated: Mapping[str, Mapping[str, Result]], role: str) -> List[str]:
    """Compared cases whose tokens every configuration reported, so means cover the same cases."""
    return [case_id for case_id in common if all(_tokens(done[case_id], role) for done in evaluated.values())]


def _performance(done: Mapping[str, Result], common: Sequence[str], token_cases: Mapping[str, Sequence[str]],
                 prices: Mapping[str, Mapping[str, float]]) -> Dict[str, Any]:
    """Latency, tokens and cost of one configuration's answers, with judging apart."""
    latencies = [done[case_id]["latency_ms"] for case_id in common if done[case_id].get("latency_ms") is not None]
    judge_times = [done[case_id]["judge_ms"] for case_id in common if done[case_id].get("judge_ms") is not None]
    tokens = {role: [_tokens(done[case_id], role) for case_id in cases] for role, cases in token_cases.items()}

    answered = [done[case_id] for case_id in token_cases[ANSWER]]
    embedding = _cost(_entries(answered, EMBEDDING), prices)
    answer = _cost(_entries(answered, ANSWER), prices)
    unpriced = sorted({*answer["unpriced"], *embedding["unpriced"]})
    per_1000 = None
    if answer["usd"] is not None and not unpriced:
        per_1000 = round((answer["usd"] + (embedding["usd"] or 0)) / len(answered) * 1000, 4)
    return {
        "latency_ms": {"mean": _mean(latencies, 0), "median": round(median(latencies)) if latencies else None},
        "answer_tokens": {"input": _mean([pair[0] for pair in tokens[ANSWER]]),
                          "output": _mean([pair[1] for pair in tokens[ANSWER]])},
        "answer_cost": {"per_1000_usd": per_1000, "unpriced": unpriced,
                        # Said on the page: an amount without its embedding part isn't the whole amount.
                        "embedding_included": embedding["usd"] is not None},
        "judging": {"mean_ms": _mean(judge_times, 0), "input": _mean([pair[0] for pair in tokens[JUDGE]]),
                    "output": _mean([pair[1] for pair in tokens[JUDGE]])},
    }


# --- Provenance -----------------------------------------------------------------------


def served_models(results: Sequence[Result]) -> Dict[str, List[str]]:
    """{role: the models the provider reports having served}, sorted."""
    served: Dict[str, Set[str]] = {}
    for result in results:
        for role, entries in (result.get("usage") or {}).items():
            served.setdefault(role, set()).update(e["served_model"] for e in entries if e.get("served_model"))
    return {role: sorted(models) for role, models in served.items()}


def _served_under_one_name(results: Sequence[Result]) -> Dict[Tuple[str, str], List[str]]:
    """{(role, configured model): the models that served it}, sorted. Configurations may differ in the model."""
    served: Dict[Tuple[str, str], Set[str]] = {}
    for result in results:
        for role, entries in (result.get("usage") or {}).items():
            for entry in entries:
                if entry.get("served_model"):
                    served.setdefault((role, entry["model"]), set()).add(entry["served_model"])
    return {name: sorted(models) for name, models in served.items()}


def provenance_warnings(runs: Sequence[Mapping[str, Any]], results: Sequence[Result]) -> List[str]:
    """Differences between the runs that aren't controlled, so they are only reported."""
    warnings = []
    commits = list(dict.fromkeys(run["config"].get("commit", "unknown") for run in runs))
    if len(commits) > 1:
        warnings.append(f"Runs used different code versions: {', '.join(commits)}.")
    if len({run["trigger"] for run in runs}) > 1:
        warnings.append("Some runs were made by the server and others from the command line, "
                        "so their latencies aren't comparable.")
    names = {ANSWER: "Answers", EMBEDDING: "Embeddings", JUDGE: "Scores"}
    for (role, _), models in _served_under_one_name(results).items():
        if len(models) > 1:
            warnings.append(f"{names.get(role, role)} came from different models under the same configured name: "
                            f"{', '.join(models)}.")
    return warnings


# --- Verdicts ---------------------------------------------------------------------------


def _acts_through_context_only(params: Mapping[str, Any], baseline: Mapping[str, Any]) -> bool:
    """Whether the two can differ only in their passages. A chosen model isn't in BY_KEY, so it can't be the case."""
    return all(key in BY_KEY and BY_KEY[key].context_only
               for key in {*params, *baseline} if params.get(key) != baseline.get(key))


def verdict(compared: int, changes: Mapping[str, str], newly_passing: int, newly_failing: int,
            passages_differ: int, context_only: bool = True) -> Tuple[str, List[str]]:
    """A candidate's verdict and its reasons. The first rule that applies is used."""
    improved = [label for label, change in changes.items() if change == IMPROVED]
    regressed = [label for label, change in changes.items() if change == REGRESSED]
    reasons = []
    if improved:
        reasons.append(f"improved: {', '.join(improved)}")
    if regressed:
        reasons.append(f"regressed: {', '.join(regressed)}")
    if newly_passing or newly_failing:
        reasons.append(f"{newly_passing} case(s) newly pass, {newly_failing} newly fail")

    if compared < MIN_CASES_FOR_VERDICT:
        return NOT_ENOUGH_DATA, [f"{compared} compared case(s); a verdict needs {MIN_CASES_FOR_VERDICT}"]
    if context_only and passages_differ == 0:
        return NO_REAL_DIFFERENCE, ["the model was given the same passages in every compared case, "
                                    "so any score difference is chance"]
    if improved and not regressed and newly_failing <= newly_passing:
        return BETTER, reasons
    if regressed and not improved:
        return WORSE, reasons
    if not improved and not regressed:
        return NO_CLEAR_DIFFERENCE, [f"no metric changed by {METRIC_MARGIN:.2f} or more", *reasons]
    return MIXED, reasons


def _leading(candidates: Sequence[Mapping[str, Any]]) -> Optional[str]:
    """The better candidate with the highest overall score; on a tie, the one using fewer tokens."""
    def rank(candidate):
        tokens = candidate["answer_tokens"]
        known = tokens["input"] is not None and tokens["output"] is not None
        return -candidate["overall"]["value"], tokens["input"] + tokens["output"] if known else float("inf")

    better = [candidate for candidate in candidates if candidate["verdict"]["key"] == BETTER]
    return min(better, key=rank)["key"] if better else None


# --- Failed cases ----------------------------------------------------------------------------


def failed_cases(experiment: Mapping[str, Any], runs: Sequence[Mapping[str, Any]],
                 results: Sequence[Result]) -> Dict[str, List[Dict[str, Any]]]:
    """{configuration key: its cases that failed or weren't evaluated, with why}, in the experiment's order.

    A case counts with its evaluated result, as in the comparison, else with its
    latest attempt. Cases that were never tried are left out.
    """
    keys = [configuration["key"] for configuration in experiment["configurations"]]
    evaluated = evaluated_results(keys, runs, results)
    configuration_of = {run["id"]: run["configuration_key"] for run in runs}
    latest = {(configuration_of.get(result["run_id"]), result["case_id"]): result for result in results}
    failed: Dict[str, List[Dict[str, Any]]] = {key: [] for key in keys}
    for key in keys:
        for case_id in experiment["case_ids"]:
            result = evaluated[key].get(case_id) or latest.get((key, case_id))
            if result is None or (result["status"] == EVALUATED and result["passed"]):
                continue
            below = [{"metric": label, "score": entry["score"], "threshold": entry.get("threshold"),
                      "reason": entry.get("reason")}
                     for label, entry in result["scores"].items() if "score" in entry and not entry.get("passed")]
            failed[key].append({"case_id": case_id, "status": result["status"], "reason": result.get("reason"),
                                "metrics": below})
    return failed


# --- The comparison ------------------------------------------------------------------------


def compare(experiment: Mapping[str, Any], runs: Sequence[Mapping[str, Any]], results: Sequence[Result],
            prices: Mapping[str, Mapping[str, float]]) -> Dict[str, Any]:
    """Every figure of an experiment, over the cases that all its configurations have completed."""
    configurations = experiment["configurations"]
    baseline_key = experiment["baseline_key"]
    evaluated = evaluated_results([c["key"] for c in configurations], runs, results)
    common = [case_id for case_id in experiment["case_ids"] if all(case_id in done for done in evaluated.values())]
    token_cases = {role: _reported_everywhere(common, evaluated, role) for role in (ANSWER, JUDGE)}
    # Thresholds are frozen by the first batch; before it there is nothing to compare.
    thresholds = (experiment.get("controlled") or {}).get("thresholds") or dict.fromkeys(experiment["metrics"], 0.0)

    rows: Dict[str, Dict[str, Any]] = {}
    for configuration in configurations:
        done = evaluated[configuration["key"]]
        compared = [done[case_id] for case_id in common]
        summary = summarize(compared, len(common), experiment["metrics"], thresholds)
        rows[configuration["key"]] = {
            **configuration,
            "is_baseline": configuration["key"] == baseline_key,
            "completed_cases": sum(1 for case_id in experiment["case_ids"] if case_id in done),
            "metrics": summary["metrics"],
            "overall": {"value": summary["overall"]},
            "hit_rate": {"value": summary["expected_document_hit_rate"]},
            "passed": summary["counts"]["passed"],
            "passages_mean": _mean([len(result["passage_ids"]) for result in compared]),
            **_performance(done, common, token_cases, prices),
            "verdict": None,
        }

    baseline, baseline_done = rows[baseline_key], evaluated[baseline_key]
    changes: Dict[str, Dict[str, Any]] = {case_id: {} for case_id in common}
    for key, row in rows.items():
        if row["is_baseline"]:
            continue
        for label, metric in row["metrics"].items():
            metric["delta"] = _difference(metric["mean"], baseline["metrics"][label]["mean"])
            metric["change"] = _classify(metric["delta"], METRIC_MARGIN)
        for name in ("overall", "hit_rate"):
            row[name]["delta"] = _difference(row[name]["value"], baseline[name]["value"])
        for group, fields in (("latency_ms", ("mean", "median")), ("answer_tokens", ("input", "output")),
                              ("answer_cost", ("per_1000_usd",))):
            row[group]["delta"] = {field: _difference(row[group][field], baseline[group][field]) for field in fields}

        cases = {case_id: compare_case(evaluated[key][case_id], baseline_done[case_id]) for case_id in common}
        for case_id, case in cases.items():
            changes[case_id][key] = case
        counts = {kind: sum(1 for case in cases.values() if kind in (case["change"], case["passing"]))
                  for kind in (IMPROVED, DETERIORATED, MIXED, UNCHANGED, NEWLY_PASSING, NEWLY_FAILING)}
        differ = sum(1 for case_id in common
                     if evaluated[key][case_id]["passage_ids"] != baseline_done[case_id]["passage_ids"])
        name, reasons = verdict(len(common), {label: m["change"] for label, m in row["metrics"].items()},
                                counts[NEWLY_PASSING], counts[NEWLY_FAILING], differ,
                                _acts_through_context_only(row["params"], baseline["params"]))
        row["verdict"] = {"key": name, "reasons": reasons, "cases": counts, "passages_differ": differ}

    judging = _entries(results, JUDGE)
    return {
        "cases_selected": len(experiment["case_ids"]),
        "cases_compared": len(common),
        "cases_with_answer_tokens": len(token_cases[ANSWER]),
        "margins": {"metric": METRIC_MARGIN, "case": CASE_MARGIN, "min_cases": MIN_CASES_FOR_VERDICT},
        "baseline_key": baseline_key,
        "configurations": list(rows.values()),
        "leading": _leading([row for row in rows.values() if not row["is_baseline"]]),
        "cases": [{"case_id": case_id, "changes": changes[case_id],
                   "results": {key: {"passed": done[case_id]["passed"], "scores": _scores(done[case_id])}
                               for key, done in evaluated.items()}} for case_id in common],
        # Judging every stored result, compared or not: what the measuring itself used.
        "judging_total": {"requests": sum(entry["requests"] for entry in judging), **_cost(judging, prices)},
    }
