"""Experiment batches: linked runs, controlled variables, resuming and completing.

The real RAG pipeline and evaluation runner work on the conftest fakes; a
scripted metric backend stands in for DeepEval.
"""

import asyncio
import uuid

import pytest

from app.evaluation import runner as evaluation
from app.evaluation.dataset import load_dataset
from app.evaluation.judge import JudgeRateLimited
from app.experiments import runner
from app.experiments.definition import build
from app.experiments.parameters import TEMPLATES
from app.experiments.runner import Batch, Lab, prepare_batch
from test_evaluation_runner import CHAT, JUDGE, FakeBackend, eval_settings, no_model_requests, seed_defaults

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
