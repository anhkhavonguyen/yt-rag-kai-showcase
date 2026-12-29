# Proposal

## Why

Every MeetKai answer comes from one model, Gemini Flash, and nothing shows whether another model would answer better, faster or more cheaply. When Flash's small free quota is used up, visitors get raw passages instead of an answer. The owner wants to compare models with the existing evaluation, starting with free open-weight models on OpenRouter, and wants the planned agents to work with any of them.

This is Phase 1 of the five-phase plan in `architecture.md`, together with the model part of Phases 4 and 5. The agents and the MCP server follow in the change `agentic-rag-langgraph-mcp`.

## What Changes

- **One interface for chat models.** The existing Gemini integration is wrapped, not rewritten, and stays the first model that is asked for visitors.
- **A free fallback for visitors, on by default.** When Gemini Flash can't answer, Gemini 3.5 Flash-Lite is asked with the same prompt and passages. It is free, uses the existing key and has a quota of its own, reported at about 500 requests a day next to Flash's 20. The owner can change the list with one setting, or turn it off. Only free models are accepted.
- **OpenRouter as the first additional provider.** OpenRouter is a gateway: it forwards a request to a host that runs the chosen model. It is used through its OpenAI-compatible API, with explicit model IDs and a fixed host.
- **One list of models.** Each entry names the provider, the exact model ID, its settings (temperature, answer length, time limit, reasoning), what it can do, and its list price. Nothing else in the application names a model.
- **Only free models can be used.** The owner chose this on 2026-12-29. The list starts with:

  | Model | Usable now | Why |
  |---|---|---|
  | Gemini 3.5 Flash | Yes, the baseline | Today's model |
  | Gemini 3.5 Flash-Lite | Yes, free | The default fallback for visitors; works with the existing key |
  | Gemma 4 31B | Yes, free | Requested |
  | Nemotron 3.5 Super VL | Yes, free | The second free open-weight model; the reasons are in design.md |
  | Llama 4 Scout, Qwen4 35B | Not without credits | OpenRouter had no free Llama or Qwen model on 2026-12-29 |

- **Models can be compared in the AI Experiment Lab.** The model becomes a parameter of a configuration, next to top_k and the context limit. The 31 cases, metrics, thresholds, judge and verdicts stay as they are. A template compares the four usable models.
- **Free quotas are respected.** OpenRouter allows 50 free requests a day for the whole account, counted per UTC day. The lab plans batches with that limit and checks OpenRouter's own counter before it starts.
- **Reasons for scores.** A batch can ask the judge to explain its scores, for one more judge request per metric. A case without an answer says which kind of failure caused it.
- **Traces and logs.** Traces name the real provider and model of every request, and count retries. The inspection found one existing log line with visitors' questions, and 13 log lines and 3 API responses that can contain raw error text; they are cleaned up.

Out of scope:
- Another first model for the public chat, or another model for the embeddings or the judge.
- Switching models automatically anywhere else than in the public chat. An evaluation or experiment must be answered by the model it names.
- Limits on how many questions one visitor can ask. `/answer` has none today either.
- Groq or any other provider. Adding an OpenAI-compatible one later takes a list entry and a key.
- Streaming, and buying credits.

## Capabilities

### New Capabilities
- `chat-models`: which models can write answers and how they are called. Covers the model list, availability, protection against cost, settings per model, failures and retries, the fallback for visitors, and the command to try a model.

### Modified Capabilities

`openspec/specs/` is still empty, because no earlier change has been archived. These capabilities come from changes that are still open, so their deltas only add requirements.

- `model-provider` (from `deploy-render-with-gemini`): the configured chat model becomes the first choice instead of the only one. Its requirement "Model names are configurable" says "for every request", which this change narrows to requests that don't choose a model, and to the first attempt for visitors.
- `ai-experiments` (from `ai-experiment-lab`): the model as a parameter, its budgets, its controlled variables, and reasons.
- `ai-evaluation` (from `deepeval-ai-evaluation`): the provider and model recorded with each run, and quotas shared by an account.
- `observability` (from `add-datadog-agent-observability`): provider, model, retries and fallbacks in traces, and what logs may contain.
- `deployment` (from `deploy-render-with-gemini`): one optional secret, and a fallback that needs no setup.

## Impact

- **New code:** `app/services/llm/` (interface, model list, OpenAI-compatible client, OpenRouter specifics, command).
- **Changed code:**
  - `app/services/chat.py`, `rag.py` and `pipeline_config.py`: a model choice for evaluation, and the fallback for visitors. The prompt and the response fields of `/answer` stay as they are.
  - `app/evaluation/`: budgets per quota instead of per model, and the model in the run's record.
  - `app/experiments/` and `static/admin-experiments.html`: a parameter with named choices.
  - `app/core/config.py` and `observability.py`; log lines and error responses in `app/main.py`, `app/core/database.py`, `app/services/embedding.py` and `rag.py`.
- **Dependencies:** nothing new to install. OpenRouter is called with the installed `openai` package. `httpx`, which that package already brings, gets its own line in `requirements.txt`.
- **Settings:** `OPENROUTER_API_KEY`, `OPENROUTER_ALLOW_PAID`, `LLM_MODELS` and `CHAT_FALLBACK_MODELS`, all optional. The last one is `gemini-3.5-flash-lite` unless it is set. With `off`, visitors are served as today.
- **Database:** no schema change.
- **Hosting:** still one free Render service.
- **Data sent to OpenRouter:** the evaluation questions and passages of Kai's public profile. Visitors' questions go there only if the owner lists an OpenRouter model as a fallback. The default fallback uses the Gemini API, which already receives every question.
- **Shared quota:** the default fallback, the judge and later the agents all use Flash-Lite. Evaluation may take 400 of its reported 500 requests a day, which leaves about 100 for visitors on such days.
- **Overlap:** `cloud-vs-local-ai-hermes` (0 of 49 tasks done) plans the same package `app/services/llm/`. This change uses its names and shapes, so that its two local providers can be added to the same list. Its requirement of "exactly" three providers has to be reworded when it is built.
