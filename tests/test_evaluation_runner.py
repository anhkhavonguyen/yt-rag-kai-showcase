"""Evaluation runs: pre-flight refusals, the configuration snapshot, and the case loop.

The real RAG pipeline runs on the conftest fakes; a scripted metric backend
stands in for DeepEval; runs are stored in FakeEvaluationStore.
"""

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import openai
import pytest

import app.services.rag as rag_module
from app.core import observability
from app.core.config import Settings, get_settings
from app.data.default_documents import DEFAULT_DOCUMENTS
from app.evaluation import runner
from app.evaluation.judge import JudgeRateLimited, RequestPacer
from app.evaluation.runner import RunRequest
from app.evaluation.scoring import JUDGE_CALLS, applicable_metrics, metric_entry
from app.evaluation.store import utc_now
from app.services.chat import ChatUnavailableError, chat_service
from app.services.chunker import chunker
from app.services.llm import openai_compatible, openrouter
from app.services.llm.openrouter import CheckFailed, FreeRequests
from conftest import SDK_REQUEST, FakeRecorder, sdk_status_error

CHAT = "test-chat-model"
JUDGE = "gemini-3.5-flash-lite"
ROWS = [
    {"chunk_id": "kai_overview_v1#1", "source": "o.md", "text": "Kai is a Team Lead in Ho Chi Minh City.", "similarity": 0.82},
    {"chunk_id": "kai_dxc_v1#1", "source": "d.md", "text": "Kai was at DXC from 2014 to 2016.", "similarity": 0.61},
]


def eval_settings(**overrides):
    values = {"eval_daily_budgets": {CHAT: 100, JUDGE: 400}, "eval_request_interval_seconds": 0.0}
    values.update(overrides)
    return Settings().model_copy(update=values)


def seed_defaults(fake_db):
    for chunk in chunker.chunk_documents(DEFAULT_DOCUMENTS):
        fake_db.stored[chunk["chunk_id"]] = {"chunk_id": chunk["chunk_id"], "text": chunk["text"]}


@pytest.fixture
def pipeline(rag, fake_db):
    seed_defaults(fake_db)
    fake_db.search_results = list(ROWS)
    return rag


class ScriptedChat:
    """Answers every question, except those listed as unavailable (extractive fallback)."""

    def __init__(self, unavailable=()):
        self.unavailable = set(unavailable)
        self.calls = []

    async def generate_answer(self, query, context_blocks):
        self.calls.append(query)
        if query in self.unavailable:
            raise ChatUnavailableError("Chat model request failed (RateLimitError)")
        return f"Answer to: {query} [kai_overview_v1#1]"


class FakeBackend:
    """Stands in for DeepEval. Scores come from `script[(case_id, label)]`: a number, or an exception to raise."""

    def __init__(self, script=None, default=0.9, reason="SECRET-REASON-TEXT"):
        self.script = script or {}
        self.default = default
        self.reason = reason
        self.asked: list[tuple[str, list[str]]] = []
        self.measured: list[tuple[str, str]] = []
        self.loaded = False
        self.budget = None
        self.settings = None

    def load(self):
        self.loaded = True

    def judge(self, settings, pacer, budget):
        self.settings, self.budget = settings, budget
        return "scripted-judge"

    def build_metrics(self, case, judge, enabled, thresholds, include_reason):
        assert judge == "scripted-judge"
        labels = applicable_metrics(case.answerable, enabled)
        self.asked.append((case.id, labels))
        self.thresholds, self.include_reason = thresholds, include_reason
        return {label: label for label in labels}

    def build_test_case(self, case, answer, passages):
        return {"case": case, "answer": answer, "passages": passages}

    async def measure(self, metrics, test_case):
        [(label, _)] = metrics.items()
        case_id = test_case["case"].id
        self.measured.append((case_id, label))
        for _ in range(JUDGE_CALLS[label][0]):
            self.budget.reserve(self.settings.eval_judge_model)
        outcome = self.script.get((case_id, label), self.default)
        if isinstance(outcome, BaseException):
            raise outcome
        if outcome == "error":
            return {label: {"error": "JudgeUnavailableError"}}
        return {label: metric_entry(outcome, self.thresholds[label], self.reason if self.include_reason else None)}


def prepare(request, store, rag, settings, **kwargs):
    return asyncio.run(runner.preflight(request, store=store, rag=rag, settings=settings, trigger="cli", **kwargs))


def run_eval(request, store, rag, settings=None, backend=None):
    settings = settings or eval_settings()
    backend = backend or FakeBackend()
    prepared = prepare(request, store, rag, settings)
    store.create_run(prepared.row())
    status = asyncio.run(runner.execute(prepared, store=store, rag=rag, settings=settings, backend=backend,
                                        pacer=RequestPacer(0)))
    return prepared, status, store.get_run(prepared.id), backend


def no_model_requests(fake_chat, fake_embedding):
    return fake_chat.calls == [] and fake_embedding.embedded_texts == []


# --- Pre-flight refusals: each before any model request -------------------------------------


def test_unknown_case_id_is_refused(pipeline, fake_store, fake_chat, fake_embedding):
    with pytest.raises(runner.SelectionRefused, match="nope"):
        prepare(RunRequest(case_ids=["nope"]), fake_store, pipeline, eval_settings())
    assert no_model_requests(fake_chat, fake_embedding)


def test_unknown_tag_is_refused(pipeline, fake_store, fake_chat, fake_embedding):
    with pytest.raises(runner.SelectionRefused, match="nope"):
        prepare(RunRequest(tags=["nope"]), fake_store, pipeline, eval_settings())
    assert no_model_requests(fake_chat, fake_embedding)


def test_top_k_out_of_range_is_refused(pipeline, fake_store):
    with pytest.raises(runner.SelectionRefused, match="top_k"):
        prepare(RunRequest(tags=["smoke"], top_k=21), fake_store, pipeline, eval_settings())


def test_deepeval_unavailable_is_refused(pipeline, fake_store, fake_chat, fake_embedding, monkeypatch):
    monkeypatch.setattr(runner.deepeval_metrics, "deepeval_installed", lambda: False)

    with pytest.raises(runner.LibraryUnavailable, match="python -m app.evaluation"):
        prepare(RunRequest(tags=["smoke"]), fake_store, pipeline, eval_settings())
    assert no_model_requests(fake_chat, fake_embedding)


def test_dry_run_checks_work_without_deepeval(pipeline, fake_store, monkeypatch):
    monkeypatch.setattr(runner.deepeval_metrics, "deepeval_installed", lambda: False)

    prepared = prepare(RunRequest(tags=["smoke"]), fake_store, pipeline, eval_settings(),
                       require_library=False, check_active=False)

    assert prepared.describe()["case_count"] == 6


def test_missing_storage_is_refused(pipeline, fake_store, fake_chat, fake_embedding):
    fake_store.is_ready = False

    with pytest.raises(runner.StorageUnavailable, match="eval_schema.sql"):
        prepare(RunRequest(tags=["smoke"]), fake_store, pipeline, eval_settings())
    assert no_model_requests(fake_chat, fake_embedding)


def test_an_active_run_is_refused(pipeline, fake_store, fake_chat, fake_embedding):
    fake_store.create_run({"id": "busy", "status": "running", "trigger": "admin"})

    with pytest.raises(runner.RunActive):
        prepare(RunRequest(tags=["smoke"]), fake_store, pipeline, eval_settings())
    assert no_model_requests(fake_chat, fake_embedding)


def test_knowledge_base_missing_a_document_is_refused_by_name(pipeline, fake_db, fake_store, fake_chat,
                                                              fake_embedding):
    for chunk_id in [c for c in fake_db.stored if c.startswith("kai_dxc_v1")]:
        del fake_db.stored[chunk_id]

    with pytest.raises(runner.KnowledgeBaseMismatch, match="kai_dxc_v1"):
        prepare(RunRequest(case_ids=["dxc-project"]), fake_store, pipeline, eval_settings())
    assert no_model_requests(fake_chat, fake_embedding)


def test_budget_overrun_is_refused_with_model_and_numbers(pipeline, fake_store, fake_chat, fake_embedding):
    fake_store.create_run({"id": "earlier", "status": "completed", "trigger": "cli",
                           "started_at": utc_now().isoformat(), "requests": {CHAT: 8}})
    settings = eval_settings(eval_daily_budgets={CHAT: 10, JUDGE: 400})

    with pytest.raises(runner.BudgetRefused) as error:
        prepare(RunRequest(tags=["smoke"]), fake_store, pipeline, settings)

    message = str(error.value)
    assert CHAT in message and "8 used" in message and "6 needed" in message and "budget 10" in message
    assert no_model_requests(fake_chat, fake_embedding)


def test_requests_before_the_quota_day_dont_count(pipeline, fake_store):
    yesterday = (utc_now() - timedelta(days=2)).isoformat()
    fake_store.create_run({"id": "old", "status": "completed", "trigger": "cli", "started_at": yesterday,
                           "requests": {CHAT: 10}})
    settings = eval_settings(eval_daily_budgets={CHAT: 10, JUDGE: 400})

    prepared = prepare(RunRequest(tags=["smoke"]), fake_store, pipeline, settings)

    assert prepared.budget[CHAT] == {"used": 0, "limit": 10}


def test_judge_model_without_a_budget_is_refused(pipeline, fake_store, fake_chat, fake_embedding):
    settings = eval_settings(eval_daily_budgets={CHAT: 100})

    with pytest.raises(runner.BudgetRefused, match=f"no daily budget for {JUDGE}"):
        prepare(RunRequest(tags=["smoke"]), fake_store, pipeline, settings)
    assert no_model_requests(fake_chat, fake_embedding)


def test_a_stale_run_is_marked_interrupted_and_does_not_block(pipeline, fake_store):
    stale = (utc_now() - timedelta(minutes=12)).isoformat()
    fake_store.create_run({"id": "stale", "status": "running", "trigger": "admin",
                           "started_at": stale, "heartbeat_at": stale})

    prepare(RunRequest(tags=["smoke"]), fake_store, pipeline, eval_settings())

    assert fake_store.runs["stale"]["status"] == "interrupted"


# --- The configuration snapshot ---------------------------------------------------------------


def test_snapshot_records_models_metrics_and_budgets(pipeline, fake_store):
    prepared = prepare(RunRequest(tags=["smoke"], top_k=3), fake_store, pipeline, eval_settings())

    config = prepared.config
    assert config["chat_model"] == CHAT and config["judge_model"] == JUDGE
    assert config["embed_model"] == "test-embed-model"
    assert config["top_k"] == 3
    assert config["metrics"] == ["faithfulness", "contextual_recall"]
    assert config["include_reason"] is False
    assert config["deepeval_version"] == "4.3.7"
    assert config["budgets"] == {CHAT: 100, JUDGE: 400}
    assert len(config["prompt_version"]) == 8
    assert prepared.row()["case_ids"] == ["who-is-kai", "dxc-project", "production-incidents",
                                          "dxc-vs-orient", "build-with-ai-organizer", "rates"]


def test_default_chunks_match_the_defaults_and_an_edit_does_not(pipeline, fake_db, fake_store):
    matching = prepare(RunRequest(tags=["smoke"]), fake_store, pipeline, eval_settings())
    first = next(iter(fake_db.stored))
    fake_db.stored[first]["text"] += " Edited."
    edited = prepare(RunRequest(tags=["smoke"]), fake_store, pipeline, eval_settings())

    assert matching.config["kb_matches_defaults"] is True
    assert edited.config["kb_matches_defaults"] is False
    assert edited.config["kb_fingerprint"] != matching.config["kb_fingerprint"]


def test_commit_prefers_render(monkeypatch):
    monkeypatch.setenv("RENDER_GIT_COMMIT", "abcdef1234567890")

    assert runner.current_commit() == "abcdef1"


def test_prompt_version_follows_the_system_prompt(monkeypatch):
    before = runner.prompt_version()
    monkeypatch.setattr("app.services.chat.SYSTEM_PROMPT", "a different prompt")

    assert runner.prompt_version() != before


# --- The case loop ------------------------------------------------------------------------------


def test_results_are_stored_in_order_with_snapshot_passages_and_hit(pipeline, fake_store):
    prepared, status, run, backend = run_eval(RunRequest(tags=["smoke"]), fake_store, pipeline)

    assert status == "completed"
    assert backend.loaded
    results = run["results"]
    assert [r["case_id"] for r in results] == [c.id for c in prepared.cases]
    first = results[0]
    assert first["question"] == "Who is Kai?" and first["expected_documents"] == ["kai_overview_v1", "kai_current_role_v1"]
    assert first["answer_mode"] == "generated"
    assert first["passages"] == [{"chunk_id": r["chunk_id"], "text": r["text"], "similarity": r["similarity"]} for r in ROWS]
    assert first["expected_document_hit"] is True
    dxc_vs_orient = next(r for r in results if r["case_id"] == "build-with-ai-organizer")
    assert dxc_vs_orient["expected_document_hit"] is False
    rates = next(r for r in results if r["case_id"] == "rates")
    assert rates["expected_document_hit"] is None
    assert run["status"] == "completed"
    assert run["summary"]["counts"] == {"selected": 6, "evaluated": 6, "passed": 6, "failed": 0, "not_evaluated": 0}


def test_default_metrics_unanswerable_cases_get_faithfulness_only(pipeline, fake_store):
    _, _, run, backend = run_eval(RunRequest(tags=["smoke"]), fake_store, pipeline)

    asked = dict(backend.asked)
    assert asked["rates"] == ["faithfulness"]
    assert asked["who-is-kai"] == ["faithfulness", "contextual_recall"]
    assert all(label in ("faithfulness", "contextual_recall") for _, labels in backend.asked for label in labels)
    rates = next(r for r in run["results"] if r["case_id"] == "rates")
    assert rates["scores"]["contextual_recall"] == {"applicable": False}


def test_extractive_answer_is_not_evaluated_and_not_judged(pipeline, fake_store, monkeypatch):
    chat = ScriptedChat(unavailable={"Who is Kai?"})
    monkeypatch.setattr(pipeline, "chat_service", chat)

    _, status, run, backend = run_eval(RunRequest(tags=["smoke"]), fake_store, pipeline)

    first = run["results"][0]
    assert first["status"] == "not_evaluated" and first["answer_mode"] == "extractive"
    assert "who-is-kai" not in dict(backend.asked)
    assert status == "partial"


def test_three_extractive_answers_in_a_row_stop_the_run(pipeline, fake_store, monkeypatch):
    chat = ScriptedChat(unavailable={"Who is Kai?", "What project did Kai work on at DXC Technology?",
                                     "How does Kai handle production issues on the DEKRA platform?"})
    monkeypatch.setattr(pipeline, "chat_service", chat)

    _, status, run, _ = run_eval(RunRequest(tags=["smoke"]), fake_store, pipeline)

    assert status == "partial"
    assert len(chat.calls) == 3
    rest = run["results"][3:]
    assert len(rest) == 3
    assert all(r["status"] == "not_evaluated" and r["reason"].startswith("stopped early") for r in rest)
    assert run["summary"]["stop_reason"] == "stopped early: model unavailable on 3 consecutive cases"


def test_judge_rate_limited_stops_the_run_at_once(pipeline, fake_store, fake_embedding):
    backend = FakeBackend(script={("dxc-project", "faithfulness"): JudgeRateLimited(JUDGE)})

    _, status, run, _ = run_eval(RunRequest(tags=["smoke"]), fake_store, pipeline, backend=backend)

    assert status == "partial"
    assert backend.measured[-1] == ("dxc-project", "faithfulness")
    assert len(fake_embedding.embedded_texts) == 2  # no pipeline call after the stop
    second = run["results"][1]
    assert second["status"] == "not_evaluated" and second["reason"] == "stopped early: judge rate-limited"
    assert all(r["reason"] == "stopped early: judge rate-limited" for r in run["results"][2:])


def test_budget_reached_mid_run_stops_and_requests_match_attempts(pipeline, fake_store):
    # Pre-flight passes; then the judge budget turns out smaller than the run needs
    # (as when retries use more requests than estimated). who-is-kai uses 4 judge
    # requests, and dxc-project's faithfulness needs 3 more than the 2 left.
    settings = eval_settings()
    prepared = prepare(RunRequest(tags=["smoke"]), fake_store, pipeline, settings)
    prepared.budgets[JUDGE] = 6
    fake_store.create_run(prepared.row())
    backend = FakeBackend()

    status = asyncio.run(runner.execute(prepared, store=fake_store, rag=pipeline, settings=settings,
                                        backend=backend, pacer=RequestPacer(0)))
    run = fake_store.get_run(prepared.id)

    assert status == "partial"
    assert run["results"][1]["reason"] == f"stopped early: daily budget reached for {JUDGE}"
    assert run["requests"] == {CHAT: 2, "test-embed-model": 2, JUDGE: 6}
    assert backend.budget.counts == run["requests"]
    assert all(r["reason"].startswith("stopped early: daily budget") for r in run["results"][2:])


def test_a_metric_error_makes_the_case_an_error(pipeline, fake_store):
    backend = FakeBackend(script={("who-is-kai", "faithfulness"): "error"})

    _, status, run, _ = run_eval(RunRequest(case_ids=["who-is-kai"]), fake_store, pipeline, backend=backend)

    assert run["results"][0]["status"] == "error"
    assert status == "partial"


def test_the_knowledge_base_is_never_written(pipeline, fake_db, fake_store):
    run_eval(RunRequest(tags=["smoke"]), fake_store, pipeline)

    assert fake_db.writes == []


def test_unexpected_error_fails_the_run_by_type_only(pipeline, fake_store):
    backend = FakeBackend()
    backend.load = lambda: (_ for _ in ()).throw(RuntimeError("secret-xyz detail"))

    _, status, run, _ = run_eval(RunRequest(tags=["smoke"]), fake_store, pipeline, backend=backend)

    assert status == "failed"
    assert run["status"] == "failed" and run["error"] == "RuntimeError"
    assert "secret-xyz" not in repr(run)


def test_budget_reached_before_the_pipeline_records_the_case(pipeline, fake_store, fake_embedding):
    settings = eval_settings(eval_daily_budgets={CHAT: 100, JUDGE: 400})
    prepared = prepare(RunRequest(tags=["smoke"]), fake_store, pipeline, settings)
    prepared.used_today[CHAT] = 99  # one chat request left
    fake_store.create_run(prepared.row())

    status = asyncio.run(runner.execute(prepared, store=fake_store, rag=pipeline, settings=settings,
                                        backend=FakeBackend(), pacer=RequestPacer(0)))

    results = fake_store.get_run(prepared.id)["results"]
    assert status == "partial"
    assert results[0]["status"] == "evaluated"
    assert results[1]["reason"] == f"stopped early: daily budget reached for {CHAT}"
    assert len(fake_embedding.embedded_texts) == 1


# --- Tracing ----------------------------------------------------------------------------------------


def test_each_case_is_one_evaluation_trace_with_scores(pipeline, fake_store, recorder):
    run_eval(RunRequest(tags=["smoke"]), fake_store, pipeline, settings=eval_settings(eval_include_reason=True))

    roots = recorder.roots()
    assert [r["name"] for r in roots] == ["evaluation_case"] * 6
    first = roots[0]
    assert first["tags"]["source"] == "evaluation"
    assert first["tags"]["eval_case_id"] == "who-is-kai"
    assert [(c["kind"], c["name"]) for c in recorder.children(first)] == [("workflow", "answer_question"), ("task", "judge")]
    evaluations = recorder.evaluations(first)
    assert evaluations["faithfulness"] == (0.9, "pass")
    assert evaluations["contextual_recall"] == (0.9, "pass")
    assert evaluations["expected_document_hit"] == (True, "pass")
    assert "SECRET-REASON-TEXT" not in recorder.dump()


def test_text_capture_off_sends_no_question_or_answer(pipeline, fake_store):
    fake = FakeRecorder()
    observability.use_recorder(fake, capture_text=False)

    run_eval(RunRequest(case_ids=["who-is-kai"]), fake_store, pipeline)

    dump = fake.dump()
    assert "Who is Kai?" not in dump
    assert "Answer to" not in dump
    assert recorder_has_scores(fake)


def recorder_has_scores(fake):
    root = fake.roots()[0]
    return "faithfulness" in fake.evaluations(root)


def test_tracing_off_records_nothing_and_still_runs(pipeline, fake_store):
    fake = FakeRecorder()  # never installed: tracing stays off

    _, status, _, _ = run_eval(RunRequest(case_ids=["who-is-kai"]), fake_store, pipeline)

    assert status == "completed"
    assert fake.spans == []


# --- Runs that belong to an experiment (app/experiments/) --------------------------------------------

FOUR_METRICS = ("faithfulness", "contextual_recall", "answer_relevancy", "contextual_precision")
LINK = runner.ExperimentLink("exp-1", "C", 2)


def experiment_request(**fields):
    values = dict(case_ids=["who-is-kai"], top_k=8, max_context_blocks=8, metrics=FOUR_METRICS,
                  thresholds={label: 0.95 for label in FOUR_METRICS}, experiment=LINK)
    return RunRequest(**{**values, **fields})


def test_an_ordinary_run_keeps_the_context_limit_of_answer(pipeline, fake_db, fake_store):
    fake_db.search_results = [{"chunk_id": f"doc{i}#1", "text": f"P{i}.", "similarity": 0.5} for i in range(10)]

    prepared, _, run, _ = run_eval(RunRequest(case_ids=["who-is-kai"], top_k=8), fake_store, pipeline)

    assert prepared.config["max_context_blocks"] == 4 and prepared.config["top_k"] == 8
    assert len(run["results"][0]["passages"]) == 4
    assert not {"experiment_id", "configuration_key", "experiment_batch"} & set(prepared.row())


def test_an_experiment_run_uses_its_own_parameters_metrics_and_thresholds(pipeline, fake_db, fake_store):
    fake_db.search_results = [{"chunk_id": f"doc{i}#1", "text": f"P{i}.", "similarity": 0.5} for i in range(10)]

    prepared, _, run, backend = run_eval(experiment_request(), fake_store, pipeline)

    [result] = run["results"]
    assert len(result["passages"]) == 8
    assert dict(backend.asked)["who-is-kai"] == list(FOUR_METRICS)
    assert run["thresholds"] == {label: 0.95 for label in FOUR_METRICS}
    assert result["passed"] is False  # 0.9 is below this experiment's 0.95
    assert prepared.config["metrics"] == list(FOUR_METRICS)
    assert (run["experiment_id"], run["configuration_key"], run["experiment_batch"]) == ("exp-1", "C", 2)


def test_the_estimate_and_budget_follow_the_requests_metrics(pipeline, fake_store):
    answerable = prepare(experiment_request(), fake_store, pipeline, eval_settings())
    unanswerable = prepare(experiment_request(case_ids=["rates"]), fake_store, pipeline, eval_settings())

    assert answerable.estimate.by_role == {"chat": 1, "embedding": 1, "judge": 7}
    assert unanswerable.estimate.by_role["judge"] == 5
    with pytest.raises(runner.BudgetRefused, match="7 needed"):
        prepare(experiment_request(), fake_store, pipeline, eval_settings(eval_daily_budgets={CHAT: 10, JUDGE: 6}))


def test_thresholds_default_to_the_settings_for_the_requested_metrics(pipeline, fake_store):
    prepared = prepare(experiment_request(thresholds=None), fake_store, pipeline, eval_settings())

    assert prepared.thresholds == {"faithfulness": 0.8, "contextual_recall": 0.7, "answer_relevancy": 0.7,
                                   "contextual_precision": 0.7}


@pytest.mark.parametrize("limit", [0, 21])
def test_a_context_limit_out_of_range_is_refused(pipeline, fake_store, limit):
    with pytest.raises(runner.SelectionRefused, match="context limit"):
        prepare(experiment_request(max_context_blocks=limit), fake_store, pipeline, eval_settings())


def test_model_use_is_stored_with_each_result(pipeline, fake_store, monkeypatch):
    from types import SimpleNamespace

    from app.core import usage

    class CountedChat(ScriptedChat):
        async def generate_answer(self, query, context_blocks):
            tokens = SimpleNamespace(prompt_tokens=100 * len(self.calls) + 100, completion_tokens=10)
            usage.record("answer", CHAT, SimpleNamespace(model="served", usage=tokens))
            return await super().generate_answer(query, context_blocks)

    monkeypatch.setattr(pipeline, "chat_service", CountedChat())

    _, _, run, _ = run_eval(RunRequest(case_ids=["who-is-kai", "rates"]), fake_store, pipeline)

    # Each case has only its own requests.
    assert [r["usage"]["answer"][0]["input_tokens"] for r in run["results"]] == [100, 200]
    assert run["results"][0]["usage"]["answer"][0]["served_model"] == "served"


def test_a_case_that_never_ran_has_no_usage(pipeline, fake_store):
    backend = FakeBackend(script={("who-is-kai", "faithfulness"): JudgeRateLimited(JUDGE)})

    _, _, run, _ = run_eval(RunRequest(tags=["smoke"]), fake_store, pipeline, backend=backend)

    assert run["results"][-1]["usage"] == {}


def test_experiment_runs_are_tagged_in_traces_and_ordinary_ones_are_not(pipeline, fake_store, recorder):
    run_eval(experiment_request(), fake_store, pipeline)
    run_eval(RunRequest(case_ids=["who-is-kai"]), fake_store, pipeline)

    experiment, ordinary = recorder.roots()
    assert experiment["tags"]["experiment_id"] == "exp-1"
    assert experiment["tags"]["experiment_configuration"] == "C"
    assert "experiment_id" not in ordinary["tags"]


# --- Runs answered by another model of the list ----------------------------------------------------

FREE = "openrouter:free"
GEMMA, NEMOTRON = "gemma-4-31b", "nemotron-3.5-super-vl"
NO_ANSWER = "SECRET provider text"


@pytest.fixture
def openrouter_api(pipeline, monkeypatch):
    """OpenRouter as a fake with a clock: each request takes `seconds`, and nothing waits for real.

    `replies` are returned or raised in order, and the last one again after that.
    `free` is its count of today's free requests, or an exception; `reads` counts how often it is read.
    `problems` maps a model ID to why it can't be used; `checked` lists the models that were asked about.
    `served` maps a model ID to the one the provider reports instead.
    """
    state = SimpleNamespace(replies=["Kai is a Team Lead. [kai_overview_v1#1]"], requests=[], seconds=[1.0], now=1000.0,
                            slept=[], free=FreeRequests(used=0, limit=50, remaining=50), reads=0,
                            problems={}, checked=[], served={}, usage=None)

    def next_of(items):
        return items.pop(0) if len(items) > 1 else items[0]

    async def create(**request):
        state.requests.append(request)
        state.now += next_of(state.seconds)
        reply = next_of(state.replies)
        if isinstance(reply, BaseException):
            raise reply
        return SimpleNamespace(model=state.served.get(request["model"], request["model"]), usage=state.usage, choices=[
            SimpleNamespace(message=SimpleNamespace(content=reply, tool_calls=None), finish_reason="stop")])

    async def sleep(seconds):
        state.slept.append(seconds)
        state.now += seconds

    async def free_requests(key):
        assert key == "openrouter-key"
        state.reads += 1
        if isinstance(state.free, Exception):
            raise state.free
        return state.free

    async def model_problem(spec):
        state.checked.append(spec.model)
        if isinstance(state.problems.get(spec.model), Exception):
            raise state.problems[spec.model]
        return state.problems.get(spec.model)

    state.pacer = lambda interval=0: RequestPacer(interval, clock=lambda: state.now, sleep=sleep)
    monkeypatch.setattr(get_settings(), "openrouter_api_key", "openrouter-key")
    monkeypatch.setattr(pipeline, "chat_service", chat_service)
    monkeypatch.setattr(openrouter, "free_requests", free_requests)
    monkeypatch.setattr(openrouter, "model_problem", model_problem)
    monkeypatch.setattr(openai_compatible, "AsyncOpenAI", lambda **options: SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))))
    monkeypatch.setattr(openai_compatible, "asyncio", SimpleNamespace(
        wait_for=asyncio.wait_for, get_running_loop=asyncio.get_running_loop, sleep=sleep))
    clock = SimpleNamespace(monotonic=lambda: state.now, time=lambda: state.now)
    monkeypatch.setattr(openai_compatible, "time", clock)
    monkeypatch.setattr(rag_module, "time", clock)
    return state


def refused(status, **headers):
    """The SDK's exception for a response with this status."""
    return sdk_status_error(status, NO_ANSWER, {name.replace("_", "-"): value for name, value in headers.items()})


def with_key(**overrides):
    return eval_settings(openrouter_api_key="openrouter-key", **overrides)


def run_model(state, request, store, rag, settings=None, budget_left=None, interval=0):
    """Like run_eval, on the fake's clock. `budget_left` leaves that many of the free requests."""
    settings = settings or with_key()
    prepared = prepare(request, store, rag, settings)
    if budget_left is not None:
        prepared.budgets[FREE] = prepared.used_today.get(FREE, 0) + budget_left
    store.create_run(prepared.row())
    backend = FakeBackend()
    status = asyncio.run(runner.execute(prepared, store=store, rag=rag, settings=settings, backend=backend,
                                        pacer=state.pacer(interval)))
    return prepared, status, store.get_run(prepared.id), backend


def test_a_run_records_who_answered_it_and_how(openrouter_api, pipeline, fake_store):
    prepared, status, run, _ = run_model(openrouter_api, RunRequest(case_ids=["who-is-kai"], model=GEMMA),
                                         fake_store, pipeline)

    assert status == "completed"
    assert run["config"]["answer_model"] == {
        "key": GEMMA, "label": "Gemma 4 31B (OpenRouter, free)", "provider": "openrouter", "model": "google/gemma-4-31b-it:free",
        "host": "google-ai-studio", "temperature": pytest.approx(get_settings().temperature),
        "max_output_tokens": 1000, "timeout_seconds": 60, "max_retries": 1, "reasoning": "off"}
    assert run["config"]["chat_model"] == CHAT  # the configured one, as in every run
    assert run["requests"] == {FREE: 1, "test-embed-model": 1, JUDGE: 4}
    assert openrouter_api.requests[0]["model"] == "google/gemma-4-31b-it:free"
    assert "openrouter-key" not in repr(run)


def test_an_ordinary_run_is_answered_by_the_configured_model_even_with_an_openrouter_key(
        openrouter_api, pipeline, fake_chat, fake_store, monkeypatch):
    monkeypatch.setattr(pipeline, "chat_service", fake_chat)

    without, _, _, _ = run_eval(RunRequest(tags=["smoke"]), fake_store, pipeline)
    prepared, _, run, _ = run_eval(RunRequest(tags=["smoke"]), fake_store, pipeline, settings=with_key())

    assert prepared.estimate == without.estimate
    assert prepared.estimate.requests == {CHAT: 6, "test-embed-model": 6, JUDGE: 23}
    assert prepared.budgets == {CHAT: 100, JUDGE: 400}
    assert (run["config"]["answer_model"]["key"], run["config"]["answer_model"]["model"]) == ("default", CHAT)
    assert len(fake_chat.calls) == 12
    assert openrouter_api.requests == [] and openrouter_api.reads == 0


def test_the_judge_stays_the_configured_one(openrouter_api, pipeline, fake_store):
    settings = with_key()

    prepared, _, run, backend = run_model(openrouter_api, RunRequest(case_ids=["who-is-kai"], model=NEMOTRON),
                                          fake_store, pipeline, settings)

    assert backend.settings is settings and prepared.config["judge_model"] == JUDGE
    assert run["results"][0]["passed"] is True


@pytest.mark.parametrize("model, message", [
    ("gemini-flash", "The model gemini-flash isn't in the model list"),
    ("llama-4-scout", "The model llama-4-scout can't be used"),
    ("gemini-3.5-flash-lite", "The model gemini-3.5-flash-lite can't be used"),  # another endpoint is configured
])
def test_a_model_that_cant_be_asked_is_refused_first(openrouter_api, pipeline, fake_store, fake_embedding, model,
                                                     message):
    with pytest.raises(runner.ModelRefused, match=message) as error:
        prepare(RunRequest(tags=["smoke"], model=model), fake_store, pipeline, with_key())

    assert error.value.status == 409
    assert fake_store.calls == [] and fake_embedding.embedded_texts == []
    assert openrouter_api.requests == [] and openrouter_api.reads == 0


def test_a_model_without_its_key_is_refused(openrouter_api, pipeline, fake_store):
    with pytest.raises(runner.ModelRefused, match="OPENROUTER_API_KEY"):
        prepare(RunRequest(tags=["smoke"], model=GEMMA), fake_store, pipeline, eval_settings(openrouter_api_key=""))


def test_the_setting_names_who_answers_an_ordinary_run(openrouter_api, pipeline, fake_store, fake_chat):
    """Nemotron can be evaluated on a day when the configured model has nothing left."""
    fake_store.create_run({"id": "earlier", "status": "completed", "trigger": "cli",
                           "started_at": utc_now().isoformat(), "requests": {CHAT: 100}})
    with pytest.raises(runner.BudgetRefused):
        prepare(RunRequest(tags=["smoke"]), fake_store, pipeline, with_key())

    prepared, status, run, _ = run_model(openrouter_api, RunRequest(tags=["smoke"]), fake_store, pipeline,
                                         with_key(eval_chat_model=NEMOTRON))

    assert status == "completed" and run["summary"]["counts"]["evaluated"] == 6
    assert {request["model"] for request in openrouter_api.requests} == {"nvidia/nemotron-3.5-super-vl:free"}
    assert prepared.describe()["answered_by"] == "Nemotron 3.5 Super VL (OpenRouter, free)"
    assert (run["requests"][FREE], run["requests"].get(CHAT, 0)) == (6, 0)
    assert (run["config"]["answer_model"]["key"], run["config"]["chat_model"]) == (NEMOTRON, CHAT)
    assert run["config"]["judge_model"] == JUDGE and fake_chat.calls == []


def test_a_model_in_the_request_comes_before_the_setting(openrouter_api, pipeline, fake_store):
    settings = with_key(eval_chat_model=NEMOTRON)

    assert prepare(RunRequest(tags=["smoke"], model=GEMMA), fake_store, pipeline, settings).model == GEMMA
    link = runner.ExperimentLink("e1", "A", 1)
    assert prepare(RunRequest(tags=["smoke"], experiment=link), fake_store, pipeline, settings).model == "default"


@pytest.mark.parametrize("value, key, message", [
    ("nvidia", "openrouter-key", "The model nvidia isn't in the model list: default, gemini-3.5-flash-lite, gemma-4-31b"),
    (NEMOTRON, "", "The model nemotron-3.5-super-vl can't be used: it needs a key: set OPENROUTER_API_KEY"),
])
def test_a_setting_that_cant_be_used_refuses_the_run_and_says_why(openrouter_api, pipeline, fake_store, fake_embedding,
                                                                  value, key, message):
    settings = eval_settings(eval_chat_model=value, openrouter_api_key=key)

    with pytest.raises(runner.ModelRefused) as refused_run:
        prepare(RunRequest(tags=["smoke"]), fake_store, pipeline, settings)

    assert str(refused_run.value).startswith(f"EVAL_CHAT_MODEL can't be used. {message}")
    assert fake_store.calls == [] and fake_embedding.embedded_texts == [] and openrouter_api.requests == []


# --- Budgets: OpenRouter's free models share one, with its own day and its own count


def test_two_free_models_share_a_budget(openrouter_api, pipeline, fake_store):
    now = datetime(2026, 12, 29, 12, tzinfo=timezone.utc)
    fake_store.create_run({"id": "gemma", "status": "completed", "trigger": "cli",
                           "started_at": "2026-12-29T10:00:00+00:00", "requests": {FREE: 20}})

    prepared = prepare(RunRequest(tags=["smoke"], model=NEMOTRON), fake_store, pipeline, with_key(), now=now)

    assert prepared.budget[FREE] == {"used": 20, "limit": 45}
    assert prepared.estimate.requests == {FREE: 6, "test-embed-model": 6, JUDGE: 23}


def test_between_the_midnights_only_openrouters_budget_is_full_again(openrouter_api, pipeline, fake_store):
    now = datetime(2026, 12, 30, 2, tzinfo=timezone.utc)
    fake_store.create_run({"id": "yesterday", "status": "completed", "trigger": "cli",
                           "started_at": "2026-12-29T20:00:00+00:00", "requests": {FREE: 45, CHAT: 100}})

    prepared = prepare(RunRequest(tags=["smoke"], model=GEMMA), fake_store, pipeline, with_key(), now=now)

    assert prepared.budget[FREE] == {"used": 0, "limit": 45}
    with pytest.raises(runner.BudgetRefused, match=f"{CHAT}: 100 used today"):
        prepare(RunRequest(tags=["smoke"]), fake_store, pipeline, with_key(), now=now)


def test_openrouters_count_is_used_when_it_leaves_fewer_requests(openrouter_api, pipeline, fake_store):
    openrouter_api.free = FreeRequests(used=30, limit=50, remaining=20)
    fake_store.create_run({"id": "own", "status": "completed", "trigger": "cli",
                           "started_at": utc_now().isoformat(), "requests": {FREE: 5}})

    with pytest.raises(runner.BudgetRefused) as error:
        prepare(RunRequest(limit=25, model=GEMMA), fake_store, pipeline, with_key())

    assert str(error.value) == (f"{FREE}: 25 used today + 25 needed > budget 45 "
                                "(OpenRouter counts 30 of 50 used, so 20 are left)")
    assert prepare(RunRequest(limit=20, model=GEMMA), fake_store, pipeline, with_key()).budget[FREE]["used"] == 25
    assert openrouter_api.requests == []


def test_the_own_count_is_used_when_it_leaves_fewer_requests(openrouter_api, pipeline, fake_store):
    fake_store.create_run({"id": "own", "status": "completed", "trigger": "cli",
                           "started_at": utc_now().isoformat(), "requests": {FREE: 40}})

    with pytest.raises(runner.BudgetRefused, match="40 used today \\+ 6 needed > budget 45$"):
        prepare(RunRequest(tags=["smoke"], model=GEMMA), fake_store, pipeline, with_key())


def test_a_run_is_refused_when_openrouters_count_cant_be_read(openrouter_api, pipeline, fake_store, fake_embedding):
    openrouter_api.free = CheckFailed("ConnectTimeout")

    with pytest.raises(runner.ProviderUnreachable, match="OpenRouter can't be reached") as error:
        prepare(RunRequest(tags=["smoke"], model=GEMMA), fake_store, pipeline, with_key())

    assert error.value.status == 503
    assert openrouter_api.requests == [] and fake_embedding.embedded_texts == []


# --- Attempts, used-up quotas and waiting


def test_every_attempt_counts_and_waiting_isnt_latency(openrouter_api, pipeline, fake_store):
    openrouter_api.replies = [refused(429, Retry_After="12"), "Kai is a Team Lead."]
    openrouter_api.seconds = [1.0, 3.0]

    _, status, run, _ = run_model(openrouter_api, RunRequest(case_ids=["who-is-kai"], model=GEMMA), fake_store,
                                  pipeline)

    [result] = run["results"]
    assert status == "completed" and result["status"] == "evaluated"
    assert run["requests"][FREE] == 2
    assert openrouter_api.slept == [12.0]
    assert result["latency_ms"] == 4000
    assert sum(use["requests"] for use in result["usage"]["answer"]) == 2


def test_a_retry_keeps_the_runs_pace(openrouter_api, pipeline, fake_store):
    openrouter_api.replies = [refused(429, Retry_After="2"), "Kai is a Team Lead."]

    _, _, run, _ = run_model(openrouter_api, RunRequest(case_ids=["who-is-kai"], model=GEMMA), fake_store, pipeline,
                             interval=10)

    # The first request started at 0 and took 1 second; after the wait of 2 there are 7 left of 10.
    assert openrouter_api.slept == [2.0, 7.0]
    assert run["results"][0]["latency_ms"] == 2000


def test_the_budgets_last_request_is_never_retried(openrouter_api, pipeline, fake_store):
    openrouter_api.replies = [refused(429, Retry_After="12")]

    _, status, run, backend = run_model(openrouter_api, RunRequest(tags=["smoke"], model=GEMMA), fake_store, pipeline,
                                        budget_left=1)

    assert status == "partial"
    assert len(openrouter_api.requests) == 1 and openrouter_api.slept == []
    assert run["requests"][FREE] == 1
    first, second = run["results"][:2]
    assert (first["status"], first["reason"]) == ("not_evaluated", "busy: the model was busy")
    assert second["reason"] == f"stopped early: daily budget reached for {FREE}"
    assert backend.asked == []


def test_a_used_up_quota_ends_the_run_at_once(openrouter_api, pipeline, fake_store, fake_embedding):
    openrouter_api.replies = ["One.", "Two.", "Three.", refused(429, Retry_After="40000"), "Never sent."]

    _, status, run, _ = run_model(openrouter_api, RunRequest(limit=10, model=GEMMA), fake_store, pipeline)

    reason = f"stopped early: daily quota used up for {FREE}"
    assert status == "partial"
    assert [r["status"] for r in run["results"]] == ["evaluated"] * 3 + ["not_evaluated"] * 7
    assert {r["reason"] for r in run["results"][3:]} == {reason}
    assert run["summary"]["stop_reason"] == reason
    assert len(openrouter_api.requests) == 4 and run["requests"][FREE] == 4
    assert len(fake_embedding.embedded_texts) == 4


def test_the_kind_of_failure_is_the_cases_reason(openrouter_api, pipeline, fake_store):
    openrouter_api.replies = [openai.APITimeoutError(request=SDK_REQUEST), "Kai is a Team Lead."]

    _, status, run, _ = run_model(openrouter_api, RunRequest(case_ids=["who-is-kai", "rates"], model=GEMMA),
                                  fake_store, pipeline)

    first, second = run["results"]
    assert (first["status"], first["reason"]) == ("not_evaluated", "timeout: the model reached its time limit")
    assert second["status"] == "evaluated" and status == "partial"
    assert NO_ANSWER not in repr(run)


def test_no_other_model_steps_in_for_one_that_fails(openrouter_api, pipeline, fake_store):
    openrouter_api.replies = [refused(404)]

    _, _, run, _ = run_model(openrouter_api, RunRequest(case_ids=["who-is-kai"], model=GEMMA), fake_store, pipeline)

    assert {request["model"] for request in openrouter_api.requests} == {"google/gemma-4-31b-it:free"}
    assert run["results"][0]["answer_mode"] == "extractive"
