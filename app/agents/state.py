"""What the agents hand to each other, and where the flow goes after a review. Plain data."""

from typing import List, Literal, Optional, TypedDict

MAX_DRAFTS = 2  # the first one and one retry


class Finding(TypedDict):
    """A passage and where it came from. `chunk_id` is what an answer cites."""

    chunk_id: str
    document_id: str
    title: str
    source: str
    text: str
    similarity: Optional[float]  # None for a passage read from a document
    found_by: str                # the tool


class Review(TypedDict):
    verdict: Literal["approve", "rewrite", "research", "unreviewed"]
    reasons: List[str]


class State(TypedDict):
    question: str
    evidence: List[Finding]
    draft: Optional[str]      # the latest one
    drafts: int               # how many were written
    review: Optional[Review]  # of the latest draft
    late: bool                # too late for a retry
    # Why the flow ended before a review: nothing could be searched, nothing was
    # found, or the answering model failed.
    stopped: Optional[Literal["error", "no_results", "model_failed"]]


def first_state(question: str) -> State:
    return State(question=question, evidence=[], draft=None, drafts=0, review=None, late=False, stopped=None)


def after_review(state: State) -> Optional[str]:
    """The agent a rejected first draft goes back to, or None when the flow is done."""
    if state["drafts"] >= MAX_DRAFTS or state["late"]:
        return None
    return {"rewrite": "answerer", "research": "researcher"}.get(state["review"]["verdict"])
