"""Nothing private in the log or in error responses: no question, no provider text, no key.

Every failure that is logged or answered is made to happen with a marked text
in its message, as a provider or the database might send it.
"""

import asyncio
import logging
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import app.core.database as database_module
import app.main
from app.core.database import Database
from app.services.embedding import EmbeddingService
from app.services.rag import rag_service

SECRET = "SECRET-key-AIza123 for the question 'What does Kai earn?'"


class Refused(Exception):
    status_code = 429


@pytest.fixture
def log(caplog):
    caplog.set_level(logging.DEBUG)
    return caplog


def fail(*args, **kwargs):
    raise Refused(SECRET)


async def fail_later(*args, **kwargs):
    raise Refused(SECRET)


def assert_only_the_type(log, line):
    """The failure is in the log by type and status, and its text nowhere."""
    assert f"{line}: Refused (HTTP 429)" in [record.getMessage() for record in log.records]
    assert "SECRET" not in log.text and "earn" not in log.text


# --- Responses and the application's own lines ---------------------------------------------


@pytest.mark.parametrize("target, name, method, path, body, status, line", [
    (app.main.db, "health_check", "GET", "/healthz", None, 503, "Health check failed"),
    (rag_service, "seed_documents", "POST", "/seed", {}, 500, "Seeding failed"),
    (rag_service, "answer_query", "POST", "/answer", {"query": "What does Kai earn?"}, 500, "Query processing failed"),
])
def test_a_failed_request_names_only_the_type_of_error(monkeypatch, client, log, target, name, method, path, body,
                                                       status, line):
    monkeypatch.setattr(target, name, fail_later)

    response = client.request(method, path, json=body)

    assert response.status_code == status
    assert "Refused (HTTP 429)" in response.json()["detail"]
    assert "SECRET" not in response.text and "earn" not in response.text
    assert_only_the_type(log, line)


def test_an_unexpected_error_names_only_its_type(monkeypatch, log):
    monkeypatch.setattr(app.main.evaluation_store, "ready", fail)

    response = TestClient(app.main.app, raise_server_exceptions=False).get("/admin/api/evaluations")

    assert response.status_code == 500
    assert "SECRET" not in response.text
    assert_only_the_type(log, "Internal server error")


def test_a_failed_start_names_only_the_type(monkeypatch, log):
    monkeypatch.setattr(app.main.db, "connect", fail_later)
    monkeypatch.setattr(app.main.observability, "setup", lambda settings: False)

    async def start():
        async with app.main.lifespan(app.main.app):
            pass

    with pytest.raises(Refused):
        asyncio.run(start())
    assert_only_the_type(log, "Application startup failed")


# --- Database, embedding and seeding ---------------------------------------------------------


@pytest.mark.parametrize("call, line", [
    (lambda db: db.initialize_schema(), "Database schema check failed"),
    (lambda db: db.upsert_chunks([{"chunk_id": "a#1", "source": "a", "text": "t", "embedding": [0.1]}]),
     "Failed to upsert chunks"),
    (lambda db: db.delete_chunks_except([]), "Failed to delete stale chunks"),
    (lambda db: db.vector_search([0.1]), "Vector search failed"),
    (lambda db: db.health_check(), "Database health check failed"),
])
def test_a_database_error_is_logged_by_type(log, call, line):
    db = Database()
    db.supabase = db._admin_client = SimpleNamespace(table=fail, rpc=fail)

    try:
        asyncio.run(call(db))
    except Refused:
        pass  # some are passed on, as before

    assert_only_the_type(log, line)


def test_a_failed_connection_is_logged_by_type(monkeypatch, log):
    monkeypatch.setattr(database_module, "create_client", fail)

    with pytest.raises(Refused):
        asyncio.run(Database().connect())
    assert_only_the_type(log, "Failed to initialize Supabase clients")


def test_a_failed_embedding_is_logged_by_type_here_and_while_seeding(monkeypatch, log):
    service = EmbeddingService()
    service.openai_client = SimpleNamespace(embeddings=SimpleNamespace(create=fail))
    monkeypatch.setattr(rag_service, "embedding_service", service)

    with pytest.raises(Refused):
        asyncio.run(rag_service.seed_documents(None))

    assert_only_the_type(log, "Failed to generate embeddings")
    assert_only_the_type(log, "Seeding failed")


# --- What visitors ask -------------------------------------------------------------------------


@pytest.mark.parametrize("unavailable", [False, True])
def test_a_question_is_logged_by_its_length(client, rag, fake_db, fake_chat, log, unavailable):
    question = "Is Kai looking for a job at Example Corp?"
    fake_db.search_results = [{"chunk_id": "a#1", "source": "a.md", "text": "Private passage.", "similarity": 0.9}]
    fake_chat.unavailable = unavailable

    assert client.post("/answer", json={"query": question}).status_code == 200

    lines = [record.getMessage() for record in log.records]
    assert f"Processing query of {len(question)} characters" in lines
    [outcome] = [line for line in lines if line.startswith("Answer finished")]
    assert f"mode={'extractive' if unavailable else 'generated'}" in outcome
    for text in ("Example Corp", "Private passage", fake_chat.answer):
        assert text not in log.text
