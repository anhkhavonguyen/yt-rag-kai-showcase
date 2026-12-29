"""
Checks an experiment's definition and turns it into the columns that are stored.

Pure rules, no I/O. Every refusal says what to change.
Design: openspec/changes/ai-experiment-lab/design.md, Decisions 1, 2 and 7.
"""

import re
from itertools import combinations
from typing import Any, Dict, List, Mapping, Optional, Sequence, Union

from ..evaluation.dataset import Dataset, SelectionError, select
from ..evaluation.scoring import METRIC_LABELS
from .parameters import CONTEXT_LIMIT, MAX_CONFIGURATIONS, MAX_LABEL, PARAMETERS, TOP_K, Parameter

MIN_CONFIGURATIONS = 2
MAX_NAME, MAX_TEXT = 120, 2000
_KEY_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,12}$")


class DefinitionError(ValueError):
    """The experiment can't be stored as defined. The message says why."""


def _text(value: Any, field: str, limit: int, required: bool = False) -> Optional[str]:
    text = (value or "").strip()
    if required and not text:
        raise DefinitionError(f"{field} is required")
    if len(text) > limit:
        raise DefinitionError(f"{field} must be at most {limit} characters")
    return text or None


def _choice(key: str, parameter: Parameter, value: Any) -> str:
    """The chosen value, if it is one of the parameter's and can be used now."""
    choice = next((choice for choice in parameter.choices if choice.value == value), None)
    if choice is None:
        raise DefinitionError(f"configuration {key}: {parameter.key} must be one of "
                              f"{', '.join(choice.value for choice in parameter.choices)}")
    if not choice.available:
        raise DefinitionError(f"configuration {key}: {choice.label} {choice.reason}")
    return choice.value


def _params(key: str, given: Mapping[str, Any], parameters: Sequence[Parameter]) -> Dict[str, Union[int, str]]:
    """The configuration's values: each number, given or the production default, and each choice that isn't the default.

    A default choice is left out, so definitions from before there was a choice stay the same.
    """
    names = [parameter.key for parameter in parameters]
    unknown = sorted(set(given) - set(names))
    if unknown:
        raise DefinitionError(f"configuration {key}: unknown parameter(s) {', '.join(unknown)}; "
                              f"an experiment can vary {', '.join(names)}")
    params = {}
    for parameter in parameters:
        value = given.get(parameter.key)
        value = parameter.default if value is None else value
        if parameter.choices:
            if _choice(key, parameter, value) != parameter.default:
                params[parameter.key] = value
            continue
        if isinstance(value, bool) or not isinstance(value, int) \
                or not parameter.minimum <= value <= parameter.maximum:
            raise DefinitionError(f"configuration {key}: {parameter.key} must be a whole number "
                                  f"from {parameter.minimum} to {parameter.maximum}")
        params[parameter.key] = value
    return params


def _configurations(given: Sequence[Mapping[str, Any]], parameters: Sequence[Parameter]) -> List[Dict[str, Any]]:
    if not MIN_CONFIGURATIONS <= len(given) <= MAX_CONFIGURATIONS:
        raise DefinitionError(f"an experiment needs {MIN_CONFIGURATIONS} to {MAX_CONFIGURATIONS} configurations")
    configurations: List[Dict[str, Any]] = []
    for item in given:
        key = (item.get("key") or "").strip()
        if not _KEY_PATTERN.match(key):
            raise DefinitionError("each configuration needs a key of 1 to 12 letters, digits, - or _")
        if any(key == other["key"] for other in configurations):
            raise DefinitionError(f"configuration key {key} is used twice")
        configurations.append({
            "key": key,
            "label": _text(item.get("label"), f"configuration {key}: label", MAX_LABEL) or key,
            "params": _params(key, item.get("params") or {}, parameters),
        })
    for one, other in combinations(configurations, 2):
        if one["params"] == other["params"]:
            raise DefinitionError(f"configurations {one['key']} and {other['key']} are identical, so their scores "
                                  "could differ only by chance; change a parameter")
    return configurations


def _metrics(given: Sequence[str]) -> List[str]:
    unknown = [label for label in given if label not in METRIC_LABELS]
    if unknown:
        raise DefinitionError(f"unknown metric(s) {', '.join(unknown)}; choose from {', '.join(METRIC_LABELS)}")
    if "faithfulness" not in given:
        raise DefinitionError("the metrics must include faithfulness")
    return [label for label in METRIC_LABELS if label in given]


def clean_texts(given: Mapping[str, Any]) -> Dict[str, Optional[str]]:
    """The checked texts among `given`: those that can change even after the first batch."""
    texts = {}
    if "name" in given:
        texts["name"] = _text(given["name"], "name", MAX_NAME, required=True)
    for field in ("hypothesis", "conclusion"):
        if field in given:
            texts[field] = _text(given[field], field, MAX_TEXT)
    return texts


def build(definition: Mapping[str, Any], dataset: Dataset,
          parameters: Sequence[Parameter] = PARAMETERS) -> Dict[str, Any]:
    """The stored columns of a valid definition. Raises DefinitionError.

    `definition` has name, hypothesis, selection ({case_ids, tags, limit}),
    metrics, configurations ([{key, label, params}]) and baseline_key.
    `parameters` are what it may vary; parameters.all_parameters() adds the model.
    """
    texts = clean_texts({field: definition.get(field) for field in ("name", "hypothesis")})
    metrics = _metrics(definition.get("metrics") or ())
    configurations = _configurations(definition.get("configurations") or (), parameters)
    keys = [configuration["key"] for configuration in configurations]
    baseline = definition.get("baseline_key")
    if baseline not in keys:
        raise DefinitionError(f"the baseline must be one of the configurations: {', '.join(keys)}")

    given = definition.get("selection") or {}
    selection = {field: given.get(field) or None for field in ("case_ids", "tags")}
    selection["limit"] = given.get("limit")
    try:
        cases = select(dataset, **selection)
    except SelectionError as exc:
        raise DefinitionError(str(exc)) from None
    return {
        **texts, "selection": selection,
        "case_ids": [case.id for case in cases], "metrics": metrics,
        "configurations": configurations, "baseline_key": baseline,
    }


def design_warnings(configurations: Sequence[Mapping[str, Any]]) -> List[str]:
    """Pairs of configurations that may give the model the same passages.

    True when they differ only in `top_k` and both retrieve at least as many
    passages as their shared context limit lets through. static/admin-experiments.html
    applies the same rule while the form is edited.
    """
    pairs = []
    for one, other in combinations(configurations, 2):
        a, b = one["params"], other["params"]
        differing = {key for key in {*a, *b} if a.get(key) != b.get(key)}
        if differing == {TOP_K} and min(a[TOP_K], b[TOP_K]) >= a[CONTEXT_LIMIT]:
            pairs.append(f"{one['key']} and {other['key']}")
    if not pairs:
        return []
    return [f"{', '.join(pairs)} may give the model the same passages: they differ only in top_k, and the context "
            "limit lets no more passages through. Change the context limit too."]
