"""The three agents: flow, limits, failures, traces, API, page and command.

The graph, the MCP server and its client are real. Supabase, the embedding model
and the chat models are fakes.
"""

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import app.agents.__main__ as cli
import app.main
from app.agents import graph, reviewer, service, tools
from app.agents.reviewer import Verdict
from app.agents.run import AgentsRefused
from app.core import observability
from app.core.config import get_settings
from app.mcp_server import server as mcp_server
from app.mcp_server.reader import KnowledgeReader
from app.mcp_server.server import create_server
from app.services.chat import ChatUnavailableError
from app.services.llm import registry
from app.services.llm.base import QUOTA, Generation, ProviderFailure, ToolCall, current_gate
from app.services.pipeline_config import PipelineConfig
from test_mcp_server import FakeSupabase, row

ROOT = Path(__file__).resolve().parent.parent
QUESTION = "What can Kai do?"
LITE = "gemini-3.5-flash-lite"
FOUND = [row(f"doc{n}#1", f"Passage {n}.", similarity=0.9 - n / 10) for n in range(6)]
GOOD, SECOND = "Kai builds apps [doc0#1].", "Kai leads teams [doc1#1]."


def reply(text="ENOUGH", calls=(), verdict=None, reasons=()):
    return Generation(
        text=text, provider="google", model=LITE, served_model=LITE, latency_ms=1, input_tokens=1, output_tokens=1,
        finish_reason="stop", data=Verdict(verdict=verdict, reasons=list(reasons)) if verdict else None,
        tool_calls=tuple(ToolCall(str(n), name, json.dumps(arguments)) for n, (name, arguments) in enumerate(calls)))


def search(query):
    return "search_knowledge_base", {"query": query}


APPROVE = reply(verdict="approve")
REWRITE = reply(verdict="rewrite", reasons=["The second claim has no source."])
RESEARCH = reply(verdict="research", reasons=["The rates are missing."])


class Team:
    """The fakes around the agents. `replies` and `drafts` are used up in order; an exception is raised."""

    def __init__(self):
        self.supabase = FakeSupabase(found=FOUND)
        self.replies, self.drafts = [reply(), APPROVE], [GOOD]
        self.asked, self.written = [], []

    async def generate(self, messages, options):  # the agents' model
        assert not current_gate().allow_retry("any")  # never asked twice
        self.asked.append((messages, options))
        return self._next(self.replies)

    async def generate_answer(self, query, context_blocks, model="default", guidance=()):  # the answering model
        self.written.append({"model": model, "guidance": list(guidance), "ids": [b["chunk_id"] for b in context_blocks]})
        return self._next(self.drafts)

    @staticmethod
    def _next(queue):
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def ask(self, **config):
        return asyncio.run(service.answer_with_agents(QUESTION, PipelineConfig(**config))).response


@pytest.fixture
def team(monkeypatch, rag, fake_embedding):
    team = Team()
    monkeypatch.setattr(get_settings(), "openai_base_url", "https://generativelanguage.googleapis.com/v1beta/openai/")
    monkeypatch.setattr(registry, "get_model", lambda key: team)
    monkeypatch.setattr(rag, "chat_service", team)
    monkeypatch.setattr(tools, "create_server", lambda: create_server(KnowledgeReader(team.supabase), fake_embedding))
    return team


def names(response):
    return [step["agent"] for step in response["steps"]]


# --- The flow -----------------------------------------------------------------------------------


def test_an_approved_draft_uses_the_single_agent_passages(team, rag):
    response = team.ask()

    assert team.written == [{"model": "default", "guidance": [], "ids": [
        found["chunk_id"] for found in rag.prepare_context(FOUND, 4)]}]
    assert (response["text"], response["citations"]) == (GOOD, ["doc0#1"])
    assert response["sources"] == [{"chunk_id": "doc0#1", "title": "doc0#1", "text": "Passage 0."}]
    assert response["review"] == {"status": "approved", "reasons": []}
    assert names(response) == ["researcher", "answerer", "reviewer"] and response["retried"] is False
    assert response["requests"] == {"test-chat-model": 1, LITE: 2}


def test_further_evidence_is_added_once_and_at_most_three_calls_are_made(team):
    rows = [row(f"long#{n}") for n in range(1, 8)]
    team.supabase.rows = rows
    more = ("get_document_chunks", {"document_id": "long"})
    team.replies[0] = reply(calls=[search(QUESTION), search("skills"), more, ("drop_table", {}), more,
                                   ("get_document_chunks", {"document_id": "long", "first_passage": 6}), search("x")])

    response = team.ask()

    # The first search again, an unknown tool and a repeated call cost nothing.
    assert [call["name"] for call in response["steps"][0]["tool_calls"]] == [
        "search_knowledge_base", "search_knowledge_base", "get_document_chunks", "get_document_chunks"]
    assert team.written[0]["ids"] == ["doc0#1", "doc1#1", "doc2#1", "doc3#1", "doc4#1", "doc5#1", "long#1", "long#2"]


def test_a_rewrite_gets_the_reasons_and_the_same_evidence(team):
    team.replies, team.drafts = [reply(), REWRITE, APPROVE], [GOOD, SECOND]

    response = team.ask()

    first, second = team.written
    assert second["guidance"] == ["The second claim has no source."] and second["ids"] == first["ids"]
    assert names(response) == ["researcher", "answerer", "reviewer", "answerer", "reviewer"]
    assert response["steps"][2]["verdict"] == "rewrite" and response["steps"][2]["reasons"] == second["guidance"]
    assert (response["text"], response["review"]["status"], response["retried"]) == (SECOND, "approved", True)


def test_the_longest_path_stays_within_the_limits(team):
    def calls(*words):
        return reply(calls=[search(word) for word in words])

    team.replies = [calls("a", "b", "c", "d"), RESEARCH, calls("e", "f", "g", "h"), RESEARCH]
    team.drafts = [GOOD, SECOND]

    response = team.ask()

    assert response["requests"] == {"test-chat-model": 2, LITE: 4}
    assert sum(len(step.get("tool_calls", [])) for step in response["steps"]) == 7
    assert "The rates are missing." in team.asked[2][0][1]["content"]  # the Researcher knows why
    assert (response["text"], response["review"]["status"]) == (SECOND, "rejected")
    assert response["review"]["reasons"] == ["The rates are missing."]


def test_a_made_up_citation_is_sent_back_without_asking_a_model(team):
    team.drafts = ["Kai surfs [kai_hobbies_v1#1].", GOOD]

    response = team.ask()

    assert response["steps"][2]["verdict"] == "rewrite" and "brackets" in response["steps"][2]["reasons"][0]
    assert response["requests"][LITE] == 2 and response["review"]["status"] == "approved"


def test_a_late_draft_is_returned_without_a_retry(team, monkeypatch):
    monkeypatch.setattr(reviewer, "RETRY_BEFORE_S", 0)
    team.replies = [reply(), REWRITE]

    response = team.ask()

    assert (response["text"], response["review"]["status"], response["retried"]) == (GOOD, "rejected", False)


# --- Failures --------------------------------------------------------------------------------------

DOWN = ProviderFailure(QUOTA, "RateLimitError", 429)
NO_DRAFT = ChatUnavailableError("failed", QUOTA)


@pytest.mark.parametrize(("replies", "drafts", "mode", "status", "text"), [
    ([DOWN, APPROVE], [GOOD], "generated", "approved", GOOD),                      # the Researcher's model
    ([reply(), DOWN], [GOOD], "generated", "unreviewed", GOOD),                    # the Reviewer's model
    ([reply(), REWRITE], [GOOD, NO_DRAFT], "generated", "rejected", GOOD),         # the second draft
    ([reply()], [NO_DRAFT], "extractive", None, "Passage 0."),                     # the first draft
])
def test_a_failing_model_doesnt_lose_the_answer(team, replies, drafts, mode, status, text):
    team.replies, team.drafts = list(replies), list(drafts)

    response = team.ask()

    assert (response["debug"]["answer_mode"], response["review"]["status"]) == (mode, status)
    assert text in response["text"]
    assert QUOTA in [step.get("failure") for step in response["steps"]]


def test_without_the_knowledge_base_no_model_is_asked(team):
    team.supabase.error = RuntimeError("secret address")

    response = team.ask()

    assert response["debug"]["answer_mode"] == "error" and response["requests"] == {}
    assert "secret" not in json.dumps(response)


def test_a_slow_tool_is_traced_as_a_timeout(team, recorder, monkeypatch):
    for module in (mcp_server, tools):
        monkeypatch.setattr(module, "TIME_LIMIT_S", 0.1)
    team.supabase.delay = 0.3

    assert team.ask()["debug"]["answer_mode"] == "error"
    [call] = recorder.of_kind("tool")
    assert call["error"]["type"] == "Timeout"


def test_an_unusable_model_is_refused_before_any_request(team, monkeypatch):
    with pytest.raises(AgentsRefused, match="OPENROUTER_API_KEY"):
        team.ask(model="gemma-4-31b")
    monkeypatch.setattr(get_settings(), "agent_model", "default")
    with pytest.raises(AgentsRefused, match="AGENT_MODEL"):
        team.ask()

    assert team.asked == team.written == team.supabase.calls == []


# --- Traces and privacy ------------------------------------------------------------------------------


def test_the_trace_shows_agents_and_tools_but_no_text_when_capture_is_off(team, recorder):
    observability.use_recorder(recorder, capture_text=False)
    team.replies, team.drafts = [reply(calls=[search("secret words")]), REWRITE, APPROVE], [GOOD, SECOND]

    team.ask()

    [root] = recorder.roots()
    assert (root["name"], root["tags"]) == ("answer_question_agents", {
        "answer_mode": "generated", "review_status": "approved", "retried": "true"})
    assert {"cites_sources", "citations_valid", "plain_text", "retrieval_top_score"} <= set(recorder.evaluations(root))
    agents = recorder.children(root)
    assert [(span["kind"], span["name"]) for span in agents] == [
        ("agent", name) for name in ("researcher", "answerer", "reviewer", "answerer", "reviewer")]
    calls = recorder.children(agents[0])
    assert [(span["kind"], span["name"]) for span in calls] == [("tool", "search_knowledge_base")] * 2
    assert "retrieval" in [span["kind"] for span in recorder.children(calls[0])]
    for text in (QUESTION, "secret words", "Passage 0", "builds apps", "has no source"):
        assert text not in recorder.dump()


def test_the_app_loads_no_agent_library_and_langsmith_stays_off():
    """In a process of its own, with an environment that turns LangSmith on."""
    script = """
import sys, app.main
assert not {"langgraph", "langsmith", "mcp"} & set(sys.modules), "loaded at the start"
import app.agents.graph
from langsmith.utils import tracing_is_enabled
assert not tracing_is_enabled(), "LangSmith is on"
print("fine")
"""
    env = {**os.environ, "LANGSMITH_TRACING": "true", "LANGCHAIN_TRACING_V2": "true", "LANGSMITH_API_KEY": "x"}
    done = subprocess.run([sys.executable, "-c", script], cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)

    assert done.stdout.strip() == "fine", done.stderr[-2000:]


# --- API and page ---------------------------------------------------------------------------------------

ASK = "/admin/api/agents/answer"


def test_only_the_admin_gets_the_page_and_the_api(client, team, monkeypatch):
    monkeypatch.setattr(app.main.settings, "seed_token", "agents-token")
    page = client.get("/admin/agents", follow_redirects=False)

    assert (page.status_code, page.headers["location"]) == (303, "/admin/login")
    assert client.get("/admin/api/agents").status_code == 401
    assert client.post(ASK, json={"question": QUESTION}).status_code == 401
    assert team.asked == []
    answered = client.post(ASK, json={"question": QUESTION}, headers={"Authorization": "Bearer agents-token"})
    assert answered.status_code == 200
    assert {"text", "citations", "sources", "debug", "review", "retried", "steps", "requests"} == set(answered.json())


def test_an_open_production_server_refuses_questions(client, team, monkeypatch):
    monkeypatch.setattr(app.main.settings, "environment", "production")

    assert client.post(ASK, json={"question": QUESTION}).status_code == 403
    assert team.asked == []


def test_the_overview_shows_the_models_and_the_most_requests(client, team):
    overview = client.get("/admin/api/agents").json()

    models = {model["key"]: model for model in overview["models"]}
    assert models["default"]["available"] and models["default"]["most_requests"] == 2
    assert not models["gemma-4-31b"]["available"] and "OPENROUTER_API_KEY" in models["gemma-4-31b"]["reason"]
    assert overview["agent_model"]["most_requests"] == 4 and overview["busy"] is False
    assert team.asked == []


@pytest.mark.parametrize("body", [
    {}, {"question": "  "}, {"question": "hunter2" * 100}, {"question": "Hi", "extra": "hunter2"},
    {"question": "Hi", "model": "hunter2"},
])
def test_a_bad_request_is_refused_without_repeating_it(client, team, body):
    response = client.post(ASK, json=body)

    assert response.status_code == 400 and "hunter2" not in response.text
    assert team.asked == []


def test_a_second_question_waits_its_turn(client, team, monkeypatch):
    run_agents, second = graph.run_agents, []

    async def while_asking_again(*args):
        second.append(await asyncio.to_thread(client.post, ASK, json={"question": "Another?"}))
        return await run_agents(*args)

    monkeypatch.setattr(graph, "run_agents", while_asking_again)

    assert client.post(ASK, json={"question": QUESTION}).status_code == 200
    assert second[0].status_code == 409


def test_every_admin_page_links_to_the_agents_and_shows_text_only():
    pages = {name: (ROOT / "static" / name).read_text(encoding="utf-8") for name in (
        "admin.html", "admin-evaluation.html", "admin-experiments.html", "admin-agents.html")}

    assert all('href="/admin/agents"' in page for page in pages.values())
    assert not any(way in pages["admin-agents.html"] for way in ("innerHTML", "insertAdjacentHTML", "document.write"))


# --- Command ---------------------------------------------------------------------------------------------


def test_the_command_shows_the_cost_first_and_then_the_steps(team, fake_db, monkeypatch, capsys):
    monkeypatch.setattr("app.core.database.db", fake_db)

    assert cli.main([QUESTION], settings=get_settings(), input_fn=lambda _: "n") == 1
    assert "at most 2 requests to test-chat-model" in capsys.readouterr().out and team.asked == []

    assert cli.main([QUESTION, "--yes"], settings=get_settings()) == 0
    printed = capsys.readouterr().out
    assert GOOD in printed and f'search_knowledge_base "{QUESTION}" -> 6' in printed and "Review:   approved" in printed
