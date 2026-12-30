"""The model list: built-in entries, the owner's own, what is refused, and which models can be used."""

import json
import re
from pathlib import Path

import pytest

from app.core.config import DEFAULT_EVAL_DAILY_BUDGETS, Settings
from app.services.llm import catalog
from app.services.llm.catalog import CatalogError

GEMINI = "https://generativelanguage.googleapis.com/v1beta/openai/"
OPENROUTER_MODELS = {"gemma-4-31b", "nemotron-3.5-super-vl", "llama-4-scout", "qwen4-35b-a3b"}
ENTRY = {"provider": "openrouter", "model": "vendor/model-1:free", "host": "some-host"}
ROOT = Path(__file__).resolve().parents[1]


def settings(**values) -> Settings:
    return Settings(_env_file=None, **{"openai_base_url": GEMINI, "openai_chat_model": "gemini-3.5-flash", **values})


def reasons(given: Settings) -> dict:
    return {key: catalog.unavailable_reason(spec, given) for key, spec in catalog.models(given).items()}


# --- The list ---------------------------------------------------------------------------


def test_the_built_in_models():
    listed = catalog.models(settings())

    assert list(listed) == ["default", "gemini-3.5-flash-lite", "gemma-4-31b", "nemotron-3.5-super-vl",
                            "llama-4-scout", "qwen4-35b-a3b"]
    gemma, nemotron = listed["gemma-4-31b"], listed["nemotron-3.5-super-vl"]
    assert (gemma.model, gemma.host, gemma.json_replies) == (
        "google/gemma-4-31b-it:free", "google-ai-studio", "object")
    assert (nemotron.model, nemotron.host, nemotron.json_replies) == (
        "nvidia/nemotron-3.5-super-vl:free", "nvidia", "schema")
    for spec in (gemma, nemotron):
        assert (spec.reasoning, spec.max_output_tokens, spec.timeout_seconds, spec.max_retries) == ("off", 1000, 60, 1)
    assert all(spec.price for key, spec in listed.items() if key != "default")


def test_default_follows_the_existing_settings():
    spec = catalog.models(settings(openai_timeout_seconds=12, openai_max_retries=0))["default"]

    assert (spec.provider, spec.model, spec.host) == ("google", "gemini-3.5-flash", None)
    assert (spec.timeout_seconds, spec.max_retries, spec.max_output_tokens) == (12, 0, 1000)
    assert spec.quota == "gemini-3.5-flash"
    assert "gemini-3.5-flash" in spec.label


def test_default_with_anthropic():
    spec = catalog.models(settings(ai_provider="anthropic", anthropic_chat_model="claude-x"))["default"]

    assert (spec.provider, spec.model) == ("anthropic", "claude-x")


def test_default_cant_be_overridden():
    with pytest.raises(CatalogError, match="entry default.*OPENAI_CHAT_MODEL"):
        catalog.models(settings(llm_models={"default": ENTRY}))


def test_the_owner_adds_a_model_and_changes_a_built_in_one():
    listed = catalog.models(settings(openrouter_api_key="k", llm_models={
        "my-model": {**ENTRY, "label": "My model", "temperature": 0.3},
        "gemma-4-31b": {"timeout_seconds": 90},
    }))

    assert (listed["my-model"].label, listed["my-model"].temperature) == ("My model", 0.3)
    assert listed["gemma-4-31b"].timeout_seconds == 90
    assert listed["gemma-4-31b"].model == "google/gemma-4-31b-it:free"
    assert catalog.unavailable_reason(listed["my-model"], settings(openrouter_api_key="k")) is None


def test_the_list_is_read_from_the_environment(monkeypatch):
    monkeypatch.setenv("LLM_MODELS", json.dumps({"my-model": ENTRY}))
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")

    assert "my-model" in catalog.models(Settings(_env_file=None))


def readme_section() -> str:
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    return text[text.index("### Chat models"):text.index("### RAG Parameters")]


def test_the_documented_entry_works():
    """The example of the README and of .env.example is one valid entry, usable with a key."""
    examples = {re.search(r"LLM_MODELS=(\{.*\})", text).group(1)
                for text in ((ROOT / ".env.example").read_text(encoding="utf-8"), readme_section())}
    [example] = examples
    given = settings(openrouter_api_key="k", llm_models=json.loads(example))
    [key] = json.loads(example)

    assert catalog.models(given)[key].free
    assert reasons(given)[key] is None


def test_the_readme_lists_every_model_and_field():
    section = readme_section()
    for key, spec in catalog.models(settings()).items():
        [row] = [line for line in section.splitlines() if line.startswith(f"| `{key}` |")]
        assert key in ("default", "gemini-3.5-flash-lite") or f"`{spec.model}`" in row
        assert ("Blocked" in row) == (reasons(settings(openrouter_api_key="k"))[key] == "needs_credits")
    fields = {field.alias or name for name, field in catalog.ModelSpec.model_fields.items()} - {"key"}
    assert {line.split("`")[1] for line in section.splitlines() if line.startswith("| `")} >= fields


# --- What is refused --------------------------------------------------------------------------


@pytest.mark.parametrize("change, named", [
    ({"model": "openrouter/free"}, "model"),
    ({"model": "openrouter/auto"}, "model"),
    ({"model": "~z-ai/glm-latest:free"}, "model"),
    ({"model": "z-ai/glm-latest:free"}, "model"),
    ({"provider": "google", "model": "gemini-flash-latest"}, "model"),
    ({"model": "just-a-name"}, "model"),
    ({"model": "https://evil.example/model"}, "model"),
    ({"model": None}, "model"),
    ({"provider": "groq"}, "provider"),
    ({"provider": "https://evil.example/v1"}, "provider"),
    ({"base_url": "https://evil.example/v1"}, "base_url"),
    ({"api_key": "SECRET-xyz"}, "api_key"),
    ({"key": "other"}, "key"),
    ({"host": "https://evil.example"}, "host"),
    ({"temperature": 3}, "temperature"),
    ({"max_retries": 2}, "max_retries"),
    ({"reasoning": "SECRET-xyz"}, "reasoning"),
    ({"json": "yes"}, "json"),
    ({"price": {"input": 1}}, "price"),
])
def test_invalid_entries_are_refused_by_name(change, named):
    with pytest.raises(CatalogError) as refused:
        catalog.models(settings(llm_models={"my-model": {**ENTRY, **change}}))

    message = str(refused.value)
    assert "entry my-model" in message and named in message
    assert "SECRET-xyz" not in message and "evil.example" not in message


@pytest.mark.parametrize("missing", ["provider", "model"])
def test_an_entry_without_provider_or_model_is_refused(missing):
    entry = {field: value for field, value in ENTRY.items() if field != missing}

    with pytest.raises(CatalogError, match=f"entry my-model: {missing}"):
        catalog.models(settings(llm_models={"my-model": entry}))


@pytest.mark.parametrize("key", ["", "My Model", "a/b", "x" * 65])
def test_unusable_keys_are_refused(key):
    with pytest.raises(CatalogError, match="a key needs"):
        catalog.models(settings(llm_models={key: ENTRY}))


# --- Which models can be used ---------------------------------------------------------------


def test_without_an_openrouter_key_only_the_gemini_models_are_available():
    given = reasons(settings())

    assert {key for key, reason in given.items() if reason is None} == {"default", "gemini-3.5-flash-lite"}
    assert {given[key] for key in OPENROUTER_MODELS} == {"needs_key"}


def test_with_a_key_the_free_models_are_available_and_the_others_need_credits():
    given = reasons(settings(openrouter_api_key="k"))

    assert given["gemma-4-31b"] is None and given["nemotron-3.5-super-vl"] is None
    assert given["llama-4-scout"] == given["qwen4-35b-a3b"] == "needs_credits"


def test_a_paid_model_needs_permission_and_a_host():
    allowed = settings(openrouter_api_key="k", openrouter_allow_paid=True)
    with_host = settings(openrouter_api_key="k", openrouter_allow_paid=True,
                         llm_models={"llama-4-scout": {"host": "some-host"}})

    assert reasons(allowed)["llama-4-scout"] == "needs_host"
    assert reasons(with_host)["llama-4-scout"] is None


@pytest.mark.parametrize("base_url", [None, "", "https://api.openai.com/v1", "https://example.com/v1",
                                      "https://generativelanguage.googleapis.com.evil.example/v1"])
def test_flash_lite_needs_the_gemini_endpoint(base_url):
    assert reasons(settings(openai_base_url=base_url))["gemini-3.5-flash-lite"] == "other_endpoint"


def test_flash_lite_counts_on_the_judges_quota():
    given = settings()

    assert catalog.models(given)["gemini-3.5-flash-lite"].quota == given.eval_judge_model
    assert given.eval_judge_model in DEFAULT_EVAL_DAILY_BUDGETS


def test_free_openrouter_models_share_a_quota_and_paid_ones_have_their_own():
    listed = catalog.models(settings())

    assert listed["gemma-4-31b"].quota == listed["nemotron-3.5-super-vl"].quota == "openrouter:free"
    assert listed["llama-4-scout"].quota == "openrouter:meta-llama/llama-4-scout"


def test_reasons_are_explained_without_a_value():
    given = settings(openrouter_api_key="SECRET-xyz")
    listed = catalog.models(given)

    assert "OPENROUTER_API_KEY" in catalog.explain("needs_key", listed["gemma-4-31b"])
    assert all("SECRET-xyz" not in catalog.explain(reason, listed["gemma-4-31b"]) for reason in catalog.REASONS)


def test_the_settings_of_a_model_on_one_line():
    line = catalog.settings_line(catalog.models(settings())["gemma-4-31b"], temperature=0.1)

    assert line == ("OpenRouter google/gemma-4-31b-it:free, host google-ai-studio, temperature 0.1, "
                    "at most 1000 output tokens, time limit 60 s, 1 retry, reasoning off")


def test_the_agents_model_is_listed_and_supports_tools():
    assert catalog.agent_model(settings()).key == "gemini-3.5-flash-lite"

    for key, problem in (("no-such-model", "isn't in the model list"), ("default", "doesn't support tools")):
        with pytest.raises(CatalogError, match=f"AGENT_MODEL: {key} {problem}"):
            catalog.agent_model(settings(agent_model=key))
    with pytest.raises(CatalogError, match="doesn't support JSON"):
        catalog.agent_model(settings(agent_model="mine", llm_models={"mine": {**ENTRY, "tools": True}}))
