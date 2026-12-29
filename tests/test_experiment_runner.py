"""Experiment batches: linked runs, controlled variables, resuming and completing.

The real RAG pipeline and evaluation runner work on the conftest fakes; a
scripted metric backend stands in for DeepEval.
"""

import asyncio
import uuid
from types import SimpleNamespace

import pytest

from app.core.config import get_settings
from app.evaluation import runner as evaluation
from app.evaluation.dataset import load_dataset
from app.evaluation.judge import JudgeRateLimited
from app.experiments import runner
from app.experiments.definition import build
from app.experiments.parameters import TEMPLATES, all_parameters
from app.experiments.report import report
from app.experiments.runner import Batch, Lab, prepare_batch
from app.services.chat import chat_service
from app.services.llm.openrouter import CheckFailed, FreeRequests
from test_evaluation_runner import (  # noqa: F401 - openrouter_api is a fixture
    CHAT,
    FREE,
    JUDGE,
    FakeBackend,
    ScriptedChat,
    eval_settings,
    no_model_requests,
    openrouter_api,
    refused,
    seed_defaults,
)

DATASET = load_dataset()
SMOKE = [case.id for case in DATASET.cases if "smoke" in case.tags]


def daily_budget(**overrides):
    """The production budgets, for the test models."""
    return eval_settings(**{"eval_daily_budgets": {CHAT: 10, JUDGE: 400}, **overrides})


def create_experiment(store, **overrides):
    [template] = TEMPLATES
    return store.create({"id": str(uuid.uuid4()),
                         **build({**template, "selection": {"tags": ["smoke"]}, **overrides}, DATASET)})


@pytest.fixture
def pipeline(rag, fake_db, monkeypatch):
    """Ten one-chunk documents, so every configuration can be given its full number of passages."""
    # Asking git takes over 0.1 s for each check of each run; tests/test_evaluation_runner.py covers it.
    monkeypatch.setattr(evaluation, "current_commit", lambda: "abc1234")
    seed_defaults(fake_db)
    fake_db.search_results = [{"chunk_id": chunk_id, "text": chunk["text"], "source": "s.md", "similarity": 0.5}
                              for chunk_id, chunk in fake_db.stored.items()]
    assert len(fake_db.search_results) == 10
    return rag


@pytest.fixture
def lab(pipeline, fake_store, fake_experiments):
    return Lab(fake_experiments, fake_store, pipeline, daily_budget())


def with_settings(lab, **overrides):
    return Lab(lab.experiments, lab.evaluations, lab.rag, daily_budget(**overrides))


def next_day(lab):
    """Move every stored run to an earlier quota day, so today's budgets are unused."""
    for run in lab.evaluations.runs.values():
        run["started_at"] = "2026-01-01T00:00:00+00:00"


def run_batch(lab, experiment, backend=None, **options):
    async def scenario():
        prepared = await prepare_batch(lab, experiment["id"], **options)
        batch = await Batch(lab, prepared, trigger="admin", backend=backend or FakeBackend()).begin()
        return batch, await batch.run()
    return asyncio.run(scenario())


def prepare(lab, experiment, **options):
    return asyncio.run(prepare_batch(lab, experiment["id"], **options))


def pairs(lab, experiment):
    """Every evaluated (configuration, case), with repeats."""
    return [(run["configuration_key"], result["case_id"]) for run in lab.experiments.runs(experiment["id"])
            for result in lab.evaluations.results[run["id"]] if result["status"] == "evaluated"]


class BackendPerRun(FakeBackend):
    """Uses the next script for each run."""

    def __init__(self, *scripts):
        super().__init__()
        self.scripts = list(scripts)

    def load(self):
        self.script = self.scripts.pop(0) if self.scripts else {}


# --- One batch ------------------------------------------------------------------------------


def test_a_batch_stores_one_linked_run_per_configuration(lab):
    experiment = create_experiment(lab.experiments)

    batch, outcome = run_batch(lab, experiment)

    runs = lab.experiments.runs(experiment["id"])
    assert outcome == "completed" and batch.stopped is None
    assert [(run["configuration_key"], run["experiment_batch"], run["status"]) for run in runs] == [
        ("A", 1, "completed"), ("B", 1, "completed"), ("C", 1, "completed")]
    assert all(run["case_ids"] == SMOKE[:3] for run in runs)
    assert runs[1]["note"] == "Experiment 001, configuration B, batch 1"
    assert lab.evaluations.list_runs() == []  # not in the ordinary history


def test_each_configuration_gives_the_model_its_own_number_of_passages(lab, fake_chat):
    run_batch(lab, create_experiment(lab.experiments), max_cases=1)

    assert [len(blocks) for _, blocks in fake_chat.calls] == [4, 6, 8]


def test_every_run_is_scored_on_the_experiments_metrics_without_reasons(lab):
    backend = FakeBackend()

    run_batch(lab, create_experiment(lab.experiments), backend, max_cases=1)

    four = ["faithfulness", "contextual_recall", "answer_relevancy", "contextual_precision"]
    assert [labels for _, labels in backend.asked] == [four] * 3
    assert backend.include_reason is False
    assert [run["requests"][JUDGE] for run in lab.evaluations.runs.values()] == [7, 7, 7]


def test_the_first_batch_freezes_the_controlled_variables(lab):
    experiment = create_experiment(lab.experiments)

    run_batch(lab, experiment)

    stored = lab.experiments.get(experiment["id"])
    assert stored["status"] == "active" and stored["started_at"]
    assert set(stored["controlled"]) == {*runner.CONTROLLED, "metrics", "thresholds"}
    assert stored["controlled"]["chat_model"] == CHAT
    assert stored["controlled"]["thresholds"]["faithfulness"] == 0.8


def test_planning_makes_no_model_request_and_stores_nothing(lab, fake_chat, fake_embedding):
    experiment = create_experiment(lab.experiments)

    plan = prepare(lab, experiment, dry_run=True).describe()

    assert plan["case_count"] == 3 and plan["estimate"]["by_role"]["chat"] == 9
    assert plan["budget"][CHAT] == {"used": 0, "limit": 10}
    assert no_model_requests(fake_chat, fake_embedding)
    assert lab.evaluations.runs == {} and lab.experiments.get(experiment["id"]) == experiment


def test_visitors_keep_four_passages_during_a_batch(lab, fake_chat):
    run_batch(lab, create_experiment(lab.experiments), max_cases=1)

    asyncio.run(lab.rag.answer_query("Who is Kai?", 6))

    assert len(fake_chat.calls[-1][1]) == 4


# --- Controlled variables ----------------------------------------------------------------------


def change_setting(name, value):
    return lambda lab, monkeypatch, fake_db: with_settings(lab, **{name: value})


def change_chat_model(lab, monkeypatch, fake_db):
    monkeypatch.setattr(lab.rag.chat_service, "model", "other-chat", raising=False)
    return with_settings(lab, eval_daily_budgets={"other-chat": 10, JUDGE: 400})


def change_prompt(lab, monkeypatch, fake_db):
    monkeypatch.setattr("app.services.chat.SYSTEM_PROMPT", "A different prompt")
    return lab


def change_library(lab, monkeypatch, fake_db):
    monkeypatch.setattr(evaluation, "deepeval_version", lambda: "99.0")
    return lab


def change_dataset(lab, monkeypatch, fake_db):
    from dataclasses import replace
    # The last case: not in the next batch, but part of the experiment.
    cases = tuple(replace(case, question="Edited?") if case.id == SMOKE[-1] else case for case in DATASET.cases)
    monkeypatch.setattr(runner, "load_dataset", lambda: replace(DATASET, cases=cases))
    return lab


def change_knowledge_base(lab, monkeypatch, fake_db):
    fake_db.stored["kai_overview_v1#1"]["text"] = "Edited."
    return lab


@pytest.mark.parametrize("change, name", [
    (change_chat_model, "chat model"),
    (change_setting("openai_embed_model", "other-embed"), "embedding model"),
    (change_setting("eval_judge_model", "other-judge"), "judge model"),
    (change_setting("temperature", 0.9), "temperature"),
    (change_prompt, "system prompt"),
    (change_library, "DeepEval version"),
    (change_dataset, "evaluation dataset"),
    (change_knowledge_base, "knowledge base"),
])
def test_a_changed_controlled_variable_blocks_the_next_batch_by_name(lab, monkeypatch, fake_db, fake_chat,
                                                                     fake_embedding, change, name):
    experiment = create_experiment(lab.experiments)
    run_batch(lab, experiment, max_cases=1)
    fake_chat.calls.clear()
    fake_embedding.embedded_texts.clear()
    changed = change(lab, monkeypatch, fake_db)

    with pytest.raises(runner.ControlledVariableChanged) as refusal:
        prepare(changed, experiment)

    message = str(refusal.value)
    assert name in message
    assert [other for other in runner.CONTROLLED.values() if other in message] == [name]
    assert no_model_requests(fake_chat, fake_embedding)
    assert len(lab.experiments.runs(experiment["id"])) == 3


def test_a_change_during_a_batch_stops_it_before_the_next_run(lab, fake_db, fake_chat):
    class EditsKnowledgeBase(FakeBackend):
        def load(self):
            fake_db.stored["kai_overview_v1#1"]["text"] = "Edited."

    experiment = create_experiment(lab.experiments)

    batch, outcome = run_batch(lab, experiment, EditsKnowledgeBase(), max_cases=1)

    assert outcome == "partial" and "knowledge base" in batch.stopped
    assert [run["configuration_key"] for run in lab.experiments.runs(experiment["id"])] == ["A"]
    assert len(fake_chat.calls) == 1


def test_a_threshold_changed_in_settings_does_not_affect_a_started_experiment(lab):
    experiment = create_experiment(lab.experiments)
    run_batch(lab, experiment, max_cases=1)

    run_batch(with_settings(lab, eval_threshold_faithfulness=0.95), experiment, max_cases=1)

    assert {run["thresholds"]["faithfulness"] for run in lab.experiments.runs(experiment["id"])} == {0.8}


def test_a_different_commit_does_not_block(lab, monkeypatch):
    experiment = create_experiment(lab.experiments)
    run_batch(lab, experiment, max_cases=1)
    monkeypatch.setattr(evaluation, "current_commit", lambda: "other")

    assert run_batch(lab, experiment, max_cases=1)[1] == "completed"


def test_a_server_without_deepeval_can_plan_but_not_run(lab, monkeypatch):
    experiment = create_experiment(lab.experiments)
    run_batch(lab, experiment, max_cases=1)
    monkeypatch.setattr(evaluation, "deepeval_version", lambda: "not installed")
    monkeypatch.setattr(evaluation.deepeval_metrics, "deepeval_installed", lambda: False)

    assert prepare(lab, experiment, dry_run=True).plan.number == 2
    with pytest.raises(evaluation.LibraryUnavailable, match="python -m app.experiments"):
        prepare(lab, experiment)


# --- Stopping and resuming -------------------------------------------------------------------------


def test_a_rate_limited_judge_stops_the_batch_and_the_next_one_finishes_those_cases_first(lab):
    experiment = create_experiment(lab.experiments)
    limited = BackendPerRun({}, {(SMOKE[0], "faithfulness"): JudgeRateLimited(JUDGE)})

    batch, outcome = run_batch(lab, experiment, limited, max_cases=2)

    assert outcome == "partial" and "rate-limited" in batch.stopped
    assert [run["configuration_key"] for run in lab.experiments.runs(experiment["id"])] == ["A", "B"]
    assert pairs(lab, experiment) == [("A", SMOKE[0]), ("A", SMOKE[1])]

    next_day(lab)
    plan = prepare(lab, experiment).plan
    assert plan.case_ids[:2] == SMOKE[:2]
    assert {run.configuration_key: run.case_ids[:2] for run in plan.runs if run.configuration_key != "A"} == {
        "B": SMOKE[:2], "C": SMOKE[:2]}
    assert not {*SMOKE[:2]} & {case for run in plan.runs if run.configuration_key == "A" for case in run.case_ids}


def test_a_failed_metric_does_not_stop_the_batch_and_stays_pending(lab):
    experiment = create_experiment(lab.experiments)
    broken = BackendPerRun({(SMOKE[0], "faithfulness"): "error"})

    batch, outcome = run_batch(lab, experiment, broken, max_cases=1)

    assert outcome == "partial" and batch.stopped is None
    assert pairs(lab, experiment) == [("B", SMOKE[0]), ("C", SMOKE[0])]
    assert [run.configuration_key for run in prepare(lab, experiment, max_cases=1).plan.runs] == ["A"]


def test_an_unexpected_error_stops_the_batch_without_raising(lab):
    class Broken(FakeBackend):
        def load(self):
            raise RuntimeError("secret detail")

    batch, outcome = run_batch(lab, create_experiment(lab.experiments), Broken())

    assert outcome == "failed" and "secret" not in batch.stopped
    assert len(batch.run_ids) == 1


def test_after_an_interruption_only_pending_pairs_run(lab, monkeypatch):
    experiment = create_experiment(lab.experiments)
    answer, asked = lab.rag.answer_with_passages, []

    async def interrupted(question, top_k=6, config=None):
        asked.append(question)
        if len(asked) == 6:
            raise asyncio.CancelledError
        return await answer(question, top_k, config=config)

    monkeypatch.setattr(lab.rag, "answer_with_passages", interrupted)
    with pytest.raises(asyncio.CancelledError):
        run_batch(lab, experiment)
    monkeypatch.setattr(lab.rag, "answer_with_passages", answer)

    assert [run["status"] for run in lab.experiments.runs(experiment["id"])] == ["completed", "interrupted"]
    assert len(pairs(lab, experiment)) == 5
    next_day(lab)
    run_batch(lab, experiment, max_cases=3)
    done = pairs(lab, experiment)
    assert len(done) == len(set(done)) == 9


def test_the_last_batch_completes_the_experiment_and_another_is_refused(lab, fake_chat):
    experiment = create_experiment(lab.experiments)
    run_batch(lab, experiment)
    assert lab.experiments.get(experiment["id"])["status"] == "active"
    next_day(lab)

    _, outcome = run_batch(lab, experiment)

    stored = lab.experiments.get(experiment["id"])
    assert outcome == "completed" and stored["status"] == "completed" and stored["completed_at"]
    done = pairs(lab, experiment)
    assert len(done) == len(set(done)) == 18
    assert "".join(run["configuration_key"] for run in lab.experiments.runs(experiment["id"])) == "ABCBCA"
    next_day(lab)
    asked = len(fake_chat.calls)
    with pytest.raises(runner.NothingPending):
        prepare(lab, experiment)
    assert len(fake_chat.calls) == asked and len(lab.experiments.runs(experiment["id"])) == 6


# --- Refusals --------------------------------------------------------------------------------------------


def test_a_used_up_budget_is_refused_with_the_reset_time(lab):
    experiment = create_experiment(lab.experiments)
    run_batch(lab, experiment)

    with pytest.raises(evaluation.BudgetRefused, match="resets at"):
        prepare(lab, experiment)


def test_the_budget_is_shared_with_evaluation_runs(lab):
    lab.evaluations.create_run({"id": "ordinary", "status": "completed", "trigger": "admin", "requests": {CHAT: 6}})

    plan = prepare(lab, create_experiment(lab.experiments)).plan

    assert len(plan.case_ids) == 1 and plan.estimate.by_role["chat"] == 3


def test_an_active_run_refuses_a_batch_but_not_its_plan(lab):
    experiment = create_experiment(lab.experiments)
    lab.evaluations.create_run({"id": "busy", "status": "running", "trigger": "cli"})

    with pytest.raises(evaluation.RunActive):
        prepare(lab, experiment)
    assert prepare(lab, experiment, dry_run=True).plan.case_ids


def test_missing_storage_names_the_script(lab):
    lab.experiments.is_ready = False

    with pytest.raises(evaluation.StorageUnavailable, match="sql/experiment_schema.sql"):
        prepare(lab, {"id": "any"})


def test_an_unknown_experiment_is_not_found(lab):
    with pytest.raises(runner.ExperimentNotFound):
        prepare(lab, {"id": "missing"})


def test_a_draft_whose_case_left_the_dataset_must_be_edited(lab, monkeypatch):
    from dataclasses import replace
    experiment = create_experiment(lab.experiments)
    shorter = replace(DATASET, cases=tuple(case for case in DATASET.cases if case.id != SMOKE[0]))
    monkeypatch.setattr(runner, "load_dataset", lambda: shorter)

    with pytest.raises(runner.ExperimentChanged, match=SMOKE[0]):
        prepare(lab, experiment)


def test_an_experiment_started_meanwhile_is_not_started_twice(lab):
    experiment = create_experiment(lab.experiments)
    prepared = prepare(lab, experiment)
    lab.experiments.update(experiment["id"], {"status": "active"})

    with pytest.raises(runner.ExperimentChanged):
        asyncio.run(Batch(lab, prepared, trigger="admin", backend=FakeBackend()).begin())
    assert lab.evaluations.runs == {}


# --- Experiments that compare models ------------------------------------------------------------------

GEMINI = "https://generativelanguage.googleapis.com/v1beta/openai/"
GEMMA, NEMOTRON = "gemma-4-31b", "nemotron-3.5-super-vl"
GEMMA_ID, NEMOTRON_ID = "google/gemma-4-31b-it:free", "nvidia/nemotron-3.5-super-vl:free"


class ConfiguredAndListed(ScriptedChat):
    """The configured model is scripted; the models of the list go through the real ChatService."""

    async def generate_answer(self, query, context_blocks, model=None):
        if model is not None:
            return await chat_service.generate_answer(query, context_blocks, model=model)
        return await super().generate_answer(query, context_blocks)


@pytest.fixture
def models_lab(lab, openrouter_api, monkeypatch):  # noqa: F811
    """The lab with an OpenRouter key and the Gemini endpoint, and `api` as the fake of both."""
    monkeypatch.setattr(get_settings(), "openai_base_url", GEMINI)
    monkeypatch.setattr(lab.rag, "chat_service", ConfiguredAndListed())
    settings = daily_budget(openrouter_api_key="openrouter-key", openai_base_url=GEMINI)
    return SimpleNamespace(lab=Lab(lab.experiments, lab.evaluations, lab.rag, settings), api=openrouter_api,
                           configured=lab.rag.chat_service)


def with_models(lab, **overrides):
    """The lab with other settings, for a change of mind between two batches."""
    return Lab(lab.experiments, lab.evaluations, lab.rag, lab.settings.model_copy(update=overrides))


def compare_models(lab, *models, **overrides):
    """An experiment on the smoke cases with one configuration for each model; None is the configured one."""
    configurations = [{"key": key, "label": f"Model {key}", "params": {"model": model} if model else {}}
                      for key, model in zip("ABCDE", models)]
    definition = {"name": "Models", "metrics": list(TEMPLATES[0]["metrics"]), "configurations": configurations,
                  "baseline_key": "A", "selection": {"tags": ["smoke"]}, **overrides}
    return lab.experiments.create({"id": str(uuid.uuid4()), **build(definition, DATASET, all_parameters(lab.settings))})


def test_each_configuration_is_answered_by_its_own_model(models_lab):
    lab, api = models_lab.lab, models_lab.api  # noqa: F811
    experiment = compare_models(lab, None, GEMMA, NEMOTRON)

    batch, outcome = run_batch(lab, experiment, max_cases=2)

    assert outcome == "completed" and batch.stopped is None
    assert [request["model"] for request in api.requests] == [GEMMA_ID] * 2 + [NEMOTRON_ID] * 2
    assert len(models_lab.configured.calls) == 2
    runs = lab.experiments.runs(experiment["id"])
    assert [run["config"]["answer_model"]["model"] for run in runs] == [CHAT, GEMMA_ID, NEMOTRON_ID]
    assert [{CHAT, FREE} & set(run["requests"]) for run in runs] == [{CHAT}, {FREE}, {FREE}]
    assert {run["config"]["judge_model"] for run in runs} == {JUDGE}
    assert batch.prepared.plan.estimate.requests == {CHAT: 2, "test-embed-model": 6, JUDGE: 42, FREE: 4}
    # All got the same passages of the same questions.
    assert api.requests[0]["messages"] == api.requests[2]["messages"]


def test_the_setting_for_evaluation_runs_doesnt_change_an_experiment(models_lab):
    lab = with_models(models_lab.lab, eval_chat_model=NEMOTRON)  # noqa: F811
    experiment = compare_models(lab, None, GEMMA)

    batch, outcome = run_batch(lab, experiment, max_cases=1)

    assert outcome == "completed" and FREE in batch.prepared.plan.estimate.requests
    assert [run["config"]["answer_model"]["model"] for run in lab.experiments.runs(experiment["id"])] == [CHAT, GEMMA_ID]


def test_an_experiment_with_models_is_a_draft_until_a_batch_is_started(models_lab):
    lab, api = models_lab.lab, models_lab.api  # noqa: F811

    experiment = compare_models(lab, None, GEMMA, NEMOTRON)

    assert lab.experiments.get(experiment["id"])["status"] == "draft" and lab.evaluations.runs == {}
    assert api.requests == [] and api.checked == [] and models_lab.configured.calls == []


def test_the_first_batch_also_freezes_how_each_model_is_asked(models_lab):
    lab = models_lab.lab  # noqa: F811
    experiment = compare_models(lab, None, GEMMA)

    run_batch(lab, experiment, max_cases=1)

    controlled = lab.experiments.get(experiment["id"])["controlled"]
    assert set(controlled) == {*runner.CONTROLLED, "metrics", "thresholds", "models"}
    assert set(controlled["models"]) == {"A", "B"}
    assert CHAT in controlled["models"]["A"]
    for part in ("OpenRouter", GEMMA_ID, "host google-ai-studio", "temperature 0.1", "1000 output tokens", "reasoning off"):
        assert part in controlled["models"]["B"]


@pytest.mark.parametrize("change, now", [
    ({"temperature": 0.7}, "temperature 0.7"),
    ({"model": "google/gemma-5-9b-it:free"}, "google/gemma-5-9b-it:free"),
    ({"host": "other-host"}, "host other-host"),
])
def test_a_changed_model_entry_refuses_the_next_batch_by_name(models_lab, change, now):
    lab, api = models_lab.lab, models_lab.api  # noqa: F811
    experiment = compare_models(lab, None, GEMMA)
    run_batch(lab, experiment, max_cases=1)
    sent, checked = len(api.requests), len(api.checked)

    with pytest.raises(runner.ControlledVariableChanged) as refusal:
        prepare(with_models(lab, llm_models={GEMMA: change}), experiment)

    message = str(refusal.value)
    assert "model of configuration B (was OpenRouter google/gemma-4-31b-it:free, host google-ai-studio" in message
    assert now in message.split(", now ")[1] and "configuration A" not in message
    assert (len(api.requests), len(api.checked)) == (sent, checked)


def test_a_model_removed_from_the_list_refuses_the_next_batch(models_lab):
    lab = models_lab.lab  # noqa: F811
    own = with_models(lab, llm_models={"own": {"provider": "openrouter", "model": "maker/own:free", "host": "maker"}})
    experiment = compare_models(own, None, "own")
    prepared = prepare(own, experiment)
    lab.experiments.update(experiment["id"], {"status": "active", "controlled": prepared.controlled})

    with pytest.raises(runner.ControlledVariableChanged, match="configuration B .*now no longer in the model list"):
        prepare(lab, experiment)


def test_a_new_model_or_key_doesnt_affect_a_started_retrieval_experiment(lab, fake_chat, monkeypatch):
    experiment = create_experiment(lab.experiments)
    run_batch(lab, experiment, max_cases=1)
    frozen = lab.experiments.get(experiment["id"])["controlled"]
    assert "models" not in frozen  # as in every experiment started before models could be compared
    later = with_models(lab, openrouter_api_key="openrouter-key", llm_models={GEMMA: {"temperature": 0.9}})

    batch, outcome = run_batch(later, experiment, max_cases=1)  # asking OpenRouter anything would fail the test

    assert outcome == "completed" and batch.prepared.plan.number == 2
    assert lab.experiments.get(experiment["id"])["controlled"] == frozen
    assert len(fake_chat.calls) == 6


def test_a_withdrawn_model_refuses_the_batch_without_any_request(models_lab, fake_embedding):
    lab, api = models_lab.lab, models_lab.api  # noqa: F811
    experiment = compare_models(lab, None, GEMMA, NEMOTRON)
    api.problems[NEMOTRON_ID] = "OpenRouter no longer offers it"

    for options in ({}, {"dry_run": True}):
        with pytest.raises(evaluation.ModelRefused) as refusal:
            prepare(lab, experiment, **options)

    assert str(refusal.value) == ("The model of configuration C, Nemotron 3.5 Super VL (OpenRouter, free), "
                                  "can't be used: OpenRouter no longer offers it")
    assert sorted(set(api.checked)) == [GEMMA_ID, NEMOTRON_ID]
    assert api.requests == [] and models_lab.configured.calls == [] and fake_embedding.embedded_texts == []
    assert lab.evaluations.runs == {}


def test_only_models_that_the_batch_still_needs_are_checked(models_lab):
    lab, api = models_lab.lab, models_lab.api  # noqa: F811
    experiment = compare_models(lab, GEMMA, NEMOTRON, selection={"case_ids": SMOKE[:1]})
    api.replies = ["Kai.", refused(404)]
    run_batch(lab, experiment)
    assert pairs(lab, experiment) == [("A", SMOKE[0])]
    api.checked.clear()
    api.problems[GEMMA_ID] = "OpenRouter no longer offers it"

    plan = prepare(lab, experiment).plan

    assert [run.configuration_key for run in plan.runs] == ["B"] and api.checked == [NEMOTRON_ID]


def test_models_that_cant_be_checked_refuse_the_batch(models_lab):
    lab, api = models_lab.lab, models_lab.api  # noqa: F811
    api.problems[GEMMA_ID] = CheckFailed("HTTP 500")

    with pytest.raises(evaluation.ProviderUnreachable, match="OpenRouter can't be reached .HTTP 500") as refusal:
        prepare(lab, compare_models(lab, None, GEMMA))

    assert refusal.value.status == 503 and api.requests == []


def test_a_model_whose_key_was_removed_refuses_the_batch(models_lab):
    experiment = compare_models(models_lab.lab, None, GEMMA)

    with pytest.raises(evaluation.ModelRefused, match="OPENROUTER_API_KEY"):
        prepare(with_models(models_lab.lab, openrouter_api_key=""), experiment)


def test_a_batch_takes_only_what_openrouter_says_is_left(models_lab):
    lab, api = models_lab.lab, models_lab.api  # noqa: F811
    api.free = FreeRequests(used=45, limit=50, remaining=5)
    experiment = compare_models(lab, None, GEMMA, NEMOTRON)

    prepared = prepare(lab, experiment, dry_run=True)

    assert len(prepared.plan.case_ids) == 2
    shown = prepared.describe()
    assert shown["budget"][FREE] == {"used": 40, "limit": 45}
    assert shown["budget_resets"][FREE].endswith("T00:00:00+00:00")
    assert shown["budget_resets"][CHAT] != shown["budget_resets"][FREE]

    api.free = FreeRequests(used=50, limit=50, remaining=0)
    with pytest.raises(evaluation.BudgetRefused, match=f"{FREE}: 45 used today.*50 of 50 used.*00:00 UTC"):
        prepare(lab, experiment)


def test_a_quota_used_up_during_a_batch_ends_it_and_leaves_the_rest_pending(models_lab):
    lab, api = models_lab.lab, models_lab.api  # noqa: F811
    experiment = compare_models(lab, None, GEMMA, NEMOTRON)
    api.replies = ["Kai.", refused(429, Retry_After="40000")]

    batch, outcome = run_batch(lab, experiment, max_cases=3)

    assert outcome == "partial" and batch.stopped == f"stopped early: daily quota used up for {FREE}"
    assert len(api.requests) == 2  # none for the other model on the same quota
    assert pairs(lab, experiment) == [("A", case) for case in SMOKE[:3]] + [("B", SMOKE[0])]


def test_an_unavailable_model_leaves_its_case_pending_and_says_why(models_lab):
    lab, api = models_lab.lab, models_lab.api  # noqa: F811
    experiment = compare_models(lab, None, GEMMA, selection={"case_ids": SMOKE[:2]})
    api.replies = [refused(404), "Kai."]

    run_batch(lab, experiment)

    found = report(lab, lab.experiments.get(experiment["id"]))
    assert found["failed_cases"] == {"A": [], "B": [{
        "case_id": SMOKE[0], "status": "not_evaluated", "metrics": [],
        "reason": "unavailable: the model was unavailable"}]}
    assert found["cases_unfinished"] == 1
    assert [(run.configuration_key, run.case_ids) for run in prepare(lab, experiment).plan.runs] == [("B", SMOKE[:1])]


# --- Reasons -----------------------------------------------------------------------------------------------


def test_a_batch_with_reasons_plans_and_stores_them(lab):
    answerable = [case.id for case in DATASET.cases if case.answerable][:5]
    experiment = create_experiment(lab.experiments, selection={"case_ids": answerable})
    roomy = with_settings(lab, eval_daily_budgets={CHAT: 100, JUDGE: 1000})

    without = prepare(roomy, experiment).plan.estimate.by_role["judge"]
    batch, _ = run_batch(roomy, experiment, include_reason=True)

    assert (without, batch.prepared.plan.estimate.by_role["judge"]) == (105, 165)
    results = [result for rows in lab.evaluations.results.values() for result in rows]
    assert len(results) == 15
    assert all(entry["reason"] == "SECRET-REASON-TEXT" for result in results for entry in result["scores"].values())


def test_batches_with_and_without_reasons_are_compared_together(lab):
    experiment = create_experiment(lab.experiments, selection={"case_ids": SMOKE[:2]})
    run_batch(lab, experiment, max_cases=1, include_reason=True)
    run_batch(lab, experiment, max_cases=1)

    assert report(lab, lab.experiments.get(experiment["id"]))["comparison"]["cases_compared"] == 2


def test_a_failed_case_names_the_metric_both_values_and_the_judges_reason(lab):
    experiment = create_experiment(lab.experiments, selection={"case_ids": SMOKE[:2]})
    weak = BackendPerRun({(SMOKE[0], "faithfulness"): 0.6})

    run_batch(lab, experiment, weak, include_reason=True)

    failed = report(lab, lab.experiments.get(experiment["id"]))["failed_cases"]
    assert failed["B"] == failed["C"] == []
    [case] = failed["A"]
    assert (case["case_id"], case["status"]) == (SMOKE[0], "evaluated")
    assert case["metrics"] == [{"metric": "faithfulness", "score": 0.6, "threshold": 0.8,
                                "reason": "SECRET-REASON-TEXT"}]


# --- What the report says about models -----------------------------------------------------------------------


def test_the_report_names_what_produced_each_configurations_results(models_lab):
    lab, api = models_lab.lab, models_lab.api  # noqa: F811
    api.served[GEMMA_ID] = "google/gemma-4-31b-it-20260402"
    api.usage = SimpleNamespace(prompt_tokens=800, completion_tokens=100)
    experiment = compare_models(lab, None, GEMMA)
    before = report(lab, experiment)

    run_batch(lab, experiment, max_cases=1)
    after = report(lab, lab.experiments.get(experiment["id"]))

    assert before["models"]["B"] == {"key": GEMMA, "label": "Gemma 4 31B (OpenRouter, free)", "provider": "openrouter",
                                     "model": GEMMA_ID, "host": "google-ai-studio", "served": []}
    assert after["models"]["B"] == {**before["models"]["B"], "served": ["google/gemma-4-31b-it-20260402"]}
    assert after["models"]["A"]["model"] == CHAT
    run = after["runs"][1]
    assert run["answer_model"]["model"] == GEMMA_ID and run["served_models"]["answer"] == [
        "google/gemma-4-31b-it-20260402"]
    assert run["latency_ms"] == 1000 and run["answer_tokens"] == {"input": 800, "output": 100}
    assert run["top_k"] and run["prompt_version"] and run["dataset_version"]
    assert after["warnings"] == []


def test_the_report_warns_when_the_judge_scores_its_own_answers(models_lab):
    lab = models_lab.lab  # noqa: F811
    experiment = compare_models(lab, None, JUDGE)

    before = report(lab, experiment)["warnings"]
    run_batch(lab, experiment, max_cases=1)

    assert before == [f"Configuration B is answered by {JUDGE}, which is also the judge, "
                      "so this model scores its own answers."]
    assert report(lab, lab.experiments.get(experiment["id"]))["warnings"] == before


def test_runs_from_before_the_model_list_are_reported_with_their_chat_model(lab):
    experiment = create_experiment(lab.experiments)
    run_batch(lab, experiment, max_cases=1)
    for run in lab.evaluations.runs.values():
        del run["config"]["answer_model"]

    found = report(lab, lab.experiments.get(experiment["id"]))

    assert {model["model"] for model in found["models"].values()} == {CHAT}
    assert found["runs"][0]["answer_model"] is None and found["runs"][0]["chat_model"] == CHAT
