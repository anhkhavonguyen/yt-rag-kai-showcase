# Tasks

**Rules for every task:**
- Everything stays on free plans. `render.yaml` keeps `plan: free` and gets no new secret.
- `add-llm-providers` is finished up to its group 6 before this change starts.
- No task calls Gemini, OpenRouter, Supabase or Datadog while implementing. Tests use the fakes in `tests/conftest.py`.
- Existing tests keep passing with their assertions unchanged.
- **Few, focused tests** (owner, 2026-12-30). "Verify" says what must hold. One test may cover several points, and a point that existing code or another test already guarantees needs none of its own.
- Each group leaves the app working. Design.md, D11, maps them to the owner's phases. Group 7 needs real services: its tasks are marked **manual (owner)**, with their request cost.
- "D<n>" means Decision n in design.md.

## 1. Foundations

- [x] 1.1 Add `langgraph>=1.3.6,<2` and `mcp>=2.4.1,<3` to `requirements.txt`, with a comment saying who imports them. Verify that `pip install -r requirements-dev.txt` changes no installed version, `pip check` reports nothing new, and the existing tests pass.
- [x] 1.2 Add the setting `AGENT_MODEL`, which names the existing list entry `gemini-3.5-flash-lite` by default (D6). Verify in `tests/test_llm_catalog.py` that the default is in the list and supports tools, and that an unknown model or one without tools is refused by name.
- [x] 1.3 Add `agent(name)` and `tool(name)` spans to `app/core/observability.py` (D8, D10). Verify in `tests/test_observability.py` that they nest, fail by error type only, omit text when capture is off, and that `DatadogRecorder` calls the SDK methods `agent` and `tool`.
- [x] 1.4 In `app/services/rag.py`, turn the helper that builds a response into a method and add the public names `prepare_context` and `extract_citations` (D8). Verify that `tests/test_rag_service.py`, `tests/test_rag_passages.py` and `tests/test_api.py` pass unchanged.
- [x] 1.5 Add optional `guidance` to `generate_answer`, for every model, and run the request of `EmbeddingService` through `asyncio.to_thread` (D8). Verify in `tests/test_chat_service.py` and `tests/test_embedding_service.py` that:
  - without guidance, the messages are identical to today's;
  - guidance appears in the user message, marked as review feedback;
  - another coroutine makes progress while a slow fake embedding request is running;
  - the embedding span and the recorded usage are the same as before.

## 2. MCP server

- [x] 2.1 Add `app/mcp_server/reader.py` with `KnowledgeReader`: search, document list and document passages, using `db.get_client(admin=False)` in a thread (D2). Verify in `tests/test_mcp_server.py` with a fake Supabase client that:
  - the client that can write is never requested;
  - a failed search raises, and an empty one returns an empty list without scores;
  - passage 10 comes after passage 9, and `kai_ai_v1` doesn't match `kaiXaiXv1`;
  - more than 1,000 rows are read in pages.
- [x] 2.2 Add `app/mcp_server/server.py` with the three tools, their input and output models, read-only markers, the strict argument check, and the limits on size and time (D3). Verify in `tests/test_mcp_server.py`, through a real in-process MCP client, every scenario of `specs/knowledge-tools/spec.md` except those about database permissions and network access (covered by 2.1, 2.3 and 7.1), including that:
  - exactly three tools are listed, each with both schemas and the read-only marker;
  - an unknown argument, 500 results and a malformed document ID are refused before any embedding or database call, and the value isn't repeated;
  - a database error gives the general message, and its text appears nowhere in the result;
  - passages beyond 50,000 characters are left out whole and reported, and a slow search ends after 15 seconds on a fake clock.
- [x] 2.3 Add `python -m app.mcp_server` (stdio), with all logging on stderr. Verify with a test that starts it as a process with placeholder settings, lists the tools, and finds nothing but protocol messages on stdout.
- [x] 2.4 Document the server in the README: what MCP is in two sentences, the three tools, and the configuration for a desktop client. In `DEPLOYMENT.md`, add a read-only SQL query that shows whether the anon role can read `rag_chunks` and run `match_chunks`, and the `GRANT` and policy statements to use if it can't. Verify that the documented command is the one tested in 2.3.

## 3. Agents

- [ ] 3.1 Add `app/agents/state.py` with the structured findings, the graph state and the pure routing function (D4, D5). Verify in `tests/test_agent_routing.py` with a table of every verdict, first and second draft, and before and after 45 seconds.
- [ ] 3.2 Add `AgentRun`: request counts and caps, steps and clock, with each model request going through the provider layer and its gate (D5 to D7). Verify that a request over the cap isn't sent, that a 429 of the agents' model isn't repeated, and that waiting at the gate doesn't count as elapsed time.
- [ ] 3.3 Add `app/agents/tools.py`: one MCP client per question, a tool span per call, and conversion of the listed tools to the model's tool format. Verify that a search's embedding and retrieval spans appear under its tool span, and that a refused call marks its span as failed.
- [ ] 3.4 Add the Researcher (D4). Verify in `tests/test_agent_researcher.py` that:
  - without further calls, the evidence equals the passages `answer_with_passages` gives the model for the same search results;
  - 6 requested calls lead to 3;
  - new passages are added after the first ones, without duplicates, up to 8;
  - a call with the arguments of an earlier one isn't made again;
  - a failed model request or malformed tool arguments keep the first evidence;
  - on a retry, the first search isn't repeated and the reasons reach the model.
- [ ] 3.5 Add the Answerer and the Reviewer (D4). Verify in `tests/test_agent_reviewer.py` that:
  - the Answerer uses the chosen model, and the Reviewer the agents' model;
  - a made-up citation or Markdown gives `rewrite` without a model request;
  - `rewrite` and `research` carry at most 3 reasons;
  - invalid JSON, an unknown verdict and a failed request give `unreviewed`.
- [ ] 3.6 Add `app/agents/graph.py` and `app/agents/service.py`, which returns an `AnswerOutcome` with the review, the requests per model, and the steps with their tool calls, verdicts and reasons (D5). Turn LangSmith off before the import (D9). Verify in `tests/test_agent_graph.py` every scenario of `specs/multi-agent-answering/spec.md` about the flow, the retry, the caps, failures, citations and memory, including that:
  - the longest path makes 2 requests to the chosen model, 4 to the agents' model and 7 tool calls;
  - LangSmith tracing is off even with its variables set to `true`.
- [ ] 3.7 Record the trace of D10, with the live answer checks on the root span. Verify in `tests/test_agent_observability.py` the span tree for an approved and a rewritten answer, 3 and 5 LLM spans with provider and model, the `review_status` and `retried` tags, the counts of model retries and tool failures, and that with text capture off no question, query, passage, draft or reason appears.
- [ ] 3.8 Add a contract test for what the code relies on in both libraries: in-process client, output schemas, read-only markers, context reaching the tools, and `StateGraph` routing. Verify that it passes with sockets blocked.
- [ ] 3.9 Document the pipeline in the README: the diagram, what each agent does, the table of requests per path, and what each review status means. Verify that the numbers equal the constants in the code.

## 4. Admin endpoint, page and command

- [ ] 4.1 Add `POST /admin/api/agents/answer` through a router in `app/agents/routes.py`, built with the app's access checks like the lab's. Import the graph in a thread on first use (D9). Verify in `tests/test_agents_api.py`:
  - 401 without a token, 403 in production without `SEED_TOKEN`, 400 for an empty, long or malformed body or an unavailable model without repeating the question, 409 while busy, and 200 with every documented field;
  - after importing `app.main` and answering through `/answer`, neither `langgraph` nor `mcp` is loaded (in a separate process);
  - `/healthz` answers while a slow import is simulated.
- [ ] 4.2 Add `python -m app.agents "question" [--model KEY] [--yes]`, which shows the most requests per model and asks before starting. Verify in `tests/test_agents_cli.py` the output, that declining makes no request, and the exit code when no answer was generated.
- [ ] 4.3 Add `GET /admin/api/agents` and the page `static/admin-agents.html` at `/admin/agents`, and link it from the three other admin pages (D12). Verify in `tests/test_agents_page.py`:
  - the page redirects to the sign-in page without a session, and isn't cached;
  - the data for the page names the available models and the most requests, which equal the constants in the code, and is refused with 401 without a token;
  - opening both makes no model request and loads neither `langgraph` nor `mcp`;
  - every admin page links to the Agents page, and the page never inserts text as HTML.

  Also open it locally with fake answers: approved at once, a retry with reasons, no answer, 409 while busy, and a narrow screen.
- [ ] 4.4 Document the page, the endpoint and the command in the README and `DEPLOYMENT.md`, with the cost of one question. Verify that the documented examples match the tests.

## 5. AI Experiment Lab

- [ ] 5.1 Add `pipeline` to `PipelineConfig`, and let `answer_with_passages` hand a multi-agent configuration to `app/agents` (D7). Verify that `answer_query` can't select it, and that single-agent results are unchanged.
- [ ] 5.2 Add the most requests per case for each pipeline, and use them in the estimate, `RunBudget` (reserving several at once on each quota, giving back the rest) and the case loop (D7). Record the pipeline in the run's `config`. Verify in the evaluation tests that:
  - estimates of ordinary runs are unchanged;
  - a case approved at once counts 1 chat and 2 agent requests;
  - with 1 chat request left, a multi-agent case makes no request and the run is `partial`;
  - 6 requests start at least 6 seconds apart on a fake clock, and the latency leaves the waiting out.
- [ ] 5.3 Refuse a multi-agent run in pre-flight when `KnowledgeReader` doesn't see the expected documents. Verify the message, and that no model request is made.
- [ ] 5.4 Add the pipeline parameter with its named choices and the template (D7). Verify in `tests/test_experiment_definition.py` the default, the refusal of `swarm`, stored configurations without a pipeline, and a configuration that sets both pipeline and model.
- [ ] 5.5 Plan batches with each configuration's requests, adding agents and judge when they share a model. Verify in `tests/test_experiment_planner.py` the days and requests of the table in D7 for Flash and Gemma, and that the existing planner tests pass unchanged.
- [ ] 5.6 Add `agent_model` and `agent_version` as controlled variables, only for experiments with a multi-agent configuration. Verify in `tests/test_experiment_runner.py` that changed instructions refuse a batch by name, and that a single-agent experiment frozen before this change continues.
- [ ] 5.7 Verify in `tests/test_experiment_comparison.py`, without changing `comparison.py`, that a multi-agent case's tokens and cost add up both models at their own prices, and that equal passages don't lead to "no real difference" between pipelines.
- [ ] 5.8 Show the pipeline on `static/admin-experiments.html` through the existing lists for named choices, and the agents' requests next to the tokens. Verify in `tests/test_experiments_page.py`, and by opening the page locally with stored fake data.
- [ ] 5.9 Document the pipeline experiment in the README: days and requests, the effect of more passages, and how to separate it with a third configuration. Explain why to start with Gemma. Verify that the figures equal the planner's for `smoke` and all 31 cases.

## 6. Integration checks

- [ ] 6.1 Run `ruff check .` and the full `pytest` suite. Verify that both pass, that no earlier test was removed or weakened, and that `render.yaml` and the SQL scripts are unchanged.
- [ ] 6.2 Verify in the pull request that CI's `docker-build` job builds the image. Docker isn't installed on the laptop, so this can only run there.
- [ ] 6.3 Run a multi-agent answer and a one-case pipeline batch end to end with the fakes, through the endpoint and the lab's API. Verify the stored result, usage, budget counts and span tree together.

## 7. Checks on real services

- [ ] 7.1 **Manual (owner, no model requests).** Run the query from `DEPLOYMENT.md` in Supabase. Verify that the anon role can read `rag_chunks` and run `match_chunks`, that a delete with the anon key removes no row, and that it reads nothing from `eval_runs`.
- [ ] 7.2 **Manual (owner, no model requests).** Deploy. Verify that chat works as before, that `/healthz` stays up, and note the service's memory in Render before any multi-agent question.
- [ ] 7.3 **Manual (owner, 6 to 12 model requests for 2 questions: 2 to 4 Flash and 4 to 8 Flash-Lite, plus embeddings).** On the deployed Agents page, ask "What can Kai do?" and "What are Kai's rates?". Verify that:
  - the page shows every step, the sources and the requests used;
  - both answers have a review status other than `unreviewed`, which shows that Gemini accepts the tool schemas and the JSON output;
  - the citations open the right passages, and the second answer doesn't invent rates;
  - the trace in Datadog has the shape of D10;
  - memory stays under 400 MB, and the first question's extra delay is noted in `DEPLOYMENT.md`.
- [ ] 7.4 **Manual (owner, at most 29 requests: 3 Flash, 18 Flash-Lite of which 14 for the judge, and 8 embedding).** Create the experiment from the template with one answerable case, and run it from the CLI. Verify the stored tokens for both models, and that the budget shows only the requests made.
- [ ] 7.5 **Manual (owner, 1 day: at most 18 OpenRouter, about 104 Flash-Lite, plus embeddings).** Run the template on `smoke` with Gemma as the model of both configurations. Verify that no case is evaluated twice under one configuration, and look at each rejected or retried answer in Datadog.
- [ ] 7.6 **Manual (owner, over 3 days: at most 93 OpenRouter, about 542 Flash-Lite, plus embeddings).** Run it on all 31 cases, after `deepeval-ai-evaluation` 2.3 and 9.1 to 9.3. Record the conclusion on the experiment's page.
- [ ] 7.7 **Manual (owner, only if the agents helped in 7.6; over 11 days: at most 93 Flash, about 542 Flash-Lite, plus embeddings).** Repeat it with Gemini Flash, and decide whether multi-agent answers are worth offering to visitors.

## Workflow follow-up

- If `cloud-vs-local-ai-hermes` is built later, remove its tasks for the agent span and the response helpers, which this change adds.
- Archive the changes this one builds on first (`add-datadog-agent-observability`, `deploy-render-with-gemini`, `deepeval-ai-evaluation`, `ai-experiment-lab`, `add-llm-providers`), so that its deltas have specs to add to.
