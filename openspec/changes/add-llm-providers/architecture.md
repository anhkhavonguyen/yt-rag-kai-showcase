# Architecture review: agentic RAG and several language models

Read this first. It describes the whole evolution; the details are in two changes that can be approved separately:

| Change | Content | Tasks |
|---|---|---|
| `add-llm-providers` (this folder) | OpenRouter next to Gemini, a free fallback for visitors, and comparing models in the lab | 33 |
| `agentic-rag-langgraph-mcp` | MCP server, three agents, and comparing pipelines in the lab | 40 |

Nothing has been implemented, installed or configured. Facts about the code were read from the repository; facts about OpenRouter are from its public API and documentation on 2026-12-29.

**Three terms**
- **OpenRouter** is a gateway, not a model. MeetKai sends it a request that names a model, and OpenRouter passes it to a company that runs that model.
- **LangGraph** is a library that runs steps in an order that depends on their results. Here the steps are three agents, and the result that matters is the review: accept, or go back once.
- **MCP** is a standard way to offer tools to AI programs. The tools describe themselves, so an agent, or a desktop app like Claude, can find and call them without special code.

## 1. Current architecture

```
Visitor -- chat page -- POST /answer --> RAGService
                                           1. embed the question    Gemini embedding
                                           2. find similar passages Supabase pgvector, match_chunks
                                           3. keep the best passage of each document, at most 4
                                           4. write the answer      ChatService -> Gemini 3.5 Flash
                                           5. keep valid citations
Admin --- AI Evaluation, AI Experiment Lab --> same RAGService, then DeepEval
                                           judge: Gemini Flash-Lite, 4 metrics, 31 cases
All of it: one FastAPI process, one free Render service, traces to Datadog
```

| Question from the brief | Finding |
|---|---|
| RAG pipeline | `app/services/rag.py`. Evaluation enters through `answer_with_passages`, which also returns the passages |
| Gemini integration | `app/services/chat.py`, through Gemini's OpenAI-compatible API. One model for the whole application |
| Evaluation and lab | `app/evaluation/` answers and judges cases; `app/experiments/` runs it once per configuration and compares. Only top_k and the context limit can vary today |
| Observability | `app/core/observability.py` is the only code that talks to Datadog |

**Two differences from the brief**
- **There is no YouTube content.** The knowledge base has 10 profile documents about Kai. No code imports videos, and nothing stores transcripts, video IDs or timestamps. You decided to keep document tools for now. Citations therefore point to documents and passages.
- **OpenRouter has no free Llama or Qwen model.** You decided to use free models only. Gemma 4 31B and Nemotron 3.5 Super VL start; Llama and Qwen are prepared, but blocked.

## 2. Target architecture

```
 Visitor           Admin (endpoint, command)        AI Experiment Lab
    |                        |                     pipeline x model x top_k
    v                        v                              |
 /answer            +-- multi-agent <-----------------------+
    |               |   LangGraph                           |
    |               |   Researcher -> Answerer -> Reviewer  |
    |               |       ^            ^           |      |
    |               |       +-- research +- rewrite -+      |
    |               |       |            |  (once)          |
    |               |   MCP client       |                  |
    |               |       | in-process |                  |
    |               |   MCP server       |                  |
    |               |   3 read-only tools|                  |
    v               |       |            v                  v
 RAGService (single-agent) -|----> ChatService ----> app/services/llm
    |                       |        |  default          |  chosen model
    v                       v        v                   v
 EmbeddingService,       Supabase   Gemini Flash      OpenRouter --> Google AI Studio (Gemma)
 Supabase                (anon key)                              --> NVIDIA (Nemotron)
                                                      Gemini API --> Flash-Lite
```

- **Visitors stay on the single-agent pipeline.** Gemini Flash is asked first. When it can't answer, Gemini Flash-Lite is asked with the same passages, and only if that fails too do visitors get the passages themselves. By the reported limits, this gives about 520 written answers a day instead of 20, or about 110 instead of 10 when evaluation uses its whole budget. It is on by default, free, and can be changed or turned off with one setting.
- **Pipeline and model are independent.** Each experiment configuration picks both.
- **Everything runs in the existing Render service.** There is no new service, database or paid plan.

This is the smallest design that meets the brief. Left out on purpose: a second service for MCP, LangChain's model classes, a general gateway such as LiteLLM, automatic switching between models outside the public chat, and new database tables.

## 3. Dependencies

| Component | Depends on | Used by |
|---|---|---|
| `app/services/llm` (new) | `openai` package, settings, `observability`, `usage` | `ChatService`, agents, lab, command |
| `ChatService` | `app/services/llm` for other models | `RAGService`, Answerer |
| `app/mcp_server` (new) | `mcp`, `EmbeddingService`, `match_chunks` with the anon key | Researcher, a local MCP client |
| `app/agents` (new) | `langgraph`, MCP client, `ChatService`, `app/services/llm`, `answer_checks` | Admin endpoint, command, lab |
| Lab and evaluation | All of the above through `answer_with_passages` | Admin pages, commands |

- **Phase 1 installs nothing new.**
- **The agents add 24 packages**, mainly `langgraph` and `mcp`. A dry run changed no installed version. `langchain-mcp-adapters` is not used, because it needs an older `mcp`.
- **External services:** OpenRouter is new and optional. Gemini, Supabase, Datadog and Render stay.

## 4. Integration points

| What | Where | Why there |
|---|---|---|
| Model providers | Below `ChatService.generate_answer` | One caller, and the prompt stays shared |
| MCP server | `EmbeddingService` and the SQL function `match_chunks` | Same ranking as `/answer`, without a second implementation |
| Agents | Behind `RAGService.answer_with_passages` | Same return value, so judging, storage and comparison work unchanged |
| Model and pipeline in the lab | `PipelineConfig` and the lab's parameter list | This list was built for new kinds of experiments |
| Budgets | `RunBudget`, with a name per quota | It already counts by name |
| Traces | `observability.agent` and `observability.tool` | All Datadog code stays in one file |

**Can the current deployment carry an MCP server?** Yes, inside the application. The agents connect to it in memory, which took 11 ms. It gets no public address. The same server can be started on your laptop for a desktop client.

## 5. Repository structure

```
app/
  services/
    llm/                    NEW  Phase 1
      base.py               result, options, failure kinds
      catalog.py            the list of models and providers
      openai_compatible.py  client with retries and tracing
      openrouter.py         fixed host, checks of models and quota
      registry.py           model key -> usable model, fallback for visitors
      __main__.py           list, check and try models
    chat.py, rag.py, pipeline_config.py, embedding.py     changed
  mcp_server/               NEW  Phase 2
    reader.py  server.py  __main__.py
  agents/                   NEW  Phase 3
    state.py  tools.py  graph.py  service.py  routes.py  __main__.py
  evaluation/, experiments/, core/, main.py               changed
static/admin-experiments.html, admin-evaluation.html      changed
render.yaml                 one optional secret: OPENROUTER_API_KEY; the fallback needs no entry
sql/                        unchanged
```

## 6. Compatibility and deployment risks

| Risk | Assessment | What the plan does |
|---|---|---|
| Memory: Render's free plan has 512 MB | Measured on Windows: 187 MB today with Datadog, and about 255 MB with LangGraph and MCP. DeepEval's use during a run isn't measured | Agent libraries load only on first use. Memory is measured on Render before the first batch there. Batches can always run on the laptop |
| 0.1 CPU: loading the agent libraries takes 2 s on the laptop, perhaps 20 s or more on Render | Only the first multi-agent question is affected | Loaded in a thread, so the health check still answers |
| Free models are overloaded or withdrawn | Likely at some point | Checked before each batch, retried once, and open cases stay for the next batch |
| 50 free OpenRouter requests a day | Enough for the planned experiments | Budget of 45, checked against OpenRouter's own counter |
| The agents may not be better | Realistic: with 10 short documents, there is little left to find | The lab decides. Visitors see no change until then |
| A Gemini model judges Gemini, Gemma and Nemotron | It may prefer its own family, and Flash-Lite judges its own answers | One judge for all, a note in the experiment, plus reading some answers yourself |
| The fallback for visitors is active before the comparison | Flash-Lite is a smaller model than Flash | It only replaces raw passages, never an answer by Flash. You try it once before the deployment |
| Visitors, judge and agents share Flash-Lite's daily quota | About 100 requests stay for visitors when evaluation uses its whole budget | The budget can be lowered, and a run that meets the limit continues the next day |
| `mcp` and `langgraph` change quickly | `mcp` 2 broke its earlier interface | Versions limited, and imports kept in three places |
| Overlap with your open change `cloud-vs-local-ai-hermes` | It plans the same `app/services/llm/` folder | Same names are used, so its local models can be added to the list later. I haven't changed that plan |

## 7. Security

- **Keys** are only in environment variables. A model entry can't contain an address, so a key can't be sent to a wrong server.
- **Cost:** without credits, OpenRouter can't charge. In addition, the application refuses paid models unless you allow them, and never accepts one as the fallback for visitors.
- **The database** is read by the tools with the anon key, which can only read the knowledge base. The key that can write is never used by a tool.
- **Tool input** is checked strictly before any work. This includes unknown arguments, which the MCP library would silently ignore.
- **Limits:** 20 passages, 50,000 characters and 15 seconds per tool call; 2 answers, 4 agent requests and 7 tool calls per question.
- **Privacy:** visitors' questions go to OpenRouter only if you list one of its models as a fallback. By default they reach only the Gemini API, which already receives them. OpenRouter gets evaluation questions and public profile text, which free hosts may keep or use for training. LangGraph's own upload service, LangSmith, is forced off.
- **Already an issue today:** the server log contains the first 100 characters of each visitor's question, and 13 log lines and 3 responses can contain raw error text. Phase 1 fixes this.

## 8. Phases

| Phase | Where | You can check it by |
|---|---|---|
| **1 Model providers** | `add-llm-providers`, groups 1 to 3 | Asking the same question with four models from the command line, and seeing Flash-Lite step in on the chat page |
| **4a Comparing models** | `add-llm-providers`, groups 4 to 7 | Running the model template on 6 cases, about 21 minutes |
| **2 MCP server** | `agentic-rag-langgraph-mcp`, groups 1 and 2 | Using the tools from a desktop client |
| **3 Agents** | `agentic-rag-langgraph-mcp`, groups 3 and 4 | Asking one question and following it in Datadog |
| **4b Comparing pipelines** | `agentic-rag-langgraph-mcp`, group 5 | Running the pipeline template on 6 cases |
| **5 Observability and deployment** | The last groups of both | Traces, memory on Render, logs without content |

I changed your order in two ways:
- **Phase 4 is split,** so you get model results before any agent exists.
- **Tracing is built with each part** instead of at the end. Phase 5 then only checks it on real services.

Each phase can be a pull request of its own and leaves the application working.

## 9. Testing and evaluation

- **Automated tests** use fakes and block the network, as today. Existing tests stay unchanged. New ones cover every failure kind, the retry limit, budgets, input checks and read-only access. A contract test shows when an update of LangGraph or MCP breaks something.
- **Checks on real services** are done by you, because they use your quotas. Each one in `tasks.md` states its number of requests.
- **Experiments** use the existing 31 cases, four metrics, thresholds and verdict rules. "Answer quality" is measured by answer relevancy.

| Question | Setup | Cases | Days | Gemini Flash requests | OpenRouter requests |
|---|---|---|---|---|---|
| Which model answers best? | Flash, Flash-Lite, Gemma, Nemotron, single-agent | 6 | 1 | 6 | 12 |
| | | 31 | 4 | 31 | 62 |
| Do agents help? | Single and multi-agent, both with Gemma | 6 | 1 | 0 | up to 18 |
| | | 31 | 3 | 0 | up to 93 |
| Do they also help with Gemini? | The same with Gemini | 31 | 11 | up to 93 | 0 |

Answering the agent question with Gemma first takes 3 days instead of 11, because OpenRouter's daily limit is higher than Flash's. The requests to Flash-Lite, as judge, agent or compared model, come on top and fit into its evaluation budget on each of these days.

No experiment starts by itself. Each batch shows its requests first and waits for you.
