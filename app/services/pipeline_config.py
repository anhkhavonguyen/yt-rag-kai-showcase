"""
The parameters of one pass through the question-answering pipeline.

`/answer` uses the defaults, with the caller's `top_k`. Experiments
(app/experiments/) set the other parameters too. A new kind of experiment adds
its parameter here, and the pipeline step that honors it.
Design: openspec/changes/ai-experiment-lab/design.md, Decision 2.
"""

from dataclasses import dataclass

from .llm.catalog import DEFAULT as DEFAULT_MODEL

DEFAULT_TOP_K = 6
# The most passages given to the model. Retrieved chunks are reduced to the best
# one of each document first, so raising `top_k` alone can't raise this.
DEFAULT_MAX_CONTEXT_BLOCKS = 4


@dataclass(frozen=True)
class PipelineConfig:
    """How to answer a question: chunks to retrieve, the most passages the model is given, and which model.

    `model` is a key of the model list (app/services/llm/catalog.py).
    """

    top_k: int = DEFAULT_TOP_K
    max_context_blocks: int = DEFAULT_MAX_CONTEXT_BLOCKS
    model: str = DEFAULT_MODEL
