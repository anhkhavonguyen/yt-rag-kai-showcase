"""The judge client: budget, pacing, structured output, the 429 retry, tracing and error sanitizing.

Fake provider clients only; the real judge clients are forbidden by conftest.py.
"""

import asyncio
import logging
import subprocess
import sys
from types import SimpleNamespace

import pytest
from pydantic import BaseModel

from app.core import observability
from app.core.config import Settings
from app.evaluation import judge as judge_module
from app.evaluation.judge import (
    BudgetReached,
    JudgeClient,
    JudgeRateLimited,
    JudgeUnavailableError,
    RequestPacer,
    RunBudget,
)

MODEL = "gemini-3.5-flash-lite"


class Verdicts(BaseModel):
    verdicts: list[str]


class ProviderError(Exception):
    """Stands in for an SDK error: carries an HTTP status and a provider message."""

    def __init__(self, status: int, message: str = "provider says no"):
        super().__init__(message)
        self.status_code = status


def reply(content, usage=(120, 30)):
    reported = SimpleNamespace(prompt_tokens=usage[0], completion_tokens=usage[1]) if usage else None
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))], usage=reported)


class FakeCompletions:
    """Scripted replies: each item is a reply to return or an exception to raise."""

    def __init__(self, script):
        self.script = list(script)
        self.requests: list[dict] = []

    def _next(self, request):
        self.requests.append(request)
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    async def create(self, **request):
        return self._next(request)


class SyncCompletions(FakeCompletions):
    def create(self, **request):
        return self._next(request)


def fake_client(script, sync=False):
    completions = (SyncCompletions if sync else FakeCompletions)(script)
    return SimpleNamespace(chat=SimpleNamespace(completions=completions)), completions


def settings(**overrides):
    values = dict(eval_judge_model=MODEL, openai_base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
                  openai_api_key="placeholder-key", openai_timeout_seconds=30.0)
    values.update(overrides)
    return SimpleNamespace(**values)


def make_judge(script, *, budget=None, sync=False, interval=0.0):
    client, completions = fake_client(script, sync=sync)
    sleeps: list[float] = []

    async def sleep(seconds):
        sleeps.append(seconds)

    clients = (None, client) if sync else (client, None)
    judge = JudgeClient(settings(), RequestPacer(interval), budget or RunBudget({MODEL: 100}),
                        clients=clients, sleep=sleep, blocking_sleep=sleeps.append)
    return judge, completions, sleeps


def run(coro):
    return asyncio.run(coro)


# --- Clients and request shape ----------------------------------------------------


def test_clients_use_the_app_endpoint_and_key_and_never_retry(monkeypatch):
    made = []
    monkeypatch.setattr(judge_module, "AsyncOpenAI", lambda **kw: made.append(("async", kw)) or "async-client")
    monkeypatch.setattr(judge_module, "OpenAI", lambda **kw: made.append(("sync", kw)) or "sync-client")

    clients = judge_module.create_clients(settings())

    assert clients == ("async-client", "sync-client")
    for _, options in made:
        assert options == {
            "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
            "api_key": "placeholder-key",
            "timeout": 30.0,
            "max_retries": 0,
        }


def test_empty_base_url_uses_the_default_endpoint(monkeypatch):
    made = []
    monkeypatch.setattr(judge_module, "AsyncOpenAI", lambda **kw: made.append(kw))
    monkeypatch.setattr(judge_module, "OpenAI", lambda **kw: made.append(kw))

    judge_module.create_clients(settings(openai_base_url=""))

    assert made[0]["base_url"] == judge_module.DEFAULT_OPENAI_BASE_URL


def test_default_judge_model_is_flash_lite():
    assert Settings().eval_judge_model == MODEL


def test_request_uses_the_judge_model_at_temperature_zero():
    judge, completions, _ = make_judge([reply('{"verdicts": ["yes"]}')])

    run(judge.a_generate("Judge this.", Verdicts))

    [request] = completions.requests
    assert request["model"] == MODEL
    assert request["temperature"] == 0
    assert request["messages"] == [{"role": "user", "content": "Judge this."}]
    assert request["response_format"]["type"] == "json_schema"
    assert request["response_format"]["json_schema"]["name"] == "Verdicts"


# --- Structured output ------------------------------------------------------------


def test_schema_reply_becomes_a_validated_instance():
    judge, _, _ = make_judge([reply('{"verdicts": ["yes", "no"]}')])

    result = run(judge.a_generate("Judge this.", Verdicts))

    assert result == Verdicts(verdicts=["yes", "no"])


def test_json_inside_code_fences_is_accepted():
    judge, _, _ = make_judge([reply('```json\n{"verdicts": ["idk"]}\n```')])

    assert run(judge.a_generate("Judge this.", Verdicts)).verdicts == ["idk"]


def test_invalid_json_raises_judge_unavailable():
    judge, _, _ = make_judge([reply("not json at all")])

    with pytest.raises(JudgeUnavailableError) as error:
        run(judge.a_generate("Judge this.", Verdicts))
    assert error.value.error_type == "InvalidJSON"


def test_empty_reply_raises_judge_unavailable():
    judge, _, _ = make_judge([reply("  ")])

    with pytest.raises(JudgeUnavailableError) as error:
        run(judge.a_generate("Judge this.", Verdicts))
    assert error.value.error_type == "EmptyResponse"


def test_without_schema_the_text_is_returned():
    judge, completions, _ = make_judge([reply("plain text")])

    assert run(judge.a_generate("Say something.")) == "plain text"
    assert "response_format" not in completions.requests[0]


def test_schema_rejected_with_400_is_retried_once_in_json_mode():
    budget = RunBudget({MODEL: 100})
    judge, completions, _ = make_judge([ProviderError(400), reply('{"verdicts": ["yes"]}')], budget=budget)

    result = run(judge.a_generate("Judge this.", Verdicts))

    assert result.verdicts == ["yes"]
    assert [r["response_format"]["type"] for r in completions.requests] == ["json_schema", "json_object"]
    assert budget.counts == {MODEL: 2}


def test_a_400_in_json_mode_is_not_retried_again():
    judge, completions, _ = make_judge([ProviderError(400), ProviderError(400)])

    with pytest.raises(JudgeUnavailableError) as error:
        run(judge.a_generate("Judge this.", Verdicts))
    assert error.value.http_status == 400
    assert len(completions.requests) == 2


# --- Rate limits and budgets --------------------------------------------------------


def test_one_429_then_success_waits_a_minute_and_retries_once():
    judge, completions, sleeps = make_judge([ProviderError(429), reply('{"verdicts": ["yes"]}')])

    assert run(judge.a_generate("Judge this.", Verdicts)).verdicts == ["yes"]
    assert len(completions.requests) == 2
    assert sleeps == [60.0]


def test_two_429s_raise_rate_limited_with_no_third_request():
    judge, completions, sleeps = make_judge([ProviderError(429), ProviderError(429), reply("{}")])

    with pytest.raises(JudgeRateLimited):
        run(judge.a_generate("Judge this.", Verdicts))
    assert len(completions.requests) == 2
    assert sleeps == [60.0]


def test_every_attempt_counts_against_the_budget():
    budget = RunBudget({MODEL: 100}, used_today={MODEL: 7})
    judge, _, _ = make_judge([ProviderError(429), reply('{"verdicts": []}')], budget=budget)

    run(judge.a_generate("Judge this.", Verdicts))

    assert budget.counts == {MODEL: 2}
    assert budget.remaining(MODEL) == 91


def test_budget_reached_stops_before_the_request():
    budget = RunBudget({MODEL: 2}, used_today={MODEL: 1})
    judge, completions, _ = make_judge([reply('{"verdicts": []}'), reply('{"verdicts": []}')], budget=budget)

    run(judge.a_generate("First.", Verdicts))
    with pytest.raises(BudgetReached):
        run(judge.a_generate("Second.", Verdicts))
    assert len(completions.requests) == 1


def test_model_without_a_budget_is_never_called():
    judge, completions, _ = make_judge([reply("{}")], budget=RunBudget({"other-model": 10}))

    with pytest.raises(BudgetReached):
        run(judge.a_generate("Judge this.", Verdicts))
    assert completions.requests == []


def test_budget_record_counts_without_a_limit():
    budget = RunBudget({MODEL: 1})
    budget.record("gemini-embedding-2")
    budget.record("gemini-embedding-2")

    assert budget.counts == {"gemini-embedding-2": 2}


# --- Error sanitizing ---------------------------------------------------------------


def test_provider_message_never_reaches_the_exception_or_the_log(caplog):
    judge, _, _ = make_judge([ProviderError(500, "quota for project secret-xyz exceeded")])

    with caplog.at_level(logging.DEBUG):
        with pytest.raises(JudgeUnavailableError) as error:
            run(judge.a_generate("Judge this.", Verdicts))

    assert "secret-xyz" not in str(error.value)
    assert error.value.__cause__ is None
    assert "secret-xyz" not in caplog.text
    assert error.value.error_type == "ProviderError"
    assert error.value.http_status == 500


def test_rate_limited_exception_carries_no_provider_text():
    judge, _, _ = make_judge([ProviderError(429, "secret-xyz"), ProviderError(429, "secret-xyz")])

    with pytest.raises(JudgeRateLimited) as error:
        run(judge.a_generate("Judge this.", Verdicts))
    assert "secret-xyz" not in str(error.value)


# --- Pacing -------------------------------------------------------------------------


class FakeClock:
    def __init__(self):
        self.now = 100.0
        self.sleeps: list[float] = []

    def __call__(self):
        return self.now

    async def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def test_request_starts_are_at_least_the_interval_apart():
    clock = FakeClock()
    pacer = RequestPacer(6.0, clock=clock, sleep=clock.sleep)
    starts = []

    async def three_requests():
        for _ in range(3):
            await pacer.acquire()
            starts.append(clock.now)
            clock.now += 1.5  # the request itself takes 1.5 s

    run(three_requests())

    assert [b - a for a, b in zip(starts, starts[1:])] == [6.0, 6.0]
    assert clock.sleeps == [4.5, 4.5]


def test_interval_zero_never_sleeps():
    clock = FakeClock()
    pacer = RequestPacer(0.0, clock=clock, sleep=clock.sleep)

    async def many():
        for _ in range(5):
            await pacer.acquire()

    run(many())

    assert clock.sleeps == []


# --- Tracing --------------------------------------------------------------------------


def test_one_llm_span_per_request_with_model_provider_and_tokens(recorder):
    judge, _, _ = make_judge([ProviderError(400), reply('{"verdicts": ["yes"]}', usage=(200, 40))])

    run(judge.a_generate("Judge this.", Verdicts))

    spans = recorder.of_kind("llm")
    assert [(s["name"], s["model"]) for s in spans] == [("judge", MODEL), ("judge", MODEL)]
    assert spans[0]["provider"] == observability.provider_label(settings().openai_base_url, "openai")
    assert spans[0]["error"] == {"type": "ProviderError", "http_status": 400}
    assert spans[1]["error"] is None
    assert spans[1]["metrics"] == {"input_tokens": 200, "output_tokens": 40, "total_tokens": 240}
    assert spans[1]["metadata"]["response_format"] == "json_object"


def test_failed_request_span_is_marked_failed(recorder):
    judge, _, _ = make_judge([ProviderError(503)])

    with pytest.raises(JudgeUnavailableError):
        run(judge.a_generate("Judge this.", Verdicts))

    [span] = recorder.of_kind("llm")
    assert span["error"] == {"type": "ProviderError", "http_status": 503}


def test_judge_prompt_text_follows_the_capture_setting():
    from conftest import FakeRecorder

    fake = FakeRecorder()
    observability.use_recorder(fake, capture_text=False)
    judge, _, _ = make_judge([reply('{"verdicts": ["yes"]}')])

    run(judge.a_generate("Secret question text", Verdicts))

    assert "Secret question text" not in fake.dump()


# --- The sync path --------------------------------------------------------------------


def test_sync_generate_uses_the_sync_client_and_blocking_sleep():
    judge, completions, sleeps = make_judge([ProviderError(429), reply('{"verdicts": ["no"]}')], sync=True)

    assert judge.generate("Judge this.", Verdicts).verdicts == ["no"]
    assert len(completions.requests) == 2
    assert sleeps == [60.0]


# --- No DeepEval at import --------------------------------------------------------------


def test_importing_the_judge_module_does_not_import_deepeval():
    code = "import app.evaluation.judge, sys; print('deepeval' in sys.modules)"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "False"
