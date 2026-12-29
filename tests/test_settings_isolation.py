"""The test suite must never pick up real credentials or settings (e.g. from a local .env)."""

import pytest
from pydantic import ValidationError

from app.core.config import Settings, get_settings
from conftest import PLACEHOLDER_SETTINGS


def assert_placeholder_settings(settings: Settings) -> None:
    assert settings.supabase_url == PLACEHOLDER_SETTINGS["SUPABASE_URL"]
    assert settings.supabase_anon_key == PLACEHOLDER_SETTINGS["SUPABASE_ANON_KEY"]
    assert settings.supabase_service_role_key == PLACEHOLDER_SETTINGS["SUPABASE_SERVICE_ROLE_KEY"]
    assert settings.openai_api_key == PLACEHOLDER_SETTINGS["OPENAI_API_KEY"]
    assert settings.anthropic_api_key == PLACEHOLDER_SETTINGS["ANTHROPIC_API_KEY"]
    assert settings.ai_provider == "openai"
    assert not settings.openai_base_url  # empty -> default OpenAI endpoint
    assert settings.openai_chat_model == PLACEHOLDER_SETTINGS["OPENAI_CHAT_MODEL"]
    assert settings.openai_embed_model == PLACEHOLDER_SETTINGS["OPENAI_EMBED_MODEL"]
    assert settings.embedding_dimensions == 1536
    assert settings.embedding_batch_size == 100
    assert settings.embedding_send_dimensions is True
    assert not settings.seed_token
    assert settings.environment == "test"
    assert settings.dd_api_key == ""
    assert settings.observability_enabled is False


def test_settings_use_placeholder_values():
    assert_placeholder_settings(get_settings())


def test_placeholders_override_conflicting_env_file(tmp_path):
    """Environment variables (set by conftest) beat any value in a .env file."""
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join([
            "SUPABASE_URL=https://real-project.supabase.co",
            "SUPABASE_ANON_KEY=real-anon",
            "SUPABASE_SERVICE_ROLE_KEY=real-service-role",
            "OPENAI_API_KEY=AIza-real-gemini-key",
            "OPENAI_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/",
            "OPENAI_CHAT_MODEL=gemini-3.5-flash",
            "OPENAI_EMBED_MODEL=gemini-embedding-2",
            "EMBEDDING_DIMENSIONS=768",
            "EMBEDDING_BATCH_SIZE=1",
            "EMBEDDING_SEND_DIMENSIONS=false",
            "ANTHROPIC_API_KEY=real-anthropic",
            "AI_PROVIDER=anthropic",
            "SEED_TOKEN=real-admin-token",
            "ENVIRONMENT=production",
            "DD_API_KEY=real-datadog-key",
            "OBSERVABILITY_ENABLED=true",
        ]),
        encoding="utf-8",
    )

    assert_placeholder_settings(Settings(_env_file=env_file))


def test_unknown_env_file_lines_are_ignored(tmp_path):
    """A .env can hold values for other tools (e.g. DD_APP_KEY for evals); the app ignores them."""
    env_file = tmp_path / ".env"
    env_file.write_text("DD_APP_KEY=real-app-key\nSOME_UNKNOWN=1\n", encoding="utf-8")

    settings = Settings(_env_file=env_file)

    assert_placeholder_settings(settings)
    assert "real-app-key" not in repr(settings.model_dump())
    assert not hasattr(settings, "dd_app_key")


def test_missing_required_setting_still_fails(tmp_path, monkeypatch):
    monkeypatch.delenv("SUPABASE_URL")
    with pytest.raises(ValidationError) as error:
        Settings(_env_file=tmp_path / "missing.env")
    assert [e["loc"] for e in error.value.errors()] == [("supabase_url",)]


def test_datadog_key_in_env_file_does_not_turn_tracing_on(tmp_path):
    """A developer's .env with a Datadog key still leaves tracing off in tests."""
    from app.core import observability

    env_file = tmp_path / ".env"
    env_file.write_text("DD_API_KEY=real-datadog-key\nOBSERVABILITY_ENABLED=true\n", encoding="utf-8")

    assert observability.setup(Settings(_env_file=env_file)) is False


# --- Evaluation settings (app/evaluation/) -------------------------------------


def _eval_settings(tmp_path, monkeypatch, **env):
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    return Settings(_env_file=tmp_path / "missing.env")


def test_evaluation_defaults_fit_the_free_tier(tmp_path, monkeypatch):
    settings = _eval_settings(tmp_path, monkeypatch)

    assert settings.eval_judge_model == "gemini-3.5-flash-lite"
    assert settings.eval_metric_labels == ("faithfulness", "contextual_recall")
    assert settings.eval_include_reason is False
    assert settings.eval_request_interval_seconds == 6.0
    assert settings.eval_daily_budgets == {"gemini-3.5-flash": 10, "gemini-3.5-flash-lite": 400}
    assert settings.eval_thresholds() == {"faithfulness": 0.8, "contextual_recall": 0.7}


@pytest.mark.parametrize("env, field", [
    ({"EVAL_THRESHOLD_FAITHFULNESS": "1.5"}, "eval_threshold_faithfulness"),
    ({"EVAL_REQUEST_INTERVAL_SECONDS": "-1"}, "eval_request_interval_seconds"),
    ({"EVAL_JUDGE_MODEL": ""}, "eval_judge_model"),
    ({"EVAL_JUDGE_MODEL": "   "}, "eval_judge_model"),
    ({"EVAL_METRICS": "contextual_recall"}, "eval_metrics"),
    ({"EVAL_METRICS": "faithfulness,bleu"}, "eval_metrics"),
    ({"EVAL_DAILY_BUDGETS": '{"m": -1}'}, "eval_daily_budgets"),
])
def test_invalid_evaluation_settings_are_refused(tmp_path, monkeypatch, env, field):
    with pytest.raises(ValidationError) as error:
        _eval_settings(tmp_path, monkeypatch, **env)
    assert [e["loc"] for e in error.value.errors()] == [(field,)]


@pytest.mark.parametrize("env, key", [
    ({}, "default"), ({"EVAL_CHAT_MODEL": "  "}, "default"),
    ({"EVAL_CHAT_MODEL": " nemotron-3.5-super-vl "}, "nemotron-3.5-super-vl"),
])
def test_evaluation_runs_are_answered_by_the_configured_model_unless_named(tmp_path, monkeypatch, env, key):
    monkeypatch.delenv("EVAL_CHAT_MODEL", raising=False)
    assert _eval_settings(tmp_path, monkeypatch, **env).eval_chat_model == key


def test_all_four_metrics_load_in_display_order(tmp_path, monkeypatch):
    settings = _eval_settings(
        tmp_path, monkeypatch,
        EVAL_METRICS="faithfulness,answer_relevancy,contextual_precision,contextual_recall",
    )

    assert settings.eval_metric_labels == (
        "faithfulness", "contextual_recall", "answer_relevancy", "contextual_precision",
    )
    assert set(settings.eval_thresholds()) == set(settings.eval_metric_labels)


def test_budgets_parse_from_json(tmp_path, monkeypatch):
    settings = _eval_settings(tmp_path, monkeypatch, EVAL_DAILY_BUDGETS='{"gemini-3.5-flash-lite": 120}')

    assert settings.eval_daily_budgets == {"gemini-3.5-flash-lite": 120}
