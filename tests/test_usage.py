"""Model use of an evaluated case: what each service reports, and what is never reported for visitors."""

import asyncio
from types import SimpleNamespace

import pytest

from app.core import usage
from app.services.chat import ChatService
from app.services.embedding import EmbeddingService


def reported(**counts):
    return SimpleNamespace(**counts)


def response(model="gemini-3.6-flash", used=None):
    return SimpleNamespace(model=model, usage=used)


def collected(*records):
    with usage.collect() as collector:
        for role, model, reply in records:
            usage.record(role, model, reply)
    return collector.to_dict()


# --- Reading a provider's counts -------------------------------------------------------


def test_reasoning_tokens_in_the_total_count_as_output():
    reply = response(used=reported(prompt_tokens=1200, completion_tokens=150, total_tokens=1650))

    assert collected(("answer", "gemini-3.5-flash", reply)) == {"answer": [{
        "model": "gemini-3.5-flash", "served_model": "gemini-3.6-flash", "requests": 1,
        "input_tokens": 1200, "output_tokens": 450,
    }]}


@pytest.mark.parametrize("used, expected", [
    (reported(prompt_tokens=100, completion_tokens=20, total_tokens=120), (100, 20)),
    (reported(prompt_tokens=100, completion_tokens=20), (100, 20)),            # no total
    (reported(prompt_tokens=100, completion_tokens=20, total_tokens=90), (100, 20)),  # an impossible total
    (reported(input_tokens=700, output_tokens=40), (700, 40)),                 # Anthropic's names
    (reported(prompt_tokens=100), (100, None)),
    (reported(prompt_tokens="100", completion_tokens=True), (None, None)),
    (reported(prompt_tokens=-1, completion_tokens=5), (None, 5)),
    (None, (None, None)),
])
def test_answer_counts(used, expected):
    assert usage.token_counts(usage.ANSWER, used) == expected


@pytest.mark.parametrize("used, expected", [
    (reported(prompt_tokens=9, total_tokens=9), (9, 0)),
    (None, (None, None)),
])
def test_embeddings_have_no_output_tokens(used, expected):
    assert usage.token_counts(usage.EMBEDDING, used) == expected


# --- Adding up -------------------------------------------------------------------------


def test_requests_to_one_model_add_up_and_served_models_stay_apart():
    tokens = reported(prompt_tokens=10, completion_tokens=1, total_tokens=11)
    used = collected(("judge", "lite", response("lite-1", tokens)), ("judge", "lite", response("lite-1", tokens)),
                     ("judge", "lite", response("lite-2", tokens)))

    assert [(e["served_model"], e["requests"], e["input_tokens"]) for e in used["judge"]] == [
        ("lite-1", 2, 20), ("lite-2", 1, 10)]


def test_one_unreported_count_makes_the_sum_missing_not_smaller():
    tokens = reported(prompt_tokens=10, completion_tokens=1)

    [entry] = collected(("judge", "lite", response("m", tokens)), ("judge", "lite", response("m", None)),
                        ("judge", "lite", response("m", tokens)))["judge"]

    assert entry["requests"] == 3
    assert entry["input_tokens"] is None and entry["output_tokens"] is None


# --- When it records --------------------------------------------------------------------


def test_nothing_is_recorded_without_a_collector():
    usage.record("answer", "m", response(used=reported(prompt_tokens=1, completion_tokens=1)))

    with usage.collect() as collector:
        pass
    usage.record("answer", "m", response())
    assert collector.to_dict() == {}


def test_a_broken_response_never_raises():
    class Broken:
        @property
        def model(self):
            raise RuntimeError("secret-xyz")

    assert collected(("answer", "m", Broken())) == {}
    assert collected(("answer", "m", None))["answer"][0]["input_tokens"] is None


def test_requests_in_tasks_started_inside_the_block_are_counted():
    async def request():
        await asyncio.sleep(0)
        usage.record("judge", "lite", response("lite", reported(prompt_tokens=5, completion_tokens=5)))

    async def scenario():
        with usage.collect() as collector:
            await asyncio.gather(*(request() for _ in range(3)))
        return collector.to_dict()

    assert asyncio.run(scenario())["judge"][0]["requests"] == 3


# --- The services report -----------------------------------------------------------------


def chat_service(monkeypatch, content="Kai is a Team Lead."):
    service = ChatService.__new__(ChatService)
    service.provider, service.model, service.provider_label = "openai", "gemini-3.5-flash", "gemini"
    reply = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content))], model="gemini-3.6-flash",
        usage=reported(prompt_tokens=800, completion_tokens=90, total_tokens=1000))
    service.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **kw: reply)))
    return service


def test_the_chat_service_reports_its_answer(monkeypatch):
    service = chat_service(monkeypatch)
    with usage.collect() as collector:
        answer = asyncio.run(service.generate_answer("Who is Kai?", []))

    assert answer == "Kai is a Team Lead."
    [entry] = collector.to_dict()["answer"]
    assert (entry["model"], entry["served_model"]) == ("gemini-3.5-flash", "gemini-3.6-flash")
    assert (entry["input_tokens"], entry["output_tokens"]) == (800, 200)


def test_the_embedding_service_reports_its_request():
    service = EmbeddingService.__new__(EmbeddingService)
    service.embed_model, service.provider = "gemini-embedding-2", "gemini"
    reply = SimpleNamespace(data=[SimpleNamespace(index=0, embedding=[1.0] * 1536)], model="gemini-embedding-2",
                            usage=reported(prompt_tokens=6, total_tokens=6))
    service.openai_client = SimpleNamespace(embeddings=SimpleNamespace(create=lambda **kw: reply))
    with usage.collect() as collector:
        asyncio.run(service.embed_query("Who is Kai?"))

    [entry] = collector.to_dict()["embedding"]
    assert entry["input_tokens"] == 6 and entry["output_tokens"] == 0
