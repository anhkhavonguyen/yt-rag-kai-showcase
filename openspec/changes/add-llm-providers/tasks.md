# Tasks

**Rules for every task:**
- Everything stays free. No credits are bought, and `render.yaml` keeps `plan: free`.
- No task calls Gemini, OpenRouter, Supabase or Datadog while implementing. Tests use fakes, and sockets stay blocked.
- Existing tests keep passing with their assertions unchanged.
- Group 7 needs real services. Its tasks are marked **manual (owner)**, with their request cost.
- "D<n>" means Decision n in design.md.

## 1. Provider layer

- [x] 1.1 Add `app/services/llm/base.py` with `Generation`, `GenerateOptions`, `ProviderFailure` and its six kinds, the `ChatModel` protocol and `RequestGate` (D1, D5, D6). Verify in `tests/test_llm_base.py` that a failure's text contains only its kind, error type and status, and that without a gate a retry is allowed and nothing waits.
- [x] 1.2 Add `app/services/llm/catalog.py` with `ModelSpec`, the providers, the built-in models of D3 and availability. Add the settings `OPENROUTER_API_KEY`, `OPENROUTER_ALLOW_PAID` and `LLM_MODELS` to `app/core/config.py` and `.env.example`. Verify in `tests/test_llm_catalog.py` that:
  - `default` follows the existing settings and can't be overridden;
  - Flash-Lite is available with the Gemini endpoint only, and counts on the same quota as the judge;
  - router and "latest" IDs, unknown providers, unknown fields and addresses are refused, naming the entry;
  - Llama and Qwen are `needs_credits`, everything on OpenRouter is `needs_key` without a key, and the free models are available with one.
- [x] 1.3 Split `ChatService.generate_answer` into `build_messages` and `complete`, which returns a `Generation` and runs its request in a thread. Give `ChatUnavailableError` a `kind` (D1, D5). Verify that `tests/test_chat_service.py`, `test_usage.py` and `test_provider_config.py` pass unchanged, and in new tests that:
  - the messages for a fixed input are identical to today's;
  - another coroutine makes progress while a slow fake request runs;
  - span and token counts are recorded as before.

## 2. OpenRouter

- [x] 2.1 Add `app/services/llm/openai_compatible.py`: async client, options by capability, failure kinds, one polite retry, one span and one usage record per attempt (D4 to D6). Block its real client in `tests/conftest.py`. Verify in `tests/test_llm_openai_compatible.py` with a table of every row of D5, and that:
  - waits come from `Retry-After`, then the reset time, then 20 seconds, and more than 60 seconds means `quota`;
  - the waiting is reported to the gate, and a gate without budget prevents the retry;
  - JSON schema, plain JSON and tools follow the entry, and a reply that doesn't fit the schema is an `error`;
  - reasoning that uses up all output tokens is an `error`;
  - provider text, key and question appear in no log line.
- [x] 2.2 Add `app/services/llm/openrouter.py`: host, `allow_fallbacks: false`, `require_parameters: true` and reasoning in every request, plus the checks for models and quota (D4, D8). Verify in `tests/test_llm_openrouter.py` the exact request body for Gemma and Nemotron, that no attribution header and no alternative model is sent, and the answers of the checks for a found, a missing and a no longer free model and for an unreachable service.
- [x] 2.3 Add `registry.get_model(key)` and the `model` argument of `generate_answer`. Verify with the same test cases against `default` and an OpenRouter model that both give the same `Generation` fields and failure behavior, and that an unavailable model causes no request.
- [x] 2.4 Add the command `python -m app.services.llm` with `list`, `list --check` and `ask MODEL "question" [--yes]`. Verify in `tests/test_llm_cli.py` the output, that `list` and `--check` make no model request, that declining makes none either, and that no part of the key is printed.
- [x] 2.5 Document models and OpenRouter in the README: what a gateway is, the table of models, how to add one, the failure kinds and the command. Verify that the documented entry is the one used in a test of 1.2.

## 3. Answering with a chosen model

- [x] 3.1 Add `model` to `PipelineConfig` and use it in `RAGService._answer`. Add the failure kind and the number of attempts to the debug data of the outcome. Verify in `tests/test_rag_passages.py` that the passages are the same for every model, and in `tests/test_api.py` that `/answer` ignores a `model` field and returns exactly its present fields.
- [x] 3.2 Add the fallback for visitors (D11): the setting `CHAT_FALLBACK_MODELS` in `app/core/config.py` and `.env.example`, built-in value `gemini-3.5-flash-lite`, `off` or empty for none; `visitor_fallback()` in `registry.py`, used only around the call in `/answer`; and the loop in `RAGService._answer`. Verify in `tests/test_visitor_fallback.py`, with a fake clock, every scenario of the seven requirements from "Visitors get the configured chat model first" to "The fallback is for visitors only", and that:
  - the default model and the fallback get identical messages, and embedding and search run once;
  - the default model's client is called without retries while a fallback is active, and with today's retries when it is off;
  - `answer_with_passages`, `python -m evals` and `verify_rag.py` never ask a fallback model;
  - the existing tests of `/answer`, the RAG service and the chat service pass unchanged.
- [x] 3.3 Document the fallback in the README: what visitors get and when, how to change the list or turn it off, and the privacy note for OpenRouter models. Correct the README's two statements that judging never uses up visitors' quota, because the fallback shares Flash-Lite's. Verify that the documented default equals the setting's.

## 4. Evaluation

- [x] 4.1 Introduce quotas (D7): names, time zones and the default budget of 45 for `openrouter:free`. Use them in `RunBudget`, `check_budget`, the estimate, pre-flight and the budget display. Verify in `tests/test_evaluation_scoring.py` and `test_evaluation_runner.py` that two free models share a budget, that at 02:00 UTC only OpenRouter's is full again, and that ordinary runs have the same estimate as before.
- [x] 4.2 Check OpenRouter's own count in pre-flight. Verify the two scenarios of "OpenRouter's own count is respected", and that nothing is read when no OpenRouter model is involved.
- [x] 4.3 Put a `RequestGate` around each case, and stop the run on `quota`. Verify every scenario about attempts, used-up quotas and waiting in `specs/ai-evaluation/spec.md` with a fake clock.
- [x] 4.4 Record provider, model ID, host and settings in the run's `config`, and the failure kind in a case's reason. Show them on `static/admin-evaluation.html`. Verify with stored runs from before this change that the page and the API still show them.

## 5. AI Experiment Lab

- [x] 5.1 Give `Parameter` optional choices and add the model parameter, its validation and the template (D8). Accept text values in `ExperimentConfiguration`. Verify in `tests/test_experiment_definition.py` an unknown and an unavailable model, stored configurations without a model, the template with four models, with the two Gemini models and with too few, and that the two number parameters behave as before.
- [x] 5.2 Plan batches with a quota per configuration. Verify in `tests/test_experiment_planner.py` the scenarios "Two quotas" and "Compared model is also the judge", the requests and days of the table in D8, and that the existing planner tests pass unchanged.
- [x] 5.3 Freeze `models`, and check the models before a batch. Verify in `tests/test_experiment_runner.py` that a changed entry refuses a batch by name, that a withdrawn model refuses it without any request, and that an experiment frozen before this change continues.
- [x] 5.4 Add the option for reasons to the API, the command (`--reasons`) and the plan. Verify 165 instead of 105 judge requests for the scenario "Batch with reasons", and that the reasons are stored.
- [x] 5.5 Adapt costs, provenance and the run list in `comparison.py` and `report.py`. Verify in `tests/test_experiment_comparison.py` list prices for free models, no warning when each configuration has its own model, and a warning when one configuration had two.
- [x] 5.6 On `static/admin-experiments.html`: lists for named choices, disabled choices with their reason, each quota with its reset time, the option for reasons, failed cases per configuration, provider and model in the comparison, and the note when the judge is one of the compared models. Verify in `tests/test_experiments_page.py`, and by opening the page locally with stored fake data.
- [x] 5.7 Document the model comparison in the README: how to set it up, requests and days, and how to read it, including the limits named in design.md. Verify that the figures equal the planner's.

## 6. Traces, logs, deployment and integration

- [x] 6.1 Add the `openrouter` label, the span fields and the root span's `model_key`, `provider`, `retries`, `failure` and `fallback` (D10). Verify in `tests/test_observability_pipeline.py` the spans of a success after a retry, of a timeout and of a fallback answer, and that nothing of the question appears with text capture off.
- [x] 6.2 Remove the question from the log of `/answer`, and raw error text from the 13 log lines and 3 responses in `app/main.py`, `app/core/database.py`, `app/services/embedding.py` and `rag.py`. Verify with a test that makes each of them fail with a marked secret text and finds it in neither log nor response.
- [x] 6.3 Add `OPENROUTER_API_KEY` with `sync: false` to `render.yaml`, and `httpx` to `requirements.txt`. Document the setup and the fallback in `DEPLOYMENT.md` as `specs/deployment/spec.md` requires, including that Render doesn't ask for new secrets of an existing service. Verify that the app starts and answers without the new settings, that the Blueprint's Gemini settings alone activate the default fallback, and that `pip install --dry-run -r requirements.txt` installs nothing.
- [x] 6.4 Run a two-model batch end to end with fakes through the lab's API, then `ruff check .` and the full `pytest` suite. Verify stored results, budgets and spans together, that no earlier test was removed or weakened, and that CI's `docker-build` job passes in the pull request.
- [x] 6.5 Let `EVAL_CHAT_MODEL` name the model that answers ordinary evaluation runs (D7), show it in the confirmation of the page and in the command, and document it. Verify that a run with Nemotron counts toward OpenRouter's budget while Flash's is used up, that visitors, the judge and experiments are unaffected, and that a wrong key refuses the run but not the start.

## 7. Checks on real services

- [ ] 7.1 **Manual (owner, no model requests).** Create the OpenRouter account and key as the guide says, and put the key into the local `.env`. Run `python -m app.services.llm list --check`. Verify that Gemma and Nemotron are found and free, and that today's count is shown.
- [ ] 7.2 **Manual (owner, 4 requests: 1 Flash, 1 Flash-Lite and 2 OpenRouter, plus 4 embeddings; retries can add up to 3).** Ask "What can Kai do?" with each of the four models. Verify that:
  - each answer cites passages and names the served model;
  - Gemma and Nemotron report no reasoning beyond their answer, by comparing output tokens with the length of the text;
  - the count of `--check` rose by the number of attempts;
  - if a model is refused with 404, the account's privacy setting is the reason, and the owner decides whether to allow it.
- [ ] 7.3 **Manual (owner, 1 Flash-Lite request, 1 refused request and 1 embedding; needs no OpenRouter key).** Start the app locally with `OPENAI_CHAT_MODEL=no-such-model`, and ask "What can Kai do?" on the chat page. Verify that a written answer with citations appears, that it reads well enough for visitors, and that the log names the failed model and `gemini-3.5-flash-lite` as the fallback. If it doesn't read well enough, deploy with `CHAT_FALLBACK_MODELS=off`.
- [ ] 7.4 **Manual (owner, 1 request).** Try Gemma 4 with the existing Gemini key through a temporary list entry. Record the result in design.md, "Open Questions".
- [ ] 7.5 **Manual (owner, 1 Flash request and 1 embedding).** Deploy without a new key, and ask one question on the page. Verify that chat works as before, that the start of Render's log names the active fallback, and that the log shows neither a question nor an error text.
- [ ] 7.6 **Manual (owner, about 21 minutes: 6 Flash, 12 OpenRouter, 166 Flash-Lite of which 160 as judge, 24 embeddings).** Run the template on `smoke` from the laptop. Verify that every case is evaluated or has a failure kind, that the traces in Datadog can be grouped by model, and that budgets and OpenRouter's count agree.
- [ ] 7.7 **Manual (owner, over 4 days, about 2.6 hours in total with reasons: 31 Flash, 62 OpenRouter, 1,331 Flash-Lite of which 1,300 as judge, 124 embeddings).** Run it on all 31 cases, after `deepeval-ai-evaluation` 2.3 and 9.1 to 9.3. Read at least five cases side by side, and record the conclusion on the experiment's page. Decide whether Flash-Lite stays the fallback for visitors.

## Workflow follow-up

- Build this change before `agentic-rag-langgraph-mcp`, which uses the provider layer, the gate and the named choices.
- When `cloud-vs-local-ai-hermes` is built, add its local providers to this list, drop its tasks 6.1 and 6.2 as far as they are done here, and reword its requirement of exactly three providers.
- Archive the changes this one builds on first (`add-datadog-agent-observability`, `deploy-render-with-gemini`, `deepeval-ai-evaluation`, `ai-experiment-lab`), so that its deltas have specs to add to. Merge "Model names are configurable" with "The configured chat model is the default" then.
