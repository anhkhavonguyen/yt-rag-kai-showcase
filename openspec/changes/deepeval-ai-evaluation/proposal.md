# Proposal

## Why

MeetKai can already tell whether an answer *came back* and whether it follows simple rules. `python -m evals` and the live answer checks (change `datadog-rag-evaluation`) test retrieval hits, required phrases, citation validity and plain text. They can't tell whether an answer is *true to its sources*, or whether retrieval found *what the answer needs*. Without that, a change to the prompt, model, embeddings or `top_k` can make answers worse and nothing shows it. Phase 1 adds LLM-judged quality metrics, a stored history of runs, and an admin dashboard, so every such change can be measured against a baseline.

Everything stays on free plans: the Gemini API free tier with no billing, Render's free web service, and the Supabase and Datadog free plans. On the free tier, Gemini's daily quota is small and set per model:
- Third-party reports from late 2026 put `gemini-3.5-flash`, the chat model, at about 20 requests a day for the whole project, visitors included.
- The same reports put `gemini-3.5-flash-lite` at about 500 requests a day.
- This project already used up Flash's daily quota once (HTTP 429, 2026-11-12).

So the plan keeps judge requests to a minimum, sends them to the cheapest model, and refuses to start a run that would use up a model's daily quota.

## What Changes

- **LLM-judged evaluation with DeepEval.** A new evaluation module runs a fixed dataset through the existing RAG pipeline, the same code path as `/answer`, with no copy of it. DeepEval metrics score each answer. The judge is `gemini-3.5-flash-lite`, the lowest-cost Gemini model, called through the existing OpenAI-compatible configuration and key. Two metrics are on by default, chosen for cost:
  - **Faithfulness**, with ambiguous claims penalized, so *unsupported* claims count as hallucinations, not only contradicted ones. It costs 3 judge requests per case.
  - **Contextual Recall**: whether the retrieved passages hold what the expected answer needs. It costs 1 judge request.

  **Answer Relevancy** and **Contextual Precision**, the brief's other two metrics, are built but off; one setting turns them on. Faithfulness is always on. A check that needs no model, whether retrieval found an expected document, runs on every case. Each metric's pass threshold is configurable. A case passes when every enabled metric that applies to it meets its threshold.
- **The lowest request cost the free tier allows.**
  - Metric reasons are off by default, which saves a third of the judge requests. A single case can be re-run with reasons to explain a failure.
  - Each model has a daily request budget. A run that would exceed a model's remaining budget for the day is refused before any request. A run that reaches a budget stops.
  - The dashboard defaults to a 6-case `smoke` subset, about 35 requests. A full run of 31 cases is about 182 requests, 120 of them for the judge. With all four metrics it would be about 271.
  - A run stops at once when the judge is rate-limited twice in a row. It also stops after 3 consecutive cases the chat model couldn't answer.
- **Evaluation dataset of 31 manually verified cases** (27 answerable, 4 unanswerable), growing to 100. Each case has a question, an expected answer, the expected source documents, tags, and whether the profile can answer it at all.
  - Cases cover single facts, multi-document synthesis, processes, "who" questions, the Kai / Kha Vo alias, and questions the profile can't answer, where a fabricated answer is the hallucination to catch.
  - Six cases, at least one from each category, are tagged `smoke` for cheap routine runs.
  - The dataset is grounded in the knowledge base as it actually is: Kai's profile documents in `app/data/default_documents.py`, not YouTube transcripts. The brief's video and product-price examples are mapped to equivalent profile questions. For example, "What is the price of this product?" becomes "What are Kai's rates?", an unanswerable case.
- **Results stored in Supabase.** Two new tables, `eval_runs` and `eval_results`, created by a separate SQL script. They are separate from the knowledge-base table, readable only with the service-role key, and never written by `/answer` or `/seed`.
  - Each run stores a snapshot of its configuration:
    - chat, embedding and judge models;
    - the enabled metrics, and whether reasons were generated;
    - `top_k`, temperature and prompt version;
    - DeepEval version and commit;
    - dataset version and a knowledge-base fingerprint;
    - the thresholds;
    - the requests made per model.
  - Each result stores its case snapshot. That way any two runs can be compared, and a regression can be traced to what changed.
- **Runs are manual and asynchronous, on the free plan.** A run starts from the admin dashboard or from a CLI. Runs go in the background, one at a time, paced for the free tier. Nothing is judged on normal chat requests.
  - Before building on DeepEval, its memory is measured under Render's free limits (512 MB, 0.1 CPU).
  - If it fits, the dashboard can start runs.
  - If it doesn't fit, DeepEval stays out of the Render image. The dashboard then becomes read-only (results, history and comparisons), and runs come from the CLI on the owner's laptop.
  - Either way, Render stays one free web service.
- **New admin section, "AI Evaluation"** (`/admin/evaluation`), behind the existing admin sign-in. It shows:
  - a run form, when the server can run evaluations, with a request estimate per model and the day's remaining budget;
  - progress while a run is going;
  - the overall score, the enabled metric scores, cases tested, passed, failed and not evaluated;
  - run history;
  - a comparison with a baseline run: metric deltas, configuration differences, and cases whose result changed;
  - per-case debugging:
    - expected answer next to generated answer;
    - the retrieved passages;
    - metric reasons when they were generated, and a one-case re-run with reasons.
- **Datadog, through the existing wrapper.** Each evaluated case is traced as an `evaluation_case` trace. The normal `answer_question` pipeline spans sit under it, with one LLM span per judge request, 4 per case by default. The metric scores are attached as numeric evaluations. No new observability platform, and no Datadog application key on Render.
- **Small internal RAG refactor with no behavior change.** The pipeline can also hand back the passages it gave the model, which faithfulness and contextual recall need. `/answer`'s response, tracing and live checks are unchanged.

Out of scope:
- Any paid plan or service: no Render worker, cron job or disk, no Gemini billing, no Supabase or Datadog upgrade.
- Editing the dataset in the UI; the dataset is edited as JSON in the repository.
- Choosing the chat model per run in the dashboard. The CLI can already do it through `OPENAI_CHAT_MODEL`.
- Running evaluations in CI or on a schedule.
- Judging live visitor traffic.
- Datadog experiments from the web app, which need `DD_APP_KEY`.
- Changes to `python -m evals` or the live answer checks.
- Charts beyond tables.
- Phases 2–4: LangGraph agents, the MCP server, and cloud-versus-local benchmarking.

## Capabilities

### New Capabilities
- `ai-evaluation`: LLM-judged measurement of answer quality on free plans. It covers:
  - the versioned evaluation dataset, its `smoke` subset, and its grounding in the knowledge base;
  - running cases through the shared RAG pipeline;
  - the DeepEval metrics (two on by default), the judge, thresholds and the pass rule;
  - pacing, daily request budgets, rate-limit handling and early stopping;
  - run and result storage in Supabase;
  - the admin evaluation API and the "AI Evaluation" dashboard, including baseline comparison;
  - the CLI;
  - Datadog tracing of evaluation runs;
  - isolation from visitor traffic and production data;
  - credential handling and free-plan operation.

### Modified Capabilities
- None. The following still hold unchanged, and their requirements live in unarchived changes:
  - `rag-evaluation` (from `datadog-rag-evaluation`): its "No model is called to grade answers" still holds for `python -m evals` and the live checks, which this change doesn't touch.
  - `question-answering`: `/answer` behaves exactly as before.
  - `admin-page`: the knowledge-base editor gains only a navigation link, specified here under `ai-evaluation`.

## Impact

- **Code:**
  - new `app/evaluation/` package: dataset and loader, judge model, metrics, runner, Supabase store, background manager, CLI;
  - `app/services/rag.py`: an internal method that returns the model's passages along with the unchanged response;
  - `app/core/config.py`: `EVAL_*` settings;
  - `app/main.py`: the evaluation page and three admin API routes;
  - new `static/admin-evaluation.html`, and a navigation link in `static/admin.html`;
  - new `sql/eval_schema.sql`.
- **APIs (admin-only, new):**
  - `GET /admin/evaluation`;
  - `POST /admin/api/evaluations`;
  - `GET /admin/api/evaluations`;
  - `GET /admin/api/evaluations/{run_id}`.

  No existing endpoint changes.
- **Dependencies:**
  - **`deepeval`**, pinned at 4.3.7 and imported lazily, only when a run starts. It is heavy: its runtime dependencies include pytest plugins, grpcio, OpenTelemetry and PostHog.
    - It goes into the Render image only if the memory measurement passes. Otherwise it lives in a separate requirements file for the laptop and CI.
    - Telemetry, `.env` autoloading and file writes are switched off before import.
  - **`tzdata`**, small and pure Python, so the quota day can follow Pacific time on Windows and on slim images.
- **External services, all on free plans:**
  - **Gemini, free tier with no billing.**
    - A full run is about 182 requests:
      - 31 chat requests on `gemini-3.5-flash`;
      - 31 embedding requests;
      - 120 judge requests on `gemini-3.5-flash-lite`.
    - A smoke run is about 35 requests, 6 of them on the chat model.
    - The default daily budgets are 10 for `gemini-3.5-flash`, which leaves room for visitors, and 400 for `gemini-3.5-flash-lite`. So the dashboard can run the smoke subset daily.
    - A full run on the deployed chat model is split by tag across days. Alternatively, it runs from the CLI with `OPENAI_CHAT_MODEL=gemini-3.5-flash-lite`, which makes about 151 Flash-Lite requests.
    - The real limits must be confirmed in AI Studio before the first run.
  - **Supabase, free plan.** Two small tables; a full run adds about 30 rows.
  - **Datadog, free plan.** About 5 LLM spans per case, about 155 for a full run, against 40K a month.
  - **Render, free plan.** Still one web service. `render.yaml` is unchanged and keeps `plan: free`.
- **Deployment:**
  - the owner runs `sql/eval_schema.sql` once;
  - `EVAL_*` settings are optional, and their defaults fit the free tier;
  - for dashboard runs, the tab must stay open during a run, or Render may spin the instance down. The CLI handles unattended runs.
- **Related changes:**
  - builds on `add-datadog-agent-observability` and `datadog-rag-evaluation`, both already on this branch;
  - the draft `cloud-vs-local-ai-hermes` (Phase 4) plans its own judge and a larger question set. After this change it should reuse this dataset, metrics, budgets and store instead.
