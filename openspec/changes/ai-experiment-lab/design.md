# Design

See proposal.md for motivation and `specs/` for the required behavior. This document explains the current architecture, what is reused, and why each choice was made.

## Context

### How evaluation works today

```
dashboard: POST /admin/api/evaluations        CLI: python -m app.evaluation
        |                                             |
  EvaluationManager.start()                           |
  (one asyncio task, one run at a time)               |
        +----------------------+----------------------+
                               v
runner.preflight(RunRequest)  -> PreparedRun      every refusal happens here, before any model request:
                               |                  dataset, selection, DeepEval, storage, active run,
                               |                  knowledge base, daily budgets; then the config snapshot
                               v
store.create_run(row)         -> eval_runs
                               v
runner.execute(PreparedRun)      for each case, in order:
   RAGService.answer_with_passages(question, top_k)    the same pipeline as /answer
   DeepEval metrics -> JudgeClient (budget, pace, 429 rule)
   store.add_result(...)      -> eval_results          stored as soon as it's ready
                               v
store.finish_run(status, summary)
```

- **Files:** `runner.py` (pre-flight, case loop), `manager.py` (background task), `store.py` (Supabase), `scoring.py` (pure rules, estimates, budgets), `metrics.py` and `judge.py` (DeepEval and its judge), `dataset.py` (31 cases, 27 answerable, 6 `smoke`).
- **Each run already records** models, `top_k`, temperature, prompt version, DeepEval version, commit, knowledge-base fingerprint, metrics, thresholds and requests per model. Each result records passages, scores, `latency_ms` and `judge_ms`.
- **Not recorded:** token counts (they go only to Datadog spans) and the model that actually served a request.
- **Metrics and thresholds are global settings.** A run can't choose its own.

### Constraints found while planning

**`top_k` has no effect above 4.** `RAGService._prepare_context` keeps the best chunk of each document and stops at 4 blocks. The 10 default documents have 59 to 164 words, and a chunk holds 300, so each is one chunk. Checked offline with the real chunker and `_prepare_context` over 1,000 random rankings: the context for `top_k` 6, 8 and 20 equaled the context for `top_k` 4 every time. Today's production setting (`top_k` 6, limit 4) therefore behaves like 4 and 4.

**Quota.** The evaluation budget is 10 chat requests and 400 judge requests per quota day (midnight Pacific). With four metrics, a case costs 1 chat, 1 embedding and 7 judge requests (5 for an unanswerable case):

| | Chat | Embedding | Judge | Minutes at 6 s |
|---|---|---|---|---|
| `smoke`, 1 configuration | 6 | 6 | 40 | 5 |
| `smoke`, 3 configurations | 18 | 18 | 120 | 16 |
| All 31, 3 configurations | 93 | 93 | 627 | 81 |

**The chat model is an alias.** [Google's deprecations page](https://ai.google.dev/gemini-api/docs/deprecations) (read 2026-12-28) says requests for `gemini-3.5-flash` are routed to `gemini-3.6-flash`. The configured name alone doesn't prove the model stayed the same.

**Hosting.** One Render free instance (512 MB, 0.1 CPU) that sleeps after 15 minutes without traffic. Whether DeepEval fits it is still unmeasured (`deepeval-ai-evaluation` 1.2), so the CLI must be able to do everything that needs the judge.

**Database.** Migrations are SQL scripts the owner runs by hand, so new code can be live before its tables exist. PostgREST gives no multi-statement transactions.

## Goals / Non-Goals

**Goals:**
- One evaluation engine. Experiments decide *what* to run and how to read it; the runner still does the running.
- A result that can be trusted, or that says it can't be.
- A new experiment type later means a new parameter, not a new subsystem.

**Non-Goals:**
- A generic workflow engine, job queue or plugin system.
- Changes to scoring rules, metric classes, judge behavior or the dataset.

## Decisions

### 1. Experiment 001 varies the context limit together with `top_k`

The 4-passage cap becomes a parameter, `max_context_blocks`, whose default stays 4. Experiment 001 sets both values to 4, 6 and 8. This keeps the brief's intent, comparing 4, 6 and 8 retrieved passages, and makes the difference reach the model.

Alternatives:
- *`top_k` only, as first described.* About 810 requests over 11 days to measure noise.
- *Remove the cap everywhere.* This changes visitors' answers before there is evidence that it helps, which is what the experiment is for.
- *Fix `top_k` at 8 and vary only the limit.* The passages would be the same as in the chosen design, but it would hide the parameter the owner asked about.

A is the baseline because it is what visitors effectively get now. Two guards keep this mistake from coming back: a warning when configurations can't differ (Decision 7), and a count of cases whose passages really differed (Decision 8).

What to expect: recall should rise with more passages. Precision is rank-weighted, so extra irrelevant passages at the end don't lower it, but a second relevant passage found at rank 7 does. C gives the model 8 of the 10 documents, so results may not carry over to a larger knowledge base.

### 2. Parameters are data in a registry

`app/experiments/parameters.py` lists each parameter's key, label, range and production default. The API publishes the list, the form builds its editor from it, and validation uses it. Configurations are stored as JSON: `{key, label, params}`.

The pipeline receives one frozen `PipelineConfig(top_k=6, max_context_blocks=4)`, defined in `app/services/pipeline_config.py`. `answer_with_passages(query, top_k=6, *, config=None)` takes it; a given `config` replaces `top_k`. `answer_query`, used by `/answer`, always uses the default limit.

How each future experiment plugs in:

| Experiment | New parameter | Pipeline work it needs |
|---|---|---|
| Prompt | `prompt`, a named prompt in code | `generate_answer` takes the system prompt; `prompt_version` stops being a controlled variable |
| Chunking | `index`, a named chunk set | A separate chunk table, never `rag_chunks`, and embedding requests to fill it. Documents are at most 164 words, so nothing changes until chunks shrink below about 220 tokens |
| Model | `chat_model` | A model per request, and a budget for each; `chat_model` stops being a controlled variable |
| Hybrid search | `retriever` | A new SQL function with full-text search |
| Reranking | `reranker` | A step between search and context: retrieve `top_k`, rerank, keep `max_context_blocks`. This is why the two are separate parameters. Its requests join the estimate |

None of these needs a table change, and the comparison, verdicts, batches and page stay as they are. Nothing in this table is built now.

Each parameter also says whether it can change an answer only through the passages (`context_only`). Both current ones do. A prompt or model parameter doesn't, so the "no real difference" verdict won't apply to it.

*Alternative: a class per experiment type.* All of them differ only in which pipeline values change, so classes would repeat the same flow.

### 3. Reuse the runner by extending its request, not by wrapping it

| Existing piece | Change |
|---|---|
| `RunRequest` | Optional `metrics`, `thresholds`, `max_context_blocks` and `experiment` (experiment ID, configuration key, batch number). `None` means today's behavior |
| `preflight` | Uses those values when given; `config` gains `max_context_blocks` |
| `PreparedRun.row()` | Adds the three link columns only for an experiment run |
| `execute`, `_evaluate_case` | Pass the pipeline config; collect usage (Decision 6); tag traces with the experiment and configuration |
| `EvaluationManager` | Can run a sequence of runs under the same lock and task |
| `metrics.py`, `scoring.py`, `dataset.py` | Unchanged. `judge.py` only reports usage |

All four metrics are already implemented and covered by contract tests, so enabling them per experiment is only a matter of passing labels. The evaluation API doesn't expose the new fields.

### 4. A batch is one new evaluation run per configuration

A batch covers N cases and creates one ordinary run for each configuration. A resumed experiment creates new runs; it never reopens an old one.

Why not reopen a run and add results to it:
- **Budgets would be wrong.** `requests_since` counts a run's requests on the day the run *started*. Requests made the next day by a reopened run would not count toward that day.
- **Runs would stop being fixed records.** Commit, start time and final status describe one execution.
- **It needs no new states.** An interrupted run keeps its results, and the next batch picks up the rest.

**Why each batch runs every configuration on the same cases,** instead of finishing A, then B, then C: over 11 days, the served model, provider load or code could change. Then A against C would also be last week against this week. Pairing keeps such drift out of the differences, and gives a usable comparison after day one. Rotating the order of configurations stops the last one from always being cut off by the quota.

**The planner** (`planner.py`) is a pure function of the experiment, its results so far, the budgets and an optional cap:
1. Pending pairs are (configuration, case) pairs without an `evaluated` result.
2. Order the cases: those only some configurations have completed first, then dataset order.
3. Add cases while the chat and judge requests for all their pending configurations fit the remaining budgets.
4. Return the case IDs for each configuration, the estimate, and what remains.

At the default budget this gives 3 cases a day (9 chat requests): `smoke` takes 2 days, the full dataset 11. A batch of 3 cases is about 81 requests and 8 minutes.

Experiments never ask the judge for reasons: a reason costs one more request per metric and doesn't change the score.

**Running it** (`runner.py`): for each configuration, call `preflight`, `create_run` and `execute`. Each run's pre-flight repeats the drift and budget checks. The batch stops after a run that failed, was interrupted or has a `stop_reason`. A single failed metric doesn't stop it; that case stays pending. When nothing is pending, the experiment becomes `completed`.

### 5. Database: one new table, and links on the existing ones

New script `sql/experiment_schema.sql`, run once after `eval_schema.sql`. It is idempotent.

```sql
CREATE TABLE IF NOT EXISTS experiments (
    id              UUID PRIMARY KEY,
    number          INT GENERATED ALWAYS AS IDENTITY UNIQUE,   -- shown as "001"
    name            TEXT NOT NULL,
    hypothesis      TEXT,
    status          TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'active', 'completed')),
    selection       JSONB NOT NULL,              -- {case_ids, tags, limit} as requested
    case_ids        TEXT[] NOT NULL,             -- the selected cases, in order
    metrics         TEXT[] NOT NULL,
    configurations  JSONB NOT NULL,              -- [{key, label, params}], in display order
    baseline_key    TEXT NOT NULL,
    controlled      JSONB,                       -- frozen by the first batch; null for a draft
    conclusion      TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at      TIMESTAMPTZ,
    completed_at    TIMESTAMPTZ,
    archived_at     TIMESTAMPTZ
);
ALTER TABLE eval_runs    ADD COLUMN IF NOT EXISTS experiment_id     UUID REFERENCES experiments(id) ON DELETE RESTRICT;
ALTER TABLE eval_runs    ADD COLUMN IF NOT EXISTS configuration_key TEXT;
ALTER TABLE eval_runs    ADD COLUMN IF NOT EXISTS experiment_batch  INT;
ALTER TABLE eval_results ADD COLUMN IF NOT EXISTS usage             JSONB;
CREATE INDEX IF NOT EXISTS eval_runs_experiment_idx ON eval_runs (experiment_id) WHERE experiment_id IS NOT NULL;
ALTER TABLE experiments ENABLE ROW LEVEL SECURITY;   -- no policies, like the evaluation tables
NOTIFY pgrst, 'reload schema';
```

**Why there is no `experiment_runs` table,** which the brief suggested considering. A run belongs to at most one experiment and one configuration. That is one-to-many, so a foreign key on `eval_runs` says it exactly. An experiment run *is* an `eval_runs` row with an `experiment_id`. A join table would:
- allow states that make no sense, such as one run in two experiments, unless constrained back to one-to-many;
- need a second write that can fail after the first, because PostgREST gives no transaction across the two;
- make "hide experiment runs from the evaluation history" an anti-join instead of a filter.

It would become worthwhile if one run had to serve several experiments, for example as a shared baseline.

**Configurations are JSON on the experiment,** not a table. They are always read with it, frozen after the first batch, and refer to parameters that will grow. A run's `config` still records what was used.

**Nothing derived is stored.** Comparisons, verdicts, progress and costs are computed from results when read. The largest experiment (5 configurations, 100 cases) is about 500 rows, read in pages.

**Code live before the script is run.** An insert that names a missing column fails, so deploying first would break ordinary evaluations. `EvaluationStore.ready()` therefore also checks for the new columns. Until they exist, results are stored without `usage`, the history isn't filtered, and the lab answers 503 with the script's name.

### 6. Usage is collected through a context variable

`app/core/usage.py` offers `collect()`, used around each evaluated case, and `record(role, model, response)`, called by the chat service, embedding service and judge after each response. With no active collector, `record` does nothing, so visitor requests are unaffected. It never raises.

*Alternative: return usage from `generate_answer` and `embed_query`.* That changes the signatures of three services and every test double, for data only evaluation needs. `observability.py` already uses a context variable for the same reason. The collector object is shared by the tasks DeepEval starts, because they copy the context; a contract test confirms it.

Stored per case as `{"answer" | "embedding" | "judge": [{model, served_model, requests, input_tokens, output_tokens}]}`.

- **Output tokens** are the larger of `completion_tokens` and `total_tokens − prompt_tokens`. Google bills reasoning tokens as output, and developers report that this endpoint leaves them out of `completion_tokens`. Its documentation doesn't say, so the first real batch must confirm it.
- **Token means** cover the compared cases whose tokens every configuration reported. Otherwise one long answer that is missing on one side would look like a difference. The page says how many cases that is.
- **Latency** is the existing `latency_ms`: embedding, search and generation, without pacing or judging. The mean is shown with the median, because one slow or retried request on a free tier distorts a mean of few cases.

**Cost.** Tokens are stored, cost is not. A new setting, `EVAL_MODEL_PRICES`, holds USD per million tokens. Applying one price list when reading keeps configurations comparable even if a price changes mid-experiment, as Gemini 3.6 Flash's does on 1 January 2027. Defaults, from [Google's pricing page](https://ai.google.dev/gemini-api/docs/pricing) on 2026-12-28:

| Model | Input | Output |
|---|---|---|
| `gemini-3.6-flash`, and its alias `gemini-3.5-flash` | 1.50 | 7.50 |
| `gemini-3.5-flash-lite` | 0.30 | 2.50 |
| `gemini-embedding-2` | 0.20 | 0 |

These are the rates from January; until then 3.6 Flash costs half. The served model's price is used, then the configured model's. Answer cost (chat and embedding) is what production would pay, so configurations are compared on it alone. Judge cost is what measuring costs.

### 7. Controlled variables are enforced, not just recorded

The first batch copies the variables listed in the spec from its run's `config` into `experiments.controlled`, plus the experiment's own `dataset_version` (each run's version covers only its batch). Later runs compare before any model request and refuse on a difference.

- **Metrics come from the experiment and thresholds from the frozen values,** so changing `EVAL_*` settings can't split an experiment.
- **Commit is a warning.** Over several days commits change for unrelated reasons, and blocking on them would strand most experiments. A code change that alters answers without altering a controlled variable is the remaining gap; the warning is there for that.
- **Served model is a warning,** because it is known only after a request has been made.

At creation, configurations equal in every parameter are refused. Configurations with the same context limit and `top_k` at or above it get a warning, not a refusal, because documents with several chunks could still make them differ.

### 8. Comparison rules are fixed in one pure module

`app/experiments/comparison.py` turns runs and results into the comparison, with no I/O, so every rule is testable. Constants: `METRIC_MARGIN = 0.05`, `CASE_MARGIN = 0.10`, `MIN_CASES_FOR_VERDICT = 15`.

- **Common cases only.** Otherwise a configuration that happened to skip hard cases would look better.
- **Margins.** The judge and the chat model vary between identical runs. 0.05 on a mean and 0.10 on a case are starting points; the calibration in `deepeval-ai-evaluation` 9.3 should correct them.
- **15 cases for a verdict.** About half the dataset. On 6 cases, a single case can move a mean by up to 0.17, so a smoke experiment checks the setup and doesn't pick a winner.
- **No p-values.** With about 30 cases, correlated metrics and a model as judge, they would look more certain than they are. Counts of improved and deteriorated cases show the same thing honestly.
- **Verdicts are rules, written before the results exist,** so the conclusion can't be fitted to them.

The mean number of passages given is shown as a check that the experiment did what it says: about 4, 6 and 8.

### 9. API

New router in `app/experiments/routes.py`, built by `create_router(...)` from the app's settings, access checks, RAG service and manager. A separate file keeps `main.py` from growing by another 200 lines. Passing the access checks in avoids a circular import.

| Route | Purpose |
|---|---|
| `GET /admin/experiments` | The page |
| `GET /admin/api/experiments` | Experiments, parameters, templates, dataset summary, budgets, active run, whether this server can run batches |
| `POST /admin/api/experiments` | Create a draft: 201 |
| `GET /admin/api/experiments/{id}` | Definition, progress, warnings, comparison, performance and cost, runs, slim case rows |
| `PATCH /admin/api/experiments/{id}` | Edit a draft; later only name, hypothesis, conclusion, archived |
| `DELETE /admin/api/experiments/{id}` | Delete a draft: 204 |
| `POST /admin/api/experiments/{id}/batches` | `dry_run`: 200 with the plan. Otherwise start: 202 |
| `GET /admin/api/experiments/{id}/cases/{case_id}` | One case in full under every configuration |

`report.py` builds the detail and case answers from the stores; the CLI's `show` uses it too.

If a batch stops between two runs (a controlled variable or the budget changed meanwhile), the server logs the reason. The page shows the cases as pending, and "Continue" then gives the same refusal by name.

Access follows evaluation: `require_admin_read` for GET, `require_seed_access` for the rest, and 403 in production without `SEED_TOKEN`. Passage and answer text is only in the case route, so the page can poll the detail route cheaply. Validation errors name fields and never echo input.

### 10. Page

`static/admin-experiments.html`: static HTML and vanilla JavaScript on `theme.css`, like the other admin pages, with all server text set through `textContent`. Sections: history; create or edit, with the template picker and configuration editor; the selected experiment with "Continue"; metric comparison and verdicts; performance and cost; cases; runs; conclusion. Changes are marked with an arrow and a word as well as color. Comparisons are tables: with 3 configurations and 4 metrics, exact numbers read better than charts.

The evaluation page's helper functions (`el`, `api`, formatting, status marks) are needed again. They go into a new `static/admin-common.js`, used only by the new page. Moving the working evaluation page onto it is a separate cleanup.

### 11. Command line

`python -m app.experiments list`, `show 1`, and `run 1 [--max-cases N] [--yes]`. Creating an experiment needs no judge, so it stays on the page, which works on any server. The CLI uses the same planner, runner and comparison.

### 12. Implementation order

Each step leaves the app working, and nothing calls a model until the owner's first batch:
1. Pipeline parameter and usage collector.
2. SQL script and storage.
3. Runner and manager extensions, with the existing evaluation tests still passing.
4. Experiment package: parameters, planner, comparison, batch runner.
5. API, CLI, page.
6. Owner's checks on real services: a one-case batch, then `smoke`, then the full Experiment 001.

## Risks / Trade-offs

- **[Results rest on an unverified dataset and judge]** The expected answers haven't been reviewed by the owner, and no calibration run has been made. → Finish `deepeval-ai-evaluation` 2.3 and 9.1 to 9.3 first. The lab can be built meanwhile.
- **[A full experiment takes 11 days]** → Comparisons are usable from the first batch. If AI Studio shows more quota than visitors need, a chat budget of 18 brings it down to 6 days.
- **[An experiment uses up the evaluation budget]** Ordinary evaluations are refused on days when a batch ran. → `--max-cases` or the form's cap leaves room.
- **[The provider may echo the configured model name]** Then a swapped model can't be detected. → Pairing limits the damage, because each batch compares configurations on the same day. The first real batch shows what is reported.
- **[Vector search may return fewer than `top_k` rows]** The IVFFlat index was built for 100 lists over a table of 10 rows. If Postgres uses it, a search can miss rows. → The mean number of passages given shows it. The one-case check verifies 4, 6 and 8 before more quota is spent.
- **[Latency on free hosting is noisy]** → Median, pairing, rotated order, and a warning when runs came from both the server and a laptop.
- **[A run check could race]** Two processes starting in the same instant could both see no active run. → Existing behavior; the budgets still limit the damage.
- **[Three test doubles take `(question, top_k=6)`]** They must accept the new keyword. → Only their signatures change; their assertions stay the same.

## Migration Plan

1. Merge and deploy. Chat and AI Evaluation work as before, and the lab asks for the script.
2. Run `sql/experiment_schema.sql` in the Supabase SQL editor.
3. Optionally set `EVAL_MODEL_PRICES`.

**Rollback:** redeploy the previous version. It ignores the new table and columns, but its evaluation history would also list experiment runs. No data needs to be removed.

## Open Questions

- Does Gemini's compatible endpoint report the served model, reasoning tokens and embedding tokens? The first real batch answers this. Missing values are already handled as "not reported".
- Are the margins right? Calibration may change the three constants, not the design.
