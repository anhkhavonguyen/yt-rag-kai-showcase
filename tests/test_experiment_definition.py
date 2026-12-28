"""Experiment definitions: what is refused and why, the defaults, the warning, and the template."""

import pytest

from app.evaluation.dataset import load_dataset
from app.experiments.definition import DefinitionError, build, design_warnings
from app.experiments.parameters import PARAMETERS, TEMPLATES, published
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
