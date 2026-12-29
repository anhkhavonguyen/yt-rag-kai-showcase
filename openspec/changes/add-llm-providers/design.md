# Design

See proposal.md for motivation and `specs/` for the required behavior. The overview of the whole evolution, including agents and MCP, is in `architecture.md`. This document explains the provider layer, how the lab uses it, and the fallback for visitors.

## Context

### Where the chat model is called today

`ChatService` (`app/services/chat.py`) is the existing Gemini integration. It builds one synchronous client from the settings when it is imported, and `generate_answer(query, context_blocks)` does everything: prompt, request, tracing, token counting and error mapping. `RAGService` calls it in one place.

The evaluation assumes one chat model for the whole application. Its budgets are counted per model name and per Pacific day.

### What OpenRouter offers without credits

Checked on 2026-12-29 through its public model list and documentation:

| Finding | Consequence |
|---|---|
| No free Llama or Qwen model | Both are in the list, but blocked (owner's decision) |
| 50 free requests a day and 20 a minute for the whole account; the day is UTC | One shared budget with its own day |
| `GET /api/v1/key` reports today's used and remaining free requests | The budget can be checked against the real count |
| The documentation doesn't say whether failed requests count | They are counted, to be safe |
| A setting that the host doesn't support is silently ignored, unless `require_parameters` is sent | It is always sent |
| With several hosts, OpenRouter chooses one per request | The host is fixed |
| Free Gemma 4 31B supports tools and JSON replies, but no JSON schema | What a model can do is part of its entry |
| Free models disappear. One listed free model, Nemotron 3 Ultra, had 0% uptime over the last day | A check before every batch |

## Goals / Non-Goals

**Goals:**
- The model becomes a value that can be passed along, while the request to the configured model stays the same byte for byte.
- Visitors get a written answer more often, at no cost and without setup.
- One place that knows model names, and one that talks to OpenRouter.
- A comparison can't cost money, and can't silently compare something else than it says.

**Non-Goals:**
- A general LLM gateway: no load balancing and no caching. The only fallback is the one for visitors (Decision 11).
- Equal settings for all models. Each is compared as it is configured, and the configuration is recorded.
- Moving the judge or the embeddings behind the new interface. The judge has its own rules for quotas and retries, and works.

## Decisions

### 1. Wrap the Gemini integration instead of rewriting it

```
/answer, evaluation            Experiment Lab            python -m app.services.llm
        \                            |                          /
         +------------- RAGService / ChatService --------------+
                                     | model = "default" or a key
                                     v
                     app/services/llm   registry.get_model(key)
                        |                               |
              "default" |                               | any other key
                        v                               v
          ChatService.complete(messages)      OpenAICompatibleProvider
          existing client, settings, span     async client, one per provider
                        |                               |
             Gemini (OPENAI_BASE_URL)             OpenRouter --> host of the model
```

- `generate_answer` is split into `build_messages(...)` and `complete(messages)`. `complete` is the existing code: same client, span and error mapping. It returns a `Generation` instead of only the text.
- `generate_answer(query, blocks, model=...)` sends any other key to the registry. Without `model`, the path is today's. The fallback for visitors calls it again with another key (Decision 11).
- The request of `complete` runs through `asyncio.to_thread`. Today it blocks every other request while Gemini writes, which already caused a 502 once.

`app/services/llm/`:

| File | Content |
|---|---|
| `base.py` | `Generation`, `GenerateOptions`, `ProviderFailure(kind)`, the `ChatModel` protocol with `generate(messages, options)` |
| `catalog.py` | `ModelSpec`, the built-in list, `LLM_MODELS`, availability, prices |
| `openai_compatible.py` | The async client: request, options, retries, failure kinds, span, token counts |
| `openrouter.py` | Host and reasoning options, checks of models and quota |
| `registry.py` | `get_model(key)`: a spec bound to its provider. The fallback list and `visitor_fallback()` (Decision 11) |
| `__main__.py` | The command |

The names `Generation`, `ProviderFailure` and `registry.py` come from `cloud-vs-local-ai-hermes`, so that change can add its two local providers here.

*Alternatives:*
- *Turn Gemini into a provider like the others and delete the code in `ChatService`.* Cleaner on paper, but it changes the request path of every visitor, and the tests that replace its client would need rewriting.
- *LiteLLM or LangChain model classes.* They bring many dependencies for two endpoints that both speak the OpenAI protocol.
- *Change `OPENAI_BASE_URL` to OpenRouter.* It works without code, but moves embeddings, judge and visitors as well, and allows one model at a time.

### 2. Models are data

```python
ModelSpec(
    key="gemma-4-31b", label="Gemma 4 31B (OpenRouter, free)",
    provider="openrouter", model="google/gemma-4-31b-it:free", host="google-ai-studio",
    temperature=None, max_output_tokens=1000, timeout_seconds=60, max_retries=1,
    reasoning="off", json="object", tools=True,
    price={"input": 0.045, "output": 0.075},   # of the paid version, for estimates
)
```

- The built-in list is in `catalog.py`. `LLM_MODELS`, a JSON object in the environment, adds entries or overrides fields. This follows `EVAL_DAILY_BUDGETS` and `EVAL_MODEL_PRICES`.
- `default` is built from the existing settings. It can't be overridden, so there is only one way to change what visitors get.
- `temperature=None` means the application's 0.1.
- An entry names a provider, never an address. A key can therefore only be sent to its own provider.
- Providers are a small table in `catalog.py`: address, name of the key setting, quota rule. It starts with `openrouter` and `google`. Groq would be one more row, one setting and its models.
- `google` uses the existing `OPENAI_BASE_URL` and `OPENAI_API_KEY`, and only when that address is the Gemini API. With OpenAI or another endpoint configured, its models are unavailable, so the key can't reach a wrong provider.
- **Availability** has no switch of its own: `needs_key` without a key, `needs_credits` for an OpenRouter ID without `:free` unless `OPENROUTER_ALLOW_PAID=true`, `other_endpoint` for a `google` model without the Gemini endpoint, otherwise available. Llama and Qwen are "off" through this rule alone.

### 3. Which models start in the list

| Model | Host | Reasoning | Notes on 2026-12-29 |
|---|---|---|---|
| **Gemini 3.5 Flash-Lite** (free tier) | Gemini API, existing key | Provider's default | Tools and JSON schema. 20 seconds, no retry. Already used as the judge |
| **Gemma 4 31B** (free) | Google AI Studio | Off by default | Tools and JSON, no schema. 99.7% uptime over one day |
| **Nemotron 3.5 Super VL** (free) | NVIDIA | Optional, sent as off | Tools and JSON schema. 98.8% uptime |
| Llama 4 Scout | To be fixed when credits exist | None | USD 0.10 in, 0.30 out per million tokens |
| Qwen4 35B A3B | To be fixed when credits exist | On by default, sent as off | USD 0.02 in, 0.15 out |

Other free models that were considered:
- **GLM 5.3:** it always reasons, at least at low effort. Reasoning uses up the 1,000 output tokens and adds latency, and its only free host runs a 4-bit version. It can be added later with a higher token limit.
- **Intellect 4 and Flint 1.1:** they always reason, too.
- **Particle 1:** its weights aren't open.
- **Nemotron 3 Ultra:** OpenRouter reported 0% uptime for it that day.
- **Gemma 4 26B:** works, but says little next to the 31B version.

### 4. What is sent to OpenRouter

Besides messages, temperature and `max_tokens`:

```json
{"provider": {"order": ["google-ai-studio"], "allow_fallbacks": false, "require_parameters": true},
 "reasoning": {"enabled": false}}
```

- One host, no fallback, and an error instead of an ignored setting.
- No list of alternative models, because OpenRouter bills a paid alternative even when the first model was free.
- No optional attribution headers, because they would name the site and the application.

### 5. Failures and retries

| What happens | Kind | Retried |
|---|---|---|
| No key, or HTTP 401 | `not_configured` | No |
| 429 with a wait of up to 60 s | `busy` | Once |
| 429 with a longer wait, or 402 | `quota` | No |
| Time limit reached, or 408 | `timeout` | No: it would double an already long wait |
| 502, 503, connection failed | `unavailable` | Once |
| 404: model or host gone, or excluded by the account's privacy setting | `unavailable` | No |
| Anything else, or no text | `error` | No |

- The wait comes from `Retry-After`, then `X-RateLimit-Reset`, else it is 20 seconds.
- The SDK's own retries are off for this client, so every attempt is seen, traced and counted.
- `default` keeps the SDK's single retry, as today, except for visitors while a fallback is active (Decision 11).
- `ChatUnavailableError` gets a `kind`. `RAGService` handles it as before by returning the passages. The kind is added to the debug data of evaluation outcomes; `/answer` copies only three named fields from there, so its response doesn't change.

### 6. One gate for budget, pace and waiting

An evaluation run must know about every attempt, but the provider layer shouldn't know about evaluation. A small object in a context variable connects them, the way `usage.collect()` already does for tokens:

```
RequestGate
  allow_retry(quota) -> bool    reserves one more request in the run's budget
  pace()                        waits for the run's minimum gap between requests
  waited_ms                     everything spent waiting, subtracted from the latency
```

Without a gate, as in the command, a retry is allowed and nothing is paced. The agents will use the same gate for each of their requests.

*Alternative: retry in the case loop.* It would repeat the embedding and the search for every retry.

### 7. Budgets per quota

- A quota is a name: the model for Gemini, as today, and `openrouter:free` for all free OpenRouter models. `ModelSpec.quota` gives it.
- `RunBudget`, `check_budget` and the counts in `eval_runs.requests` already work with names, so stored runs stay valid. Which model made the requests is in each result's `usage`.
- The default budget is 45 of the 50 requests, which leaves a few for the command.
- A quota also gives its time zone. `requests_since` is called once for the Pacific day and, only when an OpenRouter model is involved, once for the UTC day.
- Pre-flight reads OpenRouter's counter and uses the lower of both remainders. This covers requests from the command and from other applications with the same account.
- A paid model would need its own entry in `EVAL_DAILY_BUDGETS`, or the run is refused. This is the existing rule.
- `EVAL_CHAT_MODEL` (added on 2026-12-29, owner's request) names who answers ordinary runs, so that Flash's 10 requests a day don't block AI Evaluation. It is a key of the model list, checked when a run is planned and not at the start, because an evaluation setting must not take the chat page down. Experiments ignore it: their configurations without a model mean `default`, and a changed setting must not change a started experiment.

### 8. The model in the lab

- `PipelineConfig` and `RunRequest` get `model`, with `default` as the default.
- `Parameter` gets optional `choices` (value, label, available, reason). Validation, the published list and the form follow. The two number parameters stay as they are. The agents' `pipeline` parameter will reuse this.
- `context_only` is `False` for the model, so equal passages don't lead to "no real difference".
- **Planner:** it takes the quota of each configuration instead of one chat model. The scarcest quota decides how many cases fit.
- **Controlled variables:** `chat_model` keeps its meaning, the configured chat model, so stored experiments continue. Experiments with another model also freeze `models`: a readable line per configuration with provider, model ID, host and settings. A run's `config` records the model that really answered.
- **Checks before a batch:** availability, then per OpenRouter model its public endpoint list (does it exist, does the host still offer it, is it still free), then the quota. All are plain reads that cost nothing.
- **Provenance:** the warning about different served models is computed per configured model. Otherwise every model comparison would trigger it.
- **Judge among the compared models:** Flash-Lite's answers and its judge requests count on the same budget, because budgets go by model name. The experiment shows a note, like the one that the AI Evaluation page already has for a run.
- **Costs:** the catalogue's prices are added under `EVAL_MODEL_PRICES`. Free models use their paid version's price, as Gemini's free tier already does here.

**What the comparisons need,** with all four metrics:

| Experiment | Cases | Flash | Flash-Lite | OpenRouter | Judge (with reasons) | Days | Time |
|---|---|---|---|---|---|---|---|
| Flash, Flash-Lite | `smoke` (6) | 6 | 6 | 0 | 80 (124) | 1 | 10 min (15) |
| Template: Flash, Flash-Lite, Gemma, Nemotron | `smoke` (6) | 6 | 6 | 12 | 160 (248) | 1 | 21 min (30) |
| Template: Flash, Flash-Lite, Gemma, Nemotron | All 31 | 31 | 31 | 62 | 836 (1,300) | 4 | 108 min (155) |
| Gemma, Nemotron | All 31 | 0 | 0 | 62 | 418 (650) | 2 | 54 min (77) |

The judge is Flash-Lite too, so its requests and Flash-Lite's answers share 400 a day. Flash's 10 requests a day are the bottleneck, not OpenRouter. Times are the minimum at one request every 6 seconds.

### 9. Reasons

`include_reason` becomes an option of a batch, in the API, the command and the form. DeepEval creates the reason after the score, so the score isn't affected, and batches with and without reasons can be compared. It stays off by default. For the full model comparison it doesn't add a day, so it is worth turning on there.

*Alternative: explain only the failed cases.* DeepEval can do that only by measuring again, which costs the whole metric a second time and may give another score.

### 10. Traces and logs

- `provider_label` learns `openrouter.ai`. Each attempt is one `chat_completion` span with provider, model ID, host, served model, finish reason and tokens.
- The root span gets `model_key` (the model that answered), `provider`, `retries`, `failure` and the tag `fallback`. The "Answer finished" log line gets the model and `fallback` as well.
- The question's text in the log of `/answer` is replaced by its length. The 13 log lines and 3 responses with raw error text get the error type instead, as `chat.py` and `judge.py` already do.

### 11. A fallback for visitors

Reported limits are about 20 requests a day for Flash and 500 for Flash-Lite, each with its own quota. Today a visitor who comes after Flash's quota is used up gets raw passages.

`CHAT_FALLBACK_MODELS` lists model keys in order. The built-in value is `gemini-3.5-flash-lite`; `off` or an empty value turns the fallback off. The owner chose a free default instead of an empty one on 2026-12-29.

```
/answer --> with visitor_fallback(): answer_query(query, top_k)
              embed, search, prepare passages          once
              default           30 s, no retry   --+
              gemini-3.5-flash-lite  20 s        --+-- first text wins
              ... further models, if 40 s haven't passed
              passages                                 as today, if all failed
```

- **Why Flash-Lite:** it is free, needs no new key, and its provider already receives every question for the embedding. It has the largest free quota of the available models.
- **Only the route switches it on.** `python -m evals` and `verify_rag.py` call the same `answer_query` as visitors, and would silently measure another model. `visitor_fallback()` therefore sets a context variable around the route's call. The signature of `answer_query` stays, so callers and test fakes do too.
- **Every failure counts,** because a visitor doesn't care about its kind. A wrong model name would be hidden by the fallback, so each failure is logged and traced with its kind.
- **No waiting.** The installed SDK follows a `Retry-After` of up to 120 seconds, so a visitor may wait two minutes today before getting passages. While a fallback is active, the default model is called with `with_options(max_retries=0)`. The model requests of the default list then take 50 seconds at most.
- **What it brings, with the reported limits:** about 520 written answers a day instead of 20. On a day when evaluation uses its whole budget, about 110 instead of 10.
- **Free models only.** The public chat has no limit per visitor, so a paid fallback could spend money without anyone noticing. It is refused at the start, whatever `OPENROUTER_ALLOW_PAID` says.
- **Not in `render.yaml`:** the built-in value is enough, and a Blueprint sync would overwrite what the owner sets in Render.

Without the Gemini endpoint, as in the existing tests, Flash-Lite is unavailable and skipped, so nothing changes there.

*Alternatives:*
- *An empty list by default.* Visitors would only profit after the owner has compared the models and changed a setting.
- *Gemma as a second default.* It adds up to 45 answers a day, but sends visitors' questions to OpenRouter and its host, and takes requests from the lab. The owner can add `gemma-4-31b` to the list.
- *OpenRouter's own list of alternative models.* All visitors would have to go through OpenRouter, and it bills a paid alternative.
- *Flash-Lite as the first model.* Simpler, but every visitor would get the smaller model, even while Flash is free.
- *Remembering that Flash is used up.* It would save one refused request per question, which is quick, and adds state that can be wrong.

## Risks / Trade-offs

- **[Visitors get a model that hasn't been compared yet]** Flash-Lite is smaller, and the fallback is on from the first deployment. → It only replaces raw passages, never an answer by Flash. Prompt, passages and citation checks are the same. The owner tries it before the deployment, and the comparison decides whether it stays.
- **[Flash-Lite's quota is shared]** Visitors, the judge and later the agents use it. Budgets count only evaluation, so many visitors could make the judge fail. → A run that meets the limit stops as `partial` and can be continued the next day. The evaluation budget can be lowered.
- **[More load can be caused from outside]** `/answer` has no limit per visitor, and one question can now use two requests. → Everything stays free, and at worst visitors get passages, as today.
- **[Flash-Lite judges its own answers in the comparison]** → The experiment says so. The rule-based checks don't depend on the judge, and the owner reads some answers.
- **[Free models are unreliable]** They can be slow, overloaded or withdrawn. → Checks before a batch, one retry, and pending cases that the next batch picks up. A withdrawn model ends an experiment; the stored results stay readable.
- **[The comparison isn't between equals]** Gemini Flash is used as it is today, including any reasoning it does by default, while the open models have reasoning turned off. → The settings are recorded and shown. The result answers "which configured model serves MeetKai better", not "which model is better".
- **[The judge is a Gemini model]** It may prefer the style of Gemini or Gemma, both from Google. → The judge is the same for all, and the owner should read a few answers side by side before drawing a conclusion. The lab already shows them.
- **[31 cases are few]** Small differences are noise. → The lab's existing margins and "no clear difference" verdict apply.
- **[Free hosts may keep or train on prompts]** → Only evaluation questions and public profile passages are sent, unless the owner lists an OpenRouter model as a fallback for visitors. The account's privacy setting may have to allow such hosts. The guide explains both.
- **[Gemma's free host is Google]** It may share limits with other users of OpenRouter, which shows as HTTP 429. → Handled as `busy`.
- **[Two code paths for chat]** The wrapped client and the new one. → Both return the same `Generation`, and a shared test runs the same cases against both.
- **[A model ID can change behind the scenes]** → The served model is recorded for each request, and a change gives a warning.

## Migration Plan

1. Try the fallback locally once, then merge and deploy without a new key. Visitors get Flash-Lite when Flash fails, and the log lines change. Nothing else does.
2. Create an OpenRouter account and key, without buying credits. Set a spending limit on the key as well.
3. Put the key into the local `.env`, run the check, and try each model once.
4. Run the template on `smoke` from the laptop, then on all cases.
5. Decide with the results whether Flash-Lite stays the fallback.
6. Add the key in Render only if batches should be started from the page.

**Rollback:** set `CHAT_FALLBACK_MODELS=off` and remove the key, and the application behaves as before. After redeploying an older version, experiments that use `model` can't continue there and should be archived first. No data has to be removed.

## Open Questions

- Does the existing Gemini key reach Gemma 4 directly? Google's pricing page lists it as free on the Gemini API. If so, a list entry on the existing endpoint would avoid OpenRouter's 50 requests a day, and would be a good second fallback for visitors, because no further company would see their questions. The model ID and the quota are unverified. One request in the owner's checks answers it.
- What are the real daily limits in the owner's AI Studio? They change `EVAL_DAILY_BUDGETS`, and how much the fallback brings.
