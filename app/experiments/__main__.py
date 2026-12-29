"""Command line for the AI Experiment Lab.

    python -m app.experiments list
    python -m app.experiments show 1
    python -m app.experiments run 1 [--max-cases N] [--reasons] [--yes]

`run` evaluates the experiment's next batch: as many cases as today's request
budgets allow, under every configuration. Run it again another day to continue.
Experiments are created on the admin "AI Experiment Lab" page. Uses the same
checks, runs and comparison as that page, and needs the app's settings in .env,
sql/experiment_schema.sql applied, and a seeded knowledge base.

Exit status of `run`: 0 every case of the batch was evaluated, 2 some weren't
(run it again), 1 the batch couldn't start, failed, or was interrupted.
"""

import argparse
import asyncio
import logging
import sys
from typing import Any, Callable, Dict, List, Mapping, Optional

from ..evaluation.__main__ import EXIT_ERROR, EXIT_FAILED, EXIT_PASSED, _Parser, _positive, load_app_settings

EXIT_DONE, EXIT_UNFINISHED = EXIT_PASSED, EXIT_FAILED


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = _Parser(prog="python -m app.experiments",
                     description="Compare pipeline configurations on the same evaluation cases.")
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    commands.add_parser("list", help="list experiments, newest first")
    show = commands.add_parser("show", help="show an experiment's progress and comparison")
    run = commands.add_parser("run", help="evaluate an experiment's next batch")
    for command in (show, run):
        command.add_argument("number", type=_positive, help="the experiment's number, e.g. 1")
    run.add_argument("--max-cases", type=_positive, metavar="N", help="evaluate at most N cases per configuration")
    run.add_argument("--reasons", action="store_true",
                     help="ask the judge to explain each score, with one more judge request each")
    run.add_argument("--yes", action="store_true", help="start without asking for confirmation")
    return parser.parse_args(argv)


# --- Output -----------------------------------------------------------------------------


def _number(value: Optional[float], pattern: str = "{:.2f}", missing: str = "not reported") -> str:
    return missing if value is None else pattern.format(value)


def print_history(experiments: List[Mapping[str, Any]]) -> None:
    if not experiments:
        print("No experiments yet. Create one on the admin page, /admin/experiments.")
    for row in experiments:
        archived = ", archived" if row["archived_at"] else ""
        keys = ", ".join(configuration["key"] for configuration in row["configurations"])
        print(f"{row['number']:03d}  {row['status'] + archived:<20} {row['name']}  "
              f"({len(row['case_ids'])} cases, configurations {keys})")
        if row["conclusion"]:
            print(f"     Conclusion: {row['conclusion']}")


def _cost_text(cost: Mapping[str, Any]) -> str:
    if cost["unpriced"]:
        return f"no price set for {', '.join(cost['unpriced'])}"
    note = "" if cost["embedding_included"] or cost["per_1000_usd"] is None else " (without embedding: not reported)"
    return _number(cost["per_1000_usd"], "${:.2f}") + note


def _model_text(model: Mapping[str, Any]) -> str:
    details = ", ".join(filter(None, [model["provider"], model["host"] and f"host {model['host']}"]))
    served = [name for name in model["served"] if name != model["model"]]
    return (model["model"] or model["key"]) + (f" ({details})" if details else "") \
        + (f", served by {', '.join(served)}" if served else "")


def print_failed_cases(cases: List[Mapping[str, Any]]) -> None:
    for case in cases:
        if not case["metrics"]:
            print(f"   not passed: {case['case_id']}: {case['reason'] or case['status']}")
        for metric in case["metrics"]:
            why = f": {metric['reason']}" if metric["reason"] else ""
            print(f"   not passed: {case['case_id']}: {metric['metric']} {metric['score']:.2f}, "
                  f"threshold {metric['threshold']:.2f}{why}")


def print_report(found: Mapping[str, Any]) -> None:
    experiment, comparison = found["experiment"], found["comparison"]
    done = found["cases_total"] - found["cases_unfinished"]
    print(f"Experiment {experiment['number']:03d}: {experiment['name']} ({experiment['status']})")
    print(f"{done} of {found['cases_total']} cases evaluated under every configuration")
    for warning in [*found["design_warnings"], *found["warnings"]]:
        print(f"Warning: {warning}")
    if not comparison:
        print("No batch has run yet.")
        return
    for row in comparison["configurations"]:
        role = "baseline" if row["is_baseline"] else f"verdict: {row['verdict']['key']}"
        print(f"\n{row['key']}  {row['label']}  [{role}]")
        print(f"   answered by            {_model_text(found['models'][row['key']])}")
        if row["verdict"]:
            print(f"   {'; '.join(row['verdict']['reasons'])}")
        for label, metric in row["metrics"].items():
            change = "" if row["is_baseline"] else f"  {metric['delta']:+.2f}  {metric['change']}"
            print(f"   {label:<22} {metric['mean']:.2f}{change}")
        latency, tokens = row["latency_ms"], row["answer_tokens"]
        print(f"   passages given         {_number(row['passages_mean'], '{:.1f}', 'no cases yet')}")
        print(f"   latency                mean {_number(latency['mean'], '{:.0f} ms', 'no cases yet')}, "
              f"median {_number(latency['median'], '{:.0f} ms', 'no cases yet')}")
        print(f"   tokens per answer      {_number(tokens['input'], '{:.0f}')} in, "
              f"{_number(tokens['output'], '{:.0f}')} out")
        print(f"   cost of 1,000 answers  {_cost_text(row['answer_cost'])}")
        print_failed_cases(found["failed_cases"][row["key"]])
    leading = comparison["leading"]
    print(f"\n{f'Leading: {leading}' if leading else 'No candidate beats the baseline.'} "
          "Nothing is applied to production.")
    print("Costs are estimates at list prices, for a free model those of its paid version. "
          "The free tier charges nothing.")


def print_plan(plan: Mapping[str, Any], experiment: Mapping[str, Any]) -> None:
    print(f"Experiment {experiment['number']:03d}: {experiment['name']}, batch {plan['batch']}")
    for run in plan["runs"]:
        print(f"  configuration {run['configuration_key']}: {', '.join(run['case_ids'])}")
    estimate = plan["estimate"]
    several = any(quota.startswith("openrouter:") for quota in estimate["requests"])
    print(f"Estimated {'' if several else 'Gemini '}requests: {estimate['total']} (about {estimate['minutes']:g} min)"
          + (", with the judge's reasons" if plan["include_reason"] else ""))
    for model, count in estimate["requests"].items():
        budget = plan["budget"].get(model)
        if budget:
            left = budget["limit"] - budget["used"] - count
            print(f"  {model:<28} {count:>4}   today: {budget['used']} used, {left} left after this batch "
                  f"(budget {budget['limit']}, resets {plan['budget_resets'][model][:16].replace('T', ' ')} UTC)")
        else:
            print(f"  {model:<28} {count:>4}   (not budgeted)")
    print(f"Cases left after this batch: {plan['cases_left']}")


# --- Commands -------------------------------------------------------------------------------


async def run_cli(args, lab, *, input_fn: Callable[[str], str] = input, backend=None) -> int:
    from ..evaluation.runner import PreflightError, StorageUnavailable
    from .report import report
    from .runner import COMPLETED, STORAGE_HINT, Batch, prepare_batch

    def find(number: int) -> Optional[Dict[str, Any]]:
        experiment = lab.experiments.get_by_number(number)
        if experiment is None:
            print(f"No experiment {number:03d}. See: python -m app.experiments list", file=sys.stderr)
        return experiment

    try:
        if not lab.experiments.ready():
            raise StorageUnavailable(STORAGE_HINT)
        if args.command == "list":
            print_history(lab.experiments.list())
            return EXIT_DONE
        experiment = find(args.number)
        if experiment is None:
            return EXIT_ERROR
        if args.command == "show":
            print_report(report(lab, experiment))
            return EXIT_DONE

        prepared = await prepare_batch(lab, experiment["id"], max_cases=args.max_cases, include_reason=args.reasons)
        print_plan(prepared.describe(), experiment)
        if not args.yes and input_fn("Start this batch? [y/N] ").strip().lower() not in ("y", "yes"):
            print("Not started.")
            return EXIT_ERROR
        batch = await Batch(lab, prepared, trigger="cli", backend=backend).begin()
    except PreflightError as exc:
        print(f"Can't start: {exc}", file=sys.stderr)
        return EXIT_ERROR

    outcome = await batch.run()
    if batch.stopped:
        print(f"Stopped early: {batch.stopped}", file=sys.stderr)
    found = report(lab, lab.experiments.get(experiment["id"]))
    print()
    print_report(found)
    if found["cases_unfinished"]:
        print(f"{found['cases_unfinished']} case(s) left. Continue with: "
              f"python -m app.experiments run {experiment['number']}")
    if outcome == "failed":
        return EXIT_ERROR
    return EXIT_DONE if outcome == COMPLETED else EXIT_UNFINISHED


async def _run_with_app(args, settings) -> int:
    """The real CLI: connect to Supabase, turn tracing on if configured, run, disconnect."""
    from ..core import observability
    from ..core.database import db
    from ..evaluation.store import EvaluationStore
    from ..services.rag import rag_service
    from .runner import Lab
    from .store import ExperimentStore

    observability.setup(settings)
    await db.connect()
    try:
        return await run_cli(args, Lab(ExperimentStore(db), EvaluationStore(db), rag_service, settings))
    finally:
        await db.disconnect()


def main(argv: Optional[List[str]] = None, *, lab=None, input_fn: Callable[[str], str] = input, backend=None) -> int:
    """Run the CLI. Tests pass `lab`; otherwise the app's settings and stores are used."""
    args = parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    try:
        if lab is not None:
            return asyncio.run(run_cli(args, lab, input_fn=input_fn, backend=backend))
        settings = load_app_settings()
        return EXIT_ERROR if settings is None else asyncio.run(_run_with_app(args, settings))
    except KeyboardInterrupt:
        print("Interrupted: finished cases are kept. Run the same command to continue.", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
