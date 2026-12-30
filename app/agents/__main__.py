"""Ask the agents one question from the command line.

    python -m app.agents "What can Kai do?" [--model KEY] [--yes]

Shows the most requests the question can make, and asks before sending any. Needs the
app's settings in .env and a seeded knowledge base.
Exit status: 0 answered, 1 refused, failed, or no answer was written.
"""

import argparse
import asyncio
import logging
import sys
from typing import Any, Callable, Dict, List, Optional

from ..evaluation.__main__ import _Parser, load_app_settings
from .run import (
    MAX_AGENT_REQUESTS,
    MAX_ANSWER_REQUESTS,
    MAX_QUESTION_CHARS,
    MAX_TOOL_CALLS,
    AgentsRefused,
    choose_models,
)


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = _Parser(prog="python -m app.agents", description="Answer one question with the three agents.")
    parser.add_argument("question", help="the question, in quotes")
    parser.add_argument("--model", default="default", metavar="KEY",
                        help="who writes the answer: a key that `python -m app.services.llm list` shows")
    parser.add_argument("--yes", action="store_true", help="send the requests without asking for confirmation")
    return parser.parse_args(argv)


def step_line(step: Dict[str, Any]) -> str:
    """One agent's turn on one line."""
    if step["agent"] == "researcher":
        calls = [f"{call['name']} \"{call['asked_for']}\" -> {'failed' if call['results'] is None else call['results']}"
                 for call in step["tool_calls"]]
        did = ", ".join(calls) or "no tool call"
    elif step["agent"] == "answerer":
        did = "no draft" if "failure" in step else "wrote a draft"
    else:
        did = ": ".join([step["verdict"], "; ".join(step["reasons"])]) if step["reasons"] else step["verdict"]
    failure = f" (model failed: {step['failure']})" if "failure" in step else ""
    return f"  {step['agent']:<11}{step['duration_ms'] / 1000:>5.1f} s  {did}{failure}"


async def run_cli(args, *, settings, input_fn: Callable[[str], str] = input) -> int:
    from ..core.database import db
    from ..services.pipeline_config import PipelineConfig
    from .service import answer_with_agents

    question = args.question.strip()
    try:
        if not 1 <= len(question) <= MAX_QUESTION_CHARS:
            raise AgentsRefused(f"a question has 1 to {MAX_QUESTION_CHARS} characters")
        answering, agents = choose_models(settings, args.model)
    except AgentsRefused as refused:
        print(f"Can't ask: {refused}", file=sys.stderr)
        return 1
    retries = f", and {MAX_ANSWER_REQUESTS * answering.max_retries} more if it fails for the moment"
    print(f"This sends at most {MAX_ANSWER_REQUESTS} requests to {answering.model}"
          f"{retries if answering.max_retries else ''}; {MAX_AGENT_REQUESTS} to {agents.model}; "
          f"and {MAX_TOOL_CALLS} to {settings.openai_embed_model}.")
    if not args.yes and input_fn("Send them? [y/N] ").strip().lower() not in ("y", "yes"):
        print("Nothing was sent.")
        return 1

    await db.connect()
    try:
        response = (await answer_with_agents(question, PipelineConfig(model=args.model), settings=settings)).response
    finally:
        await db.disconnect()
    print("\nSteps:", *(step_line(step) for step in response["steps"]), sep="\n")
    print(f"\n{response['text']}\n")
    print(f"Sources:  {', '.join(source['title'] for source in response['sources']) or 'none'}")
    print(f"Review:   {response['review']['status'] or 'none'}")
    print(f"Requests: {', '.join(f'{count} {model}' for model, count in response['requests'].items()) or 'none'}")
    return 0 if response["debug"]["answer_mode"] == "generated" else 1


def main(argv: Optional[List[str]] = None, *, settings=None, input_fn: Callable[[str], str] = input) -> int:
    args = parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    settings = settings or load_app_settings()
    if settings is None:
        return 1
    try:
        return asyncio.run(run_cli(args, settings=settings, input_fn=input_fn))
    except KeyboardInterrupt:
        print("Interrupted.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
