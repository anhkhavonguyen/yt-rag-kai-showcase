"""`python -m app.evaluation`: exit codes, the estimate, confirmation, settings errors and Ctrl-C."""

import pytest
from pydantic import BaseModel, ValidationError

from app.evaluation import __main__ as cli
from app.evaluation.store import utc_now
from app.services.llm import openrouter
from test_evaluation_runner import ROWS, FakeBackend, eval_settings, seed_defaults

CHAT = "test-chat-model"
JUDGE = "gemini-3.5-flash-lite"


@pytest.fixture
def pipeline(rag, fake_db):
    seed_defaults(fake_db)
    fake_db.search_results = list(ROWS)
    return rag


def run(argv, store, rag, settings=None, backend=None, answer="y"):
    asked = []

    def input_fn(prompt):
        asked.append(prompt)
        return answer

    code = cli.main(argv, settings=settings or eval_settings(), store=store, rag=rag, input_fn=input_fn,
                    backend=backend or FakeBackend())
    return code, asked


def test_all_passing_exits_0_and_stores_a_cli_run(pipeline, fake_store, capsys):
    code, _ = run(["--tag", "smoke", "--yes"], fake_store, pipeline)

    assert code == cli.EXIT_PASSED
    [run_row] = fake_store.runs.values()
    assert run_row["trigger"] == "cli" and run_row["status"] == "completed"
    out = capsys.readouterr().out
    assert "PASS  who-is-kai" in out
    assert "6/6 passed" in out
    assert f"Run ID: {run_row['id']}" in out


def test_a_failing_case_exits_2(pipeline, fake_store, capsys):
    backend = FakeBackend(script={("rates", "faithfulness"): 0.5})

    code, _ = run(["--tag", "smoke", "--yes"], fake_store, pipeline, backend=backend)

    assert code == cli.EXIT_FAILED
    assert "FAIL  rates" in capsys.readouterr().out


def test_a_refused_run_exits_1_with_no_model_request(pipeline, fake_store, fake_chat, fake_embedding, capsys):
    code, _ = run(["--case", "nope", "--yes"], fake_store, pipeline)

    assert code == cli.EXIT_ERROR
    assert fake_store.runs == {}
    assert fake_chat.calls == [] and fake_embedding.embedded_texts == []
    assert "nope" in capsys.readouterr().err


def test_a_budget_refusal_exits_1(pipeline, fake_store, fake_chat, capsys):
    fake_store.create_run({"id": "earlier", "status": "completed", "trigger": "cli",
                           "started_at": utc_now().isoformat(), "requests": {CHAT: 8}})
    settings = eval_settings(eval_daily_budgets={CHAT: 10, JUDGE: 400})

    code, _ = run(["--tag", "smoke", "--yes"], fake_store, pipeline, settings=settings)

    assert code == cli.EXIT_ERROR
    assert "budget 10" in capsys.readouterr().err
    assert fake_chat.calls == []
    assert list(fake_store.runs) == ["earlier"]


def test_the_estimate_lists_requests_per_model_and_budget_use(pipeline, fake_store, capsys):
    run(["--tag", "smoke"], fake_store, pipeline, answer="n")

    out = capsys.readouterr().out
    assert "Estimated Gemini requests: 35" in out
    assert f"{CHAT}" in out and "today: 0 used, 94 left after this run (budget 100)" in out
    assert "test-embed-model" in out and "(not budgeted)" in out
    assert JUDGE in out and "377 left after this run (budget 400)" in out


def test_the_estimate_names_who_answers_and_who_judges(pipeline, fake_store, monkeypatch, capsys):
    async def left_today(key):
        return openrouter.FreeRequests(used=0, limit=50, remaining=50)

    monkeypatch.setattr(openrouter, "free_requests", left_today)
    run(["--tag", "smoke"], fake_store, pipeline, answer="n")
    run(["--tag", "smoke"], fake_store, pipeline, answer="n",
        settings=eval_settings(eval_chat_model="nemotron-3.5-super-vl", openrouter_api_key="k"))

    out = capsys.readouterr().out
    assert f"Answered by {CHAT} (configured), judged by {JUDGE}" in out
    assert f"Answered by Nemotron 3.5 Super VL (OpenRouter, free), judged by {JUDGE}\nEstimated requests: 35" in out
    assert "39 left after this run (budget 45)" in out


def test_answering_no_exits_1_and_creates_no_run(pipeline, fake_store, fake_chat, capsys):
    code, asked = run(["--tag", "smoke"], fake_store, pipeline, answer="n")

    assert code == cli.EXIT_ERROR
    assert asked == ["Start this run? [y/N] "]
    assert fake_store.runs == {}
    assert fake_chat.calls == []


def test_reasons_flag_sets_include_reason(pipeline, fake_store):
    run(["--case", "who-is-kai", "--reasons", "--yes"], fake_store, pipeline)

    [run_row] = fake_store.runs.values()
    assert run_row["config"]["include_reason"] is True


def test_a_settings_error_prints_field_names_only(monkeypatch, capsys):
    class Model(BaseModel):
        supabase_url: int

    try:
        Model(supabase_url="secret-value-xyz")
    except ValidationError as error:
        failure = error

    def broken():
        raise failure

    monkeypatch.setattr(cli, "_import_settings", broken)

    code = cli.main(["--yes"])

    assert code == cli.EXIT_ERROR
    err = capsys.readouterr().err
    assert "SUPABASE_URL" in err
    assert "secret-value-xyz" not in err


def test_ctrl_c_marks_the_run_interrupted_and_exits_1(pipeline, fake_store, monkeypatch, capsys):
    async def interrupted(question, top_k=6, config=None):
        raise KeyboardInterrupt

    monkeypatch.setattr(pipeline, "answer_with_passages", interrupted)

    code, _ = run(["--case", "who-is-kai", "--yes"], fake_store, pipeline)

    assert code == cli.EXIT_ERROR
    [run_row] = fake_store.runs.values()
    assert run_row["status"] == "interrupted"
    assert "Interrupted" in capsys.readouterr().err


@pytest.mark.parametrize("argv", [["--limit", "0"], ["--top-k", "x"], ["--bogus"]])
def test_bad_arguments_exit_1(argv):
    with pytest.raises(SystemExit) as error:
        cli.parse_args(argv)
    assert error.value.code == cli.EXIT_ERROR
