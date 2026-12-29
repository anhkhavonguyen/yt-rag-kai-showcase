"""Asking a listed model: failure kinds, the one polite retry, options by capability, spans and counts.

The provider's client is a fake, so nothing reaches the network, and no test waits for real.
"""

import asyncio
import json
import logging
from email.utils import formatdate
from types import SimpleNamespace

import openai
import pytest
from pydantic import BaseModel

from app.core import usage
from app.core.config import Settings
from app.services.llm import base, openai_compatible, registry
from app.services.llm.openai_compatible import classify

SECRET = "SECRET-xyz question about Kai"
MESSAGES = [{"role": "system", "content": "Rules."}, {"role": "user", "content": SECRET}]
NOW = 1_800_000_000.0
TOOL = {"type": "function", "function": {"name": "search", "parameters": {"type": "object"}}}


class Review(BaseModel):
    accepted: bool
    missing: list[str]


def settings(**values):
    return Settings(_env_file=None, openrouter_api_key="KEY-SECRET-123",
                    openai_base_url="https://generativelanguage.googleapis.com/v1beta/openai/", **values)


def reply(text="Kai is a Team Lead.", used=(800, 90), finish="stop", calls=None, **fields):
    message = SimpleNamespace(content=text, tool_calls=calls)
    counts = SimpleNamespace(prompt_tokens=used[0], completion_tokens=used[1]) if used else None
    return SimpleNamespace(**{"model": "served-model", "usage": counts,
                              "choices": [SimpleNamespace(message=message, finish_reason=finish)], **fields})


def http_error(status, headers=None, body=None):
    """The SDK's exception for a response, as its client would raise it."""
    client = openai.OpenAI(api_key="x", base_url="https://example.invalid")
    sdk_response = SimpleNamespace(status_code=status, headers=headers or {}, request=None)
    error = client._make_status_error(SECRET, body=body or {"message": SECRET}, response=sdk_response)
    assert error.status_code == status
    return error


@pytest.fixture
def provider(monkeypatch):
    """The provider's API: `replies` are returned or raised in order; `requests` keeps what was sent."""
    state = SimpleNamespace(replies=[], requests=[], clients=[], now=0.0, slept=[])

    async def create(**request):
        state.requests.append(request)
        state.now += 1  # each request takes a second
        result = state.replies.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result

    def client(**options):
        state.clients.append(options)
        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))

    async def sleep(seconds):
        state.slept.append(seconds)
        state.now += seconds

    monkeypatch.setattr(openai_compatible, "AsyncOpenAI", client)
    monkeypatch.setattr(openai_compatible, "asyncio", SimpleNamespace(
        **{name: getattr(asyncio, name) for name in ("wait_for", "get_running_loop")}, sleep=sleep))
    monkeypatch.setattr(openai_compatible, "time", SimpleNamespace(monotonic=lambda: state.now, time=lambda: NOW))
    return state


def ask(key="gemma-4-31b", options=base.GenerateOptions(), **changes):
    return asyncio.run(registry.get_model(key, settings(**changes)).generate(MESSAGES, options))


# --- The kinds of failure ------------------------------------------------------------------


@pytest.mark.parametrize("error, kind, wait", [
    (http_error(401), "not_configured", None),
    (http_error(429), "busy", 20),
    (http_error(429, {"Retry-After": "12"}), "busy", 12),
    (http_error(429, {"Retry-After": "60"}), "busy", 60),
    (http_error(429, {"Retry-After": "61"}), "quota", None),
    (http_error(429, {"X-RateLimit-Reset": str(int((NOW + 5 * 3600) * 1000))}), "quota", None),
    (http_error(402), "quota", None),
    (http_error(408), "timeout", None),
    (openai.APITimeoutError(request=None), "timeout", None),
    (TimeoutError(), "timeout", None),
    (http_error(502), "unavailable", 20),
    (http_error(503, {"Retry-After": "7"}), "unavailable", 7),
    (http_error(503, {"Retry-After": "300"}), "unavailable", None),
    (openai.APIConnectionError(request=None), "unavailable", 20),
    (http_error(404), "unavailable", None),
    (http_error(400), "error", None),
    (http_error(403), "error", None),
    (http_error(500), "error", None),
    (RuntimeError(SECRET), "error", None),
])
def test_every_failure_has_a_kind(error, kind, wait):
    failure = classify(error, NOW)

    assert (failure.kind, failure.wait) == (kind, wait)
    assert SECRET not in repr(failure)


@pytest.mark.parametrize("headers, body, wait", [
    ({"Retry-After": formatdate(NOW + 30, usegmt=True)}, None, 30),
    ({"Retry-After": "5", "X-RateLimit-Reset": str((NOW + 40) * 1000)}, None, 5),
    ({"X-RateLimit-Reset": str((NOW + 40) * 1000)}, None, 40),       # milliseconds, as OpenRouter sends it
    ({"X-RateLimit-Reset": str(NOW + 40)}, None, 40),                # seconds since 1970
    ({"x-ratelimit-reset": "15"}, None, 15),                         # a duration
    ({"X-RateLimit-Reset": str((NOW - 5) * 1000)}, None, 0),
    ({}, {"metadata": {"headers": {"X-RateLimit-Reset": str((NOW + 40) * 1000)}}}, 40),
    ({"Retry-After": "soon"}, None, 20),
    ({}, None, 20),
])
def test_the_wait_is_the_one_the_provider_asks_for(headers, body, wait):
    assert classify(http_error(429, headers, body), NOW).wait == pytest.approx(wait)


def test_geminis_daily_limit_is_a_quota():
    details = [{"violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]}]

    assert classify(http_error(429, body={"details": details}), NOW).kind == "quota"
    details[0]["violations"][0]["quotaId"] = "GenerateRequestsPerMinutePerProjectPerModel-FreeTier"
    assert classify(http_error(429, body={"details": details}), NOW).kind == "busy"


# --- The retry -------------------------------------------------------------------------------


def test_a_busy_host_is_asked_once_more_after_its_wait(provider, recorder):
    provider.replies = [http_error(429, {"X-RateLimit-Reset": str((NOW + 12) * 1000)}), reply()]

    with base.use_gate(base.RequestGate()) as gate, base.count_attempts() as attempts, usage.collect() as used:
        answer = ask()

    assert provider.slept == [12]
    assert (answer.attempts, attempts.sent) == (2, 2)
    assert answer.latency_ms == 2000 and gate.waited_ms == 12_000  # two requests of a second; the wait is apart
    assert [e["requests"] for e in used.to_dict()["answer"]] == [1, 1]
    failed, succeeded = recorder.spans
    assert failed["error"] == {"type": "RateLimitError", "http_status": 429}
    assert failed["metadata"]["failure"] == "busy" and succeeded["error"] is None
    assert [span["metadata"]["attempt"] for span in recorder.spans] == [1, 2]


def test_there_is_only_one_retry(provider):
    provider.replies = [http_error(503), http_error(503), reply()]

    with base.count_attempts() as attempts, pytest.raises(base.ProviderFailure) as failed:
        ask()

    assert (failed.value.kind, failed.value.http_status, attempts.sent) == ("unavailable", 503, 2)


@pytest.mark.parametrize("error", [
    http_error(429, {"Retry-After": "61"}), http_error(402), http_error(401), http_error(404), http_error(408),
    TimeoutError(), http_error(400), RuntimeError("x")])
def test_other_failures_arent_retried(provider, error):
    provider.replies = [error, reply()]

    with pytest.raises(base.ProviderFailure):
        ask()

    assert len(provider.requests) == 1 and provider.slept == []


def test_an_entry_without_retries_is_asked_once(provider):
    provider.replies = [http_error(503), reply()]

    with pytest.raises(base.ProviderFailure):
        ask("gemini-3.5-flash-lite")

    assert len(provider.requests) == 1


def test_a_gate_without_budget_prevents_the_retry(provider):
    asked = []

    class Empty(base.RequestGate):
        def allow_retry(self, quota):
            asked.append(quota)
            return False

    provider.replies = [http_error(503), reply()]
    with base.use_gate(Empty()), pytest.raises(base.ProviderFailure) as failed:
        ask()

    assert (failed.value.kind, asked, len(provider.requests), provider.slept) == (
        "unavailable", ["openrouter:free"], 1, [])


def test_the_retry_follows_the_runs_pace(provider):
    paced = []

    class Paced(base.RequestGate):
        async def pace(self):
            paced.append(len(provider.requests))

    provider.replies = [http_error(503), reply()]
    with base.use_gate(Paced()):
        ask()

    assert paced == [1]  # once, before the second request


def test_the_time_limit_holds_for_the_whole_request(monkeypatch):
    async def never(**request):
        await asyncio.sleep(30)

    monkeypatch.setattr(openai_compatible, "AsyncOpenAI", lambda **options: SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=never))))

    with pytest.raises(base.ProviderFailure) as failed:
        ask(llm_models={"gemma-4-31b": {"timeout_seconds": 0.02}})

    assert (failed.value.kind, failed.value.error_type) == ("timeout", "TimeoutError")


# --- What is sent ----------------------------------------------------------------------------


def test_a_model_is_asked_with_its_own_settings(provider):
    provider.replies = [reply(), reply()]

    ask("gemini-3.5-flash-lite", temperature=0.4)
    ask("gemini-3.5-flash-lite", llm_models={"gemini-3.5-flash-lite": {
        "temperature": 0.9, "max_output_tokens": 50, "reasoning": "off"}})

    first, second = provider.requests
    assert first == {"model": "gemini-3.5-flash-lite", "messages": MESSAGES, "temperature": 0.4, "max_tokens": 1000}
    assert (second["temperature"], second["max_tokens"]) == (0.9, 50)
    assert second["extra_body"] == {"reasoning_effort": "none"}


def test_the_sdk_never_retries_by_itself(provider):
    provider.replies = [reply(), reply()]
    ask()
    ask("gemini-3.5-flash-lite")

    openrouter, gemini = provider.clients
    assert openrouter["max_retries"] == gemini["max_retries"] == 0
    assert (openrouter["base_url"], openrouter["api_key"]) == ("https://openrouter.ai/api/v1", "KEY-SECRET-123")
    assert (gemini["base_url"], gemini["api_key"]) == (settings().openai_base_url, "placeholder-openai-key")


# --- Structured replies and tools ----------------------------------------------------------------


def test_a_schema_is_sent_only_to_a_model_that_supports_it(provider):
    provider.replies = [reply('{"accepted": true, "missing": []}'),
                        reply('```json\n{"accepted": false, "missing": ["dates"]}\n```')]
    options = base.GenerateOptions(reply=Review)

    with_schema = ask("nemotron-3.5-super-vl", options)
    plain = ask("gemma-4-31b", options)

    assert provider.requests[0]["response_format"] == {
        "type": "json_schema", "json_schema": {"name": "Review", "schema": Review.model_json_schema()}}
    assert provider.requests[1]["response_format"] == {"type": "json_object"}
    assert with_schema.data == Review(accepted=True, missing=[])
    assert plain.data == Review(accepted=False, missing=["dates"])


@pytest.mark.parametrize("text", ['{"accepted": "perhaps"}', "I accept it.", '{"accepted": true'])
def test_a_reply_that_doesnt_fit_the_schema_is_an_error(provider, text, caplog):
    provider.replies = [reply(text)]

    with pytest.raises(base.ProviderFailure) as failed:
        ask(options=base.GenerateOptions(reply=Review))

    assert (failed.value.kind, failed.value.error_type) == ("error", "InvalidReply")
    assert text not in caplog.text


def test_tools_are_sent_and_the_models_calls_returned(provider):
    call = SimpleNamespace(id="c1", function=SimpleNamespace(name="search", arguments='{"query": "Kai"}'))
    provider.replies = [reply(None, calls=[call], finish="tool_calls")]

    answer = ask(options=base.GenerateOptions(tools=[TOOL]))

    assert provider.requests[0]["tools"] == [TOOL]
    assert answer.tool_calls == (base.ToolCall("c1", "search", '{"query": "Kai"}'),)
    assert answer.text == ""


@pytest.mark.parametrize("fields, options, error_type", [
    ({"tools": False}, base.GenerateOptions(tools=[TOOL]), "ToolsNotSupported"),
    ({"json": "none"}, base.GenerateOptions(reply=Review), "JsonNotSupported"),
])
def test_an_unsupported_option_is_refused_before_any_request(provider, fields, options, error_type):
    with pytest.raises(base.ProviderFailure, match=error_type):
        ask(options=options, llm_models={"gemma-4-31b": fields})

    assert provider.requests == provider.clients == []


# --- Reading the reply -----------------------------------------------------------------------------


def test_a_reply_becomes_a_generation(provider, recorder):
    provider.replies = [reply()]

    answer = ask()

    assert answer == base.Generation(
        text="Kai is a Team Lead.", provider="openrouter", model="google/gemma-4-31b-it:free",
        served_model="served-model", latency_ms=1000, input_tokens=800, output_tokens=90, finish_reason="stop")
    [span] = recorder.spans
    assert (span["kind"], span["name"], span["provider"], span["model"]) == (
        "llm", "chat_completion", "openrouter", "google/gemma-4-31b-it:free")
    assert span["metrics"] == {"input_tokens": 800, "output_tokens": 90, "total_tokens": 890}
    assert span["metadata"] == {
        "model_key": "gemma-4-31b", "temperature": 0.1, "max_tokens": 1000, "attempt": 1, "reasoning": "off",
        "host": "google-ai-studio", "served_model": "served-model", "finish_reason": "stop"}


def test_unreported_tokens_are_unknown_not_zero(provider):
    provider.replies = [reply(used=None)]

    with usage.collect() as used:
        answer = ask()

    assert (answer.input_tokens, answer.output_tokens) == (None, None)
    assert used.to_dict()["answer"][0]["output_tokens"] is None


@pytest.mark.parametrize("text", [None, "", "  \n"])
def test_reasoning_that_uses_up_all_tokens_is_an_error(provider, recorder, text):
    provider.replies = [reply(text, used=(800, 1000), finish="length")]

    with usage.collect() as used, pytest.raises(base.ProviderFailure) as failed:
        ask()

    assert (failed.value.kind, failed.value.error_type) == ("error", "EmptyAnswer")
    assert recorder.spans[0]["error"]["type"] == "EmptyAnswer"
    assert recorder.spans[0]["metadata"]["finish_reason"] == "length"
    assert used.to_dict()["answer"][0]["output_tokens"] == 1000  # they were used


@pytest.mark.parametrize("fields", [
    {"choices": None, "error": {"code": 502, "message": SECRET}},
    {"choices": [SimpleNamespace(message=None, error={"code": 502, "message": SECRET})]},
])
def test_an_error_inside_a_successful_response_is_a_failure(provider, fields):
    provider.replies = [reply(**fields), reply()]

    assert ask().attempts == 2


# --- Nothing leaks -----------------------------------------------------------------------------------


def test_logs_and_failures_contain_no_provider_text_key_or_question(provider, recorder, caplog):
    provider.replies = [http_error(503), http_error(400)]

    with caplog.at_level(logging.DEBUG), pytest.raises(base.ProviderFailure) as failed:
        ask()

    seen = caplog.text + repr(failed.value) + str(failed.value.__cause__)
    assert "SECRET" not in seen
    assert "gemma-4-31b" in caplog.text and "InternalServerError, HTTP 503" in caplog.text
    recorder.spans[0]["input"] = recorder.spans[1]["input"] = None  # the question, which text capture allows
    assert "SECRET" not in json.dumps(recorder.dump())
