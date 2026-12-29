"""
What an experiment can vary, as data.

A parameter's key is also the name of the `RunRequest` field that carries its
value to the pipeline (app/evaluation/runner.py). The API publishes this list,
the page builds its configuration editor from it, and definition.py validates
against it, so a new kind of experiment starts with an entry here.
Design: openspec/changes/ai-experiment-lab/design.md, Decision 2.
"""

from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Optional, Tuple, Union

from ..evaluation.runner import CONTEXT_BLOCKS_MAX, CONTEXT_BLOCKS_MIN, TOP_K_MAX, TOP_K_MIN
from ..services.llm import catalog
from ..services.pipeline_config import DEFAULT_MAX_CONTEXT_BLOCKS, DEFAULT_MODEL, DEFAULT_TOP_K

TOP_K, CONTEXT_LIMIT, MODEL = "top_k", "max_context_blocks", "model"
MAX_CONFIGURATIONS, MAX_LABEL = 5, 60


@dataclass(frozen=True)
class Choice:
    """One of a parameter's named values. `reason` says why it can't be chosen now."""

    value: str
    label: str
    available: bool = True
    reason: Optional[str] = None


@dataclass(frozen=True)
class Parameter:
    """A pipeline parameter: a whole number, or one of its named `choices`.

    `default` is what visitors' questions use. `context_only` says the parameter
    can change an answer only by changing the passages the model is given.
    Configurations that differ only in such parameters, and gave the same
    passages, can't really differ.
    """

    key: str
    label: str
    help: str
    minimum: Optional[int]
    maximum: Optional[int]
    default: Union[int, str]
    context_only: bool = True
    choices: Tuple[Choice, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


PARAMETERS: Tuple[Parameter, ...] = (
    Parameter(TOP_K, "Passages retrieved (top_k)",
              "Chunks the vector search returns. Only the best chunk of each document is kept.",
              TOP_K_MIN, TOP_K_MAX, DEFAULT_TOP_K),
    Parameter(CONTEXT_LIMIT, "Context limit",
              "The most passages given to the model. Raising top_k above it changes little.",
              CONTEXT_BLOCKS_MIN, CONTEXT_BLOCKS_MAX, DEFAULT_MAX_CONTEXT_BLOCKS),
)
BY_KEY: Dict[str, Parameter] = {parameter.key: parameter for parameter in PARAMETERS}


def _passages(key: str, count: int) -> Dict[str, Any]:
    return {"key": key, "label": f"{count} passages", "params": {TOP_K: count, CONTEXT_LIMIT: count}}


# Choosing a template only fills in the form.
TEMPLATES: Tuple[Dict[str, Any], ...] = (
    {
        "key": "retrieval-optimization",
        "label": "Retrieval optimization",
        "name": "Retrieval optimization",
        "hypothesis": "Giving the model more passages raises contextual recall without lowering faithfulness.",
        "metrics": ["faithfulness", "contextual_recall", "answer_relevancy", "contextual_precision"],
        "configurations": [_passages("A", 4), _passages("B", 6), _passages("C", 8)],
        "baseline_key": "A",
    },
)


def published() -> List[Dict[str, Any]]:
    return [parameter.to_dict() for parameter in PARAMETERS]


# --- The chat model: its choices and its template follow the model list in the settings -----------


def model_parameter(settings) -> Parameter:
    """The chat model as a parameter. Unavailable models are listed with the reason."""
    choices = []
    for key, spec in catalog.models(settings).items():
        reason = catalog.unavailable_reason(spec, settings)
        choices.append(Choice(key, spec.label, reason is None, catalog.explain(reason, spec) if reason else None))
    return Parameter(MODEL, "Chat model", "The model that writes the answers. The judge stays the same.",
                     None, None, DEFAULT_MODEL, context_only=False, choices=tuple(choices))


def all_parameters(settings) -> Tuple[Parameter, ...]:
    return (*PARAMETERS, model_parameter(settings))


def model_template(settings) -> Dict[str, Any]:
    """Compares the configured chat model with each other available free model.

    `note` says what is missing: without a second model there are no
    configurations, and an experiment holds only MAX_CONFIGURATIONS of them.
    """
    listed = catalog.models(settings)
    configured = listed[DEFAULT_MODEL]
    others = [spec for key, spec in listed.items()
              if key != DEFAULT_MODEL and catalog.unavailable_reason(spec, settings) is None
              and (spec.free or spec.provider == catalog.GOOGLE)
              and (spec.provider, spec.model) != (configured.provider, configured.model)]
    chosen = [configured, *others][:MAX_CONFIGURATIONS]
    note = None
    if not others:
        chosen = []
        note = "Needs a second available model. The model list of a configuration says what each one needs."
    elif len(others) >= MAX_CONFIGURATIONS:
        left_out = ", ".join(spec.label for spec in others[MAX_CONFIGURATIONS - 1:])
        note = f"An experiment has at most {MAX_CONFIGURATIONS} configurations. Not included: {left_out}."
    return {
        "key": "model-comparison",
        "label": "Model comparison",
        "name": "Model comparison",
        "hypothesis": "Another free model answers as well as the configured one, from the same passages.",
        "metrics": list(TEMPLATES[0]["metrics"]),
        "configurations": [{
            "key": key, "label": spec.label[:MAX_LABEL],
            "params": {TOP_K: DEFAULT_TOP_K, CONTEXT_LIMIT: DEFAULT_MAX_CONTEXT_BLOCKS,
                       **({} if spec.key == DEFAULT_MODEL else {MODEL: spec.key})},
        } for key, spec in zip("ABCDE", chosen)],
        "baseline_key": "A",
        "note": note,
    }


def all_templates(settings) -> List[Dict[str, Any]]:
    return [*TEMPLATES, model_template(settings)]
