"""The MCP server, called through a real MCP client. Supabase and the embedding model are fakes."""

import asyncio
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from mcp import Client

from app.mcp_server import server as mcp_server
from app.mcp_server.reader import KnowledgeReader

ROOT = Path(__file__).resolve().parent.parent
TOOLS = {"search_knowledge_base", "get_document_metadata", "get_document_chunks"}
SECRET = "postgres://user:hunter2@db.example"


def row(chunk_id, text="Some text.", **fields):
    return {"chunk_id": chunk_id, "source": "a.md", "text": text, "created_at": "2026-12-01T00:00:00+00:00", **fields}


class FakeSupabase:
    """The read calls of a Supabase client. Anything else, such as a write, doesn't exist."""

    def __init__(self, rows=(), found=()):
        self.rows, self.found = list(rows), list(found)
        self.calls, self.error, self.delay = [], None, 0

    def get_client(self, admin=True):
        assert admin is False, "a tool asked for the key that can write"
        return self

    def rpc(self, name, arguments):
        self.calls.append((name, arguments["match_count"]))
        return SimpleNamespace(execute=lambda: self._reply(self.found[:arguments["match_count"]]))

    def table(self, name):
        self.calls.append((name,))
        self._selected = list(self.rows)
        return self

    def select(self, columns):
        return self

    def like(self, column, pattern):
        # As in SQL: "_" stands for any character, "%" for any text.
        prefix = pattern.removesuffix("%")
        self._selected = [r for r in self._selected if len(r[column]) >= len(prefix)
                          and all(p in ("_", c) for p, c in zip(prefix, r[column]))]
        return self

    def order(self, column):
        return self

    def range(self, first, last):
        page = self._selected[first:last + 1][:1000]
        return SimpleNamespace(execute=lambda: self._reply(page))

    def _reply(self, data):
        time.sleep(self.delay)
        if self.error:
            raise self.error
        return SimpleNamespace(data=data)


def call(supabase, embedding, *requests):
    """The results of these (tool, arguments) calls, made one after another."""
    async def run():
        server = mcp_server.create_server(KnowledgeReader(supabase), embedding)
        async with Client(server) as client:
            return [await client.call_tool(name, arguments) for name, arguments in requests]

    return asyncio.run(run())


def error_of(result):
    assert result.is_error
    return result.content[0].text


def test_exactly_three_read_only_tools_are_offered(fake_embedding):
    async def run():
        async with Client(mcp_server.create_server(KnowledgeReader(FakeSupabase()), fake_embedding)) as client:
            return (await client.list_tools()).tools

    tools = {tool.name: tool for tool in asyncio.run(run())}

    assert set(tools) == TOOLS
    for tool in tools.values():
        assert tool.annotations.read_only_hint and tool.description
        assert tool.input_schema["properties"] and tool.output_schema["properties"]


def test_search_returns_citable_passages_best_first(fake_embedding):
    supabase = FakeSupabase(found=[row("kai_expertise_v1#1", similarity=0.9), row("other#2", similarity=0.4)])

    [result] = call(supabase, fake_embedding, ("search_knowledge_base", {"query": "What can Kai do?"}))

    first, second = result.structured_content["passages"]
    assert first == {"chunk_id": "kai_expertise_v1#1", "document_id": "kai_expertise_v1", "title": "Core expertise",
                     "source": "a.md", "text": "Some text.", "score": 0.9}
    assert second["chunk_id"] == "other#2"
    assert supabase.calls == [("match_chunks", 6)]


def test_a_search_without_matches_is_empty_and_no_error(fake_embedding):
    [result] = call(FakeSupabase(rows=[row("a#1")]), fake_embedding, ("search_knowledge_base", {"query": "x"}))

    assert not result.is_error
    assert result.structured_content == {"passages": [], "incomplete": False}


@pytest.mark.parametrize(("tool", "arguments", "named"), [
    ("search_knowledge_base", {}, "query"),
    ("search_knowledge_base", {"query": "Kai", "top_k": 500}, "top_k"),
    ("search_knowledge_base", {"query": "Kai", "top_k": "5"}, "top_k"),
    ("search_knowledge_base", {"query": "Kai", "table": "eval_runs"}, "table"),
    ("get_document_chunks", {"document_id": "a%,b"}, "document_id"),
])
def test_bad_input_is_refused_before_any_work(fake_embedding, tool, arguments, named):
    supabase = FakeSupabase()

    [result] = call(supabase, fake_embedding, (tool, arguments))

    assert error_of(result) == f"Invalid arguments: {named}"  # the name, never the value
    assert supabase.calls == [] and fake_embedding.embedded_texts == []


def test_a_document_is_read_in_order_and_not_mixed_with_a_similar_id(fake_embedding):
    rows = [row(f"kai_ai_v1#{n}") for n in (10, 2, 1, 12, 11, 3, 4, 5, 6, 7, 8, 9)] + [row("kaiXaiXv1#1")]

    chunks, metadata, unknown = call(
        FakeSupabase(rows), fake_embedding,
        ("get_document_chunks", {"document_id": "kai_ai_v1", "first_passage": 9}),
        ("get_document_metadata", {"document_id": "kai_ai_v1"}),
        ("get_document_chunks", {"document_id": "kai_hobbies_v1"}),
    )

    assert [p["chunk_id"] for p in chunks.structured_content["passages"]] == [f"kai_ai_v1#{n}" for n in (9, 10, 11, 12)]
    assert chunks.structured_content["total"] == 12
    assert [d["passages"] for d in metadata.structured_content["documents"]] == [12]
    assert error_of(unknown) == "No document has this ID"


def test_every_document_is_listed_without_text_beyond_1000_rows(fake_embedding):
    rows = [row(f"long#{n}", "secret text") for n in range(1, 1101)] + [row("short#1", "secret text")]

    [result] = call(FakeSupabase(rows), fake_embedding, ("get_document_metadata", {}))

    listed = {d["document_id"]: d["passages"] for d in result.structured_content["documents"]}
    assert listed == {"long": 1100, "short": 1}
    assert "secret text" not in result.model_dump_json()


def test_large_results_leave_out_whole_passages(fake_embedding):
    found = [row(f"d{n}#1", "x" * 4000, similarity=1 - n / 100) for n in range(20)]

    [result] = call(FakeSupabase(found=found), fake_embedding, ("search_knowledge_base", {"query": "x", "top_k": 20}))

    assert [len(p["text"]) for p in result.structured_content["passages"]] == [4000] * 12
    assert result.structured_content["incomplete"] is True


def test_a_failure_is_an_error_that_reveals_nothing(fake_embedding, caplog):
    supabase = FakeSupabase()
    supabase.error = RuntimeError(SECRET)

    results = call(supabase, fake_embedding,
                   ("search_knowledge_base", {"query": "x"}), ("get_document_metadata", {}))

    assert [error_of(result) for result in results] == [mcp_server.UNAVAILABLE] * 2
    assert "RuntimeError" in caplog.text and SECRET not in caplog.text


def test_a_slow_call_ends_and_the_next_one_works(fake_embedding, monkeypatch):
    monkeypatch.setattr(mcp_server, "TIME_LIMIT_S", 0.1)
    supabase = FakeSupabase(rows=[row("a#1")])

    async def run():
        async with Client(mcp_server.create_server(KnowledgeReader(supabase), fake_embedding)) as client:
            supabase.delay = 0.5
            slow = await client.call_tool("search_knowledge_base", {"query": "x"})
            supabase.delay = 0
            return slow, await client.call_tool("get_document_metadata", {})

    slow, following = asyncio.run(run())

    assert error_of(slow) == mcp_server.UNAVAILABLE
    assert not following.is_error


def test_the_command_speaks_only_the_protocol_on_stdout(tmp_path):
    """Started as a desktop client does it: from another folder, with only PYTHONPATH pointing here."""
    def message(method, **fields):
        return json.dumps({"jsonrpc": "2.0", "method": method, **fields}) + "\n"

    hello = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}
    with subprocess.Popen(
        [sys.executable, "-m", "app.mcp_server"], cwd=tmp_path, env={**os.environ, "PYTHONPATH": str(ROOT)},
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
    ) as process:
        too_long = threading.Timer(60, process.kill)
        too_long.start()
        try:
            process.stdin.write(message("initialize", id=1, params=hello))
            process.stdin.flush()
            started = json.loads(process.stdout.readline())
            process.stdin.write(message("notifications/initialized") + message("tools/list", id=2))
            process.stdin.flush()
            listed = json.loads(process.stdout.readline())
            process.stdin.close()
            rest = process.stdout.read()
        finally:
            too_long.cancel()
            process.kill()

    assert started["result"]["serverInfo"]["name"] == "meetkai"
    assert {tool["name"] for tool in listed["result"]["tools"]} == TOOLS
    assert rest == ""
