"""Command line for LLM-judged evaluation runs.

    python -m app.evaluation [--case ID ...] [--tag TAG ...] [--limit N] [--top-k K]
                             [--reasons] [--note TEXT] [--yes]

Runs the same checks, pipeline, storage and scoring as the admin "AI Evaluation"
page, records the run as started from the CLI, and prints a per-case table.
Needs the app's settings in .env (Gemini and Supabase keys), sql/eval_schema.sql
applied, and a seeded knowledge base. Settings such as EVAL_CHAT_MODEL or
EVAL_METRICS can be changed for one run in the environment.

Exit status: 0 every case passed, 2 any case failed or wasn't evaluated, 1 the
run couldn't start, failed, or was interrupted.
"""

import argparse
import asyncio
import logging
import sys
from typing import Callable, List, Optional

EXIT_PASSED, EXIT_ERROR, EXIT_FAILED = 0, 1, 2


class _Parser(argparse.ArgumentParser):
    """Bad arguments exit with 1 (couldn't start), not argparse's 2 (which means "failed" here)."""

    def error(self, message):
        self.print_usage(sys.stderr)
        print(f"{self.prog}: error: {message}", file=sys.stderr)
        sys.exit(EXIT_ERROR)


def _positive(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return number


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = _Parser(prog="python -m app.evaluation",
                     description="Score the profile assistant's answers with model-judged metrics.")
    parser.add_argument("--case", nargs="+", action="extend", metavar="ID", help="evaluate only these case IDs")
    parser.add_argument("--tag", nargs="+", action="extend", metavar="TAG",
                        help="evaluate only cases with these tags, e.g. smoke (default: every case)")
    parser.add_argument("--limit", type=_positive, metavar="N", help="keep only the first N selected cases")
    parser.add_argument("--top-k", type=_positive, metavar="K", help="chunks to retrieve, 1 to 20 (default 6)")
    parser.add_argument("--reasons", action="store_true",
                        help="ask the judge to explain each score (one more request per metric)")
    parser.add_argument("--note", metavar="TEXT", help="a note stored with the run")
    parser.add_argument("--yes", action="store_true", help="start without asking for confirmation")
    return parser.parse_args(argv)


def _import_settings():
    """The app's settings. Separate so tests can simulate missing settings."""
    from app.core.config import get_settings

    return get_settings()


def load_app_settings():
    """The app's settings, or None after printing which ones are missing or invalid.

    Only field names are printed: pydantic's own message includes the input
    values, which can be secrets.
    """
    from pydantic import ValidationError

    try:
        return _import_settings()
    except ValidationError as e:
        names = sorted({".".join(str(part) for part in error["loc"]).upper() for error in e.errors()})
        print(f"Missing or invalid settings: {', '.join(names)}. Set them in .env (see .env.example).",
              file=sys.stderr)
        return None


def print_estimate(prepared) -> None:
    estimate = prepared.estimate
    reasons = "on" if prepared.include_reason else "off"
    print(f"Evaluation of {len(prepared.cases)} case(s), top_k {prepared.top_k}, "
          f"metrics {', '.join(prepared.enabled)}, reasons {reasons}")
    print(f"Answered by {prepared.config['answer_model']['label']}, judged by {prepared.config['judge_model']}")
    provider = "" if any(name.startswith("openrouter:") for name in estimate.requests) else "Gemini "
    print(f"Estimated {provider}requests: {estimate.total} (about {estimate.minutes:g} min)")
    for model, count in estimate.requests.items():
        if model in prepared.budgets:
            used, limit = prepared.used_today.get(model, 0), prepared.budgets[model]
            print(f"  {model:<28} {count:>4}   today: {used} used, {limit - used - count} left after this run "
                  f"(budget {limit})")
        else:
            print(f"  {model:<28} {count:>4}   (not budgeted)")


def _score_text(result, enabled) -> str:
    if result["status"] != "evaluated":
        return result.get("reason") or result["status"]
    parts = []
    for label in enabled:
        entry = result["scores"].get(label, {})
        if "score" in entry:
            mark = "" if entry["passed"] else " (below)"
            parts.append(f"{label} {entry['score']:.2f}{mark}")
    return "  ".join(parts)


def print_report(run, enabled) -> None:
    for result in run.get("results", []):
        label = {"evaluated": "PASS" if result["passed"] else "FAIL", "error": "ERROR"}.get(result["status"], "N/E")
        print(f"  {label:<5} {result['case_id']:<26} {_score_text(result, enabled)}")
    summary = run.get("summary") or {}
    counts = summary.get("counts", {})
    metric_text = ", ".join(
        f"{label} {data['mean']:.2f} ({'met' if data['met'] else 'below'} {data['threshold']:.2f})"
        for label, data in summary.get("metrics", {}).items()
    )
    overall = summary.get("overall")
    print(f"Status {run.get('status')}: {counts.get('passed', 0)}/{counts.get('selected', 0)} passed"
          + (f", overall {overall:.2f}" if overall is not None else "")
          + (f"; {metric_text}" if metric_text else ""))
    if summary.get("stop_reason"):
        print(f"  {summary['stop_reason']}")
    requests = run.get("requests") or {}
    if requests:
        print("Requests made: " + ", ".join(f"{model} {count}" for model, count in requests.items()))
    print(f"Run ID: {run.get('id')} (open /admin/evaluation to compare runs)")


async def run_cli(args, *, settings, store, rag, input_fn: Callable[[str], str] = input, backend=None) -> int:
    from . import runner

    request = runner.RunRequest(case_ids=args.case, tags=args.tag, limit=args.limit, top_k=args.top_k,
                                include_reason=True if args.reasons else None, note=args.note)
    try:
        prepared = await runner.preflight(request, store=store, rag=rag, settings=settings, trigger="cli")
    except runner.PreflightError as exc:
        print(f"Can't start: {exc}", file=sys.stderr)
        return EXIT_ERROR

    print_estimate(prepared)
    if not args.yes:
        answer = input_fn("Start this run? [y/N] ")
        if answer.strip().lower() not in ("y", "yes"):
            print("Not started.")
            return EXIT_ERROR

    store.create_run(prepared.row())
    status = await runner.execute(prepared, store=store, rag=rag, settings=settings, backend=backend)
    run = store.get_run(prepared.id) or {"id": prepared.id, "status": status}
    print_report(run, prepared.enabled)
    if status in ("failed", "interrupted"):
        return EXIT_ERROR
    counts = (run.get("summary") or {}).get("counts", {})
    return EXIT_PASSED if counts.get("passed") == counts.get("selected") else EXIT_FAILED


async def _run_with_app(args, settings) -> int:
    """The real CLI: connect to Supabase, turn tracing on if configured, run, disconnect."""
    from app.core import observability
    from app.core.database import db
    from app.services.rag import rag_service

    from .store import EvaluationStore

    observability.setup(settings)
    await db.connect()
    try:
        return await run_cli(args, settings=settings, store=EvaluationStore(db), rag=rag_service)
    finally:
        await db.disconnect()


def main(argv: Optional[List[str]] = None, *, settings=None, store=None, rag=None,
         input_fn: Callable[[str], str] = input, backend=None) -> int:
    """Run the CLI. Tests pass `settings`, `store` and `rag`; otherwise the app's are used."""
    args = parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    try:
        if settings is None:
            settings = load_app_settings()
            if settings is None:
                return EXIT_ERROR
            return asyncio.run(_run_with_app(args, settings))
        return asyncio.run(run_cli(args, settings=settings, store=store, rag=rag, input_fn=input_fn,
                                   backend=backend))
    except KeyboardInterrupt:
        print("Interrupted: the run is marked interrupted.", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
