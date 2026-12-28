"""The experiment API: access, definitions, drafts, batches, refusals, and what each answer contains."""

import asyncio
import subprocess
import sys
import time
import uuid

import pytest

import app.main
from app.core import admin_session
from app.evaluation import runner as evaluation
from app.evaluation.manager import EvaluationManager
from app.experiments import routes
from app.experiments.parameters import TEMPLATES
from app.experiments.runner import Lab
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
