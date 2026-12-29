"""Contract tests: the DeepEval 4.3.7 behaviors app/evaluation relies on.

Real DeepEval metrics run against scripted judges that return schema instances.
Sockets are blocked, so any network attempt (telemetry, a hosted service, a
default model) fails the test. If a DeepEval upgrade changes a call count, the
schema handshake or how ambiguous claims are scored, these tests fail before
scores silently shift.
"""

import asyncio
import json
import os
import socket
import subprocess
import sys
import typing
from types import SimpleNamespace

import pytest

from app.core import usage
from app.core.config import Settings
from app.evaluation import metrics as metrics_module
from app.evaluation import scoring
from app.evaluation.judge import BudgetReached, JudgeRateLimited, RequestPacer, RunBudget, create_judge
from app.evaluation.metrics import build_metrics, build_test_case, load_deepeval, measure

MODULES = load_deepeval()
DeepEvalBaseLLM = MODULES.models.DeepEvalBaseLLM

ANSWERABLE = SimpleNamespace(
    answerable=True,
    question="Where did Kai work before Orient Software?",
    expected_answer="Kai was a Software Engineer at DXC Technology Vietnam from 2014 to 2016.",
)
UNANSWERABLE = SimpleNamespace(answerable=False, question="What are Kai's rates?",
                               expected_answer="The profile doesn't cover Kai's rates.")
PASSAGES = [{"chunk_id": "kai_dxc_v1#1", "text": "From 2014 to 2016 Kai was a Software Engineer at DXC."},
            {"chunk_id": "kai_overview_v1#1", "text": "Kai is a Team Lead in Ho Chi Minh City."}]
ANSWER = "Kai worked at DXC Technology Vietnam. Kai also speaks German."
THRESHOLDS = Settings().eval_thresholds() | {"answer_relevancy": 0.7, "contextual_precision": 0.7}


LOOPBACK = {"127.0.0.1", "::1", "localhost"}


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Refuse every connection except loopback (asyncio's own self-pipe on Windows)."""
    attempts = []
    real_connect, real_connect_ex = socket.socket.connect, socket.socket.connect_ex

    def host_of(address):
        return address[0] if isinstance(address, tuple) else address

    def guarded(real):
        def connect(self, address, *args, **kwargs):
            if host_of(address) in LOOPBACK:
                return real(self, address, *args, **kwargs)
            attempts.append(address)
            raise OSError("network blocked in contract tests")
        return connect

    def refuse_create_connection(address, *args, **kwargs):
        attempts.append(address)
        raise OSError("network blocked in contract tests")

    monkeypatch.setattr(socket.socket, "connect", guarded(real_connect))
    monkeypatch.setattr(socket.socket, "connect_ex", guarded(real_connect_ex))
    monkeypatch.setattr(socket, "create_connection", refuse_create_connection)
    yield
    assert not attempts, f"DeepEval tried to open a connection: {attempts[:3]}"


def _item_class(schema):
    """The item class of a `verdicts: List[Item]` field."""
    return typing.get_args(schema.model_fields["verdicts"].annotation)[0]


class ScriptedJudge(DeepEvalBaseLLM):
    """A DeepEval model that answers each schema with a scripted instance and records every call."""

    def __init__(self, verdicts=("yes", "yes"), claims=("Kai worked at DXC.", "Kai speaks German.")):
        self.calls: list[tuple[str, str]] = []
        self.verdicts = list(verdicts)
        self.claims = list(claims)
        super().__init__(model="scripted-judge")

    def load_model(self, *args, **kwargs):
        return self

    def get_model_name(self, *args, **kwargs):
        return "scripted-judge"

    def _answer(self, schema):
        fields = schema.model_fields
        if "truths" in fields:
            return schema(truths=["Kai was a Software Engineer at DXC from 2014 to 2016."])
        if "claims" in fields:
            return schema(claims=self.claims)
        if "statements" in fields:
            return schema(statements=["Kai worked at DXC Technology Vietnam.", "Kai also speaks German."])
        if "verdicts" in fields:
            item = _item_class(schema)
            return schema(verdicts=[item(verdict=v, reason="scripted") for v in self.verdicts])
        if set(fields) == {"reason"}:
            return schema(reason="scripted reason")
        raise AssertionError(f"unexpected schema {schema.__name__}")

    def generate(self, prompt, schema=None, **kwargs):
        self.calls.append(("generate", schema.__name__ if schema else None))
        return self._answer(schema)

    async def a_generate(self, prompt, schema=None, **kwargs):
        self.calls.append(("a_generate", schema.__name__ if schema else None))
        return self._answer(schema)


def measure_one(case, judge, enabled, include_reason=False):
    built = build_metrics(case, judge, enabled, THRESHOLDS, include_reason)
    test_case = build_test_case(case, ANSWER, PASSAGES)
    return built, asyncio.run(measure(built, test_case))


# --- The schema handshake -------------------------------------------------------------


def test_async_mode_calls_a_generate_with_a_schema():
    judge = ScriptedJudge()

    measure_one(ANSWERABLE, judge, ("faithfulness", "contextual_recall"))

    assert judge.calls
    assert all(method == "a_generate" for method, _ in judge.calls)
    assert all(schema is not None for _, schema in judge.calls)


# --- Ambiguous claims ------------------------------------------------------------------


def test_ambiguous_claim_counts_as_unfaithful_only_with_the_penalty():
    judge = ScriptedJudge(verdicts=("yes", "borderline"))
    _, results = measure_one(ANSWERABLE, judge, ("faithfulness",))

    unpenalized = MODULES.metrics.FaithfulnessMetric(
        threshold=0.8, model=ScriptedJudge(verdicts=("yes", "borderline")), eval_mode="llm",
        include_reason=False, async_mode=True,
    )
    asyncio.run(unpenalized.a_measure(build_test_case(ANSWERABLE, ANSWER, PASSAGES), _show_indicator=False))

    assert results["faithfulness"]["score"] == 0.5
    assert results["faithfulness"]["passed"] is False
    assert unpenalized.score == 1.0


# --- Judge call counts (D5's table) --------------------------------------------------------


@pytest.mark.parametrize("label", list(scoring.JUDGE_CALLS))
@pytest.mark.parametrize("include_reason", [False, True])
def test_judge_calls_per_metric_match_the_estimate(label, include_reason):
    judge = ScriptedJudge()

    measure_one(ANSWERABLE, judge, (label,), include_reason)

    assert len(judge.calls) == scoring.JUDGE_CALLS[label][1 if include_reason else 0]


def test_default_settings_make_4_calls_answerable_and_3_unanswerable():
    settings = Settings()
    answerable, unanswerable = ScriptedJudge(), ScriptedJudge()

    measure_one(ANSWERABLE, answerable, settings.eval_metric_labels)
    _, results = measure_one(UNANSWERABLE, unanswerable, settings.eval_metric_labels)

    assert len(answerable.calls) == 4
    assert len(unanswerable.calls) == 3
    assert set(results) == {"faithfulness"}


def test_reasons_are_stored_only_when_asked_for():
    _, without = measure_one(ANSWERABLE, ScriptedJudge(), ("faithfulness",))
    _, with_reason = measure_one(ANSWERABLE, ScriptedJudge(), ("faithfulness",), include_reason=True)

    assert without["faithfulness"]["reason"] is None
    assert with_reason["faithfulness"]["reason"] == "scripted reason"


# --- Never DeepEval's default model ----------------------------------------------------------


@pytest.mark.parametrize("enabled", [
    ("faithfulness", "contextual_recall"),
    ("faithfulness", "contextual_recall", "answer_relevancy", "contextual_precision"),
    ("faithfulness",),
])
def test_every_metric_uses_our_judge(enabled):
    judge = ScriptedJudge()

    built = build_metrics(ANSWERABLE, judge, enabled, THRESHOLDS, False)

    assert set(built) == set(enabled)
    for metric in built.values():
        assert metric.model is judge
        assert metric.using_native_model is False
        assert str(metric.eval_mode) == "llm"


def test_build_metrics_refuses_to_run_without_the_judge():
    with pytest.raises(ValueError):
        build_metrics(ANSWERABLE, None, ("faithfulness",), THRESHOLDS, False)


def test_eval_mode_setting_cannot_switch_away_from_the_judge(monkeypatch):
    monkeypatch.setenv("DEEPEVAL_EVAL_MODE", "system_one")

    built = build_metrics(ANSWERABLE, ScriptedJudge(), ("faithfulness",), THRESHOLDS, False)

    assert str(built["faithfulness"].eval_mode) == "llm"


def test_faithfulness_is_built_with_the_ambiguity_penalty():
    built = build_metrics(ANSWERABLE, ScriptedJudge(), ("faithfulness", "contextual_recall"), THRESHOLDS, False)

    assert built["faithfulness"].penalize_ambiguous_claims is True
    assert built["faithfulness"].threshold == 0.8
    assert built["contextual_recall"].threshold == 0.7


# --- measure(): failures ------------------------------------------------------------------------


class FailingJudge(ScriptedJudge):
    def __init__(self, error):
        self.error = error
        super().__init__()

    async def a_generate(self, prompt, schema=None, **kwargs):
        raise self.error


def test_a_failing_metric_is_recorded_by_type():
    _, results = measure_one(ANSWERABLE, FailingJudge(RuntimeError("provider detail secret-xyz")), ("faithfulness",))

    assert results == {"faithfulness": {"error": "RuntimeError"}}


@pytest.mark.parametrize("error", [BudgetReached("m"), JudgeRateLimited("m")])
def test_budget_and_rate_limit_stops_propagate(error):
    with pytest.raises(type(error)):
        measure_one(ANSWERABLE, FailingJudge(error), ("faithfulness",))


# --- GeminiJudge end to end, through JudgeClient and a fake OpenAI client --------------------------


class SchemaReplies:
    """A fake chat-completions endpoint that answers each json_schema request with valid JSON."""

    def __init__(self):
        self.requests = []

    async def create(self, **request):
        self.requests.append(request)
        name = request["response_format"]["json_schema"]["name"]
        content = {
            "Truths": {"truths": ["Kai was at DXC from 2014 to 2016."]},
            "Claims": {"claims": ["Kai worked at DXC."]},
            "Verdicts": {"verdicts": [{"verdict": "yes", "reason": "supported"}]},
        }.get(name, {"reason": "because"})
        message = SimpleNamespace(content=json.dumps(content))
        return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=None)


def test_gemini_judge_runs_the_default_metrics_within_the_budget():
    endpoint = SchemaReplies()
    client = SimpleNamespace(chat=SimpleNamespace(completions=endpoint))
    settings = Settings()
    budget = RunBudget({settings.eval_judge_model: 400})
    judge = create_judge(settings, RequestPacer(0), budget, clients=(client, None))

    assert isinstance(judge, DeepEvalBaseLLM)
    assert judge.get_model_name() == "gemini-3.5-flash-lite"
    _, results = measure_one(ANSWERABLE, judge, settings.eval_metric_labels)

    assert results["faithfulness"]["score"] == 1.0
    assert results["contextual_recall"]["score"] == 1.0
    assert len(endpoint.requests) == 4
    assert budget.counts == {"gemini-3.5-flash-lite": 4}
    assert {r["model"] for r in endpoint.requests} == {"gemini-3.5-flash-lite"}


class CountedReplies(SchemaReplies):
    """The same endpoint for every metric's schema, reporting a served model and tokens."""

    async def create(self, **request):
        reply = await super().create(**request)
        name = request["response_format"]["json_schema"]["name"]
        if name == "Statements":
            reply.choices[0].message.content = json.dumps({"statements": ["Kai worked at DXC."]})
        reply.model = "gemini-3.5-flash-lite-001"
        reply.usage = SimpleNamespace(prompt_tokens=100, completion_tokens=10, total_tokens=130)
        return reply


@pytest.mark.parametrize("case, expected", [(ANSWERABLE, 7), (UNANSWERABLE, 5)])
def test_every_judge_request_reaches_the_usage_collector(case, expected):
    """DeepEval runs steps in its own asyncio tasks; they must share the case's collector."""
    endpoint = CountedReplies()
    client = SimpleNamespace(chat=SimpleNamespace(completions=endpoint))
    settings = Settings()
    judge = create_judge(settings, RequestPacer(0), RunBudget({settings.eval_judge_model: 400}), clients=(client, None))
    built = build_metrics(case, judge, tuple(scoring.METRIC_LABELS), THRESHOLDS, False)

    async def measured():
        with usage.collect() as used:
            results = await measure(built, build_test_case(case, ANSWER, PASSAGES))
        return used.to_dict(), results

    used, results = asyncio.run(measured())

    assert all("score" in entry for entry in results.values()), results
    assert len(endpoint.requests) == expected
    assert used == {"judge": [{
        "model": "gemini-3.5-flash-lite", "served_model": "gemini-3.5-flash-lite-001", "requests": expected,
        "input_tokens": 100 * expected, "output_tokens": 30 * expected,
    }]}


# --- Environment and import isolation -------------------------------------------------------------


def test_load_deepeval_overwrites_the_opt_outs(monkeypatch):
    monkeypatch.setenv("DEEPEVAL_TELEMETRY_OPT_OUT", "0")
    monkeypatch.setenv("DEEPEVAL_DISABLE_DOTENV", "0")
    monkeypatch.setenv("DEEPEVAL_FILE_SYSTEM", "READ_WRITE")

    modules = load_deepeval()

    assert os.environ["DEEPEVAL_TELEMETRY_OPT_OUT"] == "1"
    assert os.environ["DEEPEVAL_DISABLE_DOTENV"] == "1"
    assert os.environ["DEEPEVAL_FILE_SYSTEM"] == "READ_ONLY"
    assert modules.version == "4.3.7"


def test_deepeval_is_installed_check_needs_no_import():
    assert metrics_module.deepeval_installed() is True


def test_importing_the_app_does_not_import_deepeval():
    code = "import app.main, sys; print('deepeval' in sys.modules)"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "False"
