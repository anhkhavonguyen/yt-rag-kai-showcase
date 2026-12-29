"""The deployment files: what a deployment without any new setting does, and which secrets are declared."""

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.main
from app.core.config import Settings, get_settings
from app.services.llm import catalog, registry
from conftest import PLACEHOLDER_SETTINGS

ROOT = Path(__file__).resolve().parents[1]
NEW_SETTINGS = ("OPENROUTER_API_KEY", "OPENROUTER_ALLOW_PAID", "LLM_MODELS", "CHAT_FALLBACK_MODELS", "EVAL_CHAT_MODEL")


def blueprint() -> dict:
    """{variable: its lines after the key} of render.yaml, without comments."""
    text = "\n".join(line.split(" #")[0].rstrip() for line in (ROOT / "render.yaml").read_text(encoding="utf-8").splitlines())
    return {name: rest.strip() for name, rest in re.findall(r"- key: (\w+)\n([^\n]*)", text)}


def deployed(monkeypatch, **overrides) -> Settings:
    """The settings of a deployment with the Blueprint's values, placeholder secrets and nothing else."""
    for name in NEW_SETTINGS:
        monkeypatch.delenv(name, raising=False)
    for name, line in blueprint().items():
        if line.startswith("value:"):
            monkeypatch.setenv(name, line.removeprefix("value:").strip().strip('"'))
        else:
            monkeypatch.setenv(name, PLACEHOLDER_SETTINGS.get(name, ""))
    for name, value in overrides.items():
        monkeypatch.setenv(name, value)
    return Settings(_env_file=None)


def test_the_openrouter_key_is_an_optional_secret_and_the_service_stays_free():
    declared = blueprint()

    assert declared["OPENROUTER_API_KEY"] == "sync: false"
    # The app's default applies, and a sync can't overwrite what the owner sets.
    assert not {"CHAT_FALLBACK_MODELS", "OPENROUTER_ALLOW_PAID", "LLM_MODELS", "EVAL_CHAT_MODEL"} & set(declared)
    text = (ROOT / "render.yaml").read_text(encoding="utf-8")
    assert re.findall(r"^\s+plan: (\w+)", text, re.M) == ["free"]
    assert text.count("- type:") == 1


def test_the_blueprint_alone_activates_the_default_fallback(monkeypatch):
    settings = deployed(monkeypatch)

    assert registry.announce_fallback(settings) == ("gemini-3.5-flash-lite",)
    assert {spec.provider for key, spec in catalog.models(settings).items()
            if catalog.unavailable_reason(spec, settings) is None} == {"google"}


def test_the_fallback_can_be_turned_off_in_the_environment(monkeypatch):
    assert registry.announce_fallback(deployed(monkeypatch, CHAT_FALLBACK_MODELS="off")) == ()


@pytest.mark.parametrize("settings_from", ["blueprint", "before"])
def test_the_app_starts_and_answers_without_the_new_settings(monkeypatch, rag, fake_db, settings_from):
    """`before`: a deployment that isn't on Gemini, as in the other tests' settings."""
    if settings_from == "blueprint":
        fresh = deployed(monkeypatch)
    else:
        for name in NEW_SETTINGS:
            monkeypatch.delenv(name, raising=False)
        fresh = Settings(_env_file=None)
    for name in Settings.model_fields:
        monkeypatch.setattr(get_settings(), name, getattr(fresh, name))

    async def nothing(*args, **kwargs):
        return None

    for name in ("connect", "initialize_schema", "disconnect"):
        monkeypatch.setattr(app.main.db, name, nothing)
    fake_db.search_results = [{"chunk_id": "a#1", "source": "a.md", "text": "Kai builds apps.", "similarity": 0.9}]

    with TestClient(app.main.app) as client:  # runs the start and the shutdown
        response = client.post("/answer", json={"query": "What can Kai do?"})

    assert response.status_code == 200
    assert response.json()["debug"]["answer_mode"] == "generated"


def test_the_guide_covers_openrouter_and_the_fallback():
    guide = (ROOT / "DEPLOYMENT.md").read_text(encoding="utf-8")
    section = guide.split("## 8. Optional: OpenRouter (free models)")[1].split("\n## ")[0]

    assert f"Evaluation uses at most {app.main.quotas.DEFAULT_OPENROUTER_BUDGET} of the 50" in section
    for named in ("credit limit", "https://openrouter.ai/settings/privacy", "midnight UTC", "list --check",
                  "**doesn't ask**", "CHAT_FALLBACK_MODELS=off", "gemini-3.5-flash-lite,gemma-4-31b", "Shared quota",
                  "sends visitors' questions to OpenRouter"):
        assert named in section
    # Links from the README and the settings template point to this heading.
    assert "DEPLOYMENT.md#8-optional-openrouter-free-models" in (ROOT / "README.md").read_text(encoding="utf-8")
