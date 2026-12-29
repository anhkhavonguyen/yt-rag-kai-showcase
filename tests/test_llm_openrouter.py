"""OpenRouter: the exact request body, and the checks of models and free requests. No network."""

import asyncio
import json
from types import SimpleNamespace

import httpx
import openai
import pytest

from app.core.config import Settings
from app.services.llm import catalog, openai_compatible, openrouter, registry
from app.services.llm.openrouter import CheckFailed, FreeRequests

MESSAGES = [{"role": "system", "content": "Rules."}, {"role": "user", "content": "Who is Kai?"}]
KEY = "KEY-SECRET-123"
FREE = {"prompt": "0", "completion": "0", "discount": 0}


def settings(**values):
    return Settings(_env_file=None, openrouter_api_key=KEY, **values)


def spec(key="gemma-4-31b"):
    return catalog.models(settings())[key]


# --- What is sent ------------------------------------------------------------------------


@pytest.fixture
def sent(monkeypatch):
    """The HTTP requests of the real SDK, answered by a fake transport."""
    import importlib

    http = importlib.import_module(openai.DefaultAsyncHttpxClient.__mro__[1].__module__.split(".")[0])
    requests = []

    def handle(request):
        requests.append(request)
        return http.Response(200, json={
            "id": "1", "object": "chat.completion", "created": 1, "model": "served",
            "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "Kai."}}]})

    monkeypatch.setattr(openai_compatible, "AsyncOpenAI", lambda **options: openai.AsyncOpenAI(
        http_client=openai.DefaultAsyncHttpxClient(transport=http.MockTransport(handle)), **options))
    return requests


@pytest.mark.parametrize("key, model, host", [
    ("gemma-4-31b", "google/gemma-4-31b-it:free", "google-ai-studio"),
    ("nemotron-3.5-super-vl", "nvidia/nemotron-3.5-super-vl:free", "nvidia"),
])
def test_the_exact_request(sent, key, model, host):
    asyncio.run(registry.get_model(key, settings()).generate(MESSAGES))

    [request] = sent
    assert str(request.url) == "https://openrouter.ai/api/v1/chat/completions"
    assert json.loads(request.content) == {
        "model": model,
        "messages": MESSAGES,
        "temperature": 0.1,
        "max_tokens": 1000,
        "provider": {"order": [host], "allow_fallbacks": False, "require_parameters": True},
        "reasoning": {"enabled": False},
    }


def test_no_header_names_the_application(sent):
    asyncio.run(registry.get_model("gemma-4-31b", settings()).generate(MESSAGES))

    headers = {name.lower() for name in sent[0].headers}
    assert sent[0].headers["authorization"] == f"Bearer {KEY}"
    assert not headers & {"http-referer", "referer", "x-title", "x-openrouter-title", "x-openrouter-categories"}


def test_the_reasoning_setting():
    provider = openrouter.OpenRouterProvider(openrouter.BASE_URL, KEY, 0.1)

    assert "reasoning" not in provider.extra_body(spec("llama-4-scout"))
    low = spec().model_copy(update={"reasoning": "low"})
    assert provider.extra_body(low)["reasoning"] == {"effort": "low"}


# --- The checks -----------------------------------------------------------------------------


@pytest.fixture
def service(monkeypatch):
    """OpenRouter's public endpoints: `answers` maps a path to (status, JSON) or an exception."""
    state = SimpleNamespace(answers={}, requests=[])

    def handle(request):
        state.requests.append(request)
        answer = state.answers[request.url.path.removeprefix("/api/v1")]
        if isinstance(answer, Exception):
            raise answer
        status, body = answer
        return httpx.Response(status, json=body) if not isinstance(body, str) else httpx.Response(status, text=body)

    monkeypatch.setattr(openrouter, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handle)))
    return state


def endpoints(*offers):
    return 200, {"data": {"id": "x", "endpoints": [{"tag": tag, "pricing": pricing} for tag, pricing in offers]}}


def problem(service, answer, key="gemma-4-31b"):
    service.answers[f"/models/{spec(key).model}/endpoints"] = answer
    return asyncio.run(openrouter.model_problem(spec(key)))


def test_a_model_that_is_still_offered_and_free(service):
    assert problem(service, endpoints(("other", FREE), ("google-ai-studio", FREE))) is None
    assert "authorization" not in service.requests[0].headers  # a public list: the key stays here


@pytest.mark.parametrize("answer, says", [
    ((404, {"error": {"message": "x"}}), "no longer offers it"),
    ((200, {"data": {"endpoints": []}}), "no longer offers it"),
    (endpoints(("other-host", FREE)), "host google-ai-studio"),
    (endpoints(("google-ai-studio", {"prompt": "0", "completion": "0.0000001"})), "no longer free"),
    (endpoints(("google-ai-studio", {"prompt": "0", "completion": "0", "request": "0.01"})), "no longer free"),
    (endpoints(("google-ai-studio", {})), "no longer free"),
    (endpoints(("google-ai-studio", None)), "no longer free"),
    (endpoints(("google-ai-studio", {"prompt": "free", "completion": "0"})), "no longer free"),
])
def test_a_model_that_cant_be_used_any_more(service, answer, says):
    assert says in problem(service, answer)


@pytest.mark.parametrize("answer", [
    httpx.ConnectError("SECRET-xyz"), httpx.ReadTimeout("SECRET-xyz"), (500, {"error": "SECRET-xyz"}),
    (200, "not JSON SECRET-xyz"), (200, {"unexpected": 1}), (200, {"data": []})])
def test_a_check_that_cant_be_made_says_so_without_provider_text(service, answer):
    with pytest.raises(CheckFailed) as failed:
        problem(service, answer)

    assert "SECRET" not in str(failed.value) and failed.value.__cause__ is None
    service.answers["/key"] = answer
    with pytest.raises(CheckFailed):
        asyncio.run(openrouter.free_requests(KEY))


def test_todays_free_requests(service):
    service.answers["/key"] = 200, {"data": {
        "label": "sk-or-SECRET", "free_model_daily_requests": {"used": 30, "limit": 50, "remaining": 20}}}

    assert asyncio.run(openrouter.free_requests(KEY)) == FreeRequests(used=30, limit=50, remaining=20)
    assert service.requests[0].headers["authorization"] == f"Bearer {KEY}"


@pytest.mark.parametrize("data", [{}, {"free_model_daily_requests": None},
                                  {"free_model_daily_requests": {"used": 1, "limit": 50}}])
def test_a_key_answer_without_the_count_is_a_failed_check(service, data):
    service.answers["/key"] = 200, {"data": data}

    with pytest.raises(CheckFailed):
        asyncio.run(openrouter.free_requests(KEY))


def test_an_unknown_or_refused_key_is_a_failed_check(service):
    service.answers["/key"] = 401, {"error": {"message": "No auth"}}

    with pytest.raises(CheckFailed, match="HTTP 401"):
        asyncio.run(openrouter.free_requests("bad"))
