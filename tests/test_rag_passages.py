"""`RAGService.answer_with_passages`: the same answer as `answer_query`, plus the passages the model saw.

Used by evaluation (app/evaluation/). The real pipeline runs with fakes for the
embedding service, database and chat model; spans go to a FakeRecorder.
"""

import asyncio

import pytest

from app.services.pipeline_config import PipelineConfig
from app.services.rag import AnswerOutcome

ROWS = [
    {"chunk_id": "kai_overview_v1#1", "source": "overview.md", "text": "Kai is a Team Lead.", "similarity": 0.82},
    {"chunk_id": "kai_overview_v1#2", "source": "overview.md", "text": "A second overview chunk.", "similarity": 0.80},
    {"chunk_id": "kai_dxc_v1#1", "source": "dxc.md", "text": "DXC 2014 to 2016.", "similarity": 0.61},
]


def test_response_equals_answer_query(rag, fake_db, fake_chat):
    fake_db.search_results = ROWS
    fake_chat.answer = "Kai is a Team Lead [kai_overview_v1#1]."

    plain = asyncio.run(rag.answer_query("Who is Kai?", top_k=6))
    outcome = asyncio.run(rag.answer_with_passages("Who is Kai?", top_k=6))

    assert isinstance(outcome, AnswerOutcome)
    plain["debug"].pop("latency_ms")
    outcome.response["debug"].pop("latency_ms")
    assert outcome.response == plain


def test_passages_are_the_deduplicated_blocks_given_to_the_model(rag, fake_db, fake_chat):
    fake_db.search_results = ROWS

    outcome = asyncio.run(rag.answer_with_passages("Who is Kai?", top_k=6))

    [(_, given)] = fake_chat.calls
    assert [block["chunk_id"] for block in given] == ["kai_overview_v1#1", "kai_dxc_v1#1"]
    assert outcome.passages == [
        {"chunk_id": "kai_overview_v1#1", "text": "Kai is a Team Lead.", "similarity": 0.82},
        {"chunk_id": "kai_dxc_v1#1", "text": "DXC 2014 to 2016.", "similarity": 0.61},
    ]


def test_uncited_passages_are_included(rag, fake_db, fake_chat):
    fake_db.search_results = ROWS
    fake_chat.answer = "Kai is a Team Lead [kai_overview_v1#1]."

    outcome = asyncio.run(rag.answer_with_passages("Who is Kai?"))

    assert outcome.response["citations"] == ["kai_overview_v1#1"]
    assert [s["chunk_id"] for s in outcome.response["sources"]] == ["kai_overview_v1#1"]
    assert [p["chunk_id"] for p in outcome.passages] == ["kai_overview_v1#1", "kai_dxc_v1#1"]


def test_extractive_answer_keeps_its_passages(rag, fake_db, fake_chat):
    fake_db.search_results = ROWS
    fake_chat.unavailable = True

    outcome = asyncio.run(rag.answer_with_passages("Who is Kai?"))

    assert outcome.response["debug"]["answer_mode"] == "extractive"
    assert len(outcome.passages) == 2


def test_no_results_has_no_passages(rag, fake_db):
    fake_db.search_results = []

    outcome = asyncio.run(rag.answer_with_passages("Who is Kai?"))

    assert outcome.response["debug"]["answer_mode"] == "no_results"
    assert outcome.passages == []


def test_error_has_no_passages(rag, fake_embedding):
    fake_embedding.error = RuntimeError("embedding provider down")

    outcome = asyncio.run(rag.answer_with_passages("Who is Kai?"))

    assert outcome.response["debug"]["answer_mode"] == "error"
    assert outcome.passages == []


def test_missing_similarity_is_none(rag, fake_db):
    fake_db.search_results = [{"chunk_id": "kai_dxc_v1#1", "text": "DXC."}]

    outcome = asyncio.run(rag.answer_with_passages("When was Kai at DXC?"))

    assert outcome.passages == [{"chunk_id": "kai_dxc_v1#1", "text": "DXC.", "similarity": None}]


def test_each_call_is_one_answer_question_trace_with_the_same_live_checks(rag, fake_db, fake_chat, recorder):
    fake_db.search_results = ROWS
    fake_chat.answer = "Kai is a Team Lead [kai_overview_v1#1]."

    asyncio.run(rag.answer_query("Who is Kai?"))
    asyncio.run(rag.answer_with_passages("Who is Kai?"))

    roots = recorder.roots()
    assert [(r["kind"], r["name"]) for r in roots] == [("workflow", "answer_question")] * 2
    first, second = (recorder.evaluations(root) for root in roots)
    assert first == second
    assert set(first) == {"retrieval_top_score", "cites_sources", "citations_valid", "plain_text"}


# --- The context limit (app/services/pipeline_config.py) ---------------------------------


def one_chunk_documents(count):
    return [{"chunk_id": f"doc{i}#1", "source": f"doc{i}.md", "text": f"Passage {i}.", "similarity": 0.9 - i / 100}
            for i in range(count)]


@pytest.mark.parametrize("size", [4, 6, 8])
def test_the_context_limit_lets_top_k_reach_the_model(rag, fake_db, fake_chat, size):
    fake_db.search_results = one_chunk_documents(10)

    outcome = asyncio.run(rag.answer_with_passages(
        "Who is Kai?", config=PipelineConfig(top_k=size, max_context_blocks=size)))

    [(_, given)] = fake_chat.calls
    assert [block["chunk_id"] for block in given] == [f"doc{i}#1" for i in range(size)]
    assert len(outcome.passages) == size


def test_top_k_alone_never_gives_the_model_more_than_four_passages(rag, fake_db):
    fake_db.search_results = one_chunk_documents(10)

    outcome = asyncio.run(rag.answer_with_passages("Who is Kai?", top_k=8))

    assert len(outcome.passages) == 4


def test_visitors_get_at_most_four_passages_whatever_top_k_is(rag, fake_db, fake_chat):
    fake_db.search_results = one_chunk_documents(10)

    asyncio.run(rag.answer_query("Who is Kai?", top_k=20))

    [(_, given)] = fake_chat.calls
    assert len(given) == 4


def test_the_context_limit_keeps_one_chunk_per_document(rag, fake_db):
    fake_db.search_results = ROWS

    outcome = asyncio.run(rag.answer_with_passages(
        "Who is Kai?", config=PipelineConfig(top_k=3, max_context_blocks=8)))

    assert [p["chunk_id"] for p in outcome.passages] == ["kai_overview_v1#1", "kai_dxc_v1#1"]


def test_a_changed_context_limit_is_traced(rag, fake_db, recorder):
    fake_db.search_results = ROWS

    asyncio.run(rag.answer_with_passages("Who is Kai?", config=PipelineConfig(top_k=6, max_context_blocks=8)))
    asyncio.run(rag.answer_with_passages("Who is Kai?"))

    changed, default = recorder.roots()
    assert changed["metadata"]["max_context_blocks"] == 8
    assert "max_context_blocks" not in default["metadata"]
