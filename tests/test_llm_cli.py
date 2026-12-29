"""`python -m app.services.llm`: listing, checking and trying models. No test makes a model request."""

import asyncio
from types import SimpleNamespace

import pytest

from app.core import usage
from app.core.config import get_settings
from app.services.chat import ChatUnavailableError
from app.services.llm import __main__ as cli
from app.services.llm import base, openrouter
from app.services.llm.openrouter import CheckFailed, FreeRequests

GEMINI = "https://generativelanguage.googleapis.com/v1beta/openai/"
KEY = "sk-or-SECRET-123"
GEMMA, NEMOTRON = "google/gemma-4-31b-it:free", "nvidia/nemotron-3.5-super-vl:free"


@pytest.fixture
def settings(monkeypatch):
    current = get_settings()
    for name, value in {"openai_base_url": GEMINI, "openai_chat_model": "gemini-3.5-flash",
                        "openrouter_api_key": KEY}.items():
        monkeypatch.setattr(current, name, value)
    return current


@pytest.fixture
def checks(monkeypatch):
    """OpenRouter's answers: `problems` by model ID, and today's count. Exceptions are raised."""
    state = SimpleNamespace(problems={}, today=FreeRequests(5, 50, 45), read=[])

    def result(value):
        if isinstance(value, Exception):
            raise value
        return value

    async def model_problem(spec):
        state.read.append(spec.model)
        return result(state.problems.get(spec.model))

    async def free_requests(key):
        assert key == KEY
        state.read.append("key")
        return result(state.today)

    monkeypatch.setattr(openrouter, "model_problem", model_problem)
    monkeypatch.setattr(openrouter, "free_requests", free_requests)
    return state


class Chat:
    def __init__(self, failure=None):
        self.failure, self.asked = failure, []

    async def generate_answer(self, query, context_blocks, model="default"):
        self.asked.append(model)
        base.report_attempts(2)
        base.current_gate().add_wait(12)
        if self.failure:
            raise ChatUnavailableError("failed", self.failure)
        usage.record_failure(usage.ANSWER, GEMMA)
        usage.record(usage.ANSWER, GEMMA, SimpleNamespace(model="gemma-4-31b-it", usage=SimpleNamespace(
            prompt_tokens=700, completion_tokens=60)))
        return "Kai builds AI apps [kai_expertise_v1#1]."


@pytest.fixture
def pipeline(rag, fake_db, monkeypatch):
    fake_db.search_results = [{"chunk_id": "kai_expertise_v1#1", "text": "Kai builds AI apps.", "similarity": 0.8}]
    monkeypatch.setattr(rag, "chat_service", Chat())
    return rag


def run(argv, settings, rag=None, answer="y"):
    return cli.main(argv, settings=settings, rag=rag, input_fn=lambda prompt: answer)


# --- list ----------------------------------------------------------------------------------


def test_list_shows_every_model_and_whether_it_can_be_used(settings, checks, capsys):
    assert run(["list"], settings) == 0

    out = capsys.readouterr().out
    lines = {line.split()[0]: (line, state) for line, state in zip(*[iter(out.splitlines())] * 2)}
    assert list(lines) == ["default", "gemini-3.5-flash-lite", "gemma-4-31b", "nemotron-3.5-super-vl",
                           "llama-4-scout", "qwen4-35b-a3b"]
    assert "gemini-3.5-flash" in lines["default"][0] and "available" in lines["default"][1]
    assert f"OpenRouter      {GEMMA} on google-ai-studio" in lines["gemma-4-31b"][0]
    assert "needs credits" in lines["llama-4-scout"][1]
    assert checks.read == []  # nothing left the computer
    assert "SECRET" not in out


def test_list_without_a_key(settings, checks, monkeypatch, capsys):
    monkeypatch.setattr(settings, "openrouter_api_key", "")

    assert run(["list", "--check"], settings) == 0

    out = capsys.readouterr().out
    assert out.count("needs a key: set OPENROUTER_API_KEY") == 4
    assert "key" not in checks.read and "unknown without OPENROUTER_API_KEY" in out


def test_check_says_what_openrouter_still_offers_and_what_is_left(settings, checks, capsys):
    assert run(["list", "--check"], settings) == 0

    out = capsys.readouterr().out
    assert out.count("available; found, free") == 2
    assert "found, costs money" in out
    assert "5 used, 45 left of 50" in out
    assert checks.read == [GEMMA, NEMOTRON, "meta-llama/llama-4-scout", "qwen/qwen4-35b-a3b", "key"]


@pytest.mark.parametrize("change", [
    {"problems": {NEMOTRON: "it is no longer free"}}, {"problems": {NEMOTRON: CheckFailed("ConnectError")}},
    {"today": CheckFailed("HTTP 401")}])
def test_a_problem_found_by_the_check_sets_the_exit_status(settings, checks, change, capsys):
    vars(checks).update(change)

    assert run(["list", "--check"], settings) == 1

    out = capsys.readouterr().out
    assert any(said in out for said in ("missing: it is no longer free", "couldn't be checked (ConnectError)",
                                        "couldn't be read (HTTP 401)"))


# --- ask --------------------------------------------------------------------------------------


def test_ask_prints_the_answer_and_what_it_took(settings, pipeline, capsys):
    assert run(["ask", "gemma-4-31b", "What can Kai do?"], settings, pipeline) == 0

    out = capsys.readouterr().out
    assert pipeline.chat_service.asked == ["gemma-4-31b"]
    assert "1 embedding request (test-embed-model) and 1 chat request, and up to 1 more" in out
    assert GEMMA in out and "google-ai-studio" in out
    assert "Kai builds AI apps [kai_expertise_v1#1]." in out
    assert "Citations:     kai_expertise_v1#1" in out
    assert "Served by:     gemma-4-31b-it" in out
    assert "Tokens:        700 in, 60 out" in out
    assert "Chat requests: 2" in out
    assert "SECRET" not in out


def test_declining_sends_nothing(settings, pipeline, fake_embedding, fake_db, capsys):
    assert run(["ask", "gemma-4-31b", "What can Kai do?"], settings, pipeline, answer="") == 1

    assert pipeline.chat_service.asked == [] and fake_embedding.embedded_texts == []
    assert "Nothing was sent." in capsys.readouterr().out


def test_yes_asks_for_no_confirmation(settings, pipeline):
    def no_input(prompt):
        raise AssertionError("asked for confirmation")

    assert cli.main(["ask", "default", "What can Kai do?", "--yes"], settings=settings, rag=pipeline,
                    input_fn=no_input) == 0


@pytest.mark.parametrize("argv, says", [
    (["ask", "gemini-flash", "Hi"], "unknown model gemini-flash"),
    (["ask", "llama-4-scout", "Hi"], "needs credits"),
    (["ask", "gemma-4-31b", "  "], "the question is empty"),
])
def test_what_cant_be_asked_is_refused_before_any_request(settings, pipeline, fake_embedding, argv, says, capsys):
    assert run(argv, settings, pipeline) == 1

    assert says in capsys.readouterr().err
    assert pipeline.chat_service.asked == [] and fake_embedding.embedded_texts == []


def test_a_failed_model_is_reported_by_kind_and_never_replaced(settings, pipeline, capsys):
    pipeline.chat_service = Chat(failure="quota")

    assert run(["ask", "gemma-4-31b", "What can Kai do?", "--yes"], settings, pipeline) == 1

    assert "the model failed: quota" in capsys.readouterr().err
    assert pipeline.chat_service.asked == ["gemma-4-31b"]


def test_a_wrong_model_list_is_explained(settings, monkeypatch, capsys):
    monkeypatch.setattr(settings, "llm_models", {"mine": {"provider": "groq", "model": "a/b"}})

    assert run(["list"], settings) == 1
    assert "entry mine" in capsys.readouterr().err


def test_the_module_runs_as_a_command():
    assert asyncio.iscoroutinefunction(cli.run_cli)
    with pytest.raises(SystemExit) as stopped:
        cli.main(["--help"])
    assert stopped.value.code == 0
