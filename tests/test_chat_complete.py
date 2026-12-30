"""ChatService as the model "default": its prompt, its Generation, and the SDK's own retries made visible.

The real SDK client runs on a fake transport, so nothing reaches the network.
"""

import asyncio
import time
from types import SimpleNamespace

import openai
import pytest

from app.core import usage
from app.core.config import get_settings
from app.services import chat
from app.services.chat import SYSTEM_PROMPT, ChatService, ChatUnavailableError, build_messages
from app.services.llm import base
from conftest import sdk_http

DefaultHttpxClient = openai.DefaultHttpxClient
CONTEXT = [{"chunk_id": "kai_overview_v1#1", "text": "Kai is a Team Lead."},
           {"chunk_id": "kai_expertise_v1#1", "text": "Kai builds AI apps."}]
QUICK = {"retry-after-ms": "1"}


def completion(text="Kai is a Team Lead [kai_overview_v1#1].", **fields):
    return {"id": "1", "object": "chat.completion", "created": 1, "model": "gemini-3.6-flash",
            "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": text}}],
            "usage": {"prompt_tokens": 800, "completion_tokens": 90, "total_tokens": 1000}, **fields}


@pytest.fixture
def endpoint(monkeypatch):
    """A ChatService on the real SDK, whose transport answers from `endpoint.replies`: (status, headers, JSON)."""
    state = SimpleNamespace(replies=[], requests=[])

    def handle(request):
        state.requests.append(request)
        status, headers, body = state.replies.pop(0)
        return sdk_http.Response(status, headers=headers, json=body)

    monkeypatch.setattr(chat.openai, "DefaultHttpxClient",
                        lambda **options: DefaultHttpxClient(transport=sdk_http.MockTransport(handle), **options))
    monkeypatch.setattr(get_settings(), "ai_provider", "openai")
    state.service = ChatService()
    return state


class Budget(base.RequestGate):
    """Has a number of requests left for retries."""

    def __init__(self, left):
        super().__init__()
        self.left = left

    def allow_retry(self, quota):
        assert quota == "test-chat-model"
        if self.left < 1:
            return False
        self.left -= 1
        return True

    def give_back(self, quota):
        self.left += 1


# --- The prompt ---------------------------------------------------------------------------


def test_the_messages_are_those_visitors_got_before_models_could_be_chosen():
    indent = " " * 24
    assert build_messages("Who is Kai?", CONTEXT) == [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": (
            f"Context:\n{indent}[kai_overview_v1#1] Kai is a Team Lead.\n\n[kai_expertise_v1#1] Kai builds AI apps."
            f"\n\n{indent}Question: Who is Kai?\n\n{indent}Please provide an answer based on the context above, "
            "including appropriate citations.")},
    ]


# --- The result ----------------------------------------------------------------------------


def test_a_reply_becomes_a_generation(endpoint):
    endpoint.replies = [(200, {}, completion())]

    with base.count_attempts() as attempts:
        reply = asyncio.run(endpoint.service.complete(build_messages("Who is Kai?", CONTEXT)))

    assert reply.text == "Kai is a Team Lead [kai_overview_v1#1]."
    assert (reply.provider, reply.model, reply.served_model) == ("openai", "test-chat-model", "gemini-3.6-flash")
    assert (reply.input_tokens, reply.output_tokens) == (800, 200)  # the total includes reasoning
    assert (reply.finish_reason, reply.attempts, attempts.sent) == ("stop", 1, 1)
    assert reply.latency_ms >= 0


def test_unreported_tokens_are_unknown(endpoint):
    endpoint.replies = [(200, {}, completion(usage=None))]

    reply = asyncio.run(endpoint.service.complete(build_messages("Who is Kai?", [])))

    assert (reply.input_tokens, reply.output_tokens) == (None, None)


def test_other_requests_are_served_while_the_model_writes():
    """The provider's call blocks its thread, not the event loop."""
    service = ChatService()
    progress = []

    def slow(**request):
        time.sleep(0.2)
        progress.append("answered")
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="Kai."))])

    service.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=slow)))

    async def scenario():
        answer = asyncio.create_task(service.generate_answer("Who is Kai?", CONTEXT))
        for _ in range(3):
            await asyncio.sleep(0.01)
            progress.append("other")
        return await answer

    assert asyncio.run(scenario()) == "Kai."
    assert progress == ["other", "other", "other", "answered"]


# --- The SDK's retry -------------------------------------------------------------------------


def test_the_sdks_retry_is_counted(endpoint, recorder):
    endpoint.replies = [(503, QUICK, {}), (200, {}, completion())]

    with base.count_attempts() as attempts, usage.collect() as used:
        reply = asyncio.run(endpoint.service.complete(build_messages("Who is Kai?", CONTEXT)))

    assert (reply.attempts, attempts.sent, attempts.retries) == (2, 2, 1)
    [span] = recorder.spans
    assert span["error"] is None and span["metadata"]["attempts"] == 2
    assert used.to_dict()["answer"][0]["input_tokens"] == 800


def test_waiting_for_the_sdks_retry_isnt_latency(endpoint):
    endpoint.replies = [(429, {"retry-after-ms": "300"}, {}), (200, {}, completion())]

    with base.use_gate(base.RequestGate()) as gate:
        reply = asyncio.run(endpoint.service.complete(build_messages("Who is Kai?", CONTEXT)))

    assert gate.waited_ms >= 290
    assert reply.latency_ms < 250


@pytest.mark.parametrize("left, sent, left_after", [(0, 1, 0), (1, 2, 0), (5, 2, 4)])
def test_a_retry_needs_a_request_in_the_budget(endpoint, left, sent, left_after):
    endpoint.replies = [(503, QUICK, {}), (503, QUICK, {})]
    gate = Budget(left)

    with base.use_gate(gate), base.count_attempts() as attempts, pytest.raises(ChatUnavailableError):
        asyncio.run(endpoint.service.complete(build_messages("Who is Kai?", CONTEXT)))

    assert len(endpoint.requests) == attempts.sent == sent
    assert gate.left == left_after


def test_an_unused_retry_goes_back_to_the_budget(endpoint):
    endpoint.replies = [(200, {}, completion())]
    gate = Budget(3)

    with base.use_gate(gate):
        asyncio.run(endpoint.service.complete(build_messages("Who is Kai?", CONTEXT)))

    assert gate.left == 3


# --- Failures ---------------------------------------------------------------------------------


@pytest.mark.parametrize("reply, kind, message", [
    ((401, {}, {}), "not_configured", "Chat model request failed (AuthenticationError)"),
    ((429, QUICK, {}), "busy", "Chat model request failed (RateLimitError)"),
    ((429, {}, [{"error": {"code": 429, "details": [{"violations": [
        {"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]}]}}]),
     "quota", "Chat model request failed (RateLimitError)"),
    ((503, QUICK, {}), "unavailable", "Chat model request failed (InternalServerError)"),
    ((404, {}, {}), "unavailable", "Chat model request failed (NotFoundError)"),
    ((400, {}, {"error": {"message": "SECRET-xyz"}}), "error", "Chat model request failed (BadRequestError)"),
    ((200, {}, completion(text="")), "error", "Chat model returned an empty answer"),
])
def test_a_failure_has_a_kind_and_the_message_from_before(endpoint, monkeypatch, caplog, reply, kind, message):
    monkeypatch.setattr(get_settings(), "openai_max_retries", 0)
    endpoint.replies = [reply]
    service = ChatService()

    with pytest.raises(ChatUnavailableError) as failed:
        asyncio.run(service.complete(build_messages("Who is Kai?", CONTEXT)))

    assert (failed.value.kind, str(failed.value)) == (kind, message)
    assert "SECRET-xyz" not in repr(failed.value) + caplog.text


def test_a_failure_made_from_a_message_alone_has_the_general_kind():
    assert ChatUnavailableError("Chat model request failed (RateLimitError)").kind == "error"


def test_review_feedback_only_adds_to_the_question():
    [system, user] = build_messages("Who is Kai?", CONTEXT)
    [same_system, with_feedback] = build_messages("Who is Kai?", CONTEXT, ["The second claim has no source."])

    assert same_system == system
    assert with_feedback["content"].startswith(user["content"])
    assert "Review feedback" in with_feedback["content"]
    assert with_feedback["content"].endswith("- The second claim has no source.")
