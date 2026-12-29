"""One set of cases for both ways of asking: the configured model through ChatService, and a listed one."""

import asyncio
from dataclasses import fields
from types import SimpleNamespace

import pytest

from app.core.config import get_settings
from app.services import chat
from app.services.chat import ChatService, ChatUnavailableError
from app.services.llm import base, openai_compatible, registry

CONTEXT = [{"chunk_id": "kai_overview_v1#1", "text": "Kai is a Team Lead."}]
KEYS = ["default", "gemma-4-31b"]


class ProviderError(Exception):
    def __init__(self, status):
        super().__init__("SECRET-xyz")
        self.status_code = status


class APITimeoutError(Exception):
    pass


@pytest.fixture
def models(monkeypatch):
    """Both models on fake clients. `result` is returned or raised; `sent` has (which, request)."""
    state = SimpleNamespace(result=None, sent=[])

    def answer(which, request):
        state.sent.append((which, request))
        if isinstance(state.result, Exception):
            raise state.result
        return state.result

    async def listed(**request):
        return answer("listed", request)

    service = ChatService()
    service.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
        create=lambda **request: answer("configured", request))))
    monkeypatch.setattr(chat, "chat_service", service)
    monkeypatch.setattr(openai_compatible, "AsyncOpenAI", lambda **options: SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=listed))))
    monkeypatch.setattr(get_settings(), "openrouter_api_key", "k")
    state.service = service
    return state


def reply(text="Kai is a Team Lead [kai_overview_v1#1].", used=(800, 90)):
    counts = SimpleNamespace(prompt_tokens=used[0], completion_tokens=used[1]) if used else None
    return SimpleNamespace(model="served", usage=counts, choices=[SimpleNamespace(
        finish_reason="stop", message=SimpleNamespace(content=text, tool_calls=None))])


@pytest.mark.parametrize("key", KEYS)
def test_both_give_the_same_generation(models, key):
    models.result = reply()

    answer = asyncio.run(registry.get_model(key).generate([{"role": "system", "content": "s"},
                                                           {"role": "user", "content": "q"}]))

    assert {field.name for field in fields(answer)} == {field.name for field in fields(base.Generation)}
    assert (answer.text, answer.served_model, answer.finish_reason) == (
        "Kai is a Team Lead [kai_overview_v1#1].", "served", "stop")
    assert (answer.input_tokens, answer.output_tokens, answer.attempts) == (800, 90, 1)
    assert answer.model == registry.find(key).model and answer.provider == registry.find(key).provider


@pytest.mark.parametrize("key", KEYS)
@pytest.mark.parametrize("result, kind", [
    (ProviderError(401), "not_configured"), (ProviderError(402), "quota"), (ProviderError(404), "unavailable"),
    (ProviderError(400), "error"), (APITimeoutError("SECRET-xyz"), "timeout"), (reply(""), "error"),
    (reply(None), "error"),
])
def test_both_fail_alike(models, key, result, kind, caplog):
    models.result = result

    with base.count_attempts() as attempts, pytest.raises(ChatUnavailableError) as failed:
        asyncio.run(models.service.generate_answer("Who is Kai?", CONTEXT, model=key))
    with pytest.raises(base.ProviderFailure) as direct:
        asyncio.run(registry.get_model(key).generate([{"role": "system", "content": "s"},
                                                      {"role": "user", "content": "q"}]))

    assert failed.value.kind == direct.value.kind == kind
    assert attempts.sent == 1
    assert "SECRET" not in repr(failed.value) + repr(direct.value) + caplog.text


def test_every_model_gets_the_same_messages(models):
    models.result = reply()

    for key in KEYS:
        assert asyncio.run(models.service.generate_answer("Who is Kai?", CONTEXT, model=key)) == models.result.\
            choices[0].message.content

    [(first, default), (second, gemma)] = models.sent
    assert (first, second) == ("configured", "listed")
    assert default["messages"] == gemma["messages"]
    assert (default["temperature"], default["max_tokens"]) == (gemma["temperature"], gemma["max_tokens"])


@pytest.mark.parametrize("key, reason", [("llama-4-scout", "needs_credits"), ("gemini-3.5-flash-lite", "other_endpoint")])
def test_an_unavailable_model_gets_no_request(models, key, reason):
    with pytest.raises(ChatUnavailableError) as failed:
        asyncio.run(models.service.generate_answer("Who is Kai?", CONTEXT, model=key))

    assert failed.value.kind == "not_configured" and reason in str(failed.value)
    assert models.sent == []


def test_without_a_key_nothing_is_sent(models, monkeypatch):
    monkeypatch.setattr(get_settings(), "openrouter_api_key", " ")

    with pytest.raises(base.ProviderFailure, match="needs_key"):
        registry.get_model("gemma-4-31b")
    assert models.sent == []


def test_an_unknown_key_is_refused():
    with pytest.raises(registry.UnknownModel, match="gemini-flash"):
        registry.get_model("gemini-flash")


@pytest.mark.parametrize("options", [base.GenerateOptions(tools=[{"type": "function"}]),
                                     base.GenerateOptions(reply=type("Reply", (), {}))])
def test_the_configured_model_is_asked_for_texts_only(models, options):
    with pytest.raises(base.ProviderFailure, match="NotSupported"):
        asyncio.run(registry.get_model("default").generate([], options))
    assert models.sent == []
