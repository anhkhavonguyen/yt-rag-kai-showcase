# Tasks

**Rules for every task:**
- Everything stays on free plans. No task adds a paid plan or service, a Render worker, cron job or disk, or Gemini billing. `render.yaml` is not changed, and keeps `plan: free`.
- No task calls Gemini, Supabase or Datadog while implementing.
- Tests use the fakes in `tests/conftest.py`, the new `FakeEvaluationStore`, and fake judge clients.
- Group 9's checks need real services. They are marked **manual (owner)** and give their Gemini request cost.
- Design decisions are cited as "D<n>" (design.md, Decision n).

## 1. Dependency and environment

- [x] 1.1 Add `deepeval==4.3.7` to `requirements.txt`, with a comment: why it is exactly pinned (D5), and that it is imported only when a run starts. Add `tzdata`, which is pure Python, for the Pacific-time quota day (D7). Install both in `venv_yt_rag`. Verify that `pip install -r requirements-dev.txt` resolves without conflicts, and that `pip check` reports nothing.
- [ ] 1.2 Measure DeepEval's cost under Render's free limits (the D9 gate).
  - Build `docker build -t yt-rag:eval .` and compare its size with the image built from `main`.
  - Run the container with `--memory=512m --cpus=0.1`, and set `DEEPEVAL_TELEMETRY_OPT_OUT=1`, `DEEPEVAL_DISABLE_DOTENV=1` and `DEEPEVAL_FILE_SYSTEM=READ_ONLY`. No network access is needed beyond the build.
    - Read `VmRSS` from `/proc/self/status` after `import app.main`.
    - Read it again after also importing `deepeval.metrics`, `deepeval.test_case` and `deepeval.models`, and time that import.
  - Record the figures in the design's Context section.
  - **If the import adds more than 150 MB RSS, or the total exceeds 350 MB, use the CLI-only mode (D9) and tell the owner.**
    - Move `deepeval` to a new `requirements-eval.txt`, included by `requirements-dev.txt` and the CI test job but not by the Dockerfile.
    - Never resolve this with a paid plan.
  - Verify that `docker build` uses only the requirements file the gate chose. In CLI-only mode, also verify that `python -c "import deepeval"` fails inside the image.

  Status (2026-12-17): **open, needs Docker.** Docker isn't installed on the owner's laptop. A provisional Windows measurement is recorded in the design's Context: +32 MB for the import, 158 MB in all, well within the gate. So DeepEval stays in `requirements.txt` until a container measurement says otherwise.
- [x] 1.3 Find the pytest plugins the new dependencies register (`importlib.metadata.entry_points(group="pytest11")`).
  - Disable DeepEval's own plugin in `pyproject.toml` `addopts`, as `-p no:ddtrace` already is.
  - Set `DEEPEVAL_TELEMETRY_OPT_OUT=1`, `DEEPEVAL_DISABLE_DOTENV=1` and `DEEPEVAL_FILE_SYSTEM=READ_ONLY` at the top of `tests/conftest.py`, and in the CI test job's `env`.

  Verify that `pytest` collects and passes the same tests as before (611 passed and 1 skipped on Windows, the symlink test), with no DeepEval banner or telemetry output, and that `ruff check .` passes.

## 2. Evaluation dataset

- [x] 2.1 Create `app/evaluation/__init__.py` and `app/evaluation/dataset.py`:
  - load and validate the dataset with the rules in D3, raising `DatasetError` that names the case ID;
  - `content_hash(cases)`, the first 12 hex digits of SHA-256 over canonical JSON;
  - `select(dataset, case_ids=None, tags=None, limit=None)`, which keeps dataset order and rejects unknown IDs or tags and empty selections.

  Verify with `tests/test_evaluation_dataset.py`. Each malformed variant raises an error naming its ID:
  - an unknown field;
  - a duplicate ID;
  - an empty question;
  - an empty expected answer;
  - an unknown document `kai_salary_v1`;
  - an answerable case without documents;
  - an unanswerable case with documents;
  - `unanswerable` tag and `answerable` flag disagreeing;
  - fewer than 30 cases;
  - a `smoke` subset with fewer than 5 cases or more than 10, or missing a category tag.

  Also verify that the hash ignores key order and changes when a case is edited, and that selection by tag, by ID and with a limit keeps order and rejects `nope`.
- [x] 2.2 Write `app/evaluation/datasets/kai_profile.json` with the 31 cases in D3.
  - Each expected answer uses only facts from the listed documents' text in `app/data/default_documents.py`.
  - Unanswerable answers say the profile doesn't cover the question and point to Kai's LinkedIn.
  - The six `smoke` cases in D3 carry the `smoke` tag.

  Verify with tests on the real file:
  - it is valid;
  - it has 30–100 cases;
  - each category tag appears on at least 2 cases;
  - the `smoke` cases are the six in D3, and together they carry every category tag;
  - it contains `rates` ("What are Kai's rates?", unanswerable);
  - every expected document is in `DOCUMENT_TITLES`.
- [ ] 2.3 **Manual (owner, no model requests).** Read each expected answer next to its documents' text, and correct anything not stated there. Verify by ticking the case list in the PR description.
- [x] 2.4 Document the dataset in a new README section, "AI Evaluation":
  - what a case holds, the tag categories, and the `smoke` subset for routine low-cost runs;
  - why the dataset lives in the repository, with each run snapshotting it in Supabase (D3);
  - how to add a case: edit the JSON, run `pytest`, and expect a new dataset version.

  Verify that the README describes the same fields and validation rules that `dataset.py` enforces.

## 3. Pipeline access for evaluation

- [x] 3.1 In `app/services/rag.py`, as in D2:
  - make `_answer` return `(response, top_score, context_blocks)`;
  - move `answer_query`'s body into `_answer_traced`, which returns `AnswerOutcome(response, passages)`;
  - keep `answer_query` returning the response;
  - add `answer_with_passages`. Passages are `{chunk_id, text, similarity}` in rank order, and empty for `no_results` and `error`.

  Verify that the existing tests pass unchanged: `tests/test_rag_service.py`, `tests/test_api.py`, `tests/test_live_evaluations.py` and `tests/test_observability_pipeline.py`. New tests check that:
  - for the same fakes, `answer_with_passages(...).response` equals `answer_query(...)`;
  - passages hold the deduplicated blocks given to the chat fake, in order, with text and scores;
  - each call opens exactly one `answer_question` workflow span with the same live checks.
- [x] 3.2 Add `Database.list_chunk_texts()`, which reads `(chunk_id, text)` in pages of `READ_PAGE_SIZE` and never writes. Add the same method to `FakeDatabase`. Verify in `tests/test_database.py`, with the fake Supabase client pattern already used there, that it pages past 1,000 rows and makes no insert, upsert or delete call.

## 4. Judge, metrics and scoring

- [x] 4.1 Add the `EVAL_*` settings in D13 to `Settings`, with their bounds. Add commented, documented entries to `.env.example`. Verify in `tests/test_settings_isolation.py` that:
  - the defaults load: judge `gemini-3.5-flash-lite`; metrics `faithfulness` and `contextual_recall`; reasons off; budgets `{"gemini-3.5-flash": 10, "gemini-3.5-flash-lite": 400}`;
  - each of these raises `ValidationError`:
    - `EVAL_THRESHOLD_FAITHFULNESS=1.5`;
    - `EVAL_REQUEST_INTERVAL_SECONDS=-1`;
    - an empty `EVAL_JUDGE_MODEL`;
    - `EVAL_METRICS=contextual_recall` (no faithfulness);
    - `EVAL_METRICS=faithfulness,bleu`;
    - `EVAL_DAILY_BUDGETS='{"m": -1}'`;
  - `EVAL_METRICS=faithfulness,answer_relevancy,contextual_precision,contextual_recall` loads.
- [x] 4.2 Create `app/evaluation/scoring.py`, which doesn't import DeepEval:
  - metric labels, the enabled set and applicability;
  - the pass rule;
  - the case status;
  - the run summary and run status;
  - the expected-document hit, using `answer_checks.document_id`;
  - the per-model request estimate and the minute estimate (D6, D7);
  - `check_budget(used, estimate, budgets)`;
  - `quota_day_start(now)`.

  Verify with `tests/test_evaluation_scoring.py`:
  - **Pass rule and summary:**
    - faithfulness 0.75 against a threshold of 0.8 fails and names `faithfulness`;
    - scores exactly at the threshold pass;
    - an unanswerable case marks contextual recall not applicable and excludes it from the means;
    - the spec's 30 / 28 / 22 summary counts;
    - the overall score is the mean of the enabled metric means;
    - `completed` versus `partial`.
  - **Estimates with the default metrics, reasons off / on:**
    - one answerable case: 6 / 8;
    - smoke: 35 / 46 (chat 6, embedding 6, judge 23 / 34);
    - all 31: 182 / 240 (chat 31, embedding 31, judge 120 / 178), which is 18.2 minutes at 6 s.
  - **Estimates with all four metrics:** 271 / 387.
  - **Budget check:**
    - `8 used + 6 needed > 10` is refused, naming the model and all three numbers;
    - a model missing from the budgets is refused;
    - chat and judge on the same model are summed.
  - **Quota day:** `quota_day_start` gives midnight `America/Los_Angeles` on ordinary dates and on both 2026 DST change dates.
- [x] 4.3 Create `app/evaluation/judge.py`, as in D4 and D7:
  - `RequestPacer(interval, clock, sleep)`;
  - `RunBudget(limits, used_today)`, whose `reserve(model)` counts and raises `BudgetReached`;
  - `JudgeUnavailableError`, carrying the error type and HTTP status, and `JudgeRateLimited`;
  - `GeminiJudge(DeepEvalBaseLLM)`, over `AsyncOpenAI` and a sync `OpenAI` with `max_retries=0`, built from the settings. It:
    - reserves budget, then paces;
    - requests structured output, falling back to JSON mode on a 400, and validates against the schema;
    - on a 429, waits 60 s and retries once, then raises `JudgeRateLimited`;
    - opens one `llm` span per request.

  Make DeepEval's base class import lazy, through `metrics.load_deepeval()`, so importing `judge.py` for the pacer doesn't import DeepEval. Forbid the real judge clients in `conftest.py`. Verify with `tests/test_evaluation_judge.py`, using a fake client and an injected sleep:
  - model is `EVAL_JUDGE_MODEL` (default `gemini-3.5-flash-lite`); temperature 0; `max_retries=0`; the base URL and key come from the settings;
  - a schema yields a validated instance; invalid JSON raises `JudgeUnavailableError`;
  - a 400 on the schema request is retried once in JSON mode;
  - a 429 then success makes exactly 2 requests with one 60 s sleep. Two 429s raise `JudgeRateLimited`, with no third request;
  - each attempt is counted on the `RunBudget`, and `reserve` raises `BudgetReached` before a request that would pass the budget;
  - a provider error whose message contains `secret-xyz` is absent from the exception text and from `caplog`;
  - with an injected clock, request starts are at least the interval apart, and an interval of 0 never sleeps;
  - `FakeRecorder` shows an `llm` span per request, with model, provider and token metrics, and `fail` on errors.
- [x] 4.4 Create `app/evaluation/metrics.py`:
  - `load_deepeval()` sets and overwrites the three environment variables, imports once and caches, and raises `EvaluationUnavailable` on `ImportError`;
  - `build_metrics(case, judge, settings, include_reason)` returns fresh instances per D5 for the enabled labels that apply to the case. Faithfulness gets `penalize_ambiguous_claims=True`, and every metric gets `model=judge`;
  - `measure(metrics, test_case)` runs them in sequence with `a_measure` and returns `{label: {score, threshold, passed, reason} | {error}}`. `BudgetReached` and `JudgeRateLimited` propagate.

  Add `tests/test_deepeval_contract.py`, using the real DeepEval metrics with a scripted fake `DeepEvalBaseLLM` that dispatches on schema class and makes no network calls. Verify that:
  - async mode calls `a_generate`, with a `schema`;
  - two claims with one ambiguous verdict score faithfulness 0.5 with `penalize_ambiguous_claims=True` and 1.0 without;
  - judge calls per metric match D5's table: 3/4 (faithfulness), 1/2 (contextual recall), 2/3 (answer relevancy) and 1/2 (contextual precision), with reasons off/on;
  - with the default settings, an answerable case makes 4 judge calls and an unanswerable case 3;
  - every metric `build_metrics` returns has our judge as its model, for every enabled set;
  - after `load_deepeval()`, the three environment values are `1`, `1` and `READ_ONLY`, even when they were set to other values beforehand;
  - in a subprocess, `import app.main` leaves `deepeval` out of `sys.modules`.

  If the call counts differ from D5, update the coefficients in `scoring.py` and D7's table together.
- [x] 4.5 Extend the README's "AI Evaluation" section with:
  - **Metrics:**
    - what each of the four metrics measures, including that unsupported claims count as unfaithful, and which cases each applies to;
    - why faithfulness and contextual recall are on by default, and how to enable the others;
    - the expected-document hit;
    - the pass rule.
  - **Settings:** the settings and threshold defaults (D13).
  - **Free tier:**
    - the reported limits, and checking AI Studio;
    - keeping billing off;
    - the free tier's data-use terms;
    - why the judge is `gemini-3.5-flash-lite`.
  - **Cost:**
    - the request cost per case, per smoke run and per full run, per model (D7's table);
    - the daily budgets and how to set them;
    - how to cut cost further: subsets, reasons off, `EVAL_METRICS=faithfulness`.

  Verify that the numbers match `scoring.py`'s estimate and D7's table.

## 5. Storage

- [x] 5.1 Write `sql/eval_schema.sql` as in D8: idempotent `CREATE ... IF NOT EXISTS`, RLS enabled with no policies, and a header with instructions and verification queries in the style of `sql/init_supabase.sql`. Verify by inspection that:
  - it creates only the two tables and their indexes;
  - it doesn't touch `rag_chunks`;
  - it can be run twice.

  Also verify that a test asserts the file contains no `CREATE POLICY` and that `rag_chunks` appears nowhere in it.
- [x] 5.2 Create `app/evaluation/store.py` (`EvaluationStore`, D8), and `FakeEvaluationStore` in `tests/conftest.py`. Verify with `tests/test_evaluation_store.py`, over a fake Supabase client:
  - `ready()` is false when a table query raises;
  - `create_run` writes the run fields;
  - `add_result` writes the case snapshot, bumps `heartbeat_at` and writes the run's `requests`;
  - `requests_since(start)` sums `requests` per model only over runs started at or after `start`;
  - `results_count` uses a head-only count;
  - `mark_stale_interrupted` updates only `running` runs older than 10 minutes;
  - `active_run` ignores stale runs;
  - `list_runs` returns newest first, 20 by default, capped at 100;
  - `get_run` returns results ordered by `position`, or `None`;
  - no call touches `rag_chunks`.
- [x] 5.3 Add an "AI Evaluation (optional)" section to `DEPLOYMENT.md`:
  - run `sql/eval_schema.sql` once in the Supabase SQL editor;
  - the tables are service-role only;
  - the optional `EVAL_*` variables in Render's Environment tab, with `render.yaml` unchanged;
  - the free-plan constraints:
    - one free Render web service, with no worker, cron job, disk or plan upgrade;
    - keep the dashboard open during a run;
    - an AI Studio key from a project without billing;
    - check the Gemini limits in AI Studio and set `EVAL_DAILY_BUDGETS` to match, leaving room for visitors;
  - what the dashboard shows when DeepEval isn't in the image (D9).

  Verify that the section matches D8, D9 and D13, and that `git grep -n EVAL_ render.yaml` finds nothing.

## 6. Runner, background execution, API and CLI

- [x] 6.1 Implement the pre-flight checks in `app/evaluation/runner.py` (D9):
  - dataset and selection;
  - DeepEval available through `importlib.util.find_spec`, without importing it;
  - storage ready;
  - stale runs marked interrupted;
  - no active run;
  - the knowledge-base document check, through `list_chunk_texts`;
  - the daily budgets, through `store.requests_since(quota_day_start(now))` and `check_budget`;
  - the configuration snapshot:
    - models, `top_k`, temperature and `prompt_version`;
    - `deepeval_version` and `commit`;
    - `kb_fingerprint`, `kb_chunks` and `kb_matches_defaults`;
    - `metrics`, `include_reason`, `request_interval_s` and `budgets`.

  Verify with `tests/test_evaluation_runner.py`. Each refusal raises a typed error and makes no chat, embedding or judge request:
  - an unknown ID;
  - an unknown tag;
  - DeepEval unavailable;
  - storage missing;
  - an active run;
  - the knowledge base missing `kai_dxc_v1`, with a message naming it;
  - a chat model with 8 of 10 used today and a 6-case selection, with a message naming the model, 8, 6 and 10;
  - a judge model missing from the budgets.

  Also check that:
  - a stale run is marked interrupted and doesn't block;
  - default-document chunks give `kb_matches_defaults` true, and one edited text gives false with a different fingerprint;
  - `commit` prefers `RENDER_GIT_COMMIT`;
  - `prompt_version` changes when `SYSTEM_PROMPT` is monkeypatched.
- [x] 6.2 Implement `runner.execute(run)`, the case loop in D9:
  - `await asyncio.to_thread(load_deepeval)` first;
  - budget reservation and pacing before each pipeline call;
  - `answer_with_passages`;
  - judging only generated answers, on the enabled metrics that apply;
  - per-case storage with heartbeats and request counts per model;
  - the stops in D7: daily budget reached, judge rate-limited, 3 consecutive unavailable cases;
  - the summary and final status;
  - `failed` with the error type on an unexpected exception;
  - the `evaluation_case` / `judge` spans and numeric evaluations (D12).

  Verify with a fake metric factory and the existing fakes:
  - results are stored in order with the snapshot fields, passages and `expected_document_hit`;
  - with the default metrics, unanswerable cases get faithfulness only, and the fake factory is never asked for answer relevancy or contextual precision;
  - an extractive answer is stored `not_evaluated` and the metrics are never called;
  - three consecutive extractive answers stop the run: the rest are "stopped early", the status is `partial`, and no more pipeline calls are made;
  - `JudgeRateLimited` on the second case stops the run at once: `partial`, the rest "stopped early: judge rate-limited", no further requests;
  - a budget reached mid-run stops it the same way, with "daily budget reached", and the stored `requests` equal the attempts made;
  - a metric that raises gives status `error`;
  - `FakeDatabase` shows no upsert or delete;
  - with `FakeRecorder`, each case has one `evaluation_case` root with an `answer_question` child and a `judge` task, the root carries the enabled metric scores with pass/fail plus `expected_document_hit`, and `recorder.dump()` contains no reason text;
  - with text capture off, the dump contains neither question nor answer;
  - with tracing off, nothing is recorded.
- [x] 6.3 Create `app/evaluation/manager.py`, the single background run (D9):
  - `start()` runs pre-flight, creates the run and schedules the task;
  - a second start while active is refused;
  - the lifespan shutdown in `app/main.py` cancels the task and marks the run `interrupted`.

  Verify in tests that:
  - `start()` returns before the task finishes;
  - a concurrent start raises the active-run error;
  - cancelling at shutdown leaves the run `interrupted`;
  - an exception inside the task leaves it `failed`, with the exception type and not its message.
- [x] 6.4 Add the routes in D10 to `app/main.py`: the `require_admin_read` dependency, the production guard, `EvaluationRunRequest` (with `include_reason`) with 400 on validation errors, and error-to-status mapping. Verify with `tests/test_evaluation_api.py`, with `SEED_TOKEN` set unless stated otherwise:
  - GETs answer 401 without credentials, and 200 with a bearer token or with a session cookie and no `Origin`;
  - POST with a session but a foreign `Origin` answers 401;
  - POST with `ENVIRONMENT=production` and no token answers 403;
  - a dry run answers 200 with `case_count`, the per-model `estimate` and `budget`, and creates no run. It does so even when DeepEval isn't installed;
  - a start answers 202 with a UUID;
  - an active run, the knowledge base missing a document, or a budget overrun answers 409, and the budget message names the model;
  - an unknown tag, `limit=0` or `top_k=21` answers 400, with no input echoed;
  - storage missing answers 503;
  - with `find_spec("deepeval")` patched to `None`, a start answers 503 with the CLI hint, and the list reports `runs_enabled: false`;
  - the list has the right shape: default 20, `active_run_id` with its results count, the dataset summary, `runs_enabled` and `budget`;
  - an unknown or malformed run ID answers 404;
  - no response body contains a placeholder key value;
  - `/answer` responses in `tests/test_api.py` are unchanged.
- [x] 6.5 Create the CLI, `app/evaluation/__main__.py` (D9), with `--case`, `--tag`, `--limit`, `--top-k`, `--reasons`, `--note` and `--yes`. Verify with tests that:
  - it exits 0 when all pass, 2 when any fail, and 1 on refusal (budget refusals included), with no model request;
  - the printed estimate lists requests per model and the day's budget use;
  - `--reasons` sets `include_reason` on the run;
  - without `--yes`, answering "n" exits 1 and creates no run;
  - the run is stored with trigger `cli`;
  - a simulated `ValidationError` prints field names only, never input values;
  - Ctrl-C (a `KeyboardInterrupt` raised by the runner) marks the run `interrupted` and exits 1.
- [x] 6.6 Extend the README's "AI Evaluation" section with:
  - prerequisites: the SQL script and a seeded knowledge base;
  - running from the dashboard, with the estimate and keeping the page open, and from the CLI (`python -m app.evaluation`, options, exit codes), which is recommended for unattended full runs;
  - the CLI-only mode, when DeepEval isn't in the Render image;
  - evaluating the cheaper chat model from the CLI with `OPENAI_CHAT_MODEL=gemini-3.5-flash-lite`, and why the model needs a budget;
  - how the run uses the same pipeline as `/answer`;
  - early stopping, budget stops and rate-limit stops;
  - interrupted runs;
  - Datadog: the `evaluation_case` traces, the `source:evaluation` filter, and LLM span cost;
  - how this differs from `python -m evals`.

  Verify that every documented option and status exists in the code.

## 7. "AI Evaluation" admin page

- [x] 7.1 Add the `GET /admin/evaluation` route: served with `no-store` when signed in, 303 to `/admin/login` otherwise. Create `static/admin-evaluation.html` with the shared top bar, `theme.css`, the section skeleton from D11, and the summary area: the overall score and one tile per enabled metric (two by default), each with mean, threshold, and met or not met as text. Read the dataviz skill before building the tiles. Add "AI Evaluation" to `admin.html`'s nav, and "Knowledge base" to the new page's nav. Verify with route tests (redirect, 200 with `no-store`) and static tests in the style of `tests/test_theme.py` (theme link, both nav links). The file must contain no `innerHTML`.
- [x] 7.2 Implement the run panel (D11):
  - shown only when `runs_enabled`; otherwise the CLI note;
  - scope: `smoke` by default, all cases, or one tag from the dataset summary;
  - limit, `top_k`, "Generate reasons" (off) and note;
  - today's budget use per model;
  - a dry-run estimate, then a confirm dialog with requests per model, the budget left after the run, and minutes, then POST;
  - error messages for 400, 409 (including budget messages) and 503;
  - a progress bar that polls the run list every 10 s only while a run is active, fetching the detail only when the results count changes;
  - the button disabled during the run, and a "keep this page open" notice.

  Verify by a browser check with the API served by test doubles (see 7.4) for each state: idle, confirm, running, refused for budget, and runs off (`runs_enabled: false`).
- [x] 7.3 Implement the history table (columns in D11, newest first, a click selects the run) and the comparison:
  - default baseline: the previous finished run with the same `dataset_version`;
  - a baseline selector;
  - metric and overall deltas;
  - differing configuration keys;
  - newly failing and newly passing cases;
  - a "not like-for-like" notice when dataset versions or metric sets differ;
  - warnings when the judge model differs, when the judge is the chat model, or when `kb_matches_defaults` is false.

  Verify by a browser check against fake runs where the second run changes `prompt_version` and fails `azure-work`. Use the spec's scenario: the comparison shows the prompt change, the deltas, and `azure-work` as newly failing.
- [x] 7.4 Implement the cases table:
  - filter: all / failed / not evaluated / changed versus baseline;
  - score cells for the run's metrics against thresholds, showing "n/a" where not applicable;
  - expandable detail:
    - question, and expected and generated answers side by side;
    - reasons, or else "Explain with reasons", which starts a one-case run with reasons after the dry-run confirmation;
    - expected documents with hit or miss;
    - passages with chunk ID, score and text, with expected-document passages marked;
    - latency and judge time.

  Verify in a browser at 1280 px and 390 px widths. Serve the page with a small dev script in the scratchpad that runs the app with `FakeEvaluationStore` holding seeded runs, and makes no real service calls. Check that:
  - "Explain with reasons" posts a one-case run with `include_reason: true` after confirming;
  - a seeded answer containing `<img src=x onerror=alert(1)>` renders literally;
  - keyboard focus reaches every control;
  - failure states are distinguishable without color.
- [x] 7.5 Extend the README's "AI Evaluation" section with how to read the dashboard: tiles, history, baseline comparison, case detail, and treating deltas below the measured run-to-run variance as noise. Verify that the described elements match the page.

## 8. Integration checks

- [ ] 8.1 Run `ruff check .`, `pytest` and `docker build -t yt-rag:ci .` locally. Verify that:
  - all three pass with no access to Gemini, Supabase or Datadog;
  - the test count is the earlier 612 plus the new tests, with no new skips;
  - `git diff main -- render.yaml` is empty.

  Status (2026-12-17): **open, needs Docker.**
  - `ruff check .` passes.
  - `pytest` passes: 852 passed, 1 skipped (the existing Windows symlink skip).
  - `render.yaml` is unchanged by this change (`git diff HEAD -- render.yaml` is empty) and keeps `plan: free`. Against `main` it differs only by earlier commits on this branch.
  - `docker build` hasn't run here: Docker isn't installed on the owner's laptop. The CI `docker-build` job builds the image on push.
- [x] 8.2 Run `openspec validate deepeval-ai-evaluation --strict`. Read `/admin/evaluation`, the API routes and `/answer` with `TestClient` and the test doubles. Verify that validation passes, and that `/answer`'s response schema in `/openapi.json` is unchanged from `main`.

  Result (2026-12-17): validation passes. The whole `/openapi.json`, `/answer` included, is identical to the one generated at HEAD before this change. That is compared with HEAD rather than `main`, which is behind this branch. The evaluation routes are left out of the schema.

## 9. Real-service checks

- [ ] 9.1 **Manual (owner, about 8 Gemini requests: 1 on `gemini-3.5-flash`, 1 embedding, 6 on `gemini-3.5-flash-lite`).**
  - First, in AI Studio:
    - confirm the key's project has no billing;
    - note the daily and per-minute limits for `gemini-3.5-flash` and `gemini-3.5-flash-lite`;
    - if they differ from the defaults' assumptions, set `EVAL_DAILY_BUDGETS` locally and on Render.
  - Then, with `sql/eval_schema.sql` applied and the defaults seeded, run `python -m app.evaluation --case who-is-kai --reasons --yes` locally with `DD_API_KEY` set.

  Verify that:
  - the run completes;
  - the stored result has faithfulness and contextual recall scores with reasons, and the passages;
  - the run's `requests` match the estimate;
  - Datadog shows one `evaluation_case` trace with the pipeline spans and N judge `llm` spans on `gemini-3.5-flash-lite`;
  - N matches D5's call count (6 with reasons), with no JSON-mode or schema errors in the log;
  - the dashboard shows the run.

  If N differs, adjust the estimate coefficients (task 4.4).
- [ ] 9.2 **Manual (owner, about 35 requests on day 1; then a full run of about 182).**
  - **Day 1, deployed instance** (if `runs_enabled`; otherwise run the same selections from the CLI):
    1. a dry run;
    2. the default `smoke` run from the dashboard, keeping the page open (6 Flash, 23 Flash-Lite);
    3. a second smoke dry run, which must be refused by the Flash budget (6 + 6 > 10) with no model request.
  - **Full run, either of:**
    - from the CLI with `OPENAI_CHAT_MODEL=gemini-3.5-flash-lite` (151 Flash-Lite requests);
    - on the deployed chat model, by tag over several days.

  Verify that:
  - progress updates while the run is active;
  - the summary, history and case detail are filled in;
  - visitors' `/answer` keeps working during the run, possibly extractive;
  - a run started during another is refused;
  - if a quota or budget runs out, the run ends `partial` with the matching "stopped early" reason.
- [ ] 9.3 **Manual (owner, no extra requests).** Calibrate from the full run:
  - review every failed case, and spot-check 5 passed cases against their passages;
  - classify each failure as a hallucination, a retrieval miss, an expected-answer problem or judge noise;
  - adjust thresholds through the environment, or fix expected answers in the JSON, especially for the 4 unanswerable cases (design Risks);
  - decide whether any failure class would have needed answer relevancy or contextual precision. If so, propose enabling it with its cost.

  Record the findings and the chosen thresholds in the PR.
- [ ] 9.4 **Manual (owner, about 35 requests per smoke run; spread over days to fit the Flash budget).**
  - Run the smoke subset twice on the same configuration, on different days, and note the per-metric differences: the run-to-run variance.
  - Run it once with `top_k` 3 instead of 6.
  - Run it once from the CLI with `OPENAI_CHAT_MODEL=gemini-3.5-flash-lite`, to compare chat models (Open Questions).

  Verify that the dashboard's comparison shows the `top_k` and chat-model differences, and that the score deltas against the variance indicate whether quality changed. Record the results in the PR as the Phase 1 baseline.

## Workflow follow-up

- Archive after `add-datadog-agent-observability` and `datadog-rag-evaluation` are archived. This change builds on their wrapper and harness, though its delta modifies neither capability.
- Revise the draft `cloud-vs-local-ai-hermes` (Phase 4), using the update workflow, so its comparison evaluation reuses this change's dataset, DeepEval metrics, judge adapter, daily budgets and `eval_*` storage instead of a separate rubric and question set.
