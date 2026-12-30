# Copyright 2024
# Directory: yt-rag/app/core/config.py

"""
Configuration management for the RAG application.
Handles environment variables and application settings.
"""

from typing import Any, Dict, Literal, Optional, Sequence, Tuple
from pydantic_settings import BaseSettings
from pydantic import Field, field_validator

# Used when OPENAI_BASE_URL is unset or empty. Passed explicitly because the
# OpenAI SDK would otherwise fall back to the raw OPENAI_BASE_URL environment
# variable, and an empty value there yields an unusable client.
DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"

# Evaluation metrics (app/evaluation/), in display order. Faithfulness is always on.
EVAL_METRIC_LABELS: Tuple[str, ...] = (
    "faithfulness",
    "contextual_recall",
    "answer_relevancy",
    "contextual_precision",
)
# Requests evaluation runs may make per model per quota day (midnight Pacific).
# Sized for Gemini's free tier: about half of Flash's reported ~20 a day, leaving
# the rest for visitors, and 400 of Flash-Lite's reported ~500. Set real values
# from AI Studio. A model without an entry is never called by a run.
DEFAULT_EVAL_DAILY_BUDGETS: Dict[str, int] = {"gemini-3.5-flash": 10, "gemini-3.5-flash-lite": 400}
# List prices in USD per million tokens, for the cost estimates of experiments
# (app/experiments/). The free tier charges nothing. From
# https://ai.google.dev/gemini-api/docs/pricing on 2026-12-28, with the Gemini 3.6
# Flash rates that apply from 2027-01-01 (half until then). Google serves requests
# for gemini-3.5-flash with gemini-3.6-flash. Reasoning tokens count as output.
DEFAULT_EVAL_MODEL_PRICES: Dict[str, Dict[str, float]] = {
    "gemini-3.6-flash": {"input": 1.50, "output": 7.50},
    "gemini-3.5-flash": {"input": 1.50, "output": 7.50},
    "gemini-3.5-flash-lite": {"input": 0.30, "output": 2.50},
    "gemini-embedding-2": {"input": 0.20, "output": 0.0},
}


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""
    
    # Supabase Configuration
    supabase_url: str = Field(..., env="SUPABASE_URL")
    supabase_anon_key: str = Field(..., env="SUPABASE_ANON_KEY")
    supabase_service_role_key: str = Field(..., env="SUPABASE_SERVICE_ROLE_KEY")
    
    # AI Provider Configuration
    ai_provider: Literal["openai", "anthropic"] = Field(default="openai", env="AI_PROVIDER")
    
    # OpenAI-compatible Configuration (used for embeddings always, and for chat
    # when AI_PROVIDER=openai). Point OPENAI_BASE_URL at any OpenAI-compatible
    # endpoint (e.g. Google Gemini) and put that provider's key in OPENAI_API_KEY.
    openai_api_key: str = Field(..., env="OPENAI_API_KEY")
    openai_base_url: Optional[str] = Field(default=None, env="OPENAI_BASE_URL")  # empty/unset = api.openai.com
    openai_embed_model: str = Field(default="text-embedding-3-small", env="OPENAI_EMBED_MODEL")
    openai_chat_model: str = Field(default="gpt-4o", env="OPENAI_CHAT_MODEL")
    # Per-request limits for OpenAI-compatible calls. A hung request counts as a
    # failure, so /answer can fall back to retrieved passages instead of waiting
    # for the SDK's 10-minute default.
    openai_timeout_seconds: float = Field(default=30.0, gt=0, env="OPENAI_TIMEOUT_SECONDS")
    openai_max_retries: int = Field(default=1, ge=0, env="OPENAI_MAX_RETRIES")
    
    # Anthropic Configuration
    anthropic_api_key: str = Field(default="", env="ANTHROPIC_API_KEY")
    anthropic_chat_model: str = Field(default="claude-3-5-sonnet-20240620", env="ANTHROPIC_CHAT_MODEL")

    # More chat models (app/services/llm/catalog.py, README "Chat models"). They are
    # used by the AI Experiment Lab and `python -m app.services.llm`, and only free
    # ones as a fallback for visitors.
    # OpenRouter's key. Empty: its models are listed, but never asked.
    openrouter_api_key: str = Field(default="")
    # True allows OpenRouter models that cost money. Never needed for the free ones.
    openrouter_allow_paid: bool = Field(default=False)
    # JSON object: key -> fields of a new entry, or changed fields of a built-in one.
    llm_models: Dict[str, Dict[str, Any]] = Field(default_factory=dict)
    # Keys of the models that answer a visitor when the configured chat model
    # can't, in this order, comma-separated. "off" or empty: none.
    chat_fallback_models: str = Field(default="gemini-3.5-flash-lite")
    # The key of the model that plans searches and reviews drafts for the agents
    # (app/agents/, not built yet). It must support tools; see catalog.agent_model.
    agent_model: str = Field(default="gemini-3.5-flash-lite")
    
    # Admin token for POST /seed (sent as "Authorization: Bearer <token>").
    # Unset or empty leaves /seed open, which is meant for local development only.
    seed_token: Optional[str] = Field(default=None, env="SEED_TOKEN")

    # Datadog Agent Observability (optional; see app/core/observability.py).
    # Tracing is on only when DD_API_KEY is set and OBSERVABILITY_ENABLED isn't false.
    dd_api_key: str = Field(default="", env="DD_API_KEY")
    dd_site: str = Field(default="datadoghq.com", env="DD_SITE")  # from the Datadog account's URL
    dd_llmobs_ml_app: str = Field(default="yt-rag", env="DD_LLMOBS_ML_APP")
    observability_enabled: bool = Field(default=True, env="OBSERVABILITY_ENABLED")
    # False sends metadata only: no question, passage, prompt or answer text.
    observability_capture_text: bool = Field(default=True, env="OBSERVABILITY_CAPTURE_TEXT")

    # Application Configuration
    environment: str = Field(default="development", env="ENVIRONMENT")
    log_level: str = Field(default="INFO", env="LOG_LEVEL")
    
    # RAG Configuration
    default_top_k: int = Field(default=6)
    chunk_size: int = Field(default=400)  # Approximate tokens
    chunk_overlap: int = Field(default=60)  # 15% overlap
    temperature: float = Field(default=0.1)
    # Every stored/searched embedding has exactly this many values; must match
    # VECTOR(n) in sql/init_supabase.sql. Longer provider vectors are truncated
    # and re-normalized; shorter ones are an error.
    embedding_dimensions: int = Field(default=1536, ge=1)
    # Max texts per embedding request.
    embedding_batch_size: int = Field(default=100, ge=1)
    # Send `dimensions=embedding_dimensions` with each embedding request. Turn off
    # for OpenAI-compatible providers that reject the parameter.
    embedding_send_dimensions: bool = Field(default=True)

    # LLM-judged evaluation (app/evaluation/, README "AI Evaluation"). Read by the
    # web app and by `python -m app.evaluation`. Defaults fit Gemini's free tier.
    # The judge: the lowest-cost Gemini model, with its own quota.
    eval_judge_model: str = Field(default="gemini-3.5-flash-lite")
    # Who answers the cases of ordinary runs: a key of the model list, checked when a
    # run starts. "default" is the configured chat model. Never affects visitors or experiments.
    eval_chat_model: str = Field(default="default")
    # Metrics to score, comma-separated; must include faithfulness.
    eval_metrics: str = Field(default="faithfulness,contextual_recall")
    eval_threshold_faithfulness: float = Field(default=0.8, ge=0, le=1)
    eval_threshold_contextual_recall: float = Field(default=0.7, ge=0, le=1)
    eval_threshold_answer_relevancy: float = Field(default=0.7, ge=0, le=1)
    eval_threshold_contextual_precision: float = Field(default=0.7, ge=0, le=1)
    # Metric reasons cost one extra judge request per metric; off by default.
    eval_include_reason: bool = Field(default=False)
    # Minimum seconds between the starts of a run's model requests.
    eval_request_interval_seconds: float = Field(default=6.0, ge=0)
    # JSON object: model -> requests evaluation may make on it per quota day.
    eval_daily_budgets: Dict[str, int] = Field(default_factory=lambda: dict(DEFAULT_EVAL_DAILY_BUDGETS))
    # JSON object: model -> {"input", "output"}, USD per million tokens.
    eval_model_prices: Dict[str, Dict[Literal["input", "output"], float]] = Field(
        default_factory=lambda: {model: dict(price) for model, price in DEFAULT_EVAL_MODEL_PRICES.items()})

    @field_validator("eval_judge_model")
    @classmethod
    def _judge_model_not_empty(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("EVAL_JUDGE_MODEL must name a model")
        return value

    @field_validator("eval_chat_model")
    @classmethod
    def _default_chat_model_when_empty(cls, value: str) -> str:
        return value.strip() or "default"

    @field_validator("eval_metrics")
    @classmethod
    def _known_metrics_with_faithfulness(cls, value: str) -> str:
        labels = [label.strip() for label in value.split(",") if label.strip()]
        unknown = [label for label in labels if label not in EVAL_METRIC_LABELS]
        if unknown:
            raise ValueError(f"EVAL_METRICS has unknown metric(s): {', '.join(unknown)}")
        if "faithfulness" not in labels:
            raise ValueError("EVAL_METRICS must include faithfulness")
        # Normalized, in display order, without duplicates.
        return ",".join(label for label in EVAL_METRIC_LABELS if label in labels)

    @field_validator("eval_daily_budgets")
    @classmethod
    def _budgets_not_negative(cls, value: Dict[str, int]) -> Dict[str, int]:
        if any(count < 0 for count in value.values()):
            raise ValueError("EVAL_DAILY_BUDGETS values must be 0 or more")
        return value

    @field_validator("eval_model_prices")
    @classmethod
    def _complete_prices(cls, value: Dict[str, Dict[str, float]]) -> Dict[str, Dict[str, float]]:
        if any(set(price) != {"input", "output"} or min(price.values()) < 0 for price in value.values()):
            raise ValueError('EVAL_MODEL_PRICES needs "input" and "output" of 0 or more for each model')
        return value

    @property
    def eval_metric_labels(self) -> Tuple[str, ...]:
        """The enabled evaluation metrics, in display order."""
        return tuple(self.eval_metrics.split(","))

    def eval_thresholds(self, labels: Optional[Sequence[str]] = None) -> Dict[str, float]:
        """Pass threshold of each given evaluation metric; by default, of the enabled ones."""
        return {label: getattr(self, f"eval_threshold_{label}") for label in labels or self.eval_metric_labels}

    class Config:
        """Pydantic configuration."""
        env_file = ".env"
        case_sensitive = False
        # Lines in .env that aren't settings here are ignored, so .env can also
        # hold values for other tools, such as DD_APP_KEY for `python -m evals`.
        extra = "ignore"


# Global settings instance
settings = Settings()


def get_settings() -> Settings:
    """Get application settings instance."""
    return settings
