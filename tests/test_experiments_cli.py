"""`python -m app.experiments`: commands, confirmation, exit codes and interruption."""

import pytest
from pydantic import ValidationError

import app.evaluation.__main__ as evaluation_cli
from app.core.config import Settings
from app.evaluation.judge import JudgeRateLimited
from app.experiments.__main__ import main
from test_evaluation_runner import JUDGE, FakeBackend, no_model_requests, refused
from test_experiment_runner import (  # noqa: F401 - lab, models_lab, openrouter_api and pipeline are fixtures
    SMOKE,
    BackendPerRun,
    compare_models,
    create_experiment,
    lab,
    models_lab,
    next_day,
    openrouter_api,
    pairs,
    pipeline,
)


def never_asked(prompt):
    raise AssertionError("asked for confirmation")


def run(lab, *argv, answer=never_asked, backend=None):  # noqa: F811
    return main(list(argv), lab=lab, input_fn=answer, backend=backend or FakeBackend())


def test_list_shows_experiments_newest_first(lab, capsys):  # noqa: F811
    assert run(lab, "list") == 0
    assert "No experiments yet" in capsys.readouterr().out
    create_experiment(lab.experiments, name="First")
    lab.experiments.update(create_experiment(lab.experiments, name="Second")["id"], {"conclusion": "Keep A."})

    assert run(lab, "list") == 0

    out = capsys.readouterr().out
    assert out.index("002") < out.index("001") and "Conclusion: Keep A." in out


def test_a_batch_runs_after_confirmation_and_exits_0(lab, capsys):  # noqa: F811
    experiment = create_experiment(lab.experiments)
    prompts = []

    status = run(lab, "run", "1", "--max-cases", "1", answer=lambda prompt: prompts.append(prompt) or "y")

    out = capsys.readouterr().out
    assert status == 0 and len(prompts) == 1
    assert "Estimated Gemini requests: 27" in out  # 3 chat, 3 embedding, 21 judge
    assert "5 case(s) left" in out and "not enough data" in out
    assert [r["trigger"] for r in lab.experiments.runs(experiment["id"])] == ["cli"] * 3


def test_reasons_are_planned_and_stored_on_request(lab, capsys):  # noqa: F811
    create_experiment(lab.experiments)

    assert run(lab, "run", "1", "--max-cases", "1", "--reasons", "--yes") == 0

    out = capsys.readouterr().out
    assert "Estimated Gemini requests: 39" in out and "with the judge's reasons" in out  # 33 judge instead of 21
    assert "(budget 400, resets " in out
    [stored] = lab.evaluations.results[next(iter(lab.evaluations.runs))]
    assert all(entry["reason"] for entry in stored["scores"].values())


def test_a_model_comparison_shows_each_model_and_quota(models_lab, capsys):  # noqa: F811
    models_lab.api.replies = [refused(404), "Kai."]
    compare_models(models_lab.lab, None, "gemma-4-31b")

    assert run(models_lab.lab, "run", "1", "--max-cases", "2", "--yes") == 2

    out = capsys.readouterr().out
    assert "Estimated requests: " in out and "Gemini requests" not in out
    assert "openrouter:free                 2" in out and " 00:00 UTC)" in out
    assert "answered by            google/gemma-4-31b-it:free (openrouter, host google-ai-studio)" in out
    assert f"not passed: {SMOKE[0]}: unavailable: the model was unavailable" in out


@pytest.mark.parametrize("answer", ["", "n", "no"])
def test_nothing_runs_without_confirmation(lab, fake_chat, fake_embedding, answer):  # noqa: F811
    experiment = create_experiment(lab.experiments)

    assert run(lab, "run", "1", answer=lambda prompt: answer) == 1

    assert no_model_requests(fake_chat, fake_embedding)
    assert lab.evaluations.runs == {} and lab.experiments.get(experiment["id"])["status"] == "draft"


def test_yes_skips_the_question(lab):  # noqa: F811
    create_experiment(lab.experiments)

    assert run(lab, "run", "1", "--yes") == 0


def test_unfinished_cases_exit_2(lab, capsys):  # noqa: F811
    create_experiment(lab.experiments)
    limited = BackendPerRun({}, {(SMOKE[0], "faithfulness"): JudgeRateLimited(JUDGE)})

    assert run(lab, "run", "1", "--yes", backend=limited) == 2
    assert "rate-limited" in capsys.readouterr().err


def test_a_failed_batch_exits_1(lab):  # noqa: F811
    class Broken(FakeBackend):
        def load(self):
            raise RuntimeError

    create_experiment(lab.experiments)

    assert run(lab, "run", "1", "--yes", backend=Broken()) == 1


def test_a_batch_that_cannot_start_exits_1_and_says_why(lab, capsys):  # noqa: F811
    create_experiment(lab.experiments)
    assert run(lab, "run", "7", "--yes") == 1
    assert "No experiment 007" in capsys.readouterr().err
    run(lab, "run", "1", "--yes")
    capsys.readouterr()

    assert run(lab, "run", "1", "--yes") == 1
    assert "resets at" in capsys.readouterr().err

    lab.experiments.is_ready = False
    assert run(lab, "list") == 1
    assert "sql/experiment_schema.sql" in capsys.readouterr().err


def test_show_prints_the_comparison(lab, capsys):  # noqa: F811
    create_experiment(lab.experiments)
    assert run(lab, "show", "1") == 0
    assert "No batch has run yet" in capsys.readouterr().out
    run(lab, "run", "1", "--yes", "--max-cases", "1")
    capsys.readouterr()

    assert run(lab, "show", "1") == 0

    out = capsys.readouterr().out
    assert "1 of 6 cases evaluated under every configuration" in out
    assert "[baseline]" in out and out.count("verdict: not enough data") == 2
    assert "tokens per answer      not reported in, not reported out" in out  # the fakes report none
    assert "No candidate beats the baseline" in out and "list prices" in out


@pytest.mark.parametrize("argv", [[], ["start"], ["run"], ["run", "0"], ["run", "1", "--max-cases", "0"], ["show", "x"]])
def test_bad_arguments_exit_1(argv):
    with pytest.raises(SystemExit) as exit_:
        main(argv)
    assert exit_.value.code == 1


def test_missing_settings_are_named_without_values(monkeypatch, capsys):
    def missing():
        try:
            Settings(_env_file=None, eval_judge_model=" ", temperature="SECRET")
        except ValidationError as exc:
            raise exc

    monkeypatch.setattr(evaluation_cli, "_import_settings", missing)

    assert main(["list"]) == 1

    err = capsys.readouterr().err
    assert "TEMPERATURE" in err and "SECRET" not in err


def test_ctrl_c_marks_the_run_interrupted_and_the_experiment_resumes(lab, monkeypatch, capsys):  # noqa: F811
    experiment = create_experiment(lab.experiments)
    answer, asked = lab.rag.answer_with_passages, []

    async def interrupted(question, top_k=6, config=None):
        asked.append(question)
        if len(asked) == 5:
            raise KeyboardInterrupt
        return await answer(question, top_k, config=config)

    monkeypatch.setattr(lab.rag, "answer_with_passages", interrupted)
    assert run(lab, "run", "1", "--yes") == 1
    assert "Run the same command to continue" in capsys.readouterr().err
    assert [r["status"] for r in lab.experiments.runs(experiment["id"])] == ["completed", "interrupted"]
    monkeypatch.setattr(lab.rag, "answer_with_passages", answer)

    for _ in range(2):
        next_day(lab)
        assert run(lab, "run", "1", "--yes") == 0

    done = pairs(lab, experiment)
    assert len(done) == len(set(done)) == 18
    assert lab.experiments.get(experiment["id"])["status"] == "completed"
