# Proposal

## Why

AI Evaluation can score one configuration and compare two runs by hand. It can't answer "which configuration is better?": nothing groups runs that belong to one question, keeps the other settings constant, or shows quality next to latency and cost. The AI Experiment Lab adds that, starting with Experiment 001, which asks how many passages the model should be given.

Two facts found while planning shape this change:

- **Changing `top_k` alone changes nothing today.** The pipeline keeps one chunk per document and gives the model at most 4 passages, whatever `top_k` is. The knowledge base is 10 documents of one chunk each. So `top_k` 4, 6 and 8 give the model the same 4 passages: identical in 1,000 of 1,000 simulated rankings. As first described, Experiment 001 would measure only model noise.
- **The free quota is smaller than the experiment.** The chat model's default evaluation budget is 10 requests a day. Three configurations need 18 for the 6 `smoke` cases and 93 for all 31. An experiment therefore has to run in small batches over several days.

## What Changes

- **Experiments group existing evaluation runs.** An experiment has a name, a hypothesis, a set of cases, metrics, and 2 to 5 configurations, one of them the baseline. Each batch of each configuration is an ordinary evaluation run, made by the existing runner and stored in the existing tables. No second evaluation engine or result store.
- **Experiment 001 varies how many passages reach the model.** Each configuration sets `top_k` and a new parameter, the context limit, to the same number: 4, 6 or 8. It is offered as a template in the create form. Visitors' answers keep the limit of 4.
- **Everything else is held constant, and checked.** The first batch freezes the chat, judge and embedding models, temperature, prompt, dataset version, knowledge base, metrics and thresholds. A later batch is refused if any of them changed, naming what changed. The model the provider actually served is recorded too, because Google now routes `gemini-3.5-flash` to `gemini-3.6-flash`.
- **Small, sequential, resumable batches.** Each batch takes as many cases as today's budgets allow and runs every configuration on those same cases. "Continue" picks up what is missing, on any later day. Cases already evaluated are never paid for again.
- **All four metrics for experiments**: faithfulness, contextual recall, answer relevancy and contextual precision. Ordinary evaluations keep their two defaults.
- **Latency, tokens and estimated cost.** Each case records token use per model. Cost is estimated from configurable list prices. The cost of answering is shown apart from the cost of judging. The free tier itself still charges nothing.
- **Comparison that resists over-reading.** Metrics are compared only over cases every configuration has completed. The page shows improvements, regressions and the individual cases that changed. It gives each candidate a verdict from fixed rules, including "no clear difference" and "not enough data". It warns when two configurations gave the model identical passages.
- **New admin section, "AI Experiment Lab"** (`/admin/experiments`), in the existing green theme: history, create form with a configuration editor, comparison, case analysis, and performance and cost.
- **CLI**: `python -m app.experiments` lists, runs and shows experiments, for unattended batches or when the server can't run evaluations.

Out of scope:
- Running the prompt, chunking, model, hybrid-search and reranking experiments. The design says where each will plug in.
- Applying a winning configuration to production automatically. The owner decides, as a separate change.
- Scheduled runs, parallel runs, any paid plan or new hosted service.
- Statistical significance tests. The dataset is too small for them to mean much.
- Changing the configured chat model.

## Capabilities

### New Capabilities
- `ai-experiments`: comparing pipeline configurations under controlled conditions. Covers defining and managing experiments, controlled variables, resumable batches within daily budgets, like-for-like comparison and verdicts, latency, token and cost reporting, the admin API and page, and the CLI.

### Modified Capabilities
- `ai-evaluation`: runs record token use and the served model per case; a run can belong to an experiment, with that experiment's metrics, thresholds and context limit; experiment runs stay out of the evaluation history. This capability comes from `deepeval-ai-evaluation`, which is not archived yet, so the delta only adds requirements. Archive that change first.

## Impact

- **Code:**
  - new `app/experiments/` package and `static/admin-experiments.html`;
  - `app/evaluation/`: runner, store and manager extended; metrics, judge rules, scoring and dataset reused;
  - `app/services/rag.py`: the context limit becomes a parameter, defaulting to today's 4;
  - `app/services/chat.py`, `app/services/embedding.py`, `app/evaluation/judge.py`: report token use to a collector that is inactive outside evaluation;
  - `app/core/config.py`: list prices; `app/main.py`: the page and router; navigation links in both admin pages.
- **APIs:** new admin-only routes under `/admin/api/experiments`. `/answer`, `/seed` and the existing evaluation routes keep their contracts.
- **Database:** a new script, `sql/experiment_schema.sql`: one new table, `experiments`, and nullable columns on `eval_runs` and `eval_results`. Until it is run, chat and AI Evaluation work as before, and only the lab is unavailable.
- **Dependencies:** none added.
- **Gemini quota for Experiment 001**, at the default budgets:

  | Cases | Chat | Embedding | Judge | Days at 10 chat requests a day |
  |---|---|---|---|---|
  | `smoke` (6) | 18 | 18 | 120 | 2 |
  | All (31) | 93 | 93 | 627 | 11 |

- **Depends on open work in `deepeval-ai-evaluation`:**
  - 1.2 decides whether the Render instance can run batches at all, or only the CLI can;
  - 2.3 (owner review of the expected answers) and 9.1 to 9.3 (first real runs and calibration) decide how far any experiment's scores can be trusted.
- **Related draft:** `cloud-vs-local-ai-hermes` also plans a model comparison and changes `rag.py` and `chat.py`. Whichever lands second must rebase; its model comparison could later be an experiment here.
