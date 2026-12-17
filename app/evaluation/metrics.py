"""
DeepEval metrics: the lazy import, the metric factory and standalone measurement.

DeepEval is imported only through `load_deepeval()`, which first switches off
its telemetry, `.env` loading and file writes. Importing the app or this module
never imports it. Design: openspec/changes/deepeval-ai-evaluation/design.md,
Decision 5.
"""

import importlib.util
import os
from dataclasses import dataclass
from importlib import metadata
from typing import Any, Dict, Mapping, Sequence

from .scoring import applicable_metrics, metric_entry

# Overwrite any existing value: telemetry off, no .env loading, no file writes.
DEEPEVAL_ENVIRONMENT = {
    "DEEPEVAL_TELEMETRY_OPT_OUT": "1",
    "DEEPEVAL_DISABLE_DOTENV": "1",
    "DEEPEVAL_FILE_SYSTEM": "READ_ONLY",
}

# DeepEval class for each metric label.
METRIC_CLASSES = {
    "faithfulness": "FaithfulnessMetric",
    "contextual_recall": "ContextualRecallMetric",
    "answer_relevancy": "AnswerRelevancyMetric",
    "contextual_precision": "ContextualPrecisionMetric",
}


class EvaluationUnavailable(Exception):
    """DeepEval isn't installed in this environment."""


@dataclass(frozen=True)
class DeepEvalModules:
    metrics: Any
    models: Any
    test_case: Any
    version: str


_modules: "DeepEvalModules | None" = None


def deepeval_installed() -> bool:
    """Whether DeepEval can be imported here, without importing it."""
    return importlib.util.find_spec("deepeval") is not None


def load_deepeval() -> DeepEvalModules:
    """Import DeepEval once, after switching off its side effects. Raises EvaluationUnavailable."""
    global _modules
    os.environ.update(DEEPEVAL_ENVIRONMENT)
    if _modules is None:
        try:
            import deepeval.metrics
            import deepeval.models
            import deepeval.test_case
        except ImportError as exc:
            raise EvaluationUnavailable(f"DeepEval isn't installed ({type(exc).__name__})") from None
        _modules = DeepEvalModules(
            metrics=deepeval.metrics,
            models=deepeval.models,
            test_case=deepeval.test_case,
            version=metadata.version("deepeval"),
        )
    return _modules


def build_metrics(case: Any, judge: Any, enabled: Sequence[str], thresholds: Mapping[str, float],
                  include_reason: bool) -> Dict[str, Any]:
    """Fresh metric instances for the enabled metrics that apply to `case`.

    Every metric gets `model=judge`. Without it DeepEval would fall back to its
    default OpenAI model and send OPENAI_API_KEY, which holds the Gemini key,
    to OpenAI. `eval_mode="llm"` keeps every decision with that judge, whatever
    DEEPEVAL_EVAL_MODE says.
    """
    if judge is None:
        raise ValueError("build_metrics needs the judge; DeepEval's default model must never be used")
    modules = load_deepeval()
    built: Dict[str, Any] = {}
    for label in applicable_metrics(case.answerable, enabled):
        options: Dict[str, Any] = dict(
            threshold=thresholds[label],
            model=judge,
            eval_mode="llm",
            include_reason=include_reason,
            async_mode=True,
            strict_mode=False,
            verbose_mode=False,
        )
        if label == "faithfulness":
            # Unsupported claims count as unfaithful, not only contradicted ones.
            options["penalize_ambiguous_claims"] = True
        built[label] = getattr(modules.metrics, METRIC_CLASSES[label])(**options)
    return built


def build_test_case(case: Any, answer: str, passages: Sequence[Mapping[str, Any]]) -> Any:
    """DeepEval test case: the question, the answer, the expected answer and the passages in rank order."""
    modules = load_deepeval()
    return modules.test_case.LLMTestCase(
        input=case.question,
        actual_output=answer,
        expected_output=case.expected_answer,
        retrieval_context=[passage.get("text", "") for passage in passages],
    )


async def measure(metrics: Mapping[str, Any], test_case: Any) -> Dict[str, Dict[str, Any]]:
    """Measure each metric in turn: {label: {score, threshold, passed, reason} | {error}}.

    A metric that raises is recorded by error type. A daily budget reached or a
    persistent rate limit is not a metric failure: it propagates and stops the run.
    """
    from .judge import BudgetReached, JudgeRateLimited

    results: Dict[str, Dict[str, Any]] = {}
    for label, metric in metrics.items():
        try:
            await metric.a_measure(test_case, _show_indicator=False)
        except (BudgetReached, JudgeRateLimited):
            raise
        except Exception as exc:
            results[label] = {"error": type(exc).__name__}
            continue
        reason = metric.reason if metric.include_reason else None
        results[label] = metric_entry(float(metric.score), metric.threshold, reason)
    return results
