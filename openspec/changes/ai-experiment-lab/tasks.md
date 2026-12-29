# Tasks

**Rules for every task:**
- Everything stays on free plans. `render.yaml` keeps `plan: free`, and no dependency is added.
- No task calls Gemini, Supabase or Datadog while implementing. Tests use the fakes in `tests/conftest.py`.
- Existing tests keep passing with their assertions unchanged. Only the edits named in a task are allowed.
- Group 8 needs real services. Its tasks are marked **manual (owner)**, with their request cost.
- "D<n>" means Decision n in design.md.

## 1. Pipeline parameters and usage

- [x] 1.1 Add `app/services/pipeline_config.py` with the frozen `PipelineConfig(top_k=6, max_context_blocks=4)`, and use it in `app/services/rag.py` (D2). `_prepare_context` takes the limit, defaulting to 4. `answer_with_passages` takes `config`. `answer_query` always uses the default limit. Verify with new tests in `tests/test_rag_passages.py`:
  - over 10 one-chunk documents, limits 4, 6 and 8 with the same `top_k` give 4, 6 and 8 passages;
  - `top_k` 8 without a config still gives 4;
  - `answer_query` gives at most 4 passages for `top_k` 20;
  - `tests/test_rag_service.py` and `tests/test_api.py` pass unchanged.
- [x] 1.2 Add `app/core/usage.py` with `collect()` and `record()` (D6), and call `record` in `chat.py`, `embedding.py` and `judge.py`. Verify with `tests/test_usage.py`:
  - with no collector active, nothing is recorded and no error is raised;
  - 1,200 prompt, 150 completion and 1,650 total tokens record 450 output tokens;
  - missing or malformed usage is recorded as missing, and never raises;
  - the served model is recorded next to the configured one;
  - requests made in tasks started inside `collect()` are counted.
- [x] 1.3 Extend `tests/test_deepeval_contract.py`: with the real metrics and a scripted judge client, every judge request of a four-metric case reaches the collector (7 for an answerable case, 5 for an unanswerable one). Verify that the test passes with sockets blocked.

## 2. Storage

- [x] 2.1 Write `sql/experiment_schema.sql` as in D5, with instructions and verification queries in the style of `sql/eval_schema.sql`. Verify with `tests/test_experiment_schema_sql.py`:
  - it creates one table and one index, and adds the four nullable columns, each with `IF NOT EXISTS`;
  - row level security is on, with no policies;
  - it contains no `DROP`, `DELETE` or `TRUNCATE`, and never mentions `rag_chunks`.
- [x] 2.2 Extend `EvaluationStore` and `FakeEvaluationStore` (D5). `ready()` also detects the new columns. `add_result` leaves out `usage` when they're missing. `list_runs` leaves out experiment runs when they exist. Verify in `tests/test_evaluation_store.py`:
  - without the columns, ordinary runs and results are stored as before, and `list_runs` sends no experiment filter;
  - with them, `usage` is stored and experiment runs are left out of the list;
  - `requests_since` and `active_run` still include experiment runs.
- [x] 2.3 Add `app/experiments/store.py` (`ExperimentStore`), and a fake in `tests/conftest.py`: `ready`, create, list, get, update, delete, the runs of an experiment, and the results of runs, read in pages. Verify with `tests/test_experiment_store.py` that paging passes 1,000 rows, that results come back without `passages` text unless asked for, and that no call touches `rag_chunks`.
- [x] 2.4 Add the script to `DEPLOYMENT.md`, section 7: when to run it, and what works before it is run. Verify that the text matches the behavior tested in 2.2.

## 3. Runner and manager

- [x] 3.1 Extend `RunRequest`, `preflight`, `PreparedRun` and `_evaluate_case` in `app/evaluation/runner.py` (D3), storing `usage` with each result. Let the three test doubles named in the design accept the new keyword. Verify in `tests/test_evaluation_runner.py`:
  - a request with no new fields gives the same row and results as before, plus `max_context_blocks: 4` in `config` and `usage` in the results;
  - an experiment request uses its own metrics, thresholds and limits, and its row carries the three link columns;
  - the estimate and budget check follow the request's metrics: 7 judge requests for an answerable case with four metrics;
  - traces of an experiment run are tagged with the experiment and configuration.
- [x] 3.2 Let `EvaluationManager` run a sequence of runs under its existing lock and task. Verify in `tests/test_evaluation_manager.py`:
  - a sequence blocks an ordinary run, and the reverse;
  - shutdown during the second run marks that run `interrupted` and starts no third;
  - the existing manager tests pass.

## 4. Experiment logic

- [x] 4.1 Add `app/experiments/parameters.py` (registry, "Retrieval optimization" template) and `definition.py` (validation). Verify with `tests/test_experiment_definition.py`:
  - an unknown parameter, a value out of range, 1 or 6 configurations, a duplicate key, a missing baseline, and metrics without faithfulness are each refused with a message naming the problem;
  - identical configurations are refused, naming both;
  - `top_k` 4, 6 and 8 with context limit 4 gives the warning, and the template gives none;
  - an omitted parameter gets its production default.
- [x] 4.2 Add `app/experiments/planner.py` (D4). Verify with `tests/test_experiment_planner.py`:
  - 10 chat requests left gives 3 cases for 3 configurations, 4 left gives 1, and 2 left is refused with the reset time;
  - a case only A has completed comes first, planned for B and C only;
  - `not_evaluated` and `error` results stay pending, and `evaluated` ones never repeat;
  - the judge budget and the owner's cap limit the batch too;
  - the order of configurations rotates with the batch number;
  - simulated days complete `smoke` in 2 batches and all 31 cases in 11.
- [x] 4.3 Add `app/experiments/comparison.py` (D8) and the `EVAL_MODEL_PRICES` setting (D6), documented in `.env.example`. Verify with `tests/test_experiment_comparison.py`:
  - means cover common cases only;
  - changes just below, at and above 0.05 and 0.10 are classified correctly, without floating-point surprises;
  - each verdict is reached, and the first rule that applies wins;
  - identical passages in every case give "no real difference";
  - the leading configuration, and the tie broken by tokens;
  - missing tokens are never counted as zero, and a missing price is named;
  - answer cost excludes judge cost, checked against a hand-calculated example;
  - warnings for differing commits, triggers and served models.
- [x] 4.4 Add `app/experiments/runner.py`: freeze and check controlled variables (D7), run the batch, update the status. Verify with `tests/test_experiment_runner.py`, using the real pipeline on fakes and `FakeBackend`:
  - a batch of 3 cases and 3 configurations stores 3 linked runs of 3 cases;
  - A, B and C give the model 4, 6 and 8 passages;
  - each controlled variable, when changed, blocks the next batch by name before any model request;
  - thresholds changed in settings don't affect a started experiment;
  - a rate-limited judge in B's run stops the batch before C, and the next batch completes B and C for those cases first;
  - after an interruption, only pending pairs run;
  - the last batch marks the experiment `completed`, and another is refused.

## 5. API

- [x] 5.1 Add request models to `app/models/requests.py`, the router in `app/experiments/routes.py` (D9), and mount it in `app/main.py`. Verify with `tests/test_experiments_api.py`:
  - access: 401 for visitors, 403 in production without `SEED_TOKEN`, and changes with a session cookie only from this site;
  - create, edit and delete a draft; after the first batch, 409 for a configuration change or a delete;
  - 400 names the field and never echoes the input; 404 for unknown experiments and cases;
  - a dry run returns the plan and creates nothing, a start returns 202, and an active run, a finished experiment or a used-up budget returns 409;
  - 503 names the script when storage is missing, and the CLI when DeepEval is;
  - the detail response holds no passage or answer text, and the case response holds it for every configuration;
  - `import app.main` still doesn't import DeepEval, and `/answer`'s OpenAPI schema is unchanged.
- [x] 5.2 Add a README section, "AI Experiment Lab": what an experiment is, controlled variables, batches and resuming, comparison rules and verdicts, cost estimates, the request cost of Experiment 001, and why `top_k` alone changes nothing. Verify that every number in it matches the constants and estimates in the code.

## 6. Command line

- [x] 6.1 Add `app/experiments/__main__.py` with `list`, `show` and `run` (D11), and document it in the README section. Verify with `tests/test_experiments_cli.py`: exit codes 0, 1 and 2; nothing runs without confirmation or `--yes`; `--max-cases`; missing settings are named without their values; Ctrl-C marks the run interrupted and leaves the experiment resumable.

## 7. "AI Experiment Lab" page

- [x] 7.1 Add `static/admin-common.js`, `static/admin-experiments.html` with history, the create and edit form, the template picker and the configuration editor (D10), the `/admin/experiments` route, and navigation links in both existing admin pages. Verify with `tests/test_experiments_page.py`, following `tests/test_evaluation_page.py`: sign-in redirect, never cached, theme colors only, nothing loaded from other sites, no `innerHTML` in either file, and links among the three pages.
- [x] 7.2 Add the selected experiment: progress, "Continue" with its estimate and confirmation, controlled variables, warnings, metric comparison with verdicts, performance and cost, runs, and conclusion. Verify with page tests for the section IDs, a word next to every colored change, the "estimates at list prices" note, and the CLI command shown when the server can't run batches.
- [x] 7.3 Add the case list with its filters and the side-by-side case view. Verify in a browser against fake data (local app, fake stores, no model calls) at desktop and phone widths: create from the template, view a finished experiment, filter deteriorated cases, open one, use the keyboard only, and see no console errors. Save screenshots for the pull request.

## 8. Integration and real-service checks

- [ ] 8.1 Run `ruff check .`, the full `pytest` suite and `docker build -t yt-rag:ci .`. Verify that all pass, that no earlier test was removed or weakened, and that `render.yaml` and `requirements.txt` are unchanged.
  - 2026-12-28: everything but the Docker build is done (1,128 passed, 1 skipped, ruff clean, both files unchanged). Docker isn't installed on this machine; CI's `docker-build` job runs the build on the pull request. Tick this when it passes.
- [ ] 8.2 **Manual (owner, no model requests).** Deploy, and run an ordinary evaluation dry run before `sql/experiment_schema.sql` is applied. Then apply the script and open the lab. Verify that AI Evaluation works in both states, that the lab names the script before and loads after, and that the anon key reads nothing from `experiments`.
- [ ] 8.3 **Manual (owner, about 27 requests: 3 chat, 3 embedding, 21 judge).** Create a one-case experiment from the template for an answerable case, and run its batch. Verify that:
  - A, B and C gave the model 4, 6 and 8 passages. If B or C gave fewer, check the vector index before going on (design, Risks);
  - the served model, reasoning tokens and embedding tokens are reported, or shown as not reported;
  - tokens agree with Datadog's spans, if tracing is on.
- [ ] 8.4 **Manual (owner, 156 requests over 2 days: 18 chat, 18 embedding, 120 judge).** Run the template on `smoke`. Verify that the second day continues where the first stopped, that no case is evaluated twice under one configuration, and that every verdict reads "not enough data".
- [ ] 8.5 **Manual (owner, 813 requests over about 11 days: 93 chat, 93 embedding, 627 judge).** Run Experiment 001 on all 31 cases, after `deepeval-ai-evaluation` 2.3 and 9.1 to 9.3 are done. Adjust the margins in `comparison.py` first if calibration shows more noise than they allow. Verify that the experiment is `completed`, and record the conclusion on its page.

## Workflow follow-up

- Archive `deepeval-ai-evaluation` before this change, because this change adds requirements to its `ai-evaluation` capability.
- If Experiment 001 finds a better configuration, propose the production change separately.
- Consider moving `admin-evaluation.html` onto `admin-common.js`.
