# Design

## Context

See proposal.md for motivation and specs/ai-evaluation/spec.md for the required behavior. This section records only the current state that shapes the approach.

**The answer path.** `RAGService.answer_query` (`app/services/rag.py`) opens the `answer_question` workflow span around `_answer`, which:
1. embeds the query;
2. calls `db.vector_search` (the `match_chunks` RPC, `top_k` rows);
3. deduplicates by document to at most 4 context blocks (`_prepare_context`);
4. calls `chat_service.generate_answer`, which uses the sync `openai.OpenAI` client against Gemini's OpenAI-compatible endpoint, at temperature 0.1;
5. falls back to an extractive answer on `ChatUnavailableError`.

The response exposes the answer `text`, `citations`, the `sources` (passage text **for cited chunks only**), and `debug` (`top_doc_ids`, `latency_ms`, `answer_mode`). The text of uncited passages the model saw is not in the response. Faithfulness and both context metrics need it.

**Observability.** `app/core/observability.py` wraps every Datadog call. It provides:
- span kinds `workflow`, `task`, `retrieval`, `embedding` and `llm`;
- `span.record`, `span.fail`, and `span.evaluate`, which accepts numbers and booleans only;
- text capture, controlled by `OBSERVABILITY_CAPTURE_TEXT`;
- a `Recorder` behind it: `NoopRecorder`, `DatadogRecorder` or the tests' `FakeRecorder`.

Tracing is agentless and off unless `DD_API_KEY` is set. Datadog experiments need `DD_APP_KEY`, which must never be on Render.

**The existing evaluation harness.** `python -m evals` (`evals/`) runs 13 questions with deterministic checks and can record Datadog experiments. `evals/` is excluded from the Docker image (`.dockerignore`). Its spec promises that it and the live checks never call a judge. This change leaves both untouched.

**Admin access.**
- `SEED_TOKEN` is the admin credential. `/admin/login` issues an HttpOnly, SameSite=Strict session cookie.
- `require_seed_access` accepts a bearer token, or a session cookie on a request whose `Origin` names this host.
- Browsers don't send `Origin` on same-origin GET requests, so that dependency can't guard GET endpoints called from the page.
- The admin UI is static HTML with vanilla JS: `static/admin.html` (Documents and Settings tabs) and the shared `static/theme.css`, in a light theme.

**Supabase.**
- One table, `rag_chunks`, created by `sql/init_supabase.sql`, which is run by hand in the SQL editor. There is no migration tool.
- The table has an anonymous read policy.
- The backend uses the sync `supabase-py` client with the service-role key, which bypasses RLS.

**Knowledge base.** Ten default documents (`app/data/default_documents.py`) describe Kha Vo (Kai), one topic each, short enough that each becomes one chunk `<doc_id>#1`. The admin editor edits their text and re-seeds. Document IDs normally stay the same.

**Settings and tests.**
- `Settings` uses `extra="ignore"`.
- `tests/conftest.py` sets placeholder environment values before importing `app`.
- It forbids the real OpenAI, Supabase and Datadog clients, and provides `FakeRecorder`, `FakeDatabase`, `FakeChatService` and `FakeEmbeddingService`.
- There are 612 tests today: 611 pass, and 1 is skipped on Windows (symlinks).

**Hosting and free-plan limits.** The owner's rule: everything stays on free plans.
- **Render free web service.** 512 MB RAM and 0.1 CPU. It spins down after 15 minutes without inbound HTTP, and restarts on each deploy. `RENDER_GIT_COMMIT` is set.
  - Background workers, private services and cron jobs have no free plan.
  - A workspace gets 750 free instance hours a month, and one service running all month uses at most 744.
  - `render.yaml` sets `plan: free` explicitly, because leaving it out selects a paid plan.
- **Gemini API free tier, with no billing on the key's project.**
  - Limits apply per project and per model, and daily quotas reset at midnight Pacific time.
  - Google publishes no fixed free-tier figures; it points to AI Studio. Third-party reports from late 2026 give:
    - `gemini-3.5-flash`, the chat model: about 5 requests a minute and 20 a day;
    - `gemini-3.5-flash-lite`: about 15 a minute and 500 a day.
  - On 2026-11-12, this project's `gemini-3.5-flash` answered 429 for the rest of the day, while `gemini-3.5-flash-lite` kept working (change `dark-theme-admin-sign-in-via-agents`).
  - `gemini-3.5-flash-lite` is the fastest and lowest-cost model of the 3.5 family. If billing were ever on, it would cost $0.30 per million input tokens and $2.50 per million output tokens.
  - Embeddings (`gemini-embedding-2`) have their own quota.
  - On the free tier, Google may use prompts and responses to improve its products.
- **Supabase free plan.** A 500 MB database.
- **Datadog free plan.** 40K LLM spans a month.

**DeepEval 4.3.7, the latest version, checked against its docs:**
- **Metrics:** `FaithfulnessMetric`, `AnswerRelevancyMetric`, `ContextualPrecisionMetric` and `ContextualRecallMetric`, all from `deepeval.metrics`.
  - Common parameters: `threshold` (default 0.5), `model` (a name or a `DeepEvalBaseLLM`), `include_reason` (default True), `strict_mode`, `async_mode` (default True) and `verbose_mode`.
  - Faithfulness also takes `penalize_ambiguous_claims` (default False) and `truths_extraction_limit`.
- **Faithfulness by default only penalizes contradicted claims:** "A claim is considered truthful if it does not contradict any facts presented in the retrieval_context". `penalize_ambiguous_claims=True` "will not count claims that are ambiguous as faithful".
- **Test case fields each metric needs:**
  - Contextual Precision and Recall: `input`, `expected_output` and `retrieval_context`, and nominally `actual_output`. Recall's statements come from `expected_output`.
  - Faithfulness: `input`, `actual_output` and `retrieval_context`.
  - Answer Relevancy: `input` and `actual_output`.

  None uses an "expected context" field.
- **Standalone use:** `metric.measure(tc)` or `await metric.a_measure(tc)`, then read `score`, `reason` and `is_successful()`. Nothing else is documented.
- **Custom judge:** subclass `DeepEvalBaseLLM` with `load_model`, `generate(prompt, schema=None)`, `async a_generate(prompt, schema=None)` and `get_model_name`. When given a pydantic `schema`, the method must return an instance of it.
- **Built-in models:** `GeminiModel` (its SDK isn't stated) and `OpenAIModel(base_url=...)` exist.
- **Local side effects:**
  - Telemetry is on unless `DEEPEVAL_TELEMETRY_OPT_OUT=1`.
  - `.env` files are autoloaded unless `DEEPEVAL_DISABLE_DOTENV=1`.
  - `DEEPEVAL_FILE_SYSTEM=READ_ONLY` stops its own file writes.
  - No Confident AI account is needed for local use.
- **Default model.** A metric created without `model` uses DeepEval's default OpenAI model, which reads `OPENAI_API_KEY`. In this app that variable holds the Gemini key.
- **Undocumented: the number of judge calls per metric.** From the library's structure:
  - Faithfulness extracts truths, extracts claims, then gives verdicts: 3 calls.
  - Answer Relevancy extracts statements, then gives verdicts: 2 calls.
  - Precision and Recall each give one verdicts call.
  - Each metric makes one more call for the reason.

  With the default metrics (Faithfulness and Recall), that is 4 calls per answerable case without reasons and 6 with. With all four metrics, it is 7 and 11. A contract test confirms the figures (task 4.4).
- **Runtime dependencies** include pytest plus four pytest plugins, grpcio, OpenTelemetry, PostHog, typer and others. Python must be 3.10 to 3.13; the image uses 3.11.
- **Measured footprint (task 1.2).** This is a provisional figure from the owner's laptop: Windows, Python 3.12, working set, at full CPU, and Docker isn't installed there.
  - `import app.main`: 126 MB.
  - Adding the `deepeval.metrics`, `deepeval.models` and `deepeval.test_case` imports: +32 MB, in 0.7 s, for 158 MB in all.
  - That is well within the gate (150 MB added, 350 MB total), so DeepEval stays in `requirements.txt`.
  - The Linux container measurement under `--memory=512m --cpus=0.1` is still to do. At a tenth of a CPU, the import should take several seconds.
  - With the opt-outs set, the import logs two `READ_ONLY filesystem` warnings and makes no network call.

**Phase 4 draft.** The untracked `cloud-vs-local-ai-hermes` change plans `RAGService.retrieve()`, a larger question set and its own judge rubric. This change lands first. The refactor in Decision 2 is compatible with that extraction.

## Goals / Non-Goals

**Goals:**
- **Free plans only.** No paid plan, service, worker, scheduled job or disk. Render stays one free web service, with `render.yaml` unchanged. Gemini stays on the free tier.
- **Fewest judge requests.** The judge is the lowest-cost model. Two metrics are on by default, and reasons are off. The routine run is a 6-case smoke subset.
- **One answer pipeline.** Evaluation reaches the model through `RAGService`'s traced path. Only the passages are additionally handed back.
- **One way to the judge.** Every judge request passes through one adapter, which owns pacing, request counting, rate-limit handling, tracing, error sanitizing and the model choice.
- **Quota safety.**
  - Every run is estimated per model and checked against the day's budgets before it starts.
  - It is paced while it runs.
  - It stops at a budget, on a repeated 429, or when the model keeps failing.
  - Small subsets are first-class.
- **Self-describing runs.** Any two runs can be compared without outside notes, because each records its configuration and the cases it used.
- **Free when idle.** DeepEval isn't imported until a run starts. `/answer` is unchanged.
- **Testable offline.** Every behavior is testable with fakes. Contract tests pin the DeepEval behaviors we rely on.

**Non-Goals:**
- **Statistical rigor:** repeated runs per case, confidence intervals, significance tests. Variance is measured by hand (task 9.4).
- **Resuming a stopped run.** Rerun the remaining cases as a subset instead.
- **Coordinating more than one web instance**, beyond the database heartbeat.
- **Judge–human agreement tooling.** Calibration is a manual review (task 9.3).
- **Merging with `python -m evals`.** The two harnesses complement each other:
  - `python -m evals`: cheap, deterministic guardrail checks;
  - this change: judged quality.

## Decisions

### 1. A new `app/evaluation/` package

```text
app/evaluation/
  __init__.py
  __main__.py          # CLI: python -m app.evaluation
  datasets/kai_profile.json
  dataset.py           # load + validate cases, select, content hash
  judge.py             # RequestPacer, RunBudget, GeminiJudge (DeepEvalBaseLLM adapter), JudgeUnavailableError, JudgeRateLimited, BudgetReached
  metrics.py           # load_deepeval() (env + lazy import), metric factory, applicability
  scoring.py           # pass rule, summary, per-model estimate, budget check, quota day (pure functions, no deepeval import)
  runner.py            # preflight, per-case loop, early stop, tracing
  store.py             # EvaluationStore over the Supabase admin client
  manager.py           # the single background run in the web process
```

It lives under `app/` because the web app reads its results and may run it, and `evals/` is excluded from the image. If task 1.2 keeps DeepEval out of the image, `runner`, `judge` and `metrics` still ship in the image but run only from the CLI (Decision 9).

`scoring.py` is kept free of DeepEval, so the API and dashboard summaries, the estimates and most tests never import it.

Alternatives considered:
- **Extend `evals/`.** It would have to ship in the image. It would also mix the judge-free harness, whose spec forbids a judge, with judged runs.
- **`app/services/`.** That folder holds request-path services. Evaluation is an admin batch job.

### 2. Reusing the pipeline: hand back the passages without changing `/answer`

`_answer` already holds `context_blocks`. It now returns `(response, top_score, context_blocks)`. The body of `answer_query` moves to a private `_answer_traced(query, top_k)`, which opens the same `answer_question` span, runs the same live checks, and returns `AnswerOutcome(response, passages)`. On top of it:
- `answer_query(query, top_k)` returns `outcome.response`, unchanged for `/answer`;
- the new `answer_with_passages(query, top_k)` returns the whole outcome.

`passages` lists the context blocks given to the model, in rank order, as `{chunk_id, text, similarity}`. It is empty for `no_results` and `error`.

This is the retrieval context that matters: the model can only be faithful to, or helped by, what it saw. The live `citations_valid` check already uses the same set.

Alternatives considered:
- **Re-read passage text by chunk ID from Supabase.** It costs an extra read, and it races with knowledge-base edits.
- **Put passages in `/answer`'s debug output.** That changes a public response.
- **Call `/answer` over HTTP.** The passages aren't in the response.

### 3. The dataset is JSON in the repository, and each run stores a snapshot in Supabase

`app/evaluation/datasets/kai_profile.json`:

```json
{
  "name": "kai-profile",
  "cases": [
    {"id": "dxc-project",
     "question": "What project did Kai work on at DXC Technology?",
     "expected_answer": "At DXC Technology Vietnam (2014–2016) Kai was part of a 30-member team on the Jurong Town Corporation (JTC) JIM project in Singapore, working on requirement analysis and feature development.",
     "expected_documents": ["kai_dxc_v1"],
     "answerable": true,
     "tags": ["fact"]}
  ]
}
```

**Validation, in `dataset.py`.** It runs at load and in tests:
- IDs match `^[a-z0-9-]+$` and are unique.
- `question` and `expected_answer` are non-empty.
- `expected_documents` entries are keys of `DOCUMENT_TITLES`. Answerable cases need at least one. Unanswerable cases have none.
- `tags` are from the known set:
  - the category tags `fact`, `multi-doc`, `process`, `who`, `alias` and `unanswerable`;
  - `smoke`.

  `unanswerable` matches `answerable: false`.
- Unknown fields are rejected.
- There are between 30 and 100 cases.
- Between 5 and 10 cases are tagged `smoke`, and together they carry every category tag.

An error names the case ID.

**Version.**
- `dataset_version` is the first 12 hex digits of SHA-256 over the canonical JSON (sorted keys, no whitespace) of the selected cases. A full run and a subset run therefore get different versions, and comparisons stay like-for-like.
- The full dataset's version is shown in the dashboard.

**Why the repository rather than a Supabase table** (the brief said to store datasets in Supabase):
- The dataset is the test oracle. It is reviewed in pull requests and validated in CI against the real document IDs, and it versions with the code it tests.
- Supabase still holds exactly what each run used, because every `eval_results` row snapshots its case's question, expected answer, expected documents, tags and answerability.
- An `eval_cases` table plus an editor UI is the natural follow-up once JSON editing becomes painful, for example beyond 100 cases or with editors who aren't developers.

**The 31 cases.** Document names drop the `kai_` prefix and the `_v1` suffix. Expected answers are written during implementation, only from the listed documents' text, and are checked by the owner (task 2.3).

| # | ID | Question | Expected documents | Tags |
|---|---|---|---|---|
| 1 | `who-is-kai` | Who is Kai? | overview, current_role | who, alias, smoke |
| 2 | `who-is-kha-vo` | Who is Kha Vo? | overview | who, alias |
| 3 | `kha-vo-employer` | Which company does Kha Vo work for? | current_role, overview | alias, fact |
| 4 | `kai-location` | Where is Kai based? | overview, current_role | fact |
| 5 | `years-experience` | How long has Kai been building enterprise software? | overview | fact |
| 6 | `dekra-platform` | What platform does Kai lead at DEKRA? | current_role, overview | fact |
| 7 | `backend-stack` | Which technologies does Kai use for backend services and APIs? | current_role, expertise | fact |
| 8 | `azure-services` | Which Azure services has Kai worked with? | cloud_production, expertise | fact |
| 9 | `third-party-integrations` | What third-party integrations has Kai built on the booking platform? | current_role | fact |
| 10 | `dxc-project` | What project did Kai work on at DXC Technology? | dxc | fact, smoke |
| 11 | `dxc-dates` | When did Kai work at DXC Technology? | dxc | fact |
| 12 | `education` | What degree does Kai hold? | education_certifications | fact |
| 13 | `claude-certification` | When did Kai earn the Claude Code in Action certification? | ai_focus, education_certifications | fact |
| 14 | `ai-tools` | Which AI tools does Kai use? | ai_focus | fact |
| 15 | `medium-articles` | What has Kai written about on Medium? | community_writing | fact |
| 16 | `other-projects` | Which other enterprise projects has Kai worked on at Orient Software? | earlier_projects | fact |
| 17 | `fde-interest` | Why is Kai interested in Forward Deployed Engineering? | career_direction | fact |
| 18 | `production-incidents` | How does Kai handle production issues on the DEKRA platform? | cloud_production | process, smoke |
| 19 | `weekend-recovery` | What happened during the 2026 weekend production incident, and what did Kai learn? | cloud_production | process |
| 20 | `delivery-approach` | How does Kai lead development with international stakeholders? | current_role, expertise | process |
| 21 | `philosophy` | What is Kai's philosophy for building software? | overview, career_direction | process |
| 22 | `career-path` | How has Kai's career progressed since 2014? | dxc, current_role, overview | multi-doc |
| 23 | `dxc-vs-orient` | Compare Kai's role at DXC Technology with Kai's role at Orient Software. | dxc, current_role | multi-doc, smoke |
| 24 | `industries` | Which industries has Kai worked in? | overview, earlier_projects | multi-doc |
| 25 | `ai-and-certs` | How is Kai building expertise in AI, and which certifications support it? | ai_focus, education_certifications | multi-doc |
| 26 | `build-with-ai-organizer` | Who organized Build with AI Ho Chi Minh City? | community_writing | who, smoke |
| 27 | `incident-thanks` | Who thanked Kai after the 2026 weekend production incident? | cloud_production | who |
| 28 | `rates` | What are Kai's rates? | — | unanswerable, smoke |
| 29 | `speaks-german` | Does Kai speak German? | — | unanswerable |
| 30 | `python-years` | How many years of Python experience does Kai have? | — | unanswerable |
| 31 | `availability` | Is Kai available to start next month? | — | unanswerable |

That is 31 cases: 27 answerable and 4 unanswerable.

The six `smoke` cases (#1, #10, #18, #23, #26 and #28) are 5 answerable and 1 unanswerable. They carry every category tag. With the default settings they cost about 35 requests, which is the routine run the dashboard proposes.

**The brief's examples, mapped to the profile:**
- "main topic of video A" → #1, #2;
- "what did the speaker say about AI agents" → #14, #25;
- "compare topic A and topic B" → #23;
- "implementation process" → #18, #20;
- "who discussed this topic" → #26, #27;
- "price of this product" → #28.

The unanswerable cases bait plausible hallucinations:
- the onsite work in Germany suggests German;
- the AI focus suggests Python;
- rates and availability are explicitly off-limits (system prompt rule 2).

### 4. The judge: a `DeepEvalBaseLLM` adapter over the existing OpenAI-compatible configuration

`GeminiJudge(DeepEvalBaseLLM)` in `judge.py`:
- **Client:** `openai.AsyncOpenAI(base_url=settings.openai_base_url or DEFAULT_OPENAI_BASE_URL, api_key=settings.openai_api_key, timeout=settings.openai_timeout_seconds, max_retries=0)`. The SDK doesn't retry on its own. Retrying a rate-limited or failed request without waiting would only spend quota, so the adapter decides.
- **Model:** `EVAL_JUDGE_MODEL`, default `gemini-3.5-flash-lite`. Temperature is 0.
- **`a_generate(prompt, schema=None)`:**
  1. `budget.reserve(judge_model)`: count the request against the run, and raise `BudgetReached` if the model's daily budget is used up (Decision 7);
  2. `await pacer.acquire()`;
  3. open `observability.llm("judge", model=..., provider=provider_label(...))`;
  4. with a `schema`, request structured output (`response_format` of type `json_schema` from `schema.model_json_schema()`). If the endpoint answers 400 to that schema, retry once with `{"type": "json_object"}`;
  5. validate the content with `schema.model_validate_json` and return the instance. Without a schema, return the text;
  6. record token usage on the span.
- **Rate limits (429).** Wait 60 seconds, then retry the same request once, through the budget and pacer again. A second 429 raises `JudgeRateLimited`, and the runner stops the run at once (Decision 7). Per-minute limits clear within the wait. A daily limit doesn't, and further requests would only fail.
- **`generate`:** the same flow, on a sync client. DeepEval should only call `a_generate` in our async use. The contract test checks this.
- **Errors:**
  - Any other provider error, invalid JSON or empty content → `span.fail(type, status)` and `JudgeUnavailableError(f"... ({type})")`, with no provider text, the same pattern as `ChatUnavailableError`.
  - The error carries `http_status`.

Alternatives considered:
- **DeepEval's `OpenAIModel(base_url=...)`.** It is documented, but has no hook for our pacing or Datadog spans, provider messages may reach its exceptions, and its cost tracking assumes OpenAI prices.
- **`GeminiModel`.** It uses a separate SDK and credential path (`GOOGLE_API_KEY`), whose dependency status isn't documented, and it has the same lack of hooks.

**Judge model choice: `gemini-3.5-flash-lite`.**
- **Cost.** It is the lowest-cost Gemini model, and has the largest reported free daily quota, about 500 requests against Flash's 20. The project's key already used it successfully on 2026-11-12.
- **Quota isolation.** Quotas are per model, so judge traffic never draws on the `gemini-3.5-flash` quota that visitors' chat depends on.
- **Bias.** It is a different model from the chat model, though the same family. That reduces self-preference bias without removing it. A human spot-check covers the rest (task 9.3).
  - When a CLI run sets `OPENAI_CHAT_MODEL=gemini-3.5-flash-lite`, the judge grades its own model's answers. The dashboard flags such runs ("judge is the chat model").
- **Recording.** Each run records its judge model, and the dashboard flags comparisons between runs judged by different models.
- **Deviation from the brief.** The brief named Gemini Flash as judge. Flash-Lite is the Flash variant that the free tier can sustain for a full run.

### 5. Metrics: two DeepEval metrics by default, measured standalone and in sequence

| Metric (label) | DeepEval class | Default | Extra parameters | Test case fields | Applies to | Judge calls (reasons off / on) |
|---|---|---|---|---|---|---|
| `faithfulness` | `FaithfulnessMetric` | on, always | `penalize_ambiguous_claims=True` | input, actual_output, retrieval_context | all cases | 3 / 4 |
| `contextual_recall` | `ContextualRecallMetric` | on | — | input, actual_output, expected_output, retrieval_context | answerable | 1 / 2 |
| `answer_relevancy` | `AnswerRelevancyMetric` | off | — | input, actual_output | all cases | 2 / 3 |
| `contextual_precision` | `ContextualPrecisionMetric` | off | — | input, actual_output, expected_output, retrieval_context | answerable | 1 / 2 |

**Why these two.** The owner asked for fewer metrics, to save free quota.
- **Faithfulness** catches the costliest failure on a profile page, an invented fact.
- **Contextual Recall** catches retrieval that misses what the answer needs, at one request.

Together they cover both halves of RAG, retrieval and generation, for 4 judge requests per answerable case instead of 7. They are backed by the model-free expected-document hit and by `python -m evals`' phrase checks. The two that are off cover less here:
- **Answer Relevancy** (2 requests): answers are short and rule-bound, so off-topic padding is rare.
- **Contextual Precision** (1 request): ranking matters little when the model sees at most 4 passages.

`EVAL_METRICS` turns either back on. Settings validation rejects a list without `faithfulness`, so every case has at least one applicable metric.

- **Common parameters:**
  - `threshold` comes from settings;
  - `model=judge`, always. `build_metrics` never creates a metric without it. Otherwise DeepEval would fall back to its default OpenAI model and send `OPENAI_API_KEY`, which holds the Gemini key, to OpenAI. A test checks every built metric's model;
  - `include_reason` comes from the run (the request, the CLI flag, or `EVAL_INCLUDE_REASON`, default false);
  - `async_mode=True`, `strict_mode=False`, `verbose_mode=False`.
- **Fields:**
  - `input` is the question;
  - `actual_output` is the generated answer;
  - `expected_output` is the case's expected answer;
  - `retrieval_context` is the passages' text, in rank order.
- **Fresh instances.** Metric objects hold state, so each case gets new ones.
- **Standalone, not `evaluate()`.** Each metric is run with `await metric.a_measure(test_case)`, one after another. DeepEval's `evaluate()` adds caching, result files, console output and Confident AI hooks, none of which a server job wants. Running in sequence keeps request order and pacing simple.
- **Per-metric failure.** A metric that raises records `{"error": "<type>"}` for that metric. The case then becomes `error`, which is not evaluated and counts toward early stopping (Decision 7). `BudgetReached` and `JudgeRateLimited` are not per-metric failures: they propagate and stop the run.
- **`penalize_ambiguous_claims=True`** is what makes Faithfulness catch *unsupported* claims, as the brief asks, instead of only contradictions. A contract test pins it (task 4.4).
- **Expected-document hit.** It is computed in `scoring.py` with `answer_checks.document_id`, with no model call. It separates retrieval misses from judge noise: low recall together with a miss is a retrieval problem, while low recall with a hit points to the judge or the expected answer.
- **Lazy import.** `metrics.load_deepeval()` does the following:
  1. sets `DEEPEVAL_TELEMETRY_OPT_OUT=1`, `DEEPEVAL_DISABLE_DOTENV=1` and `DEEPEVAL_FILE_SYSTEM=READ_ONLY` in `os.environ`, overwriting any existing value, because the spec requires them;
  2. imports `deepeval.metrics`, `deepeval.test_case` and `deepeval.models`, once, and caches the modules.

  An `ImportError` becomes `EvaluationUnavailable`. Pre-flight only checks `importlib.util.find_spec("deepeval")`, which imports nothing; when that fails, the API answers 503 and points to the CLI. The import itself runs inside the background task through `asyncio.to_thread`. On Render's 0.1 CPU it may take many seconds, and visitors are served meanwhile.
- **Exact pin.** `deepeval==4.3.7`. Metric prompts change between releases, so a silent upgrade would shift scores and look like a regression. `deepeval_version` is recorded on every run. Upgrades are deliberate and followed by a new baseline run.

### 6. Scoring rules (`scoring.py`)

- **Case status:**
  - `evaluated`: a generated answer, and every applicable metric scored;
  - `not_evaluated`: the answer mode wasn't `generated`, or the run stopped early. The reason is recorded;
  - `error`: a metric raised.
- **Pass rule:** `passed = status == "evaluated"` and every enabled metric that applies has `score >= threshold`. The failed metrics are listed in the result.
- **Run summary:**
  - `metrics.<label>.mean` averages over evaluated cases where that enabled metric applies;
  - `overall` is the unweighted mean of the metric means that exist. By default there are two; a selection of only unanswerable cases has one (faithfulness);
  - counts: `selected`, `evaluated`, `passed`, `failed` (= selected − passed) and `not_evaluated` (`not_evaluated` + `error`);
  - `expected_document_hit_rate` over evaluated answerable cases;
  - `duration_s`.
- **Run status:**
  - `completed` when every selected case was evaluated;
  - `partial` when it finished or stopped (early stop, budget, repeated 429) with any case not evaluated;
  - `failed` on an unexpected exception, recorded by type;
  - `interrupted`: see Decision 9.

### 7. Pacing, estimates, daily budgets and early stopping

- **`RequestPacer(interval)`.** An `asyncio.Lock` plus the time of the last start, shared by the judge adapter (before each request) and the runner (before each case's pipeline call).
  - The default `EVAL_REQUEST_INTERVAL_SECONDS` is 6.0, about 10 requests a minute. That is under Flash-Lite's reported 15 a minute.
  - Chat requests come once per case, at least 4 judge requests apart, which keeps them under Flash's reported 5 a minute.
  - The pipeline's embedding request uses the embedding model's separate quota and is not paced separately.
- **Estimate (`scoring.estimate`), per model.**
  - Each case makes 1 embedding request and 1 chat request, plus judge requests for its applicable enabled metrics (Decision 5's table).
  - With the defaults, an answerable case makes 4 judge requests (6 with reasons) and an unanswerable case 3 (4 with reasons).
  - Minutes ≥ total requests × interval / 60.

  | Selection | Chat (`gemini-3.5-flash`) | Embedding | Judge (`gemini-3.5-flash-lite`) | Total | Minutes at 6 s |
  |---|---|---|---|---|---|
  | one answerable case | 1 | 1 | 4 (6 with reasons) | 6 (8) | ~0.6 (0.8) |
  | `smoke`, 6 cases (5 answerable + 1) | 6 | 6 | 23 (34) | 35 (46) | ~3.5 (4.6) |
  | `multi-doc`, 4 cases | 4 | 4 | 16 (24) | 24 (32) | ~2.4 (3.2) |
  | all 31 (27 answerable + 4) | 31 | 31 | 120 (178) | 182 (240) | ~18 (24) |
  | all 31, all four metrics, for reference | 31 | 31 | 209 (325) | 271 (387) | ~27 (39) |

  The dashboard and CLI show the estimate before starting. The coefficients are checked against the first real run's judge span count (task 9.1).
- **Daily budgets (`EVAL_DAILY_BUDGETS`).** A JSON object mapping a model to the requests evaluation may make on it per quota day. The default is `{"gemini-3.5-flash": 10, "gemini-3.5-flash-lite": 400}`:
  - 10 leaves about half of Flash's reported 20 a day for visitors;
  - 400 leaves about 100 of Flash-Lite's reported 500.

  The owner sets real values from AI Studio.
  - **Quota day.** `scoring.quota_day_start(now)` gives the last midnight in `America/Los_Angeles`, through `zoneinfo`, DST included. The `tzdata` package makes it work on Windows and on slim images.
  - **Used today.** `store.requests_since(start)` sums `eval_runs.requests` (Decision 8) per model over the runs started since then. CLI runs and dashboard runs use the same key and project, so both count.
  - **Pre-flight.** For the chat model and the judge model, which share one count when they are the same model:
    - a model with no budget refuses the run;
    - so does `used + estimate > budget`. The message names the model, the requests used and needed, and the budget, e.g. "gemini-3.5-flash: 8 used today + 6 needed > budget 10". The API answers 409, and the CLI exits 1.
  - **During the run.** `RunBudget.reserve(model)` is called before each pipeline call (for the chat model) and before each judge request. It increments the run's count, and raises `BudgetReached` once the next request would pass the budget. Counts are written to the run with each result and at the end.
  - **Counting.** Attempts are counted, including failed and rate-limited ones. The chat client's single SDK retry isn't visible, so the true count can be one higher per failed chat request, and the defaults leave room for that. Embedding requests are counted but not budgeted. Visitors' requests aren't visible to the app, which is why the budgets sit below the quota.
  - **What fits in a day with the defaults:**
    - one smoke run from the dashboard (6 Flash + 23 Flash-Lite);
    - a full run on the deployed chat model needs 31 Flash requests, so it is split by tag across days;
    - from the CLI with `OPENAI_CHAT_MODEL=gemini-3.5-flash-lite`, a full run makes 151 Flash-Lite requests, so it fits twice a day.
- **Stopping.** The run stops at once and finishes `partial` in any of these cases:
  - `BudgetReached`: reason "stopped early: daily budget reached for <model>";
  - `JudgeRateLimited`, a 429 that persists after the one-minute retry (Decision 4): reason "stopped early: judge rate-limited";
  - 3 consecutive cases weren't evaluated, because the answer mode wasn't `generated` or a `JudgeUnavailableError` was raised: reason "stopped early: model unavailable on 3 consecutive cases".

  The remaining cases are recorded `not_evaluated` with that reason. On the free tier these are the usual signals that a quota ran out. Further requests would only fail and push visitors' chat into the extractive fallback.

### 8. Storage: two tables, service-role only

New `sql/eval_schema.sql`, idempotent, run once in the Supabase SQL editor:

```sql
CREATE TABLE IF NOT EXISTS eval_runs (
    id            UUID PRIMARY KEY,
    status        TEXT NOT NULL CHECK (status IN ('running','completed','partial','failed','interrupted')),
    trigger       TEXT NOT NULL CHECK (trigger IN ('admin','cli')),
    note          TEXT,
    dataset_name  TEXT NOT NULL,
    dataset_version TEXT NOT NULL,
    selection     JSONB NOT NULL,          -- {case_ids, tags, limit} as requested
    case_ids      TEXT[] NOT NULL,         -- the selected case IDs, in order
    config        JSONB NOT NULL,          -- see below
    thresholds    JSONB NOT NULL,
    summary       JSONB,                   -- Decision 6; null while running
    requests      JSONB NOT NULL DEFAULT '{}',  -- {model: attempted requests}, updated as the run goes (Decision 7)
    error         TEXT,                    -- error type only
    started_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    heartbeat_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at   TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS eval_runs_started_idx ON eval_runs (started_at DESC);

CREATE TABLE IF NOT EXISTS eval_results (
    id                 BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id             UUID NOT NULL REFERENCES eval_runs(id) ON DELETE CASCADE,
    case_id            TEXT NOT NULL,
    position           INT NOT NULL,       -- order in the selection
    question           TEXT NOT NULL,      -- case snapshot ...
    expected_answer    TEXT NOT NULL,
    expected_documents TEXT[] NOT NULL DEFAULT '{}',
    answerable         BOOLEAN NOT NULL,
    tags               TEXT[] NOT NULL DEFAULT '{}',
    answer             TEXT,               -- ... what the pipeline produced
    answer_mode        TEXT,
    citations          TEXT[] NOT NULL DEFAULT '{}',
    passages           JSONB NOT NULL DEFAULT '[]',  -- [{chunk_id, text, similarity}] in rank order
    expected_document_hit BOOLEAN,
    scores             JSONB NOT NULL DEFAULT '{}',  -- {label: {score, threshold, passed, reason} | {applicable: false} | {error}}
    status             TEXT NOT NULL CHECK (status IN ('evaluated','not_evaluated','error')),
    passed             BOOLEAN NOT NULL,
    reason             TEXT,
    latency_ms         INT,
    judge_ms           INT,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (run_id, case_id)
);

ALTER TABLE eval_runs ENABLE ROW LEVEL SECURITY;     -- no policies: anon and authenticated
ALTER TABLE eval_results ENABLE ROW LEVEL SECURITY;  -- see nothing; service role bypasses RLS
```

**`config`** holds:
- `chat_model`, `embed_model`, `judge_model`;
- `top_k`, `temperature`;
- `prompt_version`: the first 8 hex digits of SHA-256 over `chat.SYSTEM_PROMPT`;
- `deepeval_version`;
- `commit`: `RENDER_GIT_COMMIT`, else `git rev-parse --short HEAD` with `-dirty`, else `unknown`;
- `kb_fingerprint`: the first 12 hex digits of SHA-256 over the sorted `(chunk_id, text)` pairs;
- `kb_chunks`;
- `kb_matches_defaults`: whether the fingerprint equals the fingerprint of `chunker.chunk_documents(DEFAULT_DOCUMENTS)`;
- `metrics`: the enabled metric labels;
- `include_reason`, `request_interval_s`;
- `budgets`: the daily budgets in force when the run started.

**Data model choices:**
- **Scores in JSONB, not one column per metric.** The dashboard reads them whole, and adding a fifth metric later needs no migration. Analysis in SQL still works with `scores->'faithfulness'->>'score'`.
- **JSONB `summary`**, for the same reason.

**`EvaluationStore`, in `store.py`.** It uses `db.get_client(admin=True)`, the existing sync client: short, blocking calls, as elsewhere in the app. Its methods:
- `ready()`: a one-row select on both tables;
- `mark_stale_interrupted(now)`;
- `active_run(now)`;
- `create_run`, `add_result` (which also bumps `heartbeat_at` and writes the run's `requests`), `heartbeat`, `finish_run`;
- `requests_since(start)`: per-model sums of `requests` over runs with `started_at >= start`, served by the `started_at` index;
- `results_count(run_id)`: a head-only count, for progress without fetching results;
- `list_runs(limit)`, `get_run(id)`.

**Knowledge base.** `Database` gains one read-only method, `list_chunk_texts()`: paged `(chunk_id, text)` reads, the same paging as `delete_chunks_except`. It is used for the pre-flight document check and the fingerprint.

The evaluation code never calls `upsert_chunks` or `delete_chunks_except`, and a test checks this.

### 9. Execution: an in-process background task when DeepEval fits the free instance, and always the CLI

**The free-plan gate (task 1.2).** Before anything builds on it, DeepEval's import is measured in the production image under Render's free limits (`docker run --memory=512m --cpus=0.1`).
- **If it fits**, `deepeval` goes in `requirements.txt`, and the dashboard can start runs as below.
- **If it doesn't fit** (the import adds more than 150 MB RSS, or the total passes 350 MB), it goes in a new `requirements-eval.txt`. `requirements-dev.txt` and the CI test job include it, and the Dockerfile doesn't. The server then reports `runs_enabled: false`: the dashboard shows stored runs and a note with the CLI command, and `POST` answers 503.

The code is the same in both modes. The decision is only which requirements file lists DeepEval, so it can change later without a code change. Neither mode needs a paid plan, a worker or a second service.

**`EvaluationManager`, in `manager.py`.** A module-level singleton in the web process.

`start(request, trigger="admin")` does this:
1. **Pre-flight, synchronously, inside the POST request.** These checks are quick database reads, with no model request and no DeepEval import:
   - validate the dataset and selection;
   - `importlib.util.find_spec("deepeval")`, or refuse with 503 and the CLI hint;
   - `store.ready()`;
   - `store.mark_stale_interrupted()`;
   - refuse if `store.active_run()` or a local task is active;
   - read the knowledge-base chunks and check every expected document of the selected cases;
   - check the daily budgets against the estimate (Decision 7).
2. `store.create_run(...)`.
3. `asyncio.create_task(runner.execute(run))`, keeping a reference to the task. The task first runs `await asyncio.to_thread(load_deepeval)`.

The lifespan shutdown cancels the task, waits up to 5 seconds, and marks the run `interrupted`, best effort.

**Heartbeat.** It is updated:
- after each case's pipeline step;
- after each metric;
- with each stored result.

A `running` run with `heartbeat_at` older than 10 minutes counts as `interrupted`:
- in API responses;
- when the next run starts, `mark_stale_interrupted` sets that status.

The largest gap between updates is one metric: at most 4 requests × the interval, plus one 60-second rate-limit wait. That is 84 seconds by default, and under 10 minutes for any interval below 135 seconds.

**`runner.execute(run)`.** For each selected case:
1. `await pacer.acquire()`.
2. Within `observability.workflow("evaluation_case")`, call `rag_service.answer_with_passages(question, top_k)`.
3. If the answer is `generated`, build the test case and measure the applicable metrics, inside `observability.task("judge")`.
4. Score the case, store the result, and apply the early-stop rule.

At the end it writes the summary and status, and calls `observability.flush()`. Any unexpected exception → `failed`, recorded by error type.

**CLI** (`python -m app.evaluation`). Options: `--case`, `--tag` (default: all cases), `--limit`, `--top-k`, `--reasons`, `--note` and `--yes`. It parses arguments, then:
- calls `db.connect()` and `observability.setup(settings)`, so tracing turns on if `DD_API_KEY` is set;
- runs the same pre-flight checks, budgets included;
- prints the estimate per model and the day's budget use, and asks for confirmation, unless `--yes` is given;
- creates the run with trigger `cli` and awaits `runner.execute` directly;
- prints a per-case table, the summary and the run ID.

The CLI reads the same settings as the app, so environment variables change what it evaluates. For example, `OPENAI_CHAT_MODEL=gemini-3.5-flash-lite python -m app.evaluation` evaluates the cheaper chat model, and the run records it. That model needs a budget like any other.

Exit codes:
- 0: all cases passed;
- 2: any case failed;
- 1: pre-flight refused, an error occurred, or Ctrl-C, which marks the run `interrupted`.

`Settings()` validation errors print field names only, the same as `evals/__main__.py`.

**Why in-process.** It is the smallest step that works on the free plan, with no new service.

Alternatives considered:
- **A subprocess per run.** It isolates crashes and frees DeepEval's memory afterwards. But a second Python process duplicates the app's base memory on a 512 MB instance, which raises the peak. That is the wrong trade on the free plan, so the fallback is CLI-only instead.
- **A Render background worker or cron job.** Neither has a free plan.
- **A GitHub Actions `workflow_dispatch`.** It would need Gemini and Supabase secrets in GitHub plus a GitHub token on Render. That is possible later, for scheduled runs, within GitHub's free Actions allowance.

**Event-loop impact.** Judge requests, about two thirds of a default run's requests, use `AsyncOpenAI` and don't block. Each case's pipeline step uses the existing sync clients, so it blocks the loop for its 2–5 seconds, exactly like one visitor question. A full run therefore has about 31 short stalls over about 18 minutes, and a smoke run 6 over about 4 minutes. The DeepEval import runs in a thread.

**Render spin-down.** While a run is active, the dashboard polls the run list, which is small, every 10 seconds. It fetches the run's detail only when the results count changes. That counts as inbound traffic, so it keeps the instance awake, and it keeps database reads small.
- If the tab is closed, the instance may spin down after 15 minutes. The run then becomes `interrupted` through the heartbeat.
- Unattended full runs belong to the CLI.
- Keeping the instance awake during a run uses no extra free instance hours, because a single service can't exceed the monthly allowance.

### 10. API and access control

| Method & path | Guard | Purpose |
|---|---|---|
| `GET /admin/evaluation` | `admin_signed_in`, otherwise 303 to `/admin/login`, `no-store` | serves `static/admin-evaluation.html` |
| `POST /admin/api/evaluations` | `require_seed_access`, plus a production guard | dry-run estimate (200) or start (202) |
| `GET /admin/api/evaluations?limit=20` | `require_admin_read` | run list, active run ID and progress, dataset summary, `runs_enabled`, today's budget use |
| `GET /admin/api/evaluations/{run_id}` | `require_admin_read` | a run with its results, or 404 |

- **`require_admin_read`** accepts the bearer `SEED_TOKEN` or a valid session cookie, with no `Origin` check. Browsers omit `Origin` on same-origin GETs. The cookie is SameSite=Strict, so cross-site pages can't send it, and the GETs change nothing.
- **Production guard.** When `ENVIRONMENT=production` and `SEED_TOKEN` is empty, POST answers 403. An open endpoint that spends quota is worse than an open `/seed`.
- **The body** is a pydantic `EvaluationRunRequest`:
  - `case_ids: list[str] | None`;
  - `tags: list[str] | None`;
  - `limit: int | None`, 1–100;
  - `top_k: int | None`, 1–20;
  - `include_reason: bool | None`, defaulting to `EVAL_INCLUDE_REASON` (false);
  - `note: str | None`, at most 200 characters, stored as text;
  - `dry_run: bool = False`.

  Validation errors are 400, not FastAPI's default 422, and are never echoed back; this follows `/admin/login`.
- **Responses:**
  - dry run: 200, `{case_ids, case_count, estimate: {requests: {model: n}, total, minutes}, budget: {model: {used, limit}}}`;
  - start: 202, `{run_id, status: "running", case_count, estimate}`;
  - a run already active, the knowledge base missing expected documents, a model over its daily budget, or a model without one: 409, `{detail}`;
  - storage missing: 503, `{detail}`;
  - DeepEval not installed on this server: 503, `{detail: "Runs are off on this server; run python -m app.evaluation"}`.

  The dry run works in both modes, because the estimate and budgets don't need DeepEval.
- **The run list** returns:
  - runs without results;
  - `active_run_id`, with its results count from `store.results_count`;
  - the dataset summary;
  - `runs_enabled`, from `find_spec`;
  - `budget: {model: {used, limit}}` for the current quota day.

  **A run's detail** includes its results, ordered by `position`.
- **Run IDs** are UUIDs generated in Python, typed `UUID` in the path. A malformed ID is a 404.

### 11. The "AI Evaluation" page

`static/admin-evaluation.html`. It uses the same top bar and `theme.css` as `admin.html` and vanilla JS, with no new frontend dependency. `admin.html`'s nav gains "AI Evaluation", and the new page links back with "Knowledge base".

The page has these sections:
1. **Run panel**, shown when `runs_enabled` is true. Otherwise a note takes its place: "Runs are off on this server; run `python -m app.evaluation` locally. Its results appear here."
   - Fields:
     - scope: the `smoke` subset by default, all cases, or one tag from the dataset summary;
     - an optional limit and an optional `top_k`;
     - "Generate reasons", off by default, with its cost stated;
     - a note.
   - Today's budget use per model is always visible, e.g. "gemini-3.5-flash 6 / 10 today".
   - "Run evaluation" first makes a dry run, then shows a confirm dialog with the per-model estimate, the budget left after the run, and the minutes. For example: "about 35 Gemini requests: 6 on gemini-3.5-flash (4 of 10 left today), 23 on gemini-3.5-flash-lite, 6 embeddings; about 4 minutes; keep this page open". Then it posts.
   - A 409 for a budget shows the message from the response.
   - While a run is active, the panel shows a progress bar (results / `case_count`) and disables the button. It polls the run list every 10 seconds, as in Decision 9.
2. **Summary**, for the selected run, the latest by default:
   - the overall score;
   - one tile per enabled metric (two by default), each with its mean, threshold, and met or not met, in text as well as color;
   - counts: selected, passed, failed, not evaluated;
   - status, and the stop reason for `partial` runs;
   - warnings: `kb_matches_defaults` false, "judge is the chat model", and the judge model differing from the baseline.
3. **Comparison.** The baseline defaults to the previous finished run with the same `dataset_version`, and can be changed with a select. The section shows:
   - metric and overall deltas, for the metrics both runs scored;
   - configuration keys that differ;
   - cases newly failing and newly passing;
   - a "not like-for-like" notice when dataset versions or metric sets differ.

   It is computed in the browser from both runs' details.
4. **History table**, newest first: date, trigger, note, status, dataset version, chat model, judge model, prompt version, commit, overall, each metric's mean ("—" when not scored), requests made, and passed / selected. Clicking a row selects that run.
5. **Cases table.** Filter: all / failed / not evaluated / changed versus baseline. Each row shows ID, tags, the run's metric scores colored against thresholds ("n/a" where not applicable), and pass or fail. Expanding a row shows:
   - question;
   - expected answer and generated answer side by side;
   - per-metric reasons when the run generated them. Otherwise, when `runs_enabled`, an "Explain with reasons" button starts a one-case run with reasons, after the same dry-run confirmation (about 8 requests for an answerable case);
   - expected documents, with hit or miss;
   - passages: chunk ID, similarity and text, with passages from expected documents marked;
   - latency and judge time.

All dynamic text goes through `textContent` and `createElement`, never `innerHTML` with data. Model output and notes are untrusted. The metric tiles follow the project's dataviz guidance for stat tiles (task 7.1). Charts are out of scope.

### 12. Datadog through the existing wrapper

Each case is one trace:

```text
evaluation_case (workflow)  tags: source=evaluation, eval_run_id, eval_case_id, dataset_version
├── answer_question (workflow)          ← unchanged pipeline: embedding, vector_search, chat_completion; live checks
└── judge (task)
    ├── judge (llm, model=gemini-3.5-flash-lite) × 3–4 by default (up to 11 with every metric and reasons)
```

- **The root records:**
  - `input`: the question; `output`: the answer, with text capture applied;
  - `metadata`: run ID, case ID, answer mode, thresholds, status;
  - `span.evaluate(label, score, assessment="pass"|"fail")` for each scored enabled metric, plus `expected_document_hit` (boolean).
- **Reasons are not sent.** They are text. They stay in Supabase.
- **Filtering.**
  - Visitor traces have the root `answer_question`. Evaluation traces have the root `evaluation_case` and the tag `source:evaluation`.
  - Runs from Render are `env:production` and local CLI runs are `env:development`, like other traces.
- **Cost (Datadog free plan).**
  - By default, about 4 judge LLM spans per case plus the pipeline's chat span: about 155 for a full run and about 30 for a smoke run.
  - Counting every span in each trace, it is about 10 per case: about 310 for a full run, against the free plan's 40K a month.
  - No `DD_APP_KEY`, and no experiments.

### 13. Settings

Added to `Settings` in `app/core/config.py`, so the web app and the CLI read the same values. Each is optional on Render. The defaults fit the free tier and the deployed models, so `render.yaml` is unchanged.

| Variable | Default | Validation |
|---|---|---|
| `EVAL_JUDGE_MODEL` | `gemini-3.5-flash-lite` | non-empty |
| `EVAL_METRICS` | `faithfulness,contextual_recall` | comma-separated known labels; must include `faithfulness` |
| `EVAL_THRESHOLD_FAITHFULNESS` | 0.8 | 0–1 |
| `EVAL_THRESHOLD_CONTEXTUAL_RECALL` | 0.7 | 0–1 |
| `EVAL_THRESHOLD_ANSWER_RELEVANCY` | 0.7 | 0–1, used when enabled |
| `EVAL_THRESHOLD_CONTEXTUAL_PRECISION` | 0.7 | 0–1, used when enabled |
| `EVAL_INCLUDE_REASON` | false | — |
| `EVAL_REQUEST_INTERVAL_SECONDS` | 6.0 | ≥ 0 |
| `EVAL_DAILY_BUDGETS` | `{"gemini-3.5-flash": 10, "gemini-3.5-flash-lite": 400}` | JSON object of model → integer ≥ 0 |

- **Thresholds.** Faithfulness is stricter than DeepEval's default of 0.5, because an invented fact on a profile page is the costliest failure. All thresholds are calibrated after the first runs (task 9.3).
- **Changing models.** If the owner changes `OPENAI_CHAT_MODEL` or `EVAL_JUDGE_MODEL`, the new model needs an entry in `EVAL_DAILY_BUDGETS`. Until then, runs are refused rather than spending an unbudgeted quota.

### 14. Tests

- **Unit tests with fakes.** They never import DeepEval.
  - `scoring.py`:
    - pass rule, summary, applicability and statuses for the default and the full metric sets;
    - the per-model estimate;
    - the budget check;
    - `quota_day_start` across DST changes.
  - Budgets: pre-flight refusals, the mid-run stop, and request counts written to the run.
  - The judge's 429 handling: one retry after the wait, then a stop.
  - `dataset.py`: the real file, plus malformed variants.
  - Runner and manager: a fake metric factory that returns scripted scores, `FakeEvaluationStore`, and the existing `FakeDatabase`, `FakeEmbeddingService`, `FakeChatService` and `FakeRecorder`.
  - The judge adapter, with a fake `AsyncOpenAI`.
  - API routes, with `TestClient`.
- **Contract tests** (`tests/test_deepeval_contract.py`). They use the real DeepEval 4.3.7 metrics with a scripted fake `DeepEvalBaseLLM` that returns schema instances. No network. They pin:
  - that our adapter's signature is what DeepEval calls, and that `a_generate` is used in async mode;
  - that `penalize_ambiguous_claims=True` counts an ambiguous verdict as unfaithful;
  - the judge-call counts per metric with reasons on and off, the estimate's coefficients;
  - that every metric `build_metrics` returns uses our judge, never DeepEval's default model.

  If a DeepEval upgrade changes any of these, CI fails before scores silently shift.
- **Guards.**
  - `conftest.py` forbids the real judge clients;
  - the DeepEval environment opt-outs are set at the top of `conftest.py`;
  - DeepEval's pytest plugin is disabled in `pyproject.toml` (`-p no:<name>`, with the name checked in task 1.3), as `-p no:ddtrace` already is.

## Risks / Trade-offs

- **[The Gemini free quota is small and not published. Reports put Flash at about 20 requests a day and Flash-Lite at about 500. A default full run needs 31 chat requests and 120 judge requests.]** →
  - the judge on Flash-Lite;
  - two metrics, with reasons off;
  - a smoke default of about 35 requests;
  - per-model daily budgets checked before and during every run;
  - stops on a repeated 429;
  - pacing;
  - estimates confirmed before starting.

  The owner sets the budgets from AI Studio before the first run (Open Questions).
- **[Runs share the project's quota and the event loop with visitors]** →
  - the Flash budget defaults to half the reported daily quota, and judge traffic uses a different model's quota;
  - visitors already get the extractive fallback on rate limits;
  - each case blocks the loop only as long as one visitor question;
  - the README advises running at quiet times and using the CLI for full runs.
- **[Two metrics miss some failures]** Off-topic answers are what answer relevancy measures, and poor ranking is what contextual precision measures. → `python -m evals`' phrase checks and the expected-document hit cover part of this. Either metric is one `EVAL_METRICS` entry away, and calibration (task 9.3) decides whether one is worth its cost.
- **[Gemini billing switched on by mistake]** On a billed project, the same requests are charged. → The README and `DEPLOYMENT.md` say to use an AI Studio key from a project without billing, and to check that AI Studio shows the free tier. The app can't detect billing. The budgets still cap the volume.
- **[Free-tier data use]** On the free tier, Google may use prompts and responses to improve its products. → The prompts hold Kai's public profile text and the dataset's questions, which are already public. Visitor questions are never judged.
- **[DeepEval's default model would leak the key]** A metric created without `model` would call OpenAI with `OPENAI_API_KEY`, which holds the Gemini key. → `build_metrics` always passes the judge, and a contract test checks every metric.
- **[Judge noise and non-determinism make small deltas meaningless]** → Judge temperature 0, an exact DeepEval pin, and the configuration recorded per run. The owner runs the same configuration twice to measure variance (task 9.4). The README says to treat smaller deltas as noise.
- **[Self-preference: Gemini judging Gemini]** → The judge is Flash-Lite and the chat model is Flash: same family, different models. Runs where they are the same are flagged, and the judge is recorded on each run, with mismatches flagged in comparisons. Plus a human spot-check (task 9.3).
- **[Unanswerable cases could be misjudged]** A correct refusal ("the profile doesn't cover rates") may be classed as an ambiguous claim, and therefore unfaithful. → Only 4 such cases, scored on faithfulness alone by default. Calibration after the first run decides whether to keep their faithfulness or adjust thresholds (task 9.3).
- **[DeepEval's footprint: image size, memory and CPU on the free instance, its pytest plugins, telemetry, `.env` loading]** →
  - lazy import, in a thread;
  - environment opt-outs that overwrite existing values;
  - its pytest plugin disabled;
  - an exact pin;
  - import memory, import time and image size measured under `--memory=512m --cpus=0.1` before building on it (tasks 1.2, 1.3).

  If it doesn't fit, DeepEval stays out of the image and runs come from the CLI. The fallback is never a paid plan.
- **[DeepEval internals we depend on aren't documented]** Call counts, schema passing, and which generate method is used. → Contract tests at the pinned version.
- **[Gemini's OpenAI-compatible endpoint may reject some JSON schemas]** → A JSON-mode fallback, schema validation either way, and an early real check (task 9.1, one case).
- **[A restart or spin-down mid-run]** → The heartbeat marks the run `interrupted`, the dashboard asks to stay open, and the CLI handles unattended runs. Results stored so far are kept.
- **[The dataset drifts from the knowledge base after admin edits]** → The pre-flight document check, plus the fingerprint and the `kb_matches_defaults` warning on the run and in comparisons.
- **[Evaluation traces mixed into production views]** → The `evaluation_case` root and the `source:evaluation` tag. The README gives the filter.
- **[An endpoint that spends quota]** → Admin-only, same-origin POST, refused in production without a token, one run at a time, and capped by the daily budgets.
- **[Storage growth]** → About 30 rows and under 200 KB per full run; reasons are off, so there is little text besides passages. The Supabase free plan's 500 MB holds thousands of runs. Deleting a run cascades to its results.

## Migration Plan

1. Merge. CI passes offline. Render deploys the same free web service. Its image includes DeepEval only if task 1.2 found that it fits; otherwise the dashboard is read-only.
2. The owner runs `sql/eval_schema.sql` in the Supabase SQL editor. Until then, the page loads and starting a run answers 503 "run sql/eval_schema.sql".
3. The owner does three things in AI Studio:
   - confirms the key's project has no billing;
   - notes the daily and per-minute limits for `gemini-3.5-flash` and `gemini-3.5-flash-lite`;
   - if they differ from the defaults' assumptions, sets `EVAL_DAILY_BUDGETS` on Render and in the local `.env`, leaving room for visitors.
4. First runs:
   - a dry run;
   - one case (`who-is-kai`, about 8 requests with reasons);
   - the smoke subset (about 35);
   - the full dataset, from the CLI on Flash-Lite or by tag over several days (tasks 9.1–9.2).

Rollback:
- Revert the commit.
- The tables can stay, unused, or be dropped: `DROP TABLE eval_results, eval_runs;`.
- No visitor-facing behavior depends on this change.

## Open Questions

- **The actual free-tier daily and per-minute limits** for `gemini-3.5-flash` and `gemini-3.5-flash-lite` on the owner's project. They change only settings (budgets, interval) and which selection is practical. The design and tasks stay the same.
- **Whether to switch production chat to `gemini-3.5-flash-lite`.** Its free quota is about 25 times Flash's, which would help visitors too. A CLI comparison on the smoke subset (task 9.4) shows the quality cost. Switching is a settings change outside this change.
- **Final thresholds, and whether to enable answer relevancy or contextual precision**, after calibration (task 9.3). They are settings, so no spec change.
- **Whether evaluation traces should go to a separate Datadog `ml_app`**, to keep production views clean. One setting; decide after the first traced runs.
