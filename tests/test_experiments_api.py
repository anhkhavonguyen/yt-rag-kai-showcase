"""The experiment API: access, definitions, drafts, batches, refusals, and what each answer contains."""

import asyncio
import logging
import subprocess
import sys
import time
import uuid
from collections import Counter
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import app.main
from app.core import admin_session
from app.evaluation import runner as evaluation
from app.evaluation.manager import EvaluationManager
from app.experiments import routes
from app.experiments.parameters import TEMPLATES
from app.experiments.runner import Lab
from app.services.chat import ChatService
from app.services.llm import openai_compatible, openrouter
from app.services.llm.openrouter import FreeRequests
from test_evaluation_runner import CHAT, JUDGE, no_model_requests, seed_defaults
from test_experiment_runner import create_experiment, next_day, run_batch

ADMIN_TOKEN = "experiments-admin-token"
URL = "/admin/api/experiments"


@pytest.fixture(autouse=True)
def lab(monkeypatch, rag, fake_db, fake_store, fake_experiments):
    """Fake pipeline, stores and budgets, and a manager that records batches without running them."""
    seed_defaults(fake_db)
    fake_db.search_results = [{"chunk_id": chunk_id, "text": chunk["text"], "source": "s.md", "similarity": 0.5}
                              for chunk_id, chunk in fake_db.stored.items()]
    monkeypatch.setattr(evaluation, "current_commit", lambda: "abc1234")
    monkeypatch.setattr(app.main, "evaluation_store", fake_store)
    monkeypatch.setattr(app.main, "experiment_store", fake_experiments)
    monkeypatch.setattr(app.main, "evaluation_manager", EvaluationManager())
    monkeypatch.setattr(app.main.settings, "eval_daily_budgets", {CHAT: 10, JUDGE: 400})
    monkeypatch.setattr(app.main.settings, "eval_request_interval_seconds", 0.0)
    monkeypatch.setattr(app.main.settings, "seed_token", ADMIN_TOKEN)

    async def not_now(self, track=None):
        return "completed"

    monkeypatch.setattr(routes.Batch, "run", not_now)
    return Lab(fake_experiments, fake_store, rag, app.main.settings)


@pytest.fixture
def executed(monkeypatch, lab):
    """An experiment on two cases, with its only batch evaluated."""
    experiment = create_experiment(lab.experiments, selection={"case_ids": ["who-is-kai", "dxc-project"]})
    monkeypatch.setattr(routes.Batch, "run", REAL_RUN)
    run_batch(lab, experiment)
    return lab.experiments.get(experiment["id"])


REAL_RUN = routes.Batch.run


def bearer(token=ADMIN_TOKEN):
    return {"Authorization": f"Bearer {token}"}


def session_cookie():
    return {"Cookie": f"{admin_session.COOKIE_NAME}={admin_session.issue(ADMIN_TOKEN, time.time() - 60)}"}


def body(**overrides):
    [template] = TEMPLATES
    fields = ("name", "hypothesis", "metrics", "configurations", "baseline_key")
    return {**{field: template[field] for field in fields}, "selection": {"tags": ["smoke"]}, **overrides}


# --- Access ------------------------------------------------------------------------------------


REQUESTS = [("GET", ""), ("POST", ""), ("GET", "/{id}"), ("PATCH", "/{id}"), ("DELETE", "/{id}"),
            ("POST", "/{id}/batches"), ("GET", "/{id}/cases/rates")]


@pytest.mark.parametrize("method, path", REQUESTS)
def test_visitors_are_refused(client, method, path):
    assert client.request(method, URL + path.format(id=uuid.uuid4()), json={}).status_code == 401


def test_a_session_reads_without_an_origin_but_changes_only_from_this_site(client):
    assert client.get(URL, headers=session_cookie()).status_code == 200
    elsewhere = {**session_cookie(), "Origin": "https://evil.example"}
    assert client.post(URL, json=body(), headers=elsewhere).status_code == 401
    assert client.post(URL, json=body(), headers=session_cookie()).status_code == 401
    assert client.post(URL, json=body(), headers={**session_cookie(), "Origin": "http://testserver"}).status_code == 201


@pytest.mark.parametrize("method, path", [request for request in REQUESTS if request[0] != "GET"])
def test_production_without_a_token_refuses_every_change(client, monkeypatch, lab, method, path):
    experiment = create_experiment(lab.experiments)
    monkeypatch.setattr(app.main.settings, "seed_token", "")
    monkeypatch.setattr(app.main.settings, "environment", "production")

    assert client.request(method, URL + path.format(id=experiment["id"]), json=body()).status_code == 403
    assert lab.experiments.list() == [experiment] and lab.evaluations.runs == {}


# --- The list ---------------------------------------------------------------------------------------


def test_the_list_holds_what_the_page_needs(client, lab):
    create_experiment(lab.experiments, name="First")
    create_experiment(lab.experiments, name="Second")

    found = client.get(URL, headers=bearer()).json()

    assert [(row["number"], row["name"], row["status"], row["case_count"]) for row in found["experiments"]] == [
        (2, "Second", "draft", 6), (1, "First", "draft", 6)]
    assert [parameter["key"] for parameter in found["parameters"]] == ["top_k", "max_context_blocks"]
    assert found["templates"][0]["label"] == "Retrieval optimization"
    assert len(found["dataset"]["cases"]) == 31 and "smoke" in found["dataset"]["tags"]
    assert found["budget"] == {CHAT: {"used": 0, "limit": 10}, JUDGE: {"used": 0, "limit": 400}}
    assert found["busy"] is False and found["active_run"] is None


def test_the_list_reports_the_active_run(client, lab):
    lab.evaluations.create_run({"id": "busy", "status": "running", "trigger": "cli", "case_ids": ["a", "b"],
                                "experiment_id": "e1", "configuration_key": "B", "experiment_batch": 2})

    found = client.get(URL, headers=bearer()).json()

    assert found["busy"] is True
    assert found["active_run"] == {"id": "busy", "experiment_id": "e1", "configuration_key": "B", "batch": 2,
                                   "done": 0, "total": 2}


# --- Drafts -------------------------------------------------------------------------------------------


def test_create_stores_a_draft_without_a_model_request(client, lab, fake_chat, fake_embedding):
    response = client.post(URL, json=body(), headers=bearer())

    assert response.status_code == 201
    created = response.json()
    assert created["experiment"]["number"] == 1 and created["experiment"]["status"] == "draft"
    assert created["cases_total"] == created["cases_unfinished"] == 6
    assert created["comparison"] is None and created["runs"] == [] and created["design_warnings"] == []
    assert no_model_requests(fake_chat, fake_embedding)
    assert lab.evaluations.runs == {}


def test_configurations_that_may_not_differ_are_created_with_a_warning(client):
    configurations = [{"key": key, "params": {"top_k": top_k}} for key, top_k in (("A", 4), ("B", 6))]

    response = client.post(URL, json=body(configurations=configurations), headers=bearer())

    assert response.status_code == 201
    assert "same passages" in response.json()["design_warnings"][0]


@pytest.mark.parametrize("change, named", [
    ({"name": None}, "name"),
    ({"name": " "}, "name"),
    ({"metrics": "SECRET"}, "metrics"),
    ({"baseline_key": "<SECRET>"}, "baseline_key"),
    ({"configurations": [{"key": "A", "params": {"top_k": "SECRET"}}]}, "configurations"),
    ({"configurations": [{"key": "A", "params": {"<SECRET>": 1}}]}, "configurations"),
    ({"selection": {"tags": ["<SECRET>"]}}, "selection"),
    ({"configurations": body()["configurations"][:1]}, "2 to 5 configurations"),
    ({"configurations": [{"key": "A"}, {"key": "B", "params": {"chunk_size": 200}}]}, "chunk_size"),
    ({"SECRET": 1}, "Unknown field"),
])
def test_an_invalid_definition_is_a_400_that_names_the_problem(client, lab, change, named):
    response = client.post(URL, json=body(**change), headers=bearer())

    assert response.status_code == 400
    assert named in response.json()["detail"] and "SECRET" not in response.text
    assert lab.experiments.list() == []


def test_a_body_that_is_not_json_is_a_400(client):
    response = client.post(URL, content=b"SECRET", headers=bearer())

    assert response.status_code == 400 and "SECRET" not in response.text


def test_a_draft_can_be_edited_and_deleted(client, lab):
    experiment = create_experiment(lab.experiments)
    path = f"{URL}/{experiment['id']}"

    response = client.patch(path, json={"name": "Renamed", "selection": {"case_ids": ["rates"]},
                                        "metrics": ["faithfulness"]}, headers=bearer())

    assert response.status_code == 200
    stored = lab.experiments.get(experiment["id"])
    assert response.json()["experiment"] == stored
    assert (stored["name"], stored["case_ids"], stored["metrics"]) == ("Renamed", ["rates"], ["faithfulness"])
    assert stored["configurations"] == experiment["configurations"]  # not sent, so unchanged
    assert client.delete(path, headers=bearer()).status_code == 204
    assert client.get(path, headers=bearer()).status_code == 404


def test_an_invalid_edit_changes_nothing(client, lab):
    experiment = create_experiment(lab.experiments)

    response = client.patch(f"{URL}/{experiment['id']}", json={"name": "New", "baseline_key": "Z"}, headers=bearer())

    assert response.status_code == 400
    assert lab.experiments.get(experiment["id"]) == experiment


def test_after_the_first_batch_only_texts_and_archiving_change(client, lab, executed):
    path = f"{URL}/{executed['id']}"

    for change in ({"configurations": body()["configurations"]}, {"baseline_key": "B"}, {"metrics": ["faithfulness"]},
                   {"selection": {}}, {"name": "New", "baseline_key": "B"}):
        response = client.patch(path, json=change, headers=bearer())
        assert response.status_code == 409 and "already started" in response.json()["detail"]
    assert client.delete(path, headers=bearer()).status_code == 409
    assert lab.experiments.get(executed["id"]) == executed

    response = client.patch(path, json={"conclusion": " Keep A. ", "archived": True}, headers=bearer())
    stored = lab.experiments.get(executed["id"])
    assert response.status_code == 200 and stored["conclusion"] == "Keep A." and stored["archived_at"]
    client.patch(path, json={"archived": False}, headers=bearer())
    assert lab.experiments.get(executed["id"])["archived_at"] is None
    assert len(lab.experiments.runs(executed["id"])) == 3


# --- Batches ---------------------------------------------------------------------------------------------


def start(client, experiment, **payload):
    return client.post(f"{URL}/{experiment['id']}/batches", json=payload, headers=bearer())


def test_a_dry_run_returns_the_plan_and_creates_nothing(client, lab, fake_chat, fake_embedding):
    experiment = create_experiment(lab.experiments)

    response = start(client, experiment, dry_run=True)

    plan = response.json()
    assert response.status_code == 200
    assert plan["case_count"] == 3 and plan["cases_left"] == 3
    assert [run["configuration_key"] for run in plan["runs"]] == ["A", "B", "C"]
    # Each of the first three smoke cases is answerable: 3 x 3 x (1 chat, 1 embedding, 7 judge).
    assert plan["estimate"]["by_role"] == {"chat": 9, "embedding": 9, "judge": 63}
    assert lab.evaluations.runs == {} and lab.experiments.get(experiment["id"]) == experiment
    assert no_model_requests(fake_chat, fake_embedding)


def test_a_start_answers_202_with_the_first_run(client, lab):
    experiment = create_experiment(lab.experiments)

    response = start(client, experiment, max_cases=1)

    assert response.status_code == 202 and response.json()["case_count"] == 1
    [run] = lab.experiments.runs(experiment["id"])
    assert run["id"] == response.json()["run_id"] and run["trigger"] == "admin"
    assert lab.experiments.get(experiment["id"])["status"] == "active"


def test_an_active_run_a_finished_experiment_and_a_used_up_budget_are_409(client, lab, executed):
    assert start(client, executed).status_code == 409  # finished
    waiting = create_experiment(lab.experiments)
    lab.evaluations.create_run({"id": "spent", "status": "completed", "trigger": "cli", "requests": {CHAT: 9}})
    response = start(client, waiting)
    assert response.status_code == 409 and "resets at" in response.json()["detail"]
    next_day(lab)
    lab.evaluations.create_run({"id": "busy", "status": "running", "trigger": "cli"})
    assert start(client, waiting).status_code == 409
    assert lab.experiments.runs(waiting["id"]) == []


def test_a_changed_controlled_variable_is_409_by_name(client, lab, fake_db):
    experiment = create_experiment(lab.experiments)
    start(client, experiment, max_cases=1)
    next(iter(lab.evaluations.runs.values()))["status"] = "completed"
    fake_db.stored["kai_overview_v1#1"]["text"] = "Edited."

    response = start(client, experiment, dry_run=True)

    assert response.status_code == 409 and "knowledge base" in response.json()["detail"]


@pytest.mark.parametrize("payload", [{"max_cases": 0}, {"max_cases": "SECRET"}, {"extra": "SECRET"}])
def test_an_invalid_batch_request_is_400(client, lab, payload):
    response = start(client, create_experiment(lab.experiments), **payload)

    assert response.status_code == 400 and "SECRET" not in response.text


# --- Missing pieces ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("method, path", REQUESTS)
def test_missing_storage_is_503_and_names_the_script(client, lab, method, path):
    lab.experiments.is_ready = False
    payload = body() if (method, path) == ("POST", "") else {}

    response = client.request(method, URL + path.format(id=uuid.uuid4()), json=payload, headers=bearer())

    assert response.status_code == 503 and "sql/experiment_schema.sql" in response.json()["detail"]


def test_missing_deepeval_is_503_and_names_the_command(client, lab, monkeypatch):
    experiment = create_experiment(lab.experiments)
    monkeypatch.setattr(evaluation.deepeval_metrics, "deepeval_installed", lambda: False)

    response = start(client, experiment)

    assert response.status_code == 503 and "python -m app.experiments" in response.json()["detail"]
    assert start(client, experiment, dry_run=True).status_code == 200
    assert client.get(URL, headers=bearer()).json()["runs_enabled"] is False


@pytest.mark.parametrize("experiment_id", ["not-a-uuid", str(uuid.uuid4())])
@pytest.mark.parametrize("method, path", [request for request in REQUESTS if "{id}" in request[1]])
def test_unknown_experiments_are_404(client, method, path, experiment_id):
    response = client.request(method, URL + path.format(id=experiment_id), json={}, headers=bearer())

    assert response.status_code == 404 and response.json() == {"detail": "No such experiment"}


# --- Results --------------------------------------------------------------------------------------------------


def test_the_detail_compares_without_answer_or_passage_texts(client, executed, fake_db):
    response = client.get(f"{URL}/{executed['id']}", headers=bearer())

    found = response.json()
    assert response.status_code == 200
    assert found["experiment"]["status"] == "completed" and found["cases_unfinished"] == 0
    assert found["comparison"]["cases_compared"] == 2
    assert [row["passages_mean"] for row in found["comparison"]["configurations"]] == [4, 6, 8]
    assert [(run["configuration_key"], run["batch"], run["commit"]) for run in found["runs"]] == [
        ("A", 1, "abc1234"), ("B", 1, "abc1234"), ("C", 1, "abc1234")]
    assert found["questions"]["who-is-kai"]
    assert "Answer." not in response.text
    assert not any(chunk["text"][:40] in response.text for chunk in fake_db.stored.values())


def test_a_case_shows_every_configuration_in_full(client, executed):
    response = client.get(f"{URL}/{executed['id']}/cases/who-is-kai", headers=bearer())

    found = response.json()
    assert [(c["key"], c["is_baseline"], len(c["result"]["passages"])) for c in found["configurations"]] == [
        ("A", True, 4), ("B", False, 6), ("C", False, 8)]
    result = found["configurations"][0]["result"]
    assert result["answer"] and result["passages"][0]["text"] and result["expected_answer"]


def test_a_case_outside_the_experiment_is_404(client, executed):
    assert client.get(f"{URL}/{executed['id']}/cases/rates", headers=bearer()).status_code == 404


def test_the_ordinary_history_leaves_experiment_runs_out(client, executed):
    assert client.get("/admin/api/evaluations", headers=bearer()).json()["runs"] == []


# --- The rest of the app -----------------------------------------------------------------------------------------


def test_the_app_still_starts_without_importing_deepeval():
    code = "import sys, app.main, app.experiments.report; sys.exit('deepeval' in sys.modules)"

    assert subprocess.run([sys.executable, "-c", code], timeout=120).returncode == 0


def test_answer_keeps_its_public_schema(client):
    schema = client.get("/openapi.json").json()

    assert set(schema["components"]["schemas"]["AnswerRequest"]["properties"]) == {"query", "top_k"}
    assert not any("experiments" in path for path in schema["paths"])


def test_a_batch_started_from_the_page_runs_to_the_end(lab, monkeypatch):
    """Start through the manager with the real sequence, on the scripted backend."""
    from test_evaluation_runner import FakeBackend

    monkeypatch.setattr(routes.Batch, "run", REAL_RUN)
    experiment = create_experiment(lab.experiments, selection={"case_ids": ["rates"]})

    async def scenario():
        manager = app.main.evaluation_manager

        async def begin():
            prepared = await routes.prepare_batch(lab, experiment["id"])
            return await routes.Batch(lab, prepared, trigger="admin", backend=FakeBackend()).begin()

        await manager.start_sequence(begin, store=lab.evaluations)
        return await manager.wait()

    assert asyncio.run(scenario()) == "completed"
    assert lab.experiments.get(experiment["id"])["status"] == "completed"


# --- Choosing models ---------------------------------------------------------------------------------


GEMMA = "gemma-4-31b"


@pytest.fixture
def openrouter_key(monkeypatch):
    monkeypatch.setattr(app.main.settings, "openrouter_api_key", "KEY-SECRET-123")


def with_model(model):
    return body(configurations=[{"key": "A", "params": {}}, {"key": "B", "params": {"model": model}}])


def test_the_list_offers_every_model_and_says_why_one_cant_be_used(client):
    found = client.get(URL, headers=bearer()).json()

    [parameter] = found["choices"]
    assert parameter["key"] == "model" and parameter["default"] == "default"
    choices = {choice["value"]: choice for choice in parameter["choices"]}
    assert choices["default"] == {"value": "default", "label": f"{CHAT} (configured)", "available": True, "reason": None}
    assert choices[GEMMA]["available"] is False and "OPENROUTER_API_KEY" in choices[GEMMA]["reason"]
    template = found["templates"][1]
    assert template["key"] == "model-comparison" and template["configurations"] == []
    assert "second available model" in template["note"]


def test_with_a_key_the_list_offers_free_models_their_template_and_their_quota(client, openrouter_key):
    response = client.get(URL, headers=bearer())  # reading from OpenRouter would fail the test

    found = response.json()
    assert [c["params"].get("model") for c in found["templates"][1]["configurations"]] == [
        None, GEMMA, "nemotron-3.5-super-vl"]
    assert found["budget"]["openrouter:free"] == {"used": 0, "limit": 45}
    assert found["budget_resets"]["openrouter:free"].endswith("T00:00:00+00:00")
    assert found["budget_resets"][CHAT] == found["budget_resets_at"]
    assert "KEY-SECRET" not in response.text


def test_an_experiment_with_a_model_is_stored_as_a_draft_and_starts_nothing(client, lab, openrouter_key, fake_chat,
                                                                            fake_embedding):
    created = client.post(URL, json=with_model(GEMMA), headers=bearer())

    assert created.status_code == 201
    found = created.json()
    assert found["experiment"]["configurations"][1]["params"] == {"top_k": 6, "max_context_blocks": 4, "model": GEMMA}
    assert found["models"]["B"]["model"] == "google/gemma-4-31b-it:free"
    assert found["experiment"]["status"] == "draft" and found["runs"] == []
    assert lab.evaluations.runs == {} and no_model_requests(fake_chat, fake_embedding)


@pytest.mark.parametrize("model, detail", [
    ("llama-4-scout", "configuration B: Llama 4 Scout (OpenRouter) needs credits"),
    ("secret-model", "configuration B: model must be one of default"),
    ("SECRET model", "Invalid or missing: configurations"),
    ({"SECRET": 1}, "Invalid or missing: configurations"),
])
def test_a_model_that_cant_be_used_is_refused(client, openrouter_key, model, detail):
    response = client.post(URL, json=with_model(model), headers=bearer())

    assert response.status_code == 400 and detail in response.json()["detail"]
    assert "secret" not in response.text.lower()


def test_a_draft_can_be_changed_to_another_model(client, lab, openrouter_key):
    experiment = create_experiment(lab.experiments)

    changed = client.patch(f"{URL}/{experiment['id']}", headers=bearer(),
                           json={"configurations": with_model(GEMMA)["configurations"], "baseline_key": "A"})

    assert changed.status_code == 200
    assert lab.experiments.get(experiment["id"])["configurations"][1]["params"]["model"] == GEMMA


def test_a_batch_can_be_planned_with_reasons(client, lab):
    path = f"{URL}/{create_experiment(lab.experiments)['id']}/batches"

    plans = [client.post(path, json={"dry_run": True, "max_cases": 1, **options}, headers=bearer()).json()
             for options in ({}, {"include_reason": True})]

    assert [plan["include_reason"] for plan in plans] == [False, True]
    assert [plan["estimate"]["by_role"]["judge"] for plan in plans] == [21, 33]
    started = client.post(path, json={"max_cases": 1, "include_reason": True}, headers=bearer())
    assert started.status_code == 202 and started.json()["include_reason"] is True


# --- Everything together --------------------------------------------------------------------------------


class HostOverloaded(Exception):
    status_code = 503


def completion(model, tokens):
    return SimpleNamespace(
        model=model, usage=SimpleNamespace(prompt_tokens=tokens[0], completion_tokens=tokens[1]),
        choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(
            content=f"{model} says Kai leads a team. [kai_overview_v1#1]", tool_calls=None))])


def test_two_models_from_the_draft_to_the_comparison(lab, monkeypatch, recorder, caplog, openrouter_key):
    """The API, planner, runner, pipeline, chat layer, budgets, stores and traces are real.

    Only the ends are fakes: both providers, the judge, the search and the database.
    Gemma's host fails once, so its retry has to show up in the results, the budget and the trace.
    """
    from test_evaluation_runner import FakeBackend

    flash, gemma, free = "gemini-3.5-flash", "google/gemma-4-31b-it:free", "openrouter:free"
    sent, slept, host_errors = Counter(), [], [HostOverloaded("PROVIDER-SECRET")]

    def configured(**request):
        sent[request["model"]] += 1
        return completion(request["model"], (800, 60))

    async def listed(**request):
        sent[request["model"]] += 1
        if host_errors:
            raise host_errors.pop()
        return completion(request["model"], (900, 80))

    async def sleep(seconds):
        slept.append(seconds)

    async def left_today(key):
        return FreeRequests(used=sent[gemma], limit=50, remaining=50 - sent[gemma])

    async def no_problem(spec):
        return None

    async def nothing(*args, **kwargs):
        return None

    for name, value in {"openai_base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
                        "openai_chat_model": flash, "eval_daily_budgets": {flash: 10, JUDGE: 400}}.items():
        monkeypatch.setattr(app.main.settings, name, value)
    chat = ChatService()
    chat.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=configured)))
    monkeypatch.setattr(lab.rag, "chat_service", chat)
    monkeypatch.setattr(openai_compatible, "AsyncOpenAI", lambda **options: SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=listed))))
    monkeypatch.setattr(openai_compatible, "asyncio", SimpleNamespace(
        wait_for=asyncio.wait_for, get_running_loop=asyncio.get_running_loop, sleep=sleep))
    monkeypatch.setattr(openrouter, "free_requests", left_today)
    monkeypatch.setattr(openrouter, "model_problem", no_problem)
    monkeypatch.setattr(evaluation, "deepeval_backend", FakeBackend)
    monkeypatch.setattr(routes.Batch, "run", REAL_RUN)
    for name in ("connect", "initialize_schema", "disconnect"):
        monkeypatch.setattr(app.main.db, name, nothing)
    caplog.set_level(logging.INFO)

    # As a context manager, so that the batch goes on in the background after its request.
    with TestClient(app.main.app, headers=bearer()) as client:
        cases = ["who-is-kai", "dxc-project"]
        draft = client.post(URL, json={**with_model(GEMMA), "selection": {"case_ids": cases}}).json()
        path = f"{URL}/{draft['experiment']['id']}"

        plan = client.post(f"{path}/batches", json={"dry_run": True}).json()
        assert plan["estimate"]["requests"] == {flash: 2, "test-embed-model": 4, JUDGE: 28, free: 2}
        assert not sent and lab.evaluations.runs == {}

        assert client.post(f"{path}/batches", json={}).status_code == 202
        assert client.portal.call(app.main.evaluation_manager.wait) == "completed"

        detail = client.get(path)
        case = client.get(f"{path}/cases/dxc-project")
        listing = client.get(URL)
        again = client.post(f"{path}/batches", json={})

    # Results: each configuration has every case, answered by its own model, from the same passages.
    report = detail.json()
    assert report["experiment"]["status"] == "completed" and again.status_code == 409
    runs = {run["configuration_key"]: run for run in lab.experiments.runs(draft["experiment"]["id"])}
    results = {key: lab.evaluations.results[run["id"]] for key, run in runs.items()}
    assert {key: run["config"]["answer_model"]["model"] for key, run in runs.items()} == {"A": flash, "B": gemma}
    compared = {row["key"]: row for row in report["comparison"]["configurations"]}
    for key, model, tokens in (("A", flash, (800, 60)), ("B", gemma, (900, 80))):
        assert [row["case_id"] for row in results[key]] == [row["case_id"] for row in results["A"]]
        assert {row["case_id"] for row in results[key]} == set(cases)
        assert all(row["passed"] and row["answer"].startswith(f"{model} says") for row in results[key])
        assert (compared[key]["answer_tokens"]["input"], compared[key]["answer_tokens"]["output"]) == tokens
    assert report["comparison"]["cases_compared"] == 2
    assert [c["key"] for c in case.json()["configurations"]] == ["A", "B"]

    # Budgets: what was sent, the runs' records and the lab's count agree. The retry is one of them.
    assert sent == {flash: 2, gemma: 3} and slept == [20]
    assert (runs["A"]["requests"][flash], runs["B"]["requests"][free]) == (2, 3)
    budget = listing.json()["budget"]
    assert {quota: budget[quota]["used"] for quota in (flash, free, JUDGE)} == {flash: 2, free: 3, JUDGE: 28}

    # Traces: one per answer, and one span for each request that was sent.
    assert [root["name"] for root in recorder.roots()] == ["evaluation_case"] * 4
    asked = Counter((span["provider"], span["model"]) for span in recorder.of_kind("llm"))
    assert asked == {("google", flash): 2, ("openrouter", gemma): 3}
    answers = [span for span in recorder.spans if span["name"] == "answer_question"]
    assert Counter((a["metadata"]["model_key"], a["metadata"]["retries"]) for a in answers) == {
        ("default", 0): 2, (GEMMA, 0): 1, (GEMMA, 1): 1}
    [failed] = [span for span in recorder.of_kind("llm") if span["error"]]
    assert failed["error"] == {"type": "HostOverloaded", "http_status": 503}

    # Nothing private anywhere.
    everything = "".join([detail.text, case.text, listing.text, recorder.dump(), caplog.text])
    assert "KEY-SECRET" not in everything and "PROVIDER-SECRET" not in everything
    for row in results["A"]:
        assert row["question"] not in caplog.text and row["answer"] not in caplog.text
