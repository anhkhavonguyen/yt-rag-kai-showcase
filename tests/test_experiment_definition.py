"""Experiment definitions: what is refused and why, the defaults, the warning, and the template."""

import pytest

from app.core.config import Settings
from app.evaluation.dataset import load_dataset
from app.experiments.definition import DefinitionError, build, design_warnings
from app.experiments.parameters import (
    PARAMETERS,
    TEMPLATES,
    all_parameters,
    all_templates,
    model_parameter,
    model_template,
    published,
)
from app.services.pipeline_config import PipelineConfig

DATASET = load_dataset()


def configuration(key, top_k=4, limit=4, **fields):
    return {"key": key, "label": f"Configuration {key}", "params": {"top_k": top_k, "max_context_blocks": limit},
            **fields}


def definition(**overrides):
    return {
        "name": "Retrieval", "hypothesis": None, "selection": {"tags": ["smoke"]},
        "metrics": ["faithfulness", "contextual_recall"],
        "configurations": [configuration("A"), configuration("B", 6, 6)], "baseline_key": "A", **overrides,
    }


def refused(match, **overrides):
    with pytest.raises(DefinitionError, match=match):
        build(definition(**overrides), DATASET)


def test_a_valid_definition_becomes_the_stored_columns():
    row = build(definition(name="  Retrieval  ", metrics=["contextual_recall", "faithfulness"]), DATASET)

    assert row["name"] == "Retrieval"
    assert row["metrics"] == ["faithfulness", "contextual_recall"]  # display order
    assert row["selection"] == {"case_ids": None, "tags": ["smoke"], "limit": None}
    assert row["case_ids"] == [case.id for case in DATASET.cases if "smoke" in case.tags]
    assert row["baseline_key"] == "A"


def test_the_whole_dataset_is_the_default_selection_and_a_limit_shortens_it():
    assert len(build(definition(selection={}), DATASET)["case_ids"]) == 31
    assert build(definition(selection={"limit": 2}), DATASET)["case_ids"] == [c.id for c in DATASET.cases[:2]]


def test_an_unknown_parameter_is_refused_by_name():
    refused("configuration B: unknown parameter.*chunk_size", configurations=[
        configuration("A"), {"key": "B", "label": "B", "params": {"chunk_size": 200}}])


@pytest.mark.parametrize("params, name", [
    ({"top_k": 0}, "top_k"), ({"top_k": 21}, "top_k"), ({"max_context_blocks": 21}, "max_context_blocks"),
    ({"top_k": "6"}, "top_k"), ({"top_k": True}, "top_k"), ({"top_k": 4.5}, "top_k"),
])
def test_a_value_out_of_range_is_refused(params, name):
    refused(f"configuration B: {name} must be a whole number from 1 to 20",
            configurations=[configuration("A"), {"key": "B", "label": "B", "params": params}])


@pytest.mark.parametrize("count", [0, 1, 6])
def test_only_2_to_5_configurations_are_accepted(count):
    refused("2 to 5 configurations", configurations=[configuration(f"K{i}", i + 1, 8) for i in range(count)])


def test_a_duplicate_key_is_refused():
    refused("key A is used twice", configurations=[configuration("A"), configuration("A", 6, 6)])


def test_a_missing_or_malformed_key_is_refused():
    refused("needs a key", configurations=[configuration("A"), configuration("", 6, 6)])
    refused("needs a key", configurations=[configuration("A"), configuration("<b>", 6, 6)])


@pytest.mark.parametrize("baseline", [None, "", "Z"])
def test_a_missing_baseline_is_refused(baseline):
    refused("baseline must be one of the configurations: A, B", baseline_key=baseline)


def test_metrics_need_faithfulness_and_must_exist():
    refused("must include faithfulness", metrics=["contextual_recall"])
    refused("must include faithfulness", metrics=[])
    refused("unknown metric.*accuracy", metrics=["faithfulness", "accuracy"])


def test_an_unknown_case_tag_or_limit_is_refused():
    refused("unknown case ID.*nope", selection={"case_ids": ["nope"]})
    refused("unknown tag.*nope", selection={"tags": ["nope"]})
    refused("limit", selection={"limit": 0})


def test_a_name_is_required_and_long_texts_are_refused():
    refused("name is required", name="  ")
    refused("name must be at most", name="x" * 121)
    refused("hypothesis must be at most", hypothesis="x" * 2001)


def test_identical_configurations_are_refused_naming_both():
    refused("configurations A and C are identical",
            configurations=[configuration("A"), configuration("B", 6, 6), configuration("C")])


def test_an_omitted_parameter_gets_the_production_default():
    row = build(definition(configurations=[configuration("A"), {"key": "B", "params": {"top_k": 3}}]), DATASET)

    assert row["configurations"][1] == {"key": "B", "label": "B", "params": {"top_k": 3, "max_context_blocks": 4}}


def test_parameter_defaults_are_the_pipelines():
    assert PipelineConfig(**{p.key: p.default for p in PARAMETERS}) == PipelineConfig()
    assert [p["key"] for p in published()] == ["top_k", "max_context_blocks"]


def test_top_k_alone_above_the_context_limit_is_flagged():
    [warning] = design_warnings([configuration("A", 4), configuration("B", 6), configuration("C", 8)])

    assert "A and B, A and C, B and C" in warning and "Change the context limit too" in warning


@pytest.mark.parametrize("configurations", [
    [configuration("A", 4, 4), configuration("B", 6, 6)],   # both differ
    [configuration("A", 2, 4), configuration("B", 6, 4)],   # A retrieves less than the limit
    [configuration("A", 8, 4), configuration("B", 8, 6)],   # only the limit differs
])
def test_configurations_that_can_differ_are_not_flagged(configurations):
    assert design_warnings(configurations) == []


def test_the_template_is_valid_experiment_001_and_not_flagged():
    [template] = TEMPLATES
    row = build({**template, "selection": {}}, DATASET)

    assert [(c["key"], c["params"]["top_k"], c["params"]["max_context_blocks"]) for c in row["configurations"]] == [
        ("A", 4, 4), ("B", 6, 6), ("C", 8, 8)]
    assert row["baseline_key"] == "A"
    assert row["metrics"] == ["faithfulness", "contextual_recall", "answer_relevancy", "contextual_precision"]
    assert design_warnings(row["configurations"]) == []


# --- The chat model as a parameter -----------------------------------------------------------------

GEMINI = "https://generativelanguage.googleapis.com/v1beta/openai/"
FREE_MODELS = ["gemini-3.5-flash-lite", "gemma-4-31b", "nemotron-3.5-super-vl"]


def settings(**values):
    return Settings(_env_file=None, **{"openai_base_url": GEMINI, "openai_chat_model": "gemini-3.5-flash",
                                       "openrouter_api_key": "KEY-SECRET-123", **values})


def answered_by(key, model, **fields):
    params = {"top_k": 6, "max_context_blocks": 4, **({"model": model} if model else {})}
    return {"key": key, "label": f"Configuration {key}", "params": params, **fields}


def build_with(configurations, **values):
    return build(definition(configurations=configurations), DATASET, all_parameters(settings(**values)))


def test_configurations_can_differ_only_in_the_model():
    row = build_with([answered_by("A", None), answered_by("B", "gemma-4-31b"), answered_by("C", "gemini-3.5-flash-lite")])

    assert [c["params"].get("model") for c in row["configurations"]] == [None, "gemma-4-31b", "gemini-3.5-flash-lite"]
    assert design_warnings(row["configurations"]) == []


def test_naming_the_default_model_is_the_same_as_leaving_it_out():
    row = build_with([answered_by("A", "default"), answered_by("B", "gemma-4-31b")])

    assert row["configurations"][0]["params"] == {"top_k": 6, "max_context_blocks": 4}
    with pytest.raises(DefinitionError, match="A and B are identical"):
        build_with([answered_by("A", "default"), answered_by("B", None)])


@pytest.mark.parametrize("value", ["SECRET", "gpt-x", "", 5, True, ["gemma-4-31b"]])
def test_an_unknown_model_is_refused_without_repeating_it(value):
    with pytest.raises(DefinitionError, match="configuration B: model must be one of default, .*gemma-4-31b") as refusal:
        build_with([answered_by("A", None), {**answered_by("B", None), "params": {"model": value}}])

    assert "SECRET" not in str(refusal.value) and "gpt-x" not in str(refusal.value)


@pytest.mark.parametrize("model, values, reason", [
    ("llama-4-scout", {}, "Llama 4 Scout .*needs credits"),
    ("gemma-4-31b", {"openrouter_api_key": ""}, "Gemma 4 31B .*needs a key: set OPENROUTER_API_KEY"),
    ("gemini-3.5-flash-lite", {"openai_base_url": ""}, "Gemini 3.5 Flash-Lite needs the Gemini API"),
])
def test_an_unavailable_model_is_refused_with_the_reason(model, values, reason):
    with pytest.raises(DefinitionError, match=f"configuration B: {reason}"):
        build_with([answered_by("A", None), answered_by("B", model)], **values)


def test_a_stored_definition_without_a_model_stays_as_it_is():
    stored = build(definition(), DATASET)

    assert build(stored, DATASET, all_parameters(settings())) == stored


def test_the_numbers_are_checked_as_before_next_to_a_model():
    with pytest.raises(DefinitionError, match="configuration B: top_k must be a whole number from 1 to 20"):
        build_with([answered_by("A", None), {"key": "B", "params": {"model": "gemma-4-31b", "top_k": 21}}])


def test_top_k_is_still_flagged_between_configurations_of_one_model_only():
    def with_model(key, top_k, model):
        return configuration(key, params={"top_k": top_k, "max_context_blocks": 4, **({"model": model} if model else {})})

    [warning] = design_warnings([with_model("A", 4, "gemma-4-31b"), with_model("B", 6, "gemma-4-31b"),
                                 with_model("C", 6, None)])

    assert warning.startswith("A and B may give")


def test_the_choices_name_every_model_and_why_one_cant_be_used():
    parameter = model_parameter(settings(openrouter_api_key="")).to_dict()

    assert parameter["key"] == "model" and parameter["default"] == "default" and parameter["context_only"] is False
    choices = {choice["value"]: choice for choice in parameter["choices"]}
    assert [value for value, choice in choices.items() if choice["available"]] == ["default", "gemini-3.5-flash-lite"]
    assert choices["default"]["label"] == "gemini-3.5-flash (configured)"
    assert choices["gemma-4-31b"]["reason"] == "needs a key: set OPENROUTER_API_KEY"
    assert "KEY-SECRET" not in repr(model_parameter(settings()))


@pytest.mark.parametrize("values, models", [
    ({}, [None, *FREE_MODELS]),
    ({"openrouter_api_key": ""}, [None, "gemini-3.5-flash-lite"]),
    ({"openrouter_allow_paid": True, "llm_models": {"llama-4-scout": {"host": "some-host"}}}, [None, *FREE_MODELS]),
    ({"openai_chat_model": "gemini-3.5-flash-lite"}, [None, *FREE_MODELS[1:]]),  # never against itself
])
def test_the_model_template_compares_the_configured_model_with_each_other_free_one(values, models):
    template = model_template(settings(**values))

    assert template["note"] is None and template["baseline_key"] == "A"
    assert [c["params"].get("model") for c in template["configurations"]] == models
    assert {(c["params"]["top_k"], c["params"]["max_context_blocks"]) for c in template["configurations"]} == {(6, 4)}
    row = build({**template, "selection": {}}, DATASET, all_parameters(settings(**values)))
    assert row["configurations"] == template["configurations"]
    assert row["metrics"] == ["faithfulness", "contextual_recall", "answer_relevancy", "contextual_precision"]


def test_the_model_template_says_when_there_is_nothing_to_compare_with():
    template = model_template(settings(openai_base_url="", openrouter_api_key=""))

    assert template["configurations"] == [] and "second available model" in template["note"]


def test_the_model_template_names_the_models_it_has_no_room_for():
    more = {f"extra-{n}": {"label": f"Extra {n}", "provider": "openrouter", "model": f"maker/extra-{n}:free",
                           "host": "maker"} for n in (1, 2)}
    template = model_template(settings(llm_models=more))

    assert [c["params"].get("model") for c in template["configurations"]] == [None, *FREE_MODELS, "extra-1"]
    assert template["note"].endswith("Not included: Extra 2.")


def test_the_retrieval_template_stays_first():
    assert [t["key"] for t in all_templates(settings())] == ["retrieval-optimization", "model-comparison"]
