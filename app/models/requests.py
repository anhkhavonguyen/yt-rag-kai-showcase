# Copyright 2024
# Directory: yt-rag/app/models/requests.py

"""
Request models for the RAG API endpoints.
"""

from typing import Annotated, Dict, List, Optional, Union
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StringConstraints


class DocumentChunk(BaseModel):
    """Individual document chunk for seeding."""
    chunk_id: str = Field(..., description="Unique identifier for the chunk")
    source: str = Field(..., description="Source URL or identifier")
    text: str = Field(..., description="Text content of the chunk")


class SeedRequest(BaseModel):
    """Request model for the /seed endpoint."""
    docs: Optional[List[DocumentChunk]] = Field(
        None, 
        description="Optional list of documents to seed. If omitted, uses default documents."
    )


class AnswerRequest(BaseModel):
    """Request model for the /answer endpoint."""
    query: str = Field(..., description="User question to answer")
    top_k: Optional[int] = Field(
        6, 
        ge=1, 
        le=20, 
        description="Number of chunks to retrieve for context"
    )


class EvaluationRunRequest(BaseModel):
    """Body of POST /admin/api/evaluations: what to evaluate, or a dry-run estimate.

    Unknown fields are refused. Validation errors answer 400 without echoing input.
    """
    model_config = ConfigDict(extra="forbid")

    case_ids: Optional[List[str]] = Field(None, max_length=100, description="Evaluate only these case IDs")
    tags: Optional[List[str]] = Field(None, max_length=20, description="Evaluate only cases with these tags")
    limit: Optional[int] = Field(None, ge=1, le=100, description="Keep only the first N selected cases")
    top_k: Optional[int] = Field(None, ge=1, le=20, description="Chunks to retrieve; default 6")
    include_reason: Optional[bool] = Field(None, description="Ask the judge to explain each score")
    note: Optional[str] = Field(None, max_length=200, description="Free text stored with the run")
    dry_run: bool = Field(False, description="Only estimate the run; start nothing")


# Names that error messages may repeat are limited to plain identifiers.
Identifier = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,80}$")]
# A named choice, such as a key of the model list (app/services/llm/catalog.py).
ChoiceValue = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9._-]{0,63}$")]


class ExperimentSelection(BaseModel):
    """The evaluation cases of an experiment. Empty means the whole dataset."""
    model_config = ConfigDict(extra="forbid")

    case_ids: Optional[List[Identifier]] = Field(None, max_length=100)
    tags: Optional[List[Identifier]] = Field(None, max_length=20)
    limit: Optional[int] = Field(None, ge=1, le=100)


class ExperimentConfiguration(BaseModel):
    """One configuration. app/experiments/parameters.py lists the parameters."""
    model_config = ConfigDict(extra="forbid")

    key: Identifier
    label: Optional[str] = Field(None, max_length=200)
    params: Dict[Identifier, Union[StrictInt, ChoiceValue]] = Field(default_factory=dict, max_length=20)


class AgentQuestionRequest(BaseModel):
    """Body of POST /admin/api/agents/answer. `model` is a key of the model list."""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    question: str = Field(..., min_length=1, max_length=500)
    model: str = Field("default", max_length=64)


class ExperimentRequest(BaseModel):
    """Body of POST /admin/api/experiments. app/experiments/definition.py checks the rules."""
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., max_length=1000)
    hypothesis: Optional[str] = Field(None, max_length=10000)
    selection: ExperimentSelection = Field(default_factory=ExperimentSelection)
    metrics: List[Identifier] = Field(..., max_length=20)
    configurations: List[ExperimentConfiguration] = Field(..., max_length=20)
    baseline_key: Identifier


class ExperimentChanges(BaseModel):
    """Body of PATCH /admin/api/experiments/{id}. Only the fields sent are changed."""
    model_config = ConfigDict(extra="forbid")

    name: str = Field("", max_length=1000)
    hypothesis: Optional[str] = Field(None, max_length=10000)
    conclusion: Optional[str] = Field(None, max_length=10000)
    archived: bool = False
    selection: ExperimentSelection = Field(default_factory=ExperimentSelection)
    metrics: List[Identifier] = Field(default_factory=list, max_length=20)
    configurations: List[ExperimentConfiguration] = Field(default_factory=list, max_length=20)
    baseline_key: Identifier = ""


class ExperimentBatchRequest(BaseModel):
    """Body of POST /admin/api/experiments/{id}/batches."""
    model_config = ConfigDict(extra="forbid")

    max_cases: Optional[int] = Field(None, ge=1, le=100, description="Run at most this many cases")
    include_reason: bool = Field(False, description="Ask the judge to explain each score, with one more request each")
    dry_run: bool = Field(False, description="Only plan and estimate the batch; start nothing")
