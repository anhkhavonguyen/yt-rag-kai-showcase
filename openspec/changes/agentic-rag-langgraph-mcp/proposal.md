# Proposal

## Why

MeetKai answers every question the same way: one search, one prompt, one answer that nobody checks. If the search misses something or the answer claims too much, nothing notices. The owner wants to learn and show agentic RAG by adding a second pipeline, where agents gather evidence through MCP tools, write the answer and review it, and to measure with the existing AI Experiment Lab whether it is really better than the current one.

This change covers Phases 2 and 3 of the plan in `../add-llm-providers/architecture.md`, and the pipeline part of Phases 4 and 5. It is built after `add-llm-providers` (Phase 1) and uses its model list.

## What Changes

- **A multi-agent pipeline next to the current one.** A Researcher gathers evidence, an Answerer writes the answer, and a Reviewer approves it or sends it back at most once, either for a rewrite or for more evidence. It is built with LangGraph and returns the same answer, citations and sources as today, plus the review result.
- **One MeetKai MCP server with three read-only tools.** The Researcher reaches the knowledge base only through them, using an MCP client.
  - `search_knowledge_base`
  - `get_document_metadata`
  - `get_document_chunks`
- **The tools serve documents, not videos.** The brief asked for `get_video_metadata` and `get_transcript_chunks`. The repository has no YouTube ingestion, video metadata or transcripts: the knowledge base is 10 profile documents about Kai. The owner chose document tools on 2026-12-29. Video tools can follow in their own change, once there are transcripts to serve.
- **Admin only at first.** Multi-agent answers are available through an Agents page in the admin, its endpoint, a command, and the lab. The public chat and `/answer` stay single-agent and unchanged. The owner chose this because the free tier reportedly allows about 20 Gemini Flash requests a day.
- **An Agents page in the admin.** The owner asks a question and sees what each agent did: the steps with their time, the tool calls, why the Reviewer sent a draft back, the answer with its sources, and the requests used. The owner asked for it on 2026-12-30, to try the agents and to show them.
- **Any model can write the answer.** The Answerer uses the configured chat model, Gemini Flash, or another one from the model list. The Researcher and the Reviewer use one small model, Gemini Flash-Lite by default.
- **Fixed limits per question.** At most 2 requests to the answering model, 4 to the agents' model, and 7 tool calls. The current pipeline makes 1 request.
- **A new experiment parameter, the pipeline.** The lab can compare single-agent with multi-agent on the same cases, with the existing metrics, batches, budgets and verdicts. A template sets this up.
- **Tracing.** Each agent and each MCP tool call becomes a span in the existing Datadog traces.

Out of scope:
- YouTube ingestion, a video table and timestamps.
- Multi-agent answers in the public chat.
- Steps shown live while the agents work, and a history of the questions asked on the Agents page.
- An MCP endpoint reachable over the network.
- Conversation memory, streaming, parallel agents and more than one retry.
- Changes to the knowledge base, the evaluation dataset, the metrics or the judge.

## Capabilities

### New Capabilities
- `knowledge-tools`: the MeetKai MCP server. Covers its three tools, what they accept and return, read-only access, input validation, limits on size and time, and what errors reveal.
- `multi-agent-answering`: answering a question with the Researcher, Answerer and Reviewer. Covers the flow, the single retry, limits, citations, behavior when a step fails, and who can use it.

### Modified Capabilities

`openspec/specs/` is still empty, because no earlier change has been archived. These capabilities come from changes that are still open, so their deltas only add requirements.

- `ai-experiments` (from `ai-experiment-lab`): the pipeline as a parameter, its budget, and its controlled variables.
- `ai-evaluation` (from `deepeval-ai-evaluation`): ordinary runs stay single-agent, and multi-agent requests count toward the daily budgets.
- `observability` (from `add-datadog-agent-observability`): agent and tool spans.
- `deployment` (from `deploy-render-with-gemini`): the pipeline runs inside the one free service and costs nothing until it is used.

## Impact

- **New code:** `app/mcp_server/` (server, read-only reader, stdio entry point) and `app/agents/` (graph, three agents, command).
- **Changed code:**
  - `app/services/pipeline_config.py`, `rag.py` and `chat.py`: a pipeline choice, shared citation helpers, and optional guidance for a rewrite. Without these options, prompts and answers stay as they are.
  - `app/services/embedding.py`: the request runs in a thread, so that a tool's time limit can work.
  - `app/core/observability.py` and `config.py`: two span kinds and the setting `AGENT_MODEL`.
  - `app/evaluation/runner.py`, `scoring.py` and `judge.py`: the most requests of each pipeline in estimates and reservations.
  - `app/experiments/`: one more parameter with named choices, and its template.
  - `app/main.py`: one admin router.
  - `static/`: the new page `admin-agents.html`, and a link to it on the three existing admin pages.
- **API:** adds `POST /admin/api/agents/answer`, `GET /admin/api/agents` and the page `/admin/agents`. Nothing existing changes.
- **Database:** no schema change. The tools read `rag_chunks` with the anon key.
- **Dependencies:** `langgraph` and `mcp`, both free and open source. LangGraph also installs `langchain-core` and `langsmith`; LangSmith tracing is forced off.
- **Hosting:** still one free Render service. No new service, port or secret.
- **Builds on:** `add-llm-providers`, for the model list, the provider clients, the request gate and named choices in the lab.
- **Overlap:** the open change `cloud-vs-local-ai-hermes` (0 of 49 tasks done) also plans an agent span and reusable citation helpers. Whichever change is built second reuses them.
