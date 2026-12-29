"""The admin evaluation API: access, dry runs, starts, refusals, the run list and run details."""

import time
import uuid
from datetime import timedelta

import pytest

import app.evaluation.manager as manager_module
import app.main
from app.core import admin_session
from app.evaluation.manager import EvaluationManager
from app.evaluation.store import utc_now
from conftest import PLACEHOLDER_SETTINGS
from app.services.llm import openrouter
from test_evaluation_runner import ROWS, seed_defaults

ADMIN_TOKEN = "evaluation-admin-token"
HOST = "testserver"
CHAT = "test-chat-model"
JUDGE = "gemini-3.5-flash-lite"
URL = "/admin/api/evaluations"


@pytest.fixture(autouse=True)
def evaluation_backend(monkeypatch, rag, fake_db, fake_store):
    """Fake pipeline, store and budgets; a fresh manager whose runs finish at once."""
    seed_defaults(fake_db)
    fake_db.search_results = list(ROWS)
    monkeypatch.setattr(app.main, "evaluation_store", fake_store)
    monkeypatch.setattr(app.main, "evaluation_manager", EvaluationManager())
    monkeypatch.setattr(app.main.settings, "eval_daily_budgets", {CHAT: 100, JUDGE: 400})
    monkeypatch.setattr(app.main.settings, "seed_token", ADMIN_TOKEN)
    executed = []

    async def finish_at_once(prepared, **kwargs):
        executed.append(prepared.id)
        return "completed"

    monkeypatch.setattr(manager_module.runner, "execute", finish_at_once)
    return executed


def bearer(token=ADMIN_TOKEN):
    return {"Authorization": f"Bearer {token}"}


def session_cookie():
    return {"Cookie": f"{admin_session.COOKIE_NAME}={admin_session.issue(ADMIN_TOKEN, time.time() - 60)}"}


def seeded_run(fake_store, run_id=None, **fields):
    run_id = run_id or str(uuid.uuid4())
    fake_store.create_run({"id": run_id, "status": "completed", "trigger": "cli", "case_ids": ["rates"],
                           "config": {"chat_model": CHAT}, "thresholds": {"faithfulness": 0.8}, **fields})
    return run_id


# --- Access ------------------------------------------------------------------------------


@pytest.mark.parametrize("path", [URL, f"{URL}/{uuid.uuid4()}"])
def test_reads_need_the_admin(client, path):
    assert client.get(path).status_code == 401


def test_reads_accept_the_bearer_token(client):
    assert client.get(URL, headers=bearer()).status_code == 200


def test_reads_accept_a_session_without_origin(client):
    assert client.get(URL, headers=session_cookie()).status_code == 200


def test_post_with_a_session_from_another_site_is_refused(client):
    response = client.post(URL, json={"dry_run": True}, headers={**session_cookie(), "Origin": "https://evil.example"})
    assert response.status_code == 401


def test_post_with_a_session_from_this_site_is_allowed(client):
    response = client.post(URL, json={"dry_run": True, "tags": ["smoke"]},
                           headers={**session_cookie(), "Origin": f"http://{HOST}"})
    assert response.status_code == 200


def test_production_without_a_token_refuses_to_start(client, monkeypatch, fake_store):
    monkeypatch.setattr(app.main.settings, "seed_token", "")
    monkeypatch.setattr(app.main.settings, "environment", "production")

    response = client.post(URL, json={"tags": ["smoke"]})

    assert response.status_code == 403
    assert fake_store.runs == {}


# --- Dry runs and starts ------------------------------------------------------------------


def test_dry_run_estimates_without_creating_a_run(client, fake_store, evaluation_backend):
    response = client.post(URL, json={"dry_run": True, "tags": ["smoke"]}, headers=bearer())

    assert response.status_code == 200
    body = response.json()
    assert body["case_count"] == 6
    assert body["estimate"]["requests"] == {CHAT: 6, "test-embed-model": 6, JUDGE: 23}
    assert body["estimate"]["total"] == 35
    assert body["budget"] == {CHAT: {"used": 0, "limit": 100}, JUDGE: {"used": 0, "limit": 400}}
    assert fake_store.runs == {}
    assert evaluation_backend == []


def test_a_dry_run_names_the_model_that_would_answer(client, monkeypatch):
    settings = app.main.settings
    dry_run = {"dry_run": True, "tags": ["smoke"]}
    assert client.post(URL, json=dry_run, headers=bearer()).json()["answered_by"] == f"{CHAT} (configured)"

    monkeypatch.setattr(settings, "eval_chat_model", "nemotron-3.5-super-vl")
    refused = client.post(URL, json=dry_run, headers=bearer())
    assert refused.status_code == 409 and "set OPENROUTER_API_KEY" in refused.json()["detail"]

    async def left_today(key):
        return openrouter.FreeRequests(used=0, limit=50, remaining=50)

    monkeypatch.setattr(settings, "openrouter_api_key", "KEY-SECRET-123")
    monkeypatch.setattr(openrouter, "free_requests", left_today)
    response = client.post(URL, json=dry_run, headers=bearer())
    assert response.json()["answered_by"] == "Nemotron 3.5 Super VL (OpenRouter, free)"
    assert response.json()["estimate"]["requests"] == {"openrouter:free": 6, "test-embed-model": 6, JUDGE: 23}
    assert response.json()["budget"]["openrouter:free"] == {"used": 0, "limit": 45}
    assert "KEY-SECRET" not in response.text


def test_dry_run_works_without_deepeval(client, monkeypatch):
    monkeypatch.setattr("app.evaluation.runner.deepeval_metrics.deepeval_installed", lambda: False)

    assert client.post(URL, json={"dry_run": True}, headers=bearer()).status_code == 200


def test_start_answers_202_with_a_run_id(client, fake_store, evaluation_backend):
    response = client.post(URL, json={"tags": ["smoke"], "note": "baseline", "include_reason": True},
                           headers=bearer())

    assert response.status_code == 202
    body = response.json()
    uuid.UUID(body["run_id"])
    assert body["status"] == "running" and body["case_count"] == 6
    run = fake_store.runs[body["run_id"]]
    assert run["trigger"] == "admin" and run["note"] == "baseline"
    assert run["config"]["include_reason"] is True


def test_an_empty_body_starts_the_whole_dataset(client):
    response = client.post(URL, headers=bearer())

    assert response.status_code == 202
    assert response.json()["case_count"] == 31


# --- Refusals ---------------------------------------------------------------------------------


def test_an_active_run_is_refused_with_409(client, fake_store):
    fake_store.create_run({"id": "busy", "status": "running", "trigger": "cli"})

    assert client.post(URL, json={"tags": ["smoke"]}, headers=bearer()).status_code == 409


def test_a_missing_document_is_refused_with_409(client, fake_db):
    for chunk_id in [c for c in fake_db.stored if c.startswith("kai_dxc_v1")]:
        del fake_db.stored[chunk_id]

    response = client.post(URL, json={"case_ids": ["dxc-project"]}, headers=bearer())

    assert response.status_code == 409
    assert "kai_dxc_v1" in response.json()["detail"]


def test_a_budget_overrun_is_refused_with_409_naming_the_model(client, monkeypatch):
    monkeypatch.setattr(app.main.settings, "eval_daily_budgets", {CHAT: 3, JUDGE: 400})

    response = client.post(URL, json={"tags": ["smoke"], "dry_run": True}, headers=bearer())

    assert response.status_code == 409
    assert CHAT in response.json()["detail"]


@pytest.mark.parametrize("body", [
    {"tags": ["nope-secret-tag"]},
    {"case_ids": ["nope-secret-id"]},
    {"limit": 0},
    {"top_k": 21},
    {"unknown": "x"},
    {"note": "x" * 201},
])
def test_invalid_requests_answer_400_without_echoing_input(client, fake_store, body):
    response = client.post(URL, json=body, headers=bearer())

    assert response.status_code == 400
    assert "secret" not in response.text
    assert "x" * 50 not in response.text
    assert fake_store.runs == {}


def test_a_body_that_is_not_json_answers_400(client):
    response = client.post(URL, content=b"{not json", headers={**bearer(), "Content-Type": "application/json"})

    assert response.status_code == 400


def test_missing_storage_answers_503(client, fake_store):
    fake_store.is_ready = False

    assert client.post(URL, json={"tags": ["smoke"]}, headers=bearer()).status_code == 503
    assert client.get(URL, headers=bearer()).status_code == 503


def test_without_deepeval_a_start_answers_503_and_the_list_says_runs_are_off(client, monkeypatch):
    monkeypatch.setattr("app.evaluation.runner.deepeval_metrics.deepeval_installed", lambda: False)
    monkeypatch.setattr(app.main, "deepeval_installed", lambda: False)

    start = client.post(URL, json={"tags": ["smoke"]}, headers=bearer())
    listing = client.get(URL, headers=bearer())

    assert start.status_code == 503
    assert "python -m app.evaluation" in start.json()["detail"]
    assert listing.json()["runs_enabled"] is False


# --- The run list and details -------------------------------------------------------------------


def test_the_list_has_runs_progress_dataset_and_budget(client, fake_store):
    for _ in range(25):
        seeded_run(fake_store)
    active = seeded_run(fake_store, status="running", case_ids=["who-is-kai", "rates"])
    fake_store.add_result(active, {"case_id": "who-is-kai", "position": 0}, {CHAT: 1})

    body = client.get(URL, headers=bearer()).json()

    assert len(body["runs"]) == 20
    assert body["active_run_id"] == active
    assert body["active_progress"] == {"done": 1, "total": 2}
    assert body["dataset"]["name"] == "kai-profile" and body["dataset"]["case_count"] == 31
    assert body["runs_enabled"] is True
    assert body["budget"][CHAT] == {"used": 1, "limit": 100}
    assert body["defaults"]["metrics"] == ["faithfulness", "contextual_recall"]


def test_openrouters_free_models_have_a_budget_once_their_key_is_set(client, fake_store, monkeypatch):
    seeded_run(fake_store, requests={CHAT: 2, "openrouter:free": 5})
    before = client.get(URL, headers=bearer()).json()["budget"]
    monkeypatch.setattr(app.main.settings, "openrouter_api_key", "openrouter-key")

    response = client.get(URL, headers=bearer())  # reading from OpenRouter would fail the test

    assert before == {CHAT: {"used": 2, "limit": 100}, JUDGE: {"used": 0, "limit": 400}}
    assert response.json()["budget"] == {**before, "openrouter:free": {"used": 5, "limit": 45}}
    assert "openrouter-key" not in response.text


def test_runs_from_before_the_model_list_are_returned_as_stored(client, fake_store):
    old = seeded_run(fake_store)
    fake_store.add_result(old, {"case_id": "rates", "position": 0, "status": "not_evaluated",
                                "reason": "model unavailable (extractive answer)"}, {CHAT: 1})

    listed = client.get(URL, headers=bearer()).json()["runs"][0]
    detail = client.get(f"{URL}/{old}", headers=bearer()).json()

    assert listed["config"] == detail["config"] == {"chat_model": CHAT}
    assert detail["results"][0]["reason"] == "model unavailable (extractive answer)"


def test_the_list_limit_is_capped_at_100(client, fake_store):
    for _ in range(105):
        seeded_run(fake_store)

    assert len(client.get(f"{URL}?limit=500", headers=bearer()).json()["runs"]) == 100
    assert len(client.get(f"{URL}?limit=abc", headers=bearer()).json()["runs"]) == 20


def test_a_stale_running_run_is_listed_as_interrupted(client, fake_store):
    run_id = seeded_run(fake_store, status="running")
    fake_store.runs[run_id]["heartbeat_at"] = (utc_now() - timedelta(minutes=15)).isoformat()

    body = client.get(URL, headers=bearer()).json()

    assert body["runs"][0]["status"] == "interrupted"
    assert body["active_run_id"] is None


def test_run_detail_returns_results_in_order(client, fake_store):
    run_id = seeded_run(fake_store)
    fake_store.add_result(run_id, {"case_id": "b", "position": 1}, {})
    fake_store.add_result(run_id, {"case_id": "a", "position": 0}, {})

    body = client.get(f"{URL}/{run_id}", headers=bearer()).json()

    assert [r["case_id"] for r in body["results"]] == ["a", "b"]
    assert body["thresholds"] == {"faithfulness": 0.8}


@pytest.mark.parametrize("run_id", [str(uuid.uuid4()), "not-a-uuid", "1;drop"])
def test_unknown_or_malformed_run_ids_answer_404(client, run_id):
    assert client.get(f"{URL}/{run_id}", headers=bearer()).status_code == 404


def test_no_response_contains_a_placeholder_key(client, fake_store):
    run_id = seeded_run(fake_store)
    bodies = [
        client.get(URL, headers=bearer()).text,
        client.get(f"{URL}/{run_id}", headers=bearer()).text,
        client.post(URL, json={"dry_run": True}, headers=bearer()).text,
        client.post(URL, json={"tags": ["smoke"]}, headers=bearer()).text,
    ]
    secrets = [PLACEHOLDER_SETTINGS[k] for k in ("OPENAI_API_KEY", "SUPABASE_SERVICE_ROLE_KEY", "SUPABASE_ANON_KEY")]
    for body in bodies:
        assert not any(secret in body for secret in secrets + [ADMIN_TOKEN])
