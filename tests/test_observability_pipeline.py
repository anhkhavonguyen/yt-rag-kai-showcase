"""Traces of /answer and /seed: span shape, outcomes, log line, and responses unchanged by tracing.

The real EmbeddingService, ChatService and RAGService run with fake provider
clients and a fake database; spans go to a FakeRecorder.
"""

import asyncio
import logging
from types import SimpleNamespace

import pytest

from app.core import observability
from app.services.chat import ChatService
from app.services.embedding import EmbeddingService
from app.services.llm import openai_compatible
from app.services.pipeline_config import PipelineConfig
from app.services.rag import NO_RESULTS_TEXT, rag_service
from conftest import FakeDatabase, FakeRecorder

QUESTION = "What can Kai do?"
ANSWER = "Kai builds AI apps [kai_expertise_v1#1]."
ROWS = [
    {"chunk_id": "kai_expertise_v1#1", "source": "expertise.md", "text": "Kai builds AI apps.", "similarity": 0.82},
    {"chunk_id": "kai_current_role_v1#2", "source": "role.md", "text": "Kai leads a team.", "similarity": 0.77},
]


class RateLimitError(Exception):
    status_code = 429


def embeddings_api(error: Exception | None = None):
    def create(**request):
        if error:
            raise error
        return SimpleNamespace(data=[SimpleNamespace(index=i, embedding=[1.0] * 1536)
                                     for i, _ in enumerate(request["input"])])
    return SimpleNamespace(embeddings=SimpleNamespace(create=create))


def chat_api(answer: str = ANSWER, error: Exception | None = None, usage=(812, 95)):
    def create(**kwargs):
        if error:
            raise error
        reported = SimpleNamespace(prompt_tokens=usage[0], completion_tokens=usage[1]) if usage else None
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=answer))], usage=reported)
    return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))


@pytest.fixture
def pipeline(monkeypatch):
    """rag_service with a real EmbeddingService and ChatService on fake clients, and a fake database."""
    embedding = EmbeddingService()
    embedding.openai_client = embeddings_api()
    chat = ChatService()
    chat.client = chat_api()
    db = FakeDatabase(search_results=ROWS)
    monkeypatch.setattr(rag_service, "embedding_service", embedding)
    monkeypatch.setattr(rag_service, "chat_service", chat)
    monkeypatch.setattr(rag_service, "db", db)
    return SimpleNamespace(embedding=embedding, chat=chat, db=db)


def answer(question: str = QUESTION) -> dict:
    return asyncio.run(rag_service.answer_query(question, top_k=6))


# --- /answer -----------------------------------------------------------------


def test_generated_answer_is_one_trace_in_pipeline_order(pipeline, recorder):
    result = answer()

    [root] = recorder.roots()
    assert (root["kind"], root["name"]) == ("workflow", "answer_question")
    assert [(s["kind"], s["name"]) for s in recorder.children(root)] == [
        ("embedding", "embed_texts"),
        ("retrieval", "vector_search"),
        ("llm", "chat_completion"),
    ]
    assert len(recorder.of_kind("llm")) == 1
    assert root["input"] == QUESTION
    assert root["output"] == ANSWER
    assert root["metadata"] == {
        "top_k": 6,
        "answer_mode": "generated",
        "citations": ["kai_expertise_v1#1"],
        "latency_ms": result["debug"]["latency_ms"],
    }
    assert root["tags"] == {"answer_mode": "generated"}
    assert root["error"] is None


def test_nothing_retrieved_has_no_llm_span(pipeline, recorder):
    pipeline.db.search_results = []

    result = answer()

    assert result["text"] == NO_RESULTS_TEXT
    [root] = recorder.roots()
    assert [s["kind"] for s in recorder.children(root)] == ["embedding", "retrieval"]
    assert root["metadata"]["answer_mode"] == "no_results"
    assert recorder.of_kind("retrieval")[0]["output"] == []


def test_model_failure_is_extractive_with_one_failed_llm_span(pipeline, recorder):
    pipeline.chat.client = chat_api(error=RateLimitError("provider-detail-xyz for project 9876"))

    result = answer()

    assert result["debug"]["answer_mode"] == "extractive"
    [root] = recorder.roots()
    [llm] = recorder.of_kind("llm")
    assert llm["error"] == {"type": "RateLimitError", "http_status": 429}
    assert root["metadata"]["answer_mode"] == "extractive"
    assert root["error"] is None
    assert "provider-detail-xyz" not in recorder.dump()
    assert "9876" not in recorder.dump()


def test_embedding_failure_has_only_a_failed_embedding_span(pipeline, recorder):
    pipeline.embedding.openai_client = embeddings_api(error=RateLimitError("quota detail AIza-SECRET-123"))

    result = answer()

    assert result["debug"]["answer_mode"] == "error"
    [root] = recorder.roots()
    [embedding] = recorder.children(root)
    assert embedding["kind"] == "embedding"
    assert embedding["error"] == {"type": "RateLimitError", "http_status": 429}
    assert root["metadata"]["answer_mode"] == "error"
    assert "AIza-SECRET-123" not in recorder.dump()


def test_retrieval_span_lists_each_passage(pipeline, recorder):
    answer()

    [retrieval] = recorder.of_kind("retrieval")
    assert retrieval["input"] == QUESTION
    assert retrieval["metadata"] == {"top_k": 6}
    assert retrieval["output"] == [
        {"id": "kai_expertise_v1#1", "name": "Core expertise", "text": "Kai builds AI apps.", "score": 0.82},
        {"id": "kai_current_role_v1#2", "name": "Current role: DEKRA booking platform",
         "text": "Kai leads a team.", "score": 0.77},
    ]


def test_answer_log_line_carries_the_trace_id(pipeline, recorder, caplog):
    with caplog.at_level(logging.INFO, logger="app.services.rag"):
        answer()

    [line] = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Answer finished")]
    assert "mode=generated" in line
    assert f"trace_id={recorder.roots()[0]['trace_id']}" in line


@pytest.mark.parametrize("break_step", [None, "embedding", "search", "chat"])
def test_answer_log_line_is_written_for_every_outcome_without_trace_id_when_off(pipeline, caplog, break_step):
    if break_step == "embedding":
        pipeline.embedding.openai_client = embeddings_api(error=RateLimitError("x"))
    elif break_step == "search":
        pipeline.db.search_results = []
    elif break_step == "chat":
        pipeline.chat.client = chat_api(error=RateLimitError("x"))

    with caplog.at_level(logging.INFO, logger="app.services.rag"):
        result = answer()

    [line] = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Answer finished")]
    assert f"mode={result['debug']['answer_mode']}" in line
    assert f"latency={result['debug']['latency_ms']}ms" in line
    assert "trace_id" not in line


def test_text_capture_off_keeps_question_and_answer_out_of_the_trace(pipeline):
    fake = FakeRecorder()
    observability.use_recorder(fake, capture_text=False)

    answer()

    dump = fake.dump()
    assert QUESTION not in dump
    assert "Kai builds AI apps" not in dump
    [root] = fake.roots()
    assert root["input"] == f"[text omitted: {len(QUESTION)} chars]"
    assert root["metadata"]["answer_mode"] == "generated"


def test_answer_response_is_the_same_with_tracing_on_and_off(pipeline, client, monkeypatch):
    # Fixed latency, so the two responses can be compared whole.
    monkeypatch.setattr("app.services.rag.time.time", lambda: 1000.0)

    off = client.post("/answer", json={"query": QUESTION})
    observability.use_recorder(FakeRecorder())
    on = client.post("/answer", json={"query": QUESTION})

    assert on.status_code == off.status_code == 200
    assert on.json() == off.json()
    assert on.json()["debug"]["answer_mode"] == "generated"


# --- Several chat models --------------------------------------------------------

FLASH, LITE, GEMMA = "gemini-3.5-flash", "gemini-3.5-flash-lite", "google/gemma-4-31b-it:free"


class ServiceUnavailable(Exception):
    status_code = 503


class APITimeoutError(Exception):
    """Named like the SDK's error, which is how a timeout is recognized."""


@pytest.fixture
def models(pipeline, monkeypatch):
    """The Blueprint's Gemini settings and an OpenRouter key.

    `failing` holds the errors a model still raises before it answers; `slept` the waits before a retry.
    """
    from app.core.config import get_settings

    state = SimpleNamespace(failing={}, slept=[])

    def reply(request):
        errors = state.failing.get(request["model"])
        if errors:
            raise errors.pop(0)
        return SimpleNamespace(
            model=f"{request['model']}-served", usage=SimpleNamespace(prompt_tokens=812, completion_tokens=95),
            choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content=ANSWER, tool_calls=None))])

    async def create(**request):
        return reply(request)

    async def sleep(seconds):
        state.slept.append(seconds)

    for name, value in {"openai_base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
                        "openai_chat_model": FLASH, "openrouter_api_key": "sk-or-SECRET",
                        "chat_fallback_models": LITE}.items():
        monkeypatch.setattr(get_settings(), name, value)
    monkeypatch.setattr(openai_compatible, "AsyncOpenAI", lambda **options: SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))))
    monkeypatch.setattr(openai_compatible, "asyncio", SimpleNamespace(
        wait_for=asyncio.wait_for, get_running_loop=asyncio.get_running_loop, sleep=sleep))
    chat = ChatService()
    chat.client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **request: reply(request))))
    chat.client.with_options = lambda **options: chat.client
    monkeypatch.setattr(rag_service, "chat_service", chat)
    return state


def evaluate(model):
    """Answer with a chosen model, as an evaluation run does."""
    return asyncio.run(rag_service.answer_with_passages(QUESTION, config=PipelineConfig(model=model))).response


def test_a_retry_is_its_own_span_and_counted_on_the_root(models, recorder):
    models.failing[GEMMA] = [ServiceUnavailable("SECRET")]

    result = evaluate("gemma-4-31b")

    assert result["debug"]["answer_mode"] == "generated" and models.slept == [20]
    [root] = recorder.roots()
    failed, succeeded = recorder.of_kind("llm")
    assert [span["parent"] for span in (failed, succeeded)] == [root, root]
    for number, span in enumerate((failed, succeeded), start=1):
        assert (span["provider"], span["model"]) == ("openrouter", GEMMA)
        assert (span["metadata"]["host"], span["metadata"]["attempt"]) == ("google-ai-studio", number)
    assert failed["error"] == {"type": "ServiceUnavailable", "http_status": 503}
    assert succeeded["error"] is None
    assert succeeded["metadata"]["served_model"] == f"{GEMMA}-served"
    assert succeeded["metadata"]["finish_reason"] == "stop"
    assert succeeded["metrics"] == {"input_tokens": 812, "output_tokens": 95, "total_tokens": 907}
    assert {key: root["metadata"].get(key) for key in ("model_key", "provider", "retries", "failure")} == {
        "model_key": "gemma-4-31b", "provider": "openrouter", "retries": 1, "failure": None}
    assert root["tags"] == {"answer_mode": "generated", "fallback": "false"}
    assert "SECRET" not in recorder.dump()


@pytest.mark.parametrize("key, model, provider", [
    ("default", FLASH, "google"), ("gemma-4-31b", GEMMA, "openrouter")])
def test_a_timeout_is_a_failed_span_and_the_roots_failure(models, recorder, key, model, provider):
    models.failing[model] = [APITimeoutError("SECRET")]

    result = evaluate(key)

    assert result["debug"]["answer_mode"] == "extractive" and models.slept == []
    [llm] = recorder.of_kind("llm")
    assert (llm["provider"], llm["model"]) == (provider, model)
    assert llm["error"] == {"type": "APITimeoutError", "http_status": None}
    [root] = recorder.roots()
    assert (root["metadata"]["failure"], root["metadata"]["retries"]) == ("timeout", 0)
    assert root["error"] is None
    assert "SECRET" not in recorder.dump()


def test_a_fallback_answer_can_be_found(models, recorder, client):
    models.failing[FLASH] = [RateLimitError("SECRET")]

    for _ in range(2):  # the first by the fallback, the second by the configured model
        assert client.post("/answer", json={"query": QUESTION}).status_code == 200

    fallback, usual = recorder.roots()
    failed, answered = [span for span in recorder.of_kind("llm") if span["parent"] is fallback]
    assert (failed["model"], failed["error"]) == (FLASH, {"type": "RateLimitError", "http_status": 429})
    assert (answered["model"], answered["error"]) == (LITE, None)
    assert (fallback["metadata"]["model_key"], fallback["metadata"]["provider"]) == (LITE, "google")
    assert "failure" not in fallback["metadata"]  # an answer was written
    assert [root["tags"]["fallback"] for root in (fallback, usual)] == ["true", "false"]
    assert usual["metadata"]["model_key"] == "default"


def test_text_capture_off_covers_every_attempt_and_model(models, client, caplog):
    fake = FakeRecorder()
    observability.use_recorder(fake, capture_text=False)
    models.failing = {FLASH: [RateLimitError(QUESTION), APITimeoutError(QUESTION)],
                      LITE: [ServiceUnavailable(QUESTION)], GEMMA: [ServiceUnavailable(QUESTION)]}

    with caplog.at_level(logging.DEBUG):
        client.post("/answer", json={"query": QUESTION})  # both models fail
        client.post("/answer", json={"query": QUESTION})  # the fallback answers
        evaluate("gemma-4-31b")                           # a retry

    assert len(fake.of_kind("llm")) == 6
    for text in (QUESTION, "Kai builds AI apps", "sk-or-SECRET"):
        assert text not in fake.dump() and text not in caplog.text


# --- /seed -------------------------------------------------------------------

DOCS = [
    {"chunk_id": "doc_a_v1", "source": "a.md", "text": "Kai builds retrieval-augmented generation apps."},
    {"chunk_id": "doc_b_v1", "source": "b.md", "text": "Kai leads a team of engineers."},
]


def seed(docs=DOCS):
    return asyncio.run(rag_service.seed_documents(docs))


def test_seed_is_one_trace_with_counts_batches_and_writes(pipeline, recorder, monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "embedding_batch_size", 1)
    pipeline.db.store("old_doc_v1#1")

    result = seed()

    chunks = len(pipeline.db.upserted)
    [root] = recorder.roots()
    assert (root["kind"], root["name"]) == ("workflow", "seed_knowledge_base")
    assert root["metadata"] == {
        "documents": 2, "chunks": chunks, "inserted": result.inserted, "removed": 1,
        "latency_ms": root["metadata"]["latency_ms"],
    }
    kinds = [(s["kind"], s["name"]) for s in recorder.children(root)]
    assert kinds == [("embedding", "embed_texts")] * chunks + [("task", "save_chunks"), ("task", "delete_old_chunks")]
    save, delete = recorder.of_kind("task")
    assert save["metadata"] == {"chunks": chunks, "inserted": result.inserted}
    assert delete["metadata"] == {"kept": chunks, "removed": 1}
    assert recorder.of_kind("llm") == []
    assert root["error"] is None


def test_seed_embedding_failure_marks_embedding_and_root_without_writes(pipeline, recorder):
    pipeline.embedding.openai_client = embeddings_api(error=RateLimitError("quota detail"))

    with pytest.raises(RateLimitError):
        seed()

    [root] = recorder.roots()
    assert root["error"] == {"type": "RateLimitError", "http_status": 429}
    assert [s["kind"] for s in recorder.children(root)] == ["embedding"]
    assert recorder.of_kind("embedding")[0]["error"]["type"] == "RateLimitError"
    assert recorder.of_kind("task") == []
    assert "quota detail" not in recorder.dump()


def test_seed_save_failure_marks_the_save_step(pipeline, recorder):
    pipeline.db.upsert_error = RuntimeError("database detail")

    with pytest.raises(RuntimeError):
        seed()

    [root] = recorder.roots()
    [save] = recorder.of_kind("task")
    assert save["name"] == "save_chunks"
    assert save["error"] == {"type": "RuntimeError", "http_status": None}
    assert root["error"]["type"] == "RuntimeError"


def test_seed_trace_holds_no_secrets(pipeline, recorder, client, monkeypatch):
    import app.main
    from conftest import PLACEHOLDER_SETTINGS

    token = "admin-token-for-trace-test-123"
    monkeypatch.setattr(app.main.settings, "seed_token", token)

    client.cookies.set(app.main.admin_session.COOKIE_NAME, "cookie-value-xyz")
    response = client.post("/seed", json={"docs": DOCS}, headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 200
    assert recorder.roots()[0]["name"] == "seed_knowledge_base"
    dump = recorder.dump()
    for secret in (
        token,
        "cookie-value-xyz",
        PLACEHOLDER_SETTINGS["OPENAI_API_KEY"],
        PLACEHOLDER_SETTINGS["ANTHROPIC_API_KEY"],
        PLACEHOLDER_SETTINGS["SUPABASE_ANON_KEY"],
        PLACEHOLDER_SETTINGS["SUPABASE_SERVICE_ROLE_KEY"],
    ):
        assert secret not in dump


# --- app lifespan -------------------------------------------------------------

@pytest.fixture
def lifespan_db(monkeypatch):
    """Let the app lifespan run without Supabase."""
    import app.main

    async def nothing(*args, **kwargs):
        return None

    async def healthy():
        return True

    for name in ("connect", "initialize_schema", "disconnect"):
        monkeypatch.setattr(app.main.db, name, nothing)
    monkeypatch.setattr(app.main.db, "health_check", healthy)


def test_shutdown_sends_pending_traces_once(lifespan_db, recorder):
    import app.main
    from fastapi.testclient import TestClient

    with TestClient(app.main.app) as client:
        assert client.get("/healthz").status_code == 200
        assert recorder.flushes == 0

    assert recorder.flushes == 1


def test_app_starts_with_tracing_off_when_tracing_fails_to_start(lifespan_db, monkeypatch, caplog):
    import app.main
    from fastapi.testclient import TestClient
    from test_observability import SDK_ENV, FakeLLMObs

    for name in SDK_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(app.main.settings, "dd_api_key", "dd-test-key-123")
    monkeypatch.setattr(app.main.settings, "observability_enabled", True)
    monkeypatch.setattr(observability, "_load_llmobs", lambda: FakeLLMObs(enable_error=RuntimeError("no")))

    with caplog.at_level(logging.WARNING, logger="app.core.observability"):
        with TestClient(app.main.app) as client:
            assert client.get("/healthz").status_code == 200
            with observability.workflow("answer_question"):
                assert observability.current_trace_id() is None

    warnings = [r for r in caplog.records if r.name == "app.core.observability" and r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "could not start" in warnings[0].getMessage()


def test_web_app_never_passes_an_app_key(lifespan_db, monkeypatch):
    """DD_APP_KEY is for `python -m evals` only; the web app starts tracing without it."""
    import app.main
    from fastapi.testclient import TestClient
    from test_observability import SDK_ENV, FakeLLMObs

    for name in SDK_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DD_APP_KEY", "dd-app-key-456")
    monkeypatch.setattr(app.main.settings, "dd_api_key", "dd-test-key-123")
    monkeypatch.setattr(app.main.settings, "observability_enabled", True)
    sdk = FakeLLMObs()
    monkeypatch.setattr(observability, "_load_llmobs", lambda: sdk)
    monkeypatch.setattr(observability, "DatadogRecorder", lambda llmobs: FakeRecorder())

    with TestClient(app.main.app) as client:
        assert client.get("/healthz").status_code == 200

    [call] = sdk.enable_calls
    assert "app_key" not in call and "project_name" not in call
