# Design

See proposal.md for motivation and `specs/` for the required behavior. This document records what the inspection found, then explains the approach. It assumes that `add-llm-providers` is built; the overview of both changes is in `../add-llm-providers/architecture.md`.

## Context

### How a question is answered today

```
chat.html -> POST /answer -> RAGService.answer_query                 app/services/rag.py
                               | embed question   EmbeddingService    Gemini embedding, 1536 values
                               | vector search    Database            Supabase RPC match_chunks, top_k 6
                               | keep best chunk per document, at most 4
                               | write answer     ChatService         Gemini Flash, 1 request
                               | keep valid [chunk_id] citations, add title and text
                               v
                    text, citations, sources, debug.answer_mode
```

- If the chat model fails, the retrieved passages are returned (`extractive`).
- All model traffic goes through Gemini's OpenAI-compatible API with the `openai` SDK.
- `app/core/observability.py` is the only place that talks to Datadog. It keeps the current span in a context variable.

### How evaluation and experiments work today

```
AI Evaluation page / CLI --> evaluation/runner.py   preflight -> for each case: answer, judge, store
AI Experiment Lab / CLI  --> experiments/runner.py  plan a batch -> one evaluation run per configuration
                                  |
                                  v
             RAGService.answer_with_passages(question, config=PipelineConfig(top_k, max_context_blocks))
```

- `answer_with_passages` also returns the passages the model saw, which the DeepEval metrics need. Visitors never reach it.
- The judge is Gemini Flash-Lite. Daily budgets per model (10 Flash, 400 Flash-Lite) are checked before and during a run.
- `core/usage.py` collects tokens per case through a context variable. A new experiment parameter was designed to be one registry entry plus the pipeline step that honors it.

**This is the integration point.** If a multi-agent pipeline sits behind `answer_with_passages` and returns the same `AnswerOutcome`, then judging, storage, comparison, verdicts and costs work without being rewritten.

### Findings that shaped the design

| Finding | Consequence |
|---|---|
| No YouTube ingestion, video metadata or transcripts exist. `rag_chunks` has `chunk_id, source, text, embedding, created_at`, and holds 10 one-passage documents | Document tools (owner's decision) |
| Reported free quotas are about 20 Flash and 500 Flash-Lite requests a day. Google publishes the real ones only in AI Studio. OpenRouter allows 50 free requests a day | The chosen model only writes answers; Flash-Lite plans and reviews |
| `Database` uses the service-role key for everything, which bypasses row level security | The tools need their own, read-only access |
| `Database.vector_search` returns `[]` when the search fails, and rows with made-up scores when it finds nothing | The tools don't use it |
| `langchain-mcp-adapters` 0.3.2 requires `mcp<2`; the current SDK is 2.4.1 | Use the MCP SDK's own client |
| The MCP SDK silently ignores unknown arguments (tested: `"table": "users"` was accepted) | A strict check in our server |
| The embedding client is synchronous, so a time limit around a search couldn't take effect | The embedding request moves to a thread. `add-llm-providers` does the same for the chat request |

### Measured on the owner's laptop (Windows, Python 3.12; Render runs Linux and 3.11)

| | |
|---|---|
| Memory of today's app after import | 134 MB, 187 MB with the Datadog SDK |
| Added by LangGraph and MCP to a bare FastAPI process | 67 MB (43 to 110 MB) |
| Import time of both | about 2 s |
| Opening an in-process MCP client | 11 ms |
| One in-process tool call, without any work | 11 ms |
| Changes to installed packages | none; 24 are added, one of them only on Windows |

Prebuilt Linux wheels for Python 3.11 were found for the compiled packages among them, so the image needs no compiler.

## Goals / Non-Goals

**Goals:**
- One `AnswerOutcome`, two ways to produce it.
- MCP as a real boundary: the agents know tool names and schemas, never the database.
- Every limit is enforced in code, not asked of a model.
- Removing `app/agents/` and `app/mcp_server/` would leave today's app.

**Non-Goals:**
- An agent platform: configurable agents, persistence, or a general tool registry.
- LangChain model wrappers, prompt templates or retrievers.
- Replacing `orchestrator/`. That package builds code at development time and is unrelated.

## Decisions

### 1. One process: an in-process MCP server and client

```
Agents page -> /admin/api/agents  python -m app.agents      Experiment Lab (page, CLI)
             \                          |                          /
              +-------------------------+-------------------------+
                                        v
                     app/agents   LangGraph, one run per question
   START -> researcher -> answerer -> reviewer --approve, or already retried--> END
                ^            ^           |
                |            +--rewrite--+
                +------------research----+
                |            |           |
   MCP client --+      ChatService    answer_checks, then Flash-Lite
        | in-process    chosen model
        v
   app/mcp_server   search_knowledge_base, get_document_metadata, get_document_chunks
        |
        v
   EmbeddingService (reused)   +   KnowledgeReader (anon key, SELECT only) -> Supabase
```

The SDK's `Client(server)` connects to a server object directly. The full protocol runs, with schemas, validation and results, but without a socket.

Alternatives:
- *A second Render service.* It would sleep separately, so a question could wait for two cold starts, and it needs a network endpoint with its own authentication.
- *HTTP to the same process.* It adds a public route to protect, and gains nothing for a client that lives next to the server.
- *A child process over stdio.* It loads the app twice into 512 MB.

`python -m app.mcp_server` starts the same server over stdio, so a desktop MCP client or the MCP Inspector can use it on the owner's machine. A network endpoint can be added later without touching the tools.

### 2. The tools read with the anon key

`KnowledgeReader` (`app/mcp_server/reader.py`) uses `db.get_client(admin=False)`. `sql/init_supabase.sql` gives that key one SELECT policy on `rag_chunks`, and the evaluation tables have none, so the database itself enforces read-only access. `match_chunks` runs with the caller's rights, so the policy applies inside it too.

**What is reused, and what isn't.** The ranking lives in the SQL function `match_chunks`, and the vectors come from `EmbeddingService`. The reader uses both, so tools and `/answer` rank alike, and no retrieval logic exists twice. Choosing the best passage of each document stays in `RAGService`, which the Researcher calls. Only the thin database call is new. Unlike `Database.vector_search`, it raises on failure and never invents scores. It runs in a thread.

*Alternative: reuse `Database.vector_search`.* It uses the key that can write, and hides failures. Fixing it there would change `/answer`, which must stay as it is.

**Reading one document:** `_` is a wildcard in SQL `LIKE`, and document IDs contain it. The reader filters by prefix in SQL, then compares `document_id(chunk_id)` exactly and sorts by passage number, so `#10` comes after `#9`.

**Risk:** if the anon policy or grant was removed in the owner's project, reads return nothing. Pre-flight checks this (Decision 7), and the first manual task verifies it.

### 3. A strict argument check in front of the SDK's

Each tool has a small pydantic model with `extra="forbid"` and strict types. A subclass of `MCPServer` checks it in `call_tool` before the SDK does, and raises `ToolError("Invalid arguments: top_k")`. Tested: unknown and out-of-range arguments are refused, and values aren't repeated.

Other failures are raised as `ToolError("The knowledge base is unavailable")` and logged by type. Output is typed, so clients get an output schema.

**Size and time.** A result holds at most 20 passages and 50,000 characters of passage text. Beyond that, whole passages are left out from the end and the result says so; a passage is never cut, because citations and the judge need its full text. A chunk has about 300 words, so 20 of them normally fit. A call ends with the general error after 15 seconds.

### 4. Which agent uses which model, and when

| Agent | Work | Requests per run |
|---|---|---|
| Researcher | 1. Search with the exact question, without a model. 2. Show the model the question, those passages and the tool schemas; it asks for up to 3 more calls, or none. 3. Make them. On a retry, step 1 is skipped and the review's reasons are included | 1 Flash-Lite |
| Answerer | `ChatService.generate_answer` with the evidence and the chosen model: same system prompt and settings as a single-agent answer of that model. On a retry, the reasons are added as guidance | 1 to the chosen model |
| Reviewer | `answer_checks` first; a violation means `rewrite`, without a model. Then one request for JSON with `verdict` and at most 3 `reasons` | 0 or 1 Flash-Lite |

**The findings are structured.** The Researcher returns a list of passages, each with its chunk ID, document ID, title, source, text, score and the tool that found it. Later agents get this list, not a summary, so citations always point to a real passage. A call with the same arguments as an earlier one for the question isn't made again.

**The first search needs no model.** Retrieval can therefore never be worse than today's, and a comparison shows what the agents add.

**Its model is offered two of the three tools,** `search_knowledge_base` and `get_document_chunks`. It never sees a result, so `get_document_metadata`, which returns no passages, would only waste a call. That tool serves other MCP clients.

**The Researcher's model is asked once per run, and never sees the results of its own calls.** This is less "agentic" than a loop, but its cost is fixed. It also avoids sending Gemini its own tool calls back, which Gemini 3 models are documented to accept only with extra signatures that the compatible API has to carry.

*Alternative: an open tool loop.* The number of requests would depend on the model, which the daily budgets can't plan for.

**Requests per question:**

| Path | Chosen model | Flash-Lite | Tool calls | USD per 1,000 at list price, with Flash |
|---|---|---|---|---|
| Single-agent | 1 | 0 | 0 | 5.2 |
| Approved at once | 1 | 2 | 1 to 4 | 8.5 |
| Longest (`research` retry) | 2 | 4 | 7 | 17 |

A temporary failure of an OpenRouter model may be retried once, following the model's entry. Such a retry comes on top and is counted.

The costs assume 450 output tokens per Flash request with 1,200 (single) or 1,800 (multi) input tokens, and 1,500 in and 300 out per Flash-Lite request, at the January 2027 prices in `config.py`. They are estimates; the lab will measure the real ones. The free tier charges nothing.

### 5. The graph

`app/agents/graph.py` holds a `StateGraph` over one typed dictionary:

| Field | Set by |
|---|---|
| `question` | The caller |
| `evidence` | Researcher: passages in order, without duplicates |
| `draft`, `drafts` | Answerer: the latest text, and how many were written |
| `review` | Reviewer: verdict and reasons |
| `failure` | Any step that ends the flow early |

- **Routing** is one pure function of the state: `approve` ends; a first `rewrite` or `research` goes back; a second draft always ends; so does a late first one (45 seconds).
- **What isn't state:** the MCP client, request counters, steps and clock live in a per-question `AgentRun` object. State stays plain data that tests can write down.
- **No checkpointer,** so nothing is kept between questions. LangGraph's `recursion_limit` is a second guard against a loop.
- **Evidence limit:** the first search keeps the best passage of each document up to the context limit, as today. Further results are added up to 8.

*Alternative: plain Python.* Three calls and an `if` would do, and `orchestrator/` deliberately has no framework. LangGraph is here because learning and showing it is a goal. Keeping prompts, tools and model calls outside it means it could be removed by replacing `graph.py`.

### 6. The agents use the provider layer

`AGENT_MODEL` names an entry of the model list. The default is `gemini-3.5-flash-lite`, which `add-llm-providers` already has in the list, on the existing Gemini endpoint with a time limit of 20 seconds and no retry. Visitors' fallback and the judge use the same model and share its daily quota. Tool schemas and JSON replies are options of the layer's `generate`, and a model that doesn't support tools is refused before the first request. There is no model client in `app/agents/`.

Every request is one LLM span with provider and model, and is recorded by `usage.record` under `answer`. The lab's token and cost figures therefore include it without a change.

*Alternative: let the chosen model run all three agents.* The comparison would then mix two questions: which model writes better, and which one reviews better. It would also use up to 6 requests of a quota of 45 per question. `AGENT_MODEL` can still be changed for such an experiment.

### 7. How the lab runs it

- `PipelineConfig` gets `pipeline: "single_agent" | "multi_agent"`, defaulting to `single_agent`. `answer_with_passages` hands a multi-agent configuration to `app/agents`, imported at that moment. `answer_query`, which serves visitors, has no way to choose it.
- The pipeline is a second parameter with named choices, next to the model. Both can be combined. `context_only` is `False` for it, so "no real difference" can't be concluded from equal passages.
- **Budgets.** One function gives the most requests per case for a pipeline. The estimate, planner and case loop all use it. The loop reserves that many on each model's quota, and gives back what wasn't attempted.
- **Pacing.** Each request goes through the `RequestGate` of `add-llm-providers`, which waits for the run's gap. The waiting is left out of latency and of the 45 seconds.
- **Controlled variables.** `agent_model` and `agent_version` (a hash of the agents' instructions, tool descriptions and limits) are added only for experiments with a multi-agent configuration. Adding them for all would make every experiment already running refuse its next batch.
- **Pre-flight** of a multi-agent run also checks that `KnowledgeReader` sees the expected documents.
- **No schema change.** `config` and `configurations` are JSON. The review status of a case is in its Datadog trace, not in the tables. A retry can also be recognized in the stored usage by two requests to the answering model.

**Cost of the experiment:** single against multi-agent needs at most 3 requests to the chosen model per case. The daily budget is 10 for Flash and 45 for OpenRouter's free models, so the model decides how long it takes.

| Answering model | Cases | Days | Chosen model | Agents (Flash-Lite) | Judge (Flash-Lite) |
|---|---|---|---|---|---|
| Gemini Flash | `smoke` (6) | 2 | at most 18 | at most 24 | 80 |
| Gemini Flash | All 31 | 11 | at most 93 | at most 124 | 418 |
| Gemma 4 31B, free | `smoke` (6) | 1 | at most 18 | at most 24 | 80 |
| Gemma 4 31B, free | All 31 | 3 | at most 93 | at most 124 | 418 |

Starting with Gemma shows in days whether the agents help at all. Flash, the first model for visitors, then needs the longer run only if they do.

**Reading the result:** multi-agent may give its model up to 8 passages instead of 4. If it wins, more context could be the reason. The lab already shows the mean number of passages, and adding a single-agent configuration with 8 passages separates the two effects for one more request per case.

### 8. Small changes to existing services

| File | Change |
|---|---|
| `rag.py` | The helper that builds a response becomes a method, and `prepare_context` and `extract_citations` get public names. The private names stay, because tests use them |
| `chat.py` | `generate_answer` takes optional `guidance`; without it the prompt is identical to today's |
| `embedding.py` | The provider request runs through `asyncio.to_thread` |
| `observability.py` | `agent(name)` and `tool(name)`. `DatadogRecorder.start` already maps a kind to the SDK method of that name |
| `runner.py`, `scoring.py`, `judge.py` | Requests per pipeline, reserving several at once, pacing |

The thread is the only change visitors could notice: other requests no longer wait while a question is embedded. The search for `/answer` stays synchronous, as today.

### 9. Loading and privacy

- `app.main` imports neither library. The first multi-agent question imports `app.agents.graph` in a thread, as evaluation runs already do with DeepEval.
- LangGraph installs LangSmith, which uploads traces when environment variables say so. Before the import, `LANGSMITH_TRACING`, `LANGSMITH_TRACING_V2` and both `LANGCHAIN_` equivalents are set to `false`. Tested with all four set to `true` beforehand.
- Passages and reviews are inserted into prompts as marked data. Someone who can write to the knowledge base could still steer an answer, as today, but the agents have nothing except read-only tools.

### 10. Traces

```
answer_question_agents   workflow   review_status, retried, answer_mode, live answer checks
  researcher             agent
    search_knowledge_base  tool     arguments, result count
      embed_texts            embedding
      vector_search          retrieval
    chat_completion        llm      Flash-Lite
  answerer               agent
    chat_completion        llm      chosen model
  reviewer               agent
    chat_completion        llm      Flash-Lite
```

The root span also records the number of model retries and tool failures, and a time limit that was reached is recorded as the failure `timeout`. Each LLM span names its provider and model.

The current span reaches the tools because the in-process client keeps the caller's context (tested). At most 6 LLM spans per question, plus retries, count toward Datadog's 40,000 a month. ddtrace's own LangGraph and MCP integrations stay off, so nothing is recorded twice.

### 11. Phases

Each phase leaves the app working and can be its own pull request. The groups in tasks.md follow them.

| Group | Content | Phase of the owner's plan |
|---|---|---|
| 1 Foundations | Dependencies, setting, span kinds, response helpers, guidance, thread | 2 and 3 |
| 2 MCP server | Reader, tools, validation, limits, stdio command. Useful by itself with a desktop client | 2 |
| 3 Agents | Three agents and the graph | 3 |
| 4 Access | Admin endpoint, Agents page and command | 3 |
| 5 Experiment Lab | Parameter, budgets, controlled variables, template | 4 |
| 6 and 7 Checks | CI, then the owner's checks on real services, ending with the experiment that answers the question | 5 |

### 12. The Agents page

`static/admin-agents.html`, served at `/admin/agents` by the router in `app/agents/routes.py`, with the same sign-in redirect and `no-store` as the other admin pages. It uses `admin-common.js` and `theme.css`, so it needs no library and no build step.

- **`GET /admin/api/agents`** (admin read access) gives the page what it shows before a question: the available models, the agents' model, the most requests per model, the longest question, and whether another question is running. It reads settings and constants only, so neither LangGraph nor MCP is imported.
- **`POST /admin/api/agents/answer`** returns everything else, including what each tool call asked for. The page draws the steps from the response and works nothing out itself.
- **No confirmation dialog.** One question makes at most 6 requests, and the page shows that next to the button. Evaluation runs keep theirs, because they use a day's budget.
- **Text is inserted as text** through `el()`, never as HTML, because answers, reasons and passages come from a model or a document.
- **Nothing is stored.** Closing the page loses the answer; its trace stays in Datadog.

*Alternative: show the steps live.* That needs a stream or polling, with the state of a run kept on the server. A question is expected to take seconds, so the page shows all steps at the end.

*Alternative: LangGraph Studio.* It needs a LangSmith account and a separate development server.

## Risks / Trade-offs

- **[The agents may not be better]** The knowledge base has 10 short documents, and the first search already returns 4 of them. Further research has little left to find, so any gain will probably come from the review. → The experiment decides, and visitors see nothing until then.
- **[Memory on Render, 512 MB]** The estimate is about 255 MB with everything imported, on Windows. A batch started from the page also runs DeepEval, whose use during a run is still unmeasured (`deepeval-ai-evaluation` 1.2). → Measure on Render before the first batch there. The CLI on the laptop can run every batch.
- **[Slow first question]** The 2-second import could take 20 seconds or more on a tenth of a CPU. → It happens in a thread, once per start, and only for the admin.
- **[Latency]** At least three model requests follow one another instead of one. → Shown by the lab. Timeouts, no agent retries, and the 45-second limit bound it.
- **[The reviewer is a small model]** Flash-Lite may approve bad drafts or reject good ones, and it is also the judge, so both may share blind spots. → Rejected answers are visible in traces. `AGENT_MODEL` and `EVAL_JUDGE_MODEL` can be set separately.
- **[Gemini's compatible API and tools]** Tool schemas or JSON output of the agents' model may be handled differently than expected. → Unusable replies count as "no further calls" or `unreviewed`. The first manual question checks both.
- **[Fast-moving libraries]** MCP 2 changed its API, and LangGraph releases often. → Version ranges stop before the next major version, only `app/agents/graph.py`, `app/agents/tools.py` and `app/mcp_server/` import them, and a contract test covers what they rely on.
- **[Newer `rpds-py` has no wheel for Python 3.11]** pip picks 2026.9.1, which has one. → The `docker-build` job in CI would show a missing wheel before a deploy. Python 3.11 will need an upgrade eventually.
- **[Two changes that build on each other]** Problems in the provider layer would show up here. → `add-llm-providers` is built, deployed and tried with real models first.
- **[Overlap with `cloud-vs-local-ai-hermes`]** Both add an agent span and response helpers. → The names here follow that design. The second change drops its duplicate tasks.
- **[Quota used outside runs]** Questions from the Agents page or the command aren't counted in the evaluation budgets, like visitors' questions today. → Only the admin can ask them, and both show the cost first.

## Migration Plan

1. Merge and deploy. Nothing changes for visitors, and there is no SQL script and no new secret.
2. Check read-only access with the query in the deployment guide.
3. Ask one question on the Agents page, and look at its trace and the service's memory.
4. Create the experiment from the template.

**Rollback:** redeploy the previous version. It doesn't know the `pipeline` parameter, so batches of a stored pipeline experiment would fail there; archive such an experiment first. No data needs to be removed.

## Open Questions

- What are the real daily limits in the owner's AI Studio? They only change `EVAL_DAILY_BUDGETS` and how many days the experiment takes.
- If multi-agent wins, should visitors get it, and under which daily cap? That is a later change.
