"""Command line for the chat models.

    python -m app.services.llm list [--check]
    python -m app.services.llm ask MODEL "question" [--yes]

`list` shows every model and whether it can be used. With --check it also asks
OpenRouter whether its models still exist and are still free, and how many free
requests are left today; that is no model request. `ask` answers one question
with one model, through the same pipeline as the chat page, and never falls back
to another model.

Needs the app's settings in .env; `ask` also needs a seeded knowledge base.
Exit status: 0 done, 1 refused, failed, or a check found a problem.
"""

import argparse
import asyncio
import logging
import sys
from typing import Callable, List, Optional

from ...evaluation.__main__ import _Parser, load_app_settings
from .catalog import (
    DEFAULT,
    OPENROUTER,
    CatalogError,
    ModelSpec,
    explain,
    models,
    provider_name,
    settings_line,
    unavailable_reason,
)

EXIT_DONE, EXIT_ERROR = 0, 1


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = _Parser(prog="python -m app.services.llm", description="List the chat models, and try one.")
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    listing = commands.add_parser("list", help="list the models and whether they can be used")
    listing.add_argument("--check", action="store_true",
                         help="ask OpenRouter whether its models still exist and are free, and what is left today")
    ask = commands.add_parser("ask", help="answer one question with one model")
    ask.add_argument("model", help="a model's key, as `list` shows it")
    ask.add_argument("question", help="the question, in quotes")
    ask.add_argument("--yes", action="store_true", help="send the requests without asking for confirmation")
    return parser.parse_args(argv)


# --- list ---------------------------------------------------------------------------------


async def _checked(spec: ModelSpec) -> tuple:
    """(what OpenRouter says about a model, whether that is a problem)."""
    from .openrouter import CheckFailed, model_problem

    try:
        problem = await model_problem(spec)
    except CheckFailed as failed:
        return f"couldn't be checked ({failed})", True
    if problem:
        return f"missing: {problem}", True
    return "found, free" if spec.free else "found, costs money", False


async def list_models(settings, check: bool) -> int:
    listed = models(settings)
    problems = False
    for spec in listed.values():
        reason = unavailable_reason(spec, settings)
        state = explain(reason, spec) if reason else "available"
        if check and spec.provider == OPENROUTER and spec.key != DEFAULT:
            found, problem = await _checked(spec)
            state = f"{state}; {found}"
            problems = problems or (problem and not reason)
        host = f" on {spec.host}" if spec.host else ""
        print(f"{spec.key:<24} {provider_name(spec.provider):<15} {spec.model}{host}\n{'':<24} {state}")
    if check:
        problems = not await _print_free_requests(settings) or problems
    return EXIT_ERROR if problems else EXIT_DONE


async def _print_free_requests(settings) -> bool:
    """Whether today's count could be read, or needn't be."""
    from .openrouter import CheckFailed, free_requests

    key = settings.openrouter_api_key.strip()
    if not key:
        print("\nFree OpenRouter requests today: unknown without OPENROUTER_API_KEY")
        return True
    try:
        today = await free_requests(key)
    except CheckFailed as failed:
        print(f"\nFree OpenRouter requests today: couldn't be read ({failed})")
        return False
    print(f"\nFree OpenRouter requests today: {today.used} used, {today.remaining} left of {today.limit} "
          "(all free models together, until midnight UTC)")
    return True


# --- ask -----------------------------------------------------------------------------------


def _count(value: Optional[int]) -> str:
    return "not reported" if value is None else str(value)


async def ask_model(args, *, settings, rag, input_fn: Callable[[str], str]) -> int:
    from ...core import usage
    from ..pipeline_config import PipelineConfig
    from .base import RequestGate, use_gate
    from .registry import UnknownModel, find

    question = args.question.strip()
    try:
        spec = find(args.model, settings)
    except UnknownModel as unknown:
        print(f"Can't ask: {unknown}", file=sys.stderr)
        return EXIT_ERROR
    reason = unavailable_reason(spec, settings)
    if reason or not question:
        print(f"Can't ask {spec.key}: {explain(reason, spec) if reason else 'the question is empty'}", file=sys.stderr)
        return EXIT_ERROR

    print(settings_line(spec, settings.temperature))
    retries = f", and up to {spec.max_retries} more if it fails for the moment" if spec.max_retries else ""
    print(f"This sends 1 embedding request ({settings.openai_embed_model}) and 1 chat request{retries}.")
    if not args.yes and input_fn("Send them? [y/N] ").strip().lower() not in ("y", "yes"):
        print("Nothing was sent.")
        return EXIT_ERROR

    await rag.db.connect()
    try:
        with usage.collect() as used, use_gate(RequestGate()) as gate:
            outcome = await rag.answer_with_passages(question, config=PipelineConfig(model=spec.key))
    finally:
        await rag.db.disconnect()
    response, debug = outcome.response, outcome.response["debug"]
    if debug["answer_mode"] != "generated":
        why = f"the model failed: {debug['failure']}" if debug.get("failure") else debug["answer_mode"]
        print(f"No answer was written ({why}).", file=sys.stderr)
        return EXIT_ERROR

    answered = [entry for entry in used.to_dict().get(usage.ANSWER, []) if entry["served_model"]]
    [tokens] = answered or [{"served_model": "not reported", "input_tokens": None, "output_tokens": None}]
    print(f"\n{response['text']}\n")
    print(f"Citations:     {', '.join(response['citations']) or 'none'}")
    print(f"Served by:     {tokens['served_model']}")
    print(f"Response time: {(debug['latency_ms'] - gate.waited_ms) / 1000:.1f} s, search included")
    print(f"Tokens:        {_count(tokens['input_tokens'])} in, {_count(tokens['output_tokens'])} out")
    print(f"Chat requests: {debug['attempts']}")
    return EXIT_DONE


# --- Entry point -------------------------------------------------------------------------------


async def run_cli(args, *, settings, rag=None, input_fn: Callable[[str], str] = input) -> int:
    try:
        if args.command == "list":
            return await list_models(settings, args.check)
        if rag is None:
            from ..rag import rag_service as rag
        return await ask_model(args, settings=settings, rag=rag, input_fn=input_fn)
    except CatalogError as exc:
        print(f"The model list is set wrongly: {exc}", file=sys.stderr)
        return EXIT_ERROR


def main(argv: Optional[List[str]] = None, *, settings=None, rag=None,
         input_fn: Callable[[str], str] = input) -> int:
    """Run the CLI. Tests pass `settings` and `rag`; otherwise the app's are used."""
    args = parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    settings = settings or load_app_settings()
    if settings is None:
        return EXIT_ERROR
    try:
        return asyncio.run(run_cli(args, settings=settings, rag=rag, input_fn=input_fn))
    except KeyboardInterrupt:
        print("Interrupted.", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
