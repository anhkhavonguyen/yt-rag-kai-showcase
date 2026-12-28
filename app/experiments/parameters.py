"""
What an experiment can vary, as data.

A parameter's key is also the name of the `RunRequest` field that carries its
value to the pipeline (app/evaluation/runner.py). The API publishes this list,
the page builds its configuration editor from it, and definition.py validates
against it, so a new kind of experiment starts with an entry here.
Design: openspec/changes/ai-experiment-lab/design.md, Decision 2.
"""

from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Tuple

from ..evaluation.runner import CONTEXT_BLOCKS_MAX, CONTEXT_BLOCKS_MIN, TOP_K_MAX, TOP_K_MIN
from ..services.pipeline_config import DEFAULT_MAX_CONTEXT_BLOCKS, DEFAULT_TOP_K

TOP_K, CONTEXT_LIMIT = "top_k", "max_context_blocks"


@dataclass(frozen=True)
class Parameter:
    """A whole-number pipeline parameter. `default` is what visitors' questions use.

    `context_only` says the parameter can change an answer only by changing the
    passages the model is given. Configurations that differ only in such
    parameters, and gave the same passages, can't really differ. A prompt or a
    model parameter would set it to False.
    """

    key: str
    label: str
    help: str
    minimum: int
    maximum: int
    default: int
    context_only: bool = True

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
