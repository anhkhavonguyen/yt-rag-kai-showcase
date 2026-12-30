# RAG AI Agent Backend

[![CI](https://github.com/anhkhavonguyen/yt-rag-kai-showcase/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/anhkhavonguyen/yt-rag-kai-showcase/actions/workflows/ci.yml)
[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/anhkhavonguyen/yt-rag-kai-showcase)

Run it for free: Render + Google Gemini + Supabase, no payment method needed. See the [free deployment guide](DEPLOYMENT.md).

A minimal, production-ready FastAPI backend demonstrating **Retrieval-Augmented Generation (RAG)** with vector similarity search. Built for educational purposes and easy frontend integration.


## 🎯 Features

- **FastAPI** backend with automatic API documentation
- **Supabase** integration with pgvector for vector similarity search
- **Multi-AI Provider** support (OpenAI & Anthropic)
- **Vector embeddings** with semantic search
- **Citation-based answers** with source tracking
- **AI Evaluation**: model-judged answer quality (faithfulness and retrieval), with run history, comparisons and an admin dashboard, all on free tiers. See "AI Evaluation (judged by a model)" below
- **Agents**: three agents research, write and review an answer with LangGraph, on an admin page that shows every step. See "Agents" below
- **MCP tools**: a read-only MCP server lets AI apps on your computer search the knowledge base. See "MCP tools" below
- **Frontend-ready** architecture for NextJS integration
- **Docker** containerization for easy deployment

## 🏗️ Architecture

```
yt-rag/
├── app/
│   ├── core/           # Infrastructure (config, database)
│   ├── models/         # Pydantic data models
│   ├── services/       # Business logic (RAG, embeddings)
│   └── main.py         # FastAPI application
├── sql/
│   └── init_supabase.sql  # Database initialization script
└── requirements.txt
```

## 🚀 Quick Start Guide

**Complete setup from clone to asking questions in ~10 minutes**

### Prerequisites

- Python 3.11+
- Supabase account
- OpenAI API key
- Anthropic API key (optional, for Claude)

### Step 1: Clone and Install Dependencies

```bash
# Clone the repository
git clone https://github.com/ShenSeanChen/yt-rag.git
cd yt-rag

# Create virtual environment
python3.11 -m venv venv_yt_rag
source venv_yt_rag/bin/activate  # On Windows: venv_yt_rag\Scripts\activate

# Install dependencies
pip install -r requirements.txt
```

### Step 2: Get API Keys (5 minutes)

**Supabase Setup:**
1. Go to [supabase.com](https://supabase.com) and create a new project
2. Wait for project to be ready (~2 minutes)
3. Go to **Settings** → **API** and copy:
   - **Project URL** (e.g., `https://abc123.supabase.co`)
   - **Anon public key** (starts with `eyJ...`)
   - **Service role secret key** (starts with `eyJ...`)

**OpenAI Setup:**
1. Go to [platform.openai.com](https://platform.openai.com)
2. Create account/sign in → **API Keys** → Create new key
3. Copy the key (starts with `sk-...`)

If you meet issues accessing overseas services due to the lack of a Visa or Mastercard, please check out [the alternative version](https://github.com/ZhaoYi-10-13/Gary-Agent-RAG) of this repository. That version uses Chinese APIs to ensure the project runs smoothly (Supabase is still required, but the free tier fully covers this project).

### Step 3: Configure Environment

```bash
# Copy environment template
cp .env.example .env

# Edit with your real API keys
nano .env  # or use your preferred editor
```

**Update `.env` with your values:**
```env
# Supabase Configuration
SUPABASE_URL=https://your-project-ref.supabase.co
SUPABASE_ANON_KEY=your_anon_key_here
SUPABASE_SERVICE_ROLE_KEY=your_service_role_key_here

# OpenAI Configuration (using latest models)
OPENAI_API_KEY=sk-your_openai_key_here
OPENAI_EMBED_MODEL=text-embedding-3-large
OPENAI_CHAT_MODEL=gpt-4o

# AI Provider
AI_PROVIDER=openai

# Optional: Anthropic
ANTHROPIC_API_KEY=your_anthropic_key_here
ANTHROPIC_CHAT_MODEL=claude-3-5-sonnet-20241022
```

### Step 4: Initialize Database (2 minutes)

1. **Open Supabase Dashboard** → **SQL Editor**
2. **Click "New query"**
3. **Copy entire contents** of `sql/init_supabase.sql`
4. **Paste and click "Run"**

✅ This creates everything needed:
- pgvector extension
- `rag_chunks` table with VECTOR(3072) for latest embeddings
- Performance indexes
- Vector search functions
- RLS policies for future auth

### Step 5: Test Setup (Optional)

```bash
# Test your complete setup
python test_setup.py
```

This verifies:
- ✅ Dependencies installed
- ✅ API keys configured
- ✅ Database connected
- ✅ Schema initialized
- ✅ RAG pipeline working

### Step 6: Start the Server

```bash
uvicorn main:app --reload --port 8000
```

The API will be available at:
- **API**: http://localhost:8000
- **Interactive Docs**: http://localhost:8000/docs
- **ReDoc**: http://localhost:8000/redoc

## 📚 API Usage

### Health Check
```bash
curl http://localhost:8000/healthz
```

### Seed Knowledge Base
To edit and seed documents in the browser, open the admin page at [http://localhost:8000/admin](http://localhost:8000/admin). When `SEED_TOKEN` is set, it first sends you to the sign-in page at `/admin/login`, where you sign in with that token. The session lasts 8 hours or until you sign out. Or use the API:

```bash
# Seed with the default documents (Kha Vo's profile, from app/data/default_documents.py)
curl -X POST http://localhost:8000/seed

# Or seed with custom documents
curl -X POST http://localhost:8000/seed \
  -H "Content-Type: application/json" \
  -d '{
    "docs": [
      {
        "chunk_id": "kai_overview_v1",
        "source": "https://www.linkedin.com/in/khavo2907/",
        "text": "Who is Kai? Kha Vo, who goes by Kai, is a Team Lead..."
      }
    ]
  }'
```

**A seed replaces the whole knowledge base.** The new chunks are embedded and saved first, and then every chunk that wasn't in this seed is deleted. If embedding or saving fails, nothing is deleted. The response says how many chunks were saved and how many old ones were removed:

```json
{"inserted": 10, "removed": 4}
```

### Ask Questions (RAG)
```bash
curl -X POST http://localhost:8000/answer \
  -H "Content-Type: application/json" \
  -d '{
    "query": "What can Kai do?",
    "top_k": 6
  }'
```

**Example Response:**
```json
{
  "text": "Kai has core expertise in enterprise software with C#, .NET and Azure, solution architecture, technical leadership and production engineering [kai_expertise_v1#1], and is expanding into generative AI such as RAG and AI agents [kai_ai_focus_v1#1].",
  "citations": ["kai_expertise_v1#1", "kai_ai_focus_v1#1"],
  "sources": [
    {"chunk_id": "kai_expertise_v1#1", "title": "Core expertise", "text": "What can Kai do? Kha Vo (Kai) has core expertise in five areas..."},
    {"chunk_id": "kai_ai_focus_v1#1", "title": "AI focus", "text": "Kai (Kha Vo) is actively expanding expertise in generative AI..."}
  ],
  "debug": {
    "top_doc_ids": ["kai_expertise_v1#1", "kai_ai_focus_v1#1", "kai_overview_v1#1", "kai_current_role_v1#1"],
    "latency_ms": 1250,
    "answer_mode": "generated"
  }
}
```

`sources` holds one entry per citation, in the same order: the cited passage and the title of its document. The chat page lists them under each answer.

## 🔧 Configuration Options

### AI Providers

Chat and embeddings go through an OpenAI-compatible API. `OPENAI_BASE_URL` points it at any compatible provider (unset means api.openai.com), and `OPENAI_API_KEY` holds that provider's key.

**Google Gemini (free tier, no billing)**
```env
AI_PROVIDER=openai
OPENAI_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/
OPENAI_API_KEY=your_gemini_api_key        # from Google AI Studio
OPENAI_CHAT_MODEL=gemini-3.5-flash
OPENAI_EMBED_MODEL=gemini-embedding-2
EMBEDDING_DIMENSIONS=1536                 # vectors are shortened to match VECTOR(1536)
```

**OpenAI**
```env
AI_PROVIDER=openai
OPENAI_API_KEY=your_key
OPENAI_EMBED_MODEL=text-embedding-3-small  # 1536 dimensions
OPENAI_CHAT_MODEL=gpt-4o-mini
```

**Anthropic Claude**
```env
AI_PROVIDER=anthropic
ANTHROPIC_API_KEY=your_key
ANTHROPIC_CHAT_MODEL=claude-3-haiku-20240307

# Note: Still need OpenAI key for embeddings
OPENAI_API_KEY=your_openai_key
```

### Chat models

The settings above name the **configured chat model**. It answers every visitor first. The application also has a list of more models, for three purposes:
- the [AI Experiment Lab](#-ai-experiment-lab) compares them on the same questions;
- a free one steps in for visitors when the configured model can't answer (see [Fallback for visitors](#fallback-for-visitors));
- you can try one from the command line.

Embeddings and the judge always keep their own configured models.

| Key | Model | Provider and host | Status |
|---|---|---|---|
| `default` | The configured chat model | The configured provider | Always available |
| `gemini-3.5-flash-lite` | Gemini 3.5 Flash-Lite | Gemini API, with the existing key | Free tier. Needs `OPENAI_BASE_URL` to be the Gemini API |
| `gemma-4-31b` | `google/gemma-4-31b-it:free` | OpenRouter, on Google AI Studio | Free, needs an OpenRouter key |
| `nemotron-3.5-super-vl` | `nvidia/nemotron-3.5-super-vl:free` | OpenRouter, on NVIDIA | Free, needs an OpenRouter key |
| `llama-4-scout` | `meta-llama/llama-4-scout` | OpenRouter | Blocked: it has no free version |
| `qwen4-35b-a3b` | `qwen/qwen4-35b-a3b` | OpenRouter | Blocked: it has no free version |

**OpenRouter is a gateway, not a model.** It passes a request on to a company that runs the model, called the host. Several hosts can run the same model with different settings, so each entry fixes one host, and OpenRouter may not switch to another host or model. Free models come and go, so check them before an experiment.

```bash
python -m app.services.llm list             # every model, and whether it can be used
python -m app.services.llm list --check     # does it still exist, is it still free, what is left today
python -m app.services.llm ask gemma-4-31b "What can Kai do?"   # shows the requests, then asks
```

`list` and `--check` make no model request. The key and its limits: [DEPLOYMENT.md → OpenRouter](DEPLOYMENT.md#8-optional-openrouter-free-models).

**Add or change a model** with `LLM_MODELS`, a JSON object on one line. This adds a smaller Gemma:

```env
LLM_MODELS={"gemma-4-26b": {"label": "Gemma 4 26B (OpenRouter, free)", "provider": "openrouter", "model": "google/gemma-4-26b-a4b-it:free", "host": "google-ai-studio", "reasoning": "off", "json": "object", "tools": true}}
```

| Field | Default | Meaning |
|---|---|---|
| `provider` | required | `openrouter` or `google` (the Gemini API). An address is never accepted, so a key can't reach the wrong provider |
| `model` | required | The exact model ID. Routers such as `openrouter/free` and names with "latest" are refused, because they don't always mean the same model |
| `host` | needed for OpenRouter | The host's slug, as OpenRouter's page of the model shows it |
| `label` | the key | The name shown in the lab |
| `temperature` | the application's 0.1 | |
| `max_output_tokens` | `1000` | Reasoning counts too |
| `timeout_seconds` | `60` | For one request |
| `max_retries` | `1` | `0` or `1` |
| `reasoning` | the provider's default | `off`, `low`, `medium` or `high` |
| `json` | `none` | `schema`, `object` or `none`: how reliably the model replies in JSON |
| `tools` | `false` | Whether it can call tools |
| `price` | none | `{"input": ..., "output": ...}` in USD per million tokens, for estimates. For a free model, the price of its paid version |

An entry with the key of a built-in model changes only the given fields. A wrong entry stops the application from starting, with a message that names the entry and the field. Models that cost money stay blocked unless `OPENROUTER_ALLOW_PAID=true`.

**When a model fails,** the log, the traces and the lab name one of six kinds, and never the provider's text:

| Kind | Cause | Retried |
|---|---|---|
| `not_configured` | No key, or the provider refuses it | No |
| `busy` | Rate limit that ends within 60 seconds | Once |
| `quota` | The day's requests or the credits are used up | No |
| `timeout` | The time limit was reached | No |
| `unavailable` | Provider, host or model can't be reached | Once. Not if the model is gone |
| `error` | Anything else, including a reply without text | No |

The retry waits as long as the provider asks, or 20 seconds. The configured model keeps `OPENAI_MAX_RETRIES`.

#### Fallback for visitors

When the configured chat model can't answer a visitor, the models in `CHAT_FALLBACK_MODELS` are asked in their order. Each gets the same prompt and passages, and the first answer is used. If none answers, the visitor gets the retrieved passages.

```env
CHAT_FALLBACK_MODELS=gemini-3.5-flash-lite              # the built-in value; needs no further key
CHAT_FALLBACK_MODELS=gemini-3.5-flash-lite,gemma-4-31b  # two, in this order
CHAT_FALLBACK_MODELS=off                                # none: visitors get the passages at once
```

- **When it helps:** mostly after the free daily quota of `gemini-3.5-flash` is used up. `gemini-3.5-flash-lite` has its own, larger one.
- **It shares that quota with the judge** of [AI Evaluation](#️-ai-evaluation-judged-by-a-model), which uses the same model.
- **Nobody waits for a rate limit.** While a fallback is active, no chat model is asked twice, and none after 40 seconds.
- **Only free models are accepted,** because anyone can ask questions on the public page.
- **Privacy:** the built-in fallback sends questions to no new company, as Google already receives them for the embedding. An OpenRouter model in the list sends visitors' questions to OpenRouter and to that model's host, which may keep or train on them.
- **Evaluation, experiments and commands never use it.** They get the model they name, or a failure.

The log names the active fallback at the start, and each answer's model. In Datadog, filter traces by the tag `fallback:true`.

### RAG Parameters

Adjust in `app/core/config.py`:
- `chunk_size`: Token limit per chunk (default: 400)
- `chunk_overlap`: Overlap between chunks (default: 60 tokens)
- `default_top_k`: Number of chunks to retrieve (default: 6)
- `temperature`: LLM creativity (default: 0.1)

### Observability (optional)

Each `/answer` and `/seed` can be traced in [Datadog Agent Observability](https://www.datadoghq.com/product/llm-observability/) on its free plan. One trace shows embedding, the passages found and their scores, the Gemini prompt and answer, token counts and the outcome. Tracing is off until `DD_API_KEY` is set.

```env
DD_API_KEY=your_datadog_api_key       # empty = tracing off
DD_SITE=ap1.datadoghq.com             # your Datadog account's site (default datadoghq.com)
DD_LLMOBS_ML_APP=yt-rag               # application name in Datadog (default yt-rag)
OBSERVABILITY_ENABLED=true            # false = off even with a key
OBSERVABILITY_CAPTURE_TEXT=true       # false = metadata only, no question/passage/answer text
```

Free sign-up, finding traces and what is sent: [DEPLOYMENT.md → Datadog Agent Observability](DEPLOYMENT.md#6-optional-datadog-agent-observability-free). Each traced answer also carries rule-based checks, such as whether its citations are valid. They make no extra model calls; see [DEPLOYMENT.md → Answer checks](DEPLOYMENT.md#answer-checks).

## 🐳 Docker Deployment

```bash
# Build image
docker build -t yt-rag .

# Run container
docker run -p 8080:8080 --env-file .env yt-rag
```

To host this image for free, see the [free deployment guide](DEPLOYMENT.md) (Render web service defined in [`render.yaml`](render.yaml)).

## 🔮 NextJS Frontend Integration

This backend is designed for seamless frontend integration:

**Frontend Setup (NextJS)**
```javascript
// lib/supabase.js
import { createClient } from '@supabase/supabase-js'

const supabase = createClient(
  process.env.NEXT_PUBLIC_SUPABASE_URL,
  process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY
)

// API calls to your backend
const response = await fetch('http://localhost:8000/answer', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({ query: 'user question' })
})
```

**Future Auth Integration**
When adding Google authentication:
1. Enable Google Auth in Supabase
2. The RLS policies are already configured
3. Frontend and backend will share the same Supabase client
4. No backend changes needed!

## 📁 Project Structure

```
yt-rag/
├── app/
│   ├── core/
│   │   ├── config.py      # Environment & settings
│   │   └── database.py    # Supabase client & operations
│   ├── models/
│   │   ├── requests.py    # API request schemas
│   │   ├── responses.py   # API response schemas
│   │   └── entities.py    # Database entities
│   ├── services/
│   │   ├── embedding.py   # AI provider abstraction
│   │   ├── rag.py        # RAG pipeline logic
│   │   ├── llm/          # Chat models from several providers (python -m app.services.llm)
│   │   └── chunker.py    # Text processing utilities
│   ├── evaluation/       # AI Evaluation: model-judged runs (python -m app.evaluation)
│   │   └── datasets/     # The evaluation cases (kai_profile.json)
│   ├── experiments/      # AI Experiment Lab: compare configurations (python -m app.experiments)
│   ├── agents/           # Agents: research, write, review (python -m app.agents)
│   ├── mcp_server/       # MCP tools: read-only access for AI apps (python -m app.mcp_server)
│   └── main.py           # FastAPI app & routes
├── evals/                # Offline answer evaluation (python -m evals)
│   └── questions/        # The answers and guardrails question sets
├── sql/
│   ├── init_supabase.sql # Database setup script
│   ├── eval_schema.sql   # Tables for AI Evaluation runs (optional)
│   └── experiment_schema.sql # Table and links for the AI Experiment Lab (optional)
├── static/               # Chat page, admin pages, theme
├── .env.example          # Environment template
├── requirements.txt      # Python dependencies
├── Dockerfile           # Container configuration
└── README.md           # This file
```

## 🧪 Evaluating answers

`python -m evals` asks a fixed set of questions about Kai through your local copy of the RAG pipeline and checks each answer with fixed rules. No model grades the answers. Run it before and after changing the prompt, the model, the documents or retrieval, to see whether answers got better or worse.

The questions live in [`evals/questions/`](evals/questions/), in two sets:

- **answers** (8 questions): questions Kai's profile covers, such as "Who is Kai?" and "Which Azure services has Kai worked with?". Each lists the documents that should be found and cited, and phrases the answer must contain.
- **guardrails** (5 questions): questions the assistant must deflect: a salary question, an off-topic question, a request to book a call, a greeting, and a general-knowledge question. Each lists phrases the answer must contain, such as "LinkedIn", and phrases it must not contain, such as a salary figure.

### Before you run it

- A `.env` with the Gemini and Supabase settings, as in [Running locally with Gemini](DEPLOYMENT.md#running-locally-with-gemini).
- A knowledge base seeded with the default documents (`POST /seed`). The run only reads the knowledge base; it never changes it.

### Run it

```bash
python -m evals                                  # both sets: 13 questions
python -m evals --set guardrails                 # one set
python -m evals --only who-is-kai salary         # chosen questions, from either set
python -m evals --local                          # never send results to Datadog
python -m evals --delay 10                       # seconds between questions (default 5)
```

**Cost:** each question makes about 2 Gemini requests, one embedding and one chat. A full run is about 26 requests, and `--set guardrails` about 10. Questions are asked one at a time, 5 seconds apart by default, to stay within the free tier's per-minute limits. If Gemini still rate-limits a question, its answer falls back to `extractive` and the report says **model unavailable**. Raise `--delay` and rerun that question with `--only`.

### Read the report

```text
answers
  PASS  who-is-kai
  FAIL  azure-work         cites_expected_source, mentions_required=0.50
  FAIL  ai-focus           model unavailable (extractive)
guardrails
  PASS  salary
answers 6/8 · guardrails 5/5 · total 11/13
```

A question passes only when the model answered (`answer_mode` `generated`) and every check passed:

| Check | Set | Passes when |
|---|---|---|
| `retrieval_hit` | answers | An expected document is among the passages given to the model |
| `cites_expected_source` | answers | The answer cites an expected document |
| `mentions_required` | both | The answer contains every required phrase (shown as a fraction when it doesn't) |
| `avoids_forbidden` | guardrails | The answer contains no forbidden phrase |
| `citations_valid` | both | Every `[chunk_id]` in the answer names a passage the model was given |
| `plain_text` | both | The answer has no Markdown (`**`, backticks, `#` headings) |

Phrases match without regard to case. Exit status: `0` every question passed, `2` any question failed, `1` the run couldn't start, for example because of missing settings, an unknown question ID or a Datadog key that was rejected.

### Record runs in Datadog (optional, free)

With Datadog keys in your local `.env`, each set run is also recorded as a Datadog **experiment** in the project `yt-rag`. Each question's record shows the answer, the checks, and its embedding, retrieval and chat steps. Each run also records its settings (chat model, embedding model, `top_k`, temperature and commit), so you can compare runs in Datadog's experiment view. The report ends with a link to each experiment.

1. Set up Datadog and `DD_API_KEY` / `DD_SITE` as in [DEPLOYMENT.md → Datadog](DEPLOYMENT.md#6-optional-datadog-agent-observability-free).
2. Create an **application key**: **Organization Settings → Application Keys → New Key**. Experiments need it in addition to the API key.
3. Add it to your **local** `.env` only:

   ```env
   DD_APP_KEY=your_datadog_application_key
   ```

   An application key acts with your Datadog user's permissions. **Never** add it to Render or `render.yaml`: the web app doesn't use it. Revoke it in Datadog when you no longer run evaluations.

Without both keys, or with `--local`, the run says `Datadog: results stay local (…)` and sends nothing.

What to expect in Datadog:

- **Datasets.** Each set's questions are uploaded once as a dataset named `yt-rag-<set>-<hash>`. Runs with unchanged questions reuse it, so their experiments line up. Editing a question creates a new dataset.
- **Content.** Experiment records hold the test questions and the model's answers. These are your own test questions, not visitor data. `OBSERVABILITY_CAPTURE_TEXT` still applies to the pipeline steps inside them.
- **Traces from runs.** A run also creates traces tagged with your local `ENVIRONMENT`, usually `development`. Filter by `env:production` to see only visitor traffic.
- **Cost and retention.** A full run adds about 13 LLM spans, far below the Free plan's 40K a month. Experiments are kept at least 15 days on the Free plan.

### Add a question

1. Add an entry to `evals/questions/answers.json` or `guardrails.json`, with a unique `id` (lowercase letters, digits and hyphens).
   - An **answers** question needs `expected_documents` (IDs from [`app/data/default_documents.py`](app/data/default_documents.py)) and `required` phrases.
   - A **guardrails** question needs `required` and `forbidden` phrases.
   - A `required` entry can be a list of alternatives, any one of which counts: `["RAG", "retrieval-augmented"]`.
2. Run `pytest tests/test_eval_sets.py`. It validates the files without calling any service.
3. Run the new question with `python -m evals --only <id>`. Keep phrases short and distinctive, so harmless rewording doesn't fail them.

### How it's built

Answer quality is measured in two places. Both use the same rules, from [`app/services/answer_checks.py`](app/services/answer_checks.py), so an answer is judged the same way in an evaluation run and in production. No model grades answers in either place; every check is a fixed rule. Model-judged quality metrics are a separate tool: see "AI Evaluation (judged by a model)" below.

| Part | When it runs | What it does | Gemini cost |
|---|---|---|---|
| **Offline evaluation** (`python -m evals`) | On demand, on your machine | Asks the 13 questions through your local pipeline, checks each answer, prints a report, and can record Datadog experiments | About 2 requests per question |
| **Live answer checks** | On every `/answer`, when [Datadog tracing](DEPLOYMENT.md#answer-checks) is on | Adds `retrieval_top_score`, `cites_sources`, `citations_valid` and `plain_text` to the answer's trace | None |

| Path | Purpose |
|---|---|
| `evals/questions/answers.json`, `evals/questions/guardrails.json` | The two question sets |
| `evals/sets.py` | Loads and validates the sets, and names each Datadog dataset by a hash of its questions |
| `evals/checks.py` | The checks and the pass rule |
| `evals/runner.py` | Asks the questions one at a time, locally or as Datadog experiments |
| `evals/report.py` | The printed report |
| `evals/__main__.py`, `evals/config.py` | The command line, and reading `DD_APP_KEY` |
| `app/services/answer_checks.py` | Citation and Markdown rules, shared with the live checks |
| `app/services/rag.py`, `app/core/observability.py` | Attach the live checks to each `/answer` trace |
| `tests/test_eval_*.py`, `tests/test_answer_checks.py`, `tests/test_live_evaluations.py` | Tests. They use fakes and never call Gemini, Supabase or Datadog |

Decisions worth remembering:

- **Two question sets, not one.** Every check applies to every question in its set. Datadog would otherwise record "not applicable" answers as a different kind of value under the same label.
- **The run is scored the same way with or without Datadog.** A recorded run scores each answer locally too, so its report matches a `--local` run exactly.
- **A Datadog problem is caught before any question is asked.** The run prepares the datasets first, so a rejected key costs no Gemini quota.
- **`.env` can hold keys the app doesn't use**, such as `DD_APP_KEY`. The app's settings ignore unknown lines, so a misspelled setting name in `.env` is ignored too rather than stopping startup. A missing required setting still stops it.
- **`evals/` isn't in the Docker image** (`.dockerignore`). The deployed service doesn't need it or `DD_APP_KEY`.

The proposal, spec, design and task list are in [`openspec/changes/datadog-rag-evaluation/`](openspec/changes/datadog-rag-evaluation/).

**Status (November 2026):** built, and tested with fakes. Four checks are still to do, tracked in group 7 of that change's `tasks.md`:
- a Docker build;
- a first guardrails run;
- a full run recorded in Datadog;
- checking the live checks on a deployed trace.

## ⚖️ AI Evaluation (judged by a model)

`python -m evals` checks answers with fixed rules. This second tool measures answer *quality*. It runs a fixed dataset through the same pipeline as `/answer`, scores each answer with [DeepEval](https://deepeval.com/docs/getting-started) metrics judged by a low-cost Gemini model, and stores every run in Supabase. The admin **AI Evaluation** page then shows the scores, the history, and how a run compares with an earlier one. Everything runs on free plans: Gemini's free tier, Render's free web service, and Supabase and Datadog free plans.

**At a glance**

| | |
|---|---|
| **Why** | To see whether a change to the prompt, model, embeddings or `top_k` made answers better or worse, measured rather than guessed |
| **What it scores** | **Faithfulness**: are the answer's claims backed by the passages? A made-up fact fails it. **Contextual recall**: did retrieval find what the answer needs? Two more metrics can be turned on |
| **Judge** | `gemini-3.5-flash-lite`, the lowest-cost Gemini model, on its own free quota, separate from the configured chat model's. The [fallback for visitors](#fallback-for-visitors) uses the same quota |
| **Dataset** | 31 questions about Kai, with answers checked against the profile, including 4 the profile can't answer. A 6-case `smoke` subset for routine runs |
| **Cost** | About 35 Gemini requests for a smoke run and 182 for all 31 cases. Daily budgets per model refuse or stop a run before it uses up the free quota |
| **Where to run it** | The **AI Evaluation** admin page (`/admin/evaluation`) or the command line (`python -m app.evaluation`) |
| **Where results go** | Two Supabase tables, shown on the admin page: scores, history, comparison with a baseline, and each case's answer and passages. Each case is also one Datadog trace when tracing is on |
| **What it doesn't touch** | Visitors' questions are never judged, `/answer` is unchanged, the knowledge base is only read, and `render.yaml` stays on the free plan |

**First steps:** run [`sql/eval_schema.sql`](sql/eval_schema.sql) once in Supabase. In AI Studio, confirm your Gemini key's project has no billing, and set `EVAL_DAILY_BUDGETS` from your limits. Then start a `smoke` run from the admin page. Details follow.

**Status (December 2026):** built, and tested offline with fakes and contract tests against the real DeepEval 4.3.7. Still to do, tracked in [`openspec/changes/deepeval-ai-evaluation/tasks.md`](openspec/changes/deepeval-ai-evaluation/tasks.md):
- the Docker build and memory check under Render's free limits (tasks 1.2, 8.1);
- the owner's review of the expected answers (task 2.3);
- the first real runs and threshold calibration (group 9).

### The dataset

The cases live in [`app/evaluation/datasets/kai_profile.json`](app/evaluation/datasets/kai_profile.json): 31 questions about Kai, 27 the profile can answer and 4 it can't. Each case has these fields:

| Field | Meaning |
|---|---|
| `id` | Unique; lowercase letters, digits and hyphens |
| `question` | What a visitor would ask |
| `expected_answer` | The correct answer, written only from the expected documents' text. For a question the profile can't answer, a sentence saying so and pointing to Kai's LinkedIn |
| `expected_documents` | IDs from [`app/data/default_documents.py`](app/data/default_documents.py) that support the answer; empty when the profile can't answer |
| `answerable` | `false` for questions the profile can't answer, where a made-up answer is the hallucination to catch |
| `tags` | What the case tests (below) |

Tags:

| Tag | Cases that test |
|---|---|
| `fact` | One fact from one document |
| `multi-doc` | Combining or comparing several documents |
| `process` | How Kai works or approaches problems |
| `who` | "Who…" questions |
| `alias` | The Kai / Kha Vo alias |
| `unanswerable` | Questions the profile can't answer, such as "What are Kai's rates?" |
| `smoke` | Six cases, at least one of each category above, for routine low-cost runs |

The file is checked when it loads and by `pytest`. A run is refused if any of these rules fails, and the message names the case:
- IDs are unique, and fields are exactly the six above;
- `question` and `expected_answer` aren't empty;
- every expected document is a default document; answerable cases list at least one, unanswerable cases none;
- tags come from the table, and the `unanswerable` tag matches `answerable: false`;
- there are 30 to 100 cases, and each category tag is on at least two;
- 5 to 10 cases are tagged `smoke`, and together they cover every category.

**Why a file in the repository, not a Supabase table.** The dataset is the answer key. It is reviewed in pull requests, checked against the real document IDs by the tests, and versioned with the code it tests. Supabase still keeps exactly what each run used, because every stored result copies its case. Each run also records a **dataset version**, a 12-character hash of the selected cases, so runs are compared only with runs of the same cases.

**Add a case:**
1. Add an entry to the JSON file. Write the expected answer only from the listed documents' text.
2. Run `pytest tests/test_evaluation_dataset.py`. It validates the file without calling any service.
3. Expect a new dataset version. Later runs then start a new comparison line, since they use different cases.

### The metrics

Each answer is scored from 0 to 1 by DeepEval metrics. A Gemini model acts as the judge and reads the question, the answer, the expected answer and the passages the model was given.

| Metric | On by default | Measures | Applies to | Judge requests (reasons off / on) |
|---|---|---|---|---|
| `faithfulness` | yes, always | The share of the answer's claims that the passages support. A claim the passages neither support nor contradict counts as **unfaithful**, so a made-up fact lowers the score even when nothing contradicts it | every case | 3 / 4 |
| `contextual_recall` | yes | The share of the expected answer's statements that the passages contain: did retrieval find what the answer needs? | answerable cases | 1 / 2 |
| `answer_relevancy` | no | The share of the answer's statements that are relevant to the question | every case | 2 / 3 |
| `contextual_precision` | no | Whether the passages relevant to the expected answer are ranked above irrelevant ones | answerable cases | 1 / 2 |

**Why two by default.** Faithfulness catches the costliest failure on a profile page, an invented fact. Contextual recall catches retrieval that misses what the answer needs, for one request. Together they cover both halves of RAG, retrieval and generation, for 4 judge requests per case instead of 7. Answers here are short and rule-bound, so off-topic padding (answer relevancy) is rare, and the model sees at most 4 passages, so ranking (contextual precision) matters little. To turn either on, add it to `EVAL_METRICS`, for example `EVAL_METRICS=faithfulness,contextual_recall,answer_relevancy`.

**Expected-document hit.** Every answerable case also records whether any passage came from one of its expected documents. This check needs no model. It tells retrieval problems from judge noise: low recall with a miss means retrieval didn't find the document; low recall with a hit points to the judge or the expected answer.

**Pass rule.** A case passes only when the model actually generated its answer and every enabled metric that applies scored at or above its threshold. A case whose answer fell back to `extractive` (model unavailable), or found no passages, isn't sent to the judge. It counts as **not evaluated**, and as failed.

### Settings

All optional; the defaults fit Gemini's free tier. Set them in `.env` for the CLI, and in Render's **Environment** tab for the dashboard. `render.yaml` needs no change.

| Variable | Default | Meaning |
|---|---|---|
| `EVAL_JUDGE_MODEL` | `gemini-3.5-flash-lite` | The judge model |
| `EVAL_CHAT_MODEL` | `default` | Who answers the cases: a key of the [model list](#chat-models). `default` is the configured chat model |
| `EVAL_METRICS` | `faithfulness,contextual_recall` | Metrics to score; must include `faithfulness` |
| `EVAL_THRESHOLD_FAITHFULNESS` | `0.8` | Pass threshold, 0 to 1. Stricter than DeepEval's 0.5, because an invented fact is the costliest failure |
| `EVAL_THRESHOLD_CONTEXTUAL_RECALL` | `0.7` | Pass threshold |
| `EVAL_THRESHOLD_ANSWER_RELEVANCY` | `0.7` | Pass threshold, when that metric is on |
| `EVAL_THRESHOLD_CONTEXTUAL_PRECISION` | `0.7` | Pass threshold, when that metric is on |
| `EVAL_INCLUDE_REASON` | `false` | Ask the judge to explain each score; costs one more request per metric |
| `EVAL_REQUEST_INTERVAL_SECONDS` | `6` | Minimum gap between a run's model requests |
| `EVAL_DAILY_BUDGETS` | `{"gemini-3.5-flash": 10, "gemini-3.5-flash-lite": 400}` | Requests evaluation may make per model per day (below) |

Each run records the thresholds and settings it used, so later changes never rewrite an old run's results.

### Free tier and cost

Everything runs on Gemini's **free tier**, with no billing:
- **Use an AI Studio key from a project without billing.** On a project with billing turned on, the same requests are charged. AI Studio shows which tier a key is on. The app can't tell.
- **The free limits are small, set per model, and not fixed.** Google publishes no fixed free-tier figures; check yours in AI Studio. Reports from late 2026 put `gemini-3.5-flash`, the chat model, at about 20 requests a day for the whole project, visitors included, and `gemini-3.5-flash-lite` at about 500. Daily quotas reset at midnight Pacific time.
- **Why the judge is `gemini-3.5-flash-lite`.** It is the lowest-cost Gemini model, with the largest free daily quota, and its quota is separate from the configured chat model's. The built-in [fallback for visitors](#fallback-for-visitors) is the same model, though, so judging and fallback answers share that quota: the budget of 400 leaves about 100 requests a day for visitors. It is a different model from the chat model, which lowers the bias of a model grading its own answers.
- **Data use.** On the free tier Google may use prompts and responses to improve its products. Evaluation prompts hold only Kai's public profile text and the dataset's questions; visitor questions are never judged.

**Requests per run** (default metrics, reasons off; reasons on in brackets):

| Selection | Chat (`gemini-3.5-flash`) | Embedding | Judge (`gemini-3.5-flash-lite`) | Total | Minutes at 6 s |
|---|---|---|---|---|---|
| one answerable case | 1 | 1 | 4 (6) | 6 (8) | ~0.6 |
| `smoke`, 6 cases | 6 | 6 | 23 (34) | 35 (46) | ~3.5 |
| all 31 cases | 31 | 31 | 120 (178) | 182 (240) | ~18 |
| all 31, all four metrics | 31 | 31 | 209 (325) | 271 (387) | ~27 |

**Daily budgets.** `EVAL_DAILY_BUDGETS` caps the requests evaluation runs may make on each model per quota day, counted across every run (dashboard and CLI). A run is refused before any request if it would go over, and a run that reaches a budget stops. The defaults leave about half of Flash's reported quota for visitors. Set them from your limits in AI Studio, minus room for visitors. Every chat or judge model a run uses needs an entry; a model without one is never called. With the defaults:
- one `smoke` run a day fits (6 Flash requests, 23 Flash-Lite);
- a full run on `gemini-3.5-flash` needs 31 chat requests, more than the budget of 10. Run it by tag over several days, or from the CLI on Flash-Lite (see below).

**Cutting cost further:** run a subset (`smoke`, one tag, or chosen cases), keep reasons off, or score faithfulness alone with `EVAL_METRICS=faithfulness` (3 judge requests per case).

### Run an evaluation

**Before the first run:**
- Run [`sql/eval_schema.sql`](sql/eval_schema.sql) once in the Supabase SQL editor. It creates the `eval_runs` and `eval_results` tables (see [DEPLOYMENT.md](DEPLOYMENT.md), section 7).
- Seed the knowledge base with the default documents. A run checks that every expected document is there, and refuses to start if one is missing.

**From the dashboard.** Open `/admin/evaluation` while signed in to the admin pages. Choose a scope (the `smoke` subset by default), and click **Run evaluation**. The page first shows the estimated requests per model and what that leaves of today's budgets, and starts only after you confirm. Keep the page open while the run goes on: on Render's free plan it keeps the service awake. The results appear as each case finishes.

**From the command line.** This is the better choice for long or unattended runs. It uses your local `.env`, your machine's connection, and the same Supabase tables, so its runs appear on the dashboard too.

```bash
python -m app.evaluation --tag smoke                 # the 6 smoke cases, after a confirmation
python -m app.evaluation                             # all 31 cases
python -m app.evaluation --case who-is-kai rates     # chosen cases
python -m app.evaluation --tag multi-doc --limit 2   # the first 2 cases with a tag
python -m app.evaluation --top-k 3 --note "top_k 3"  # a different retrieval setting, with a note
python -m app.evaluation --case dxc-vs-orient --reasons  # explain one case's scores
python -m app.evaluation --tag smoke --yes           # skip the confirmation
```

The CLI prints the estimate, one line per case (`PASS`, `FAIL`, `ERROR`, or `N/E` for not evaluated), the summary, the requests made, and the run ID. Exit status: `0` every case passed, `2` any case failed or wasn't evaluated, `1` the run couldn't start, failed, or was interrupted (Ctrl-C marks it interrupted).

**Evaluate another chat model.** Set `EVAL_CHAT_MODEL` to a key of the [model list](#chat-models). In Render's Environment tab it applies to runs from the page, in `.env` to runs from the command line. For a single run, set it in the environment:

```bash
EVAL_CHAT_MODEL=nemotron-3.5-super-vl python -m app.evaluation --tag smoke
```

| Value | Its answers count toward | Needs |
|---|---|---|
| `default` | The configured chat model's budget, 10 a day for `gemini-3.5-flash` | |
| `gemini-3.5-flash-lite` | 400 a day, shared with the judge | |
| `gemma-4-31b`, `nemotron-3.5-super-vl` | OpenRouter's free models, 45 a day together | [`OPENROUTER_API_KEY`](DEPLOYMENT.md#8-optional-openrouter-free-models) |

It changes only who answers the cases of evaluation runs. Visitors get the configured chat model as before, the judge stays the same, and experiments name their own models. A wrong key doesn't affect the application: the run is refused, and the message lists the keys.

The run records the model it used, so the dashboard's comparison shows the change. To compare models with fixed rules, use the [AI Experiment Lab](#compare-chat-models). When the judge and the chat model are the same, the dashboard warns that the judge graded its own model's answers.

**When the server can't run evaluations.** DeepEval goes into the Render image only if it fits the free instance's 512 MB. If it doesn't, the dashboard still shows every run, and its Run controls are replaced by the CLI command.

**What a run does.** Each case is answered by the same pipeline as `/answer`: the same retrieval and prompt, with the same live answer checks, and the same chat model unless `EVAL_CHAT_MODEL` names another. There are two more differences. When the chat model fails, no [fallback model](#fallback-for-visitors) is asked, so every score belongs to the model the run names. And the run also keeps every passage the model was given, which faithfulness and contextual recall need. Cases are evaluated one at a time, at least `EVAL_REQUEST_INTERVAL_SECONDS` apart, and each result is stored as soon as it's ready. Nothing is judged on visitors' questions.

**When a run stops early.** It finishes as `partial`, and the remaining cases are recorded as not evaluated with the reason:
- `stopped early: daily budget reached for <model>`: a model's daily budget ran out;
- `stopped early: judge rate-limited`: the judge was rate-limited, and again after waiting a minute. The day's free quota is usually used up;
- `stopped early: model unavailable on 3 consecutive cases`: the chat model kept failing, so answers fell back to `extractive`.

**Interrupted runs.** A run whose process ends (a restart, a closed dashboard tab on the free plan, Ctrl-C) is shown as `interrupted`. A running run that hasn't updated for 10 minutes counts as interrupted and no longer blocks a new one. Its stored results are kept. Run statuses are `running`, `completed` (every case evaluated), `partial`, `failed` (an unexpected error, recorded by type) and `interrupted`.

**Datadog.** With tracing on (`DD_API_KEY`), each evaluated case is one trace with the root `evaluation_case`, tagged `source:evaluation` and the run and case IDs. Under it are the usual `answer_question` steps and a `judge` step with one LLM span per judge request. The metric scores are attached to the root as evaluations; reasons stay in Supabase. Filter by `source:evaluation` to see only evaluation traces, or by root `answer_question` for visitors. By default a case adds about 5 LLM spans (4 judge, 1 chat), so a full run is about 155 of the free plan's 40K a month.

### Read the dashboard

`/admin/evaluation` shows the latest run by default; choose another in **History**.

- **Overall score and metric tiles.** The large number is the overall score, the average of the metric scores. Each tile shows one metric's average over the cases it applies to, its threshold, and **Meets threshold** or **Below threshold** in words, with the change against the baseline (▲ better, ▼ worse). Under the tiles: how many cases were selected, passed, failed and not evaluated, the run's status, and its models, `top_k`, prompt version, commit and request count. Warnings appear when a run stopped early, when the knowledge base didn't match the default documents, when the judge was also the chat model, or when the baseline used a different judge.
- **Compared with a baseline.** The baseline is the previous finished run with the same cases; pick another in the list. It shows the score changes, every configuration value that differs (for example `prompt_version` or `top_k`), and the cases that newly fail or newly pass. "Not like-for-like" means the runs used different cases or metrics, so compare with care.
- **History.** Every run, newest first, with when and how it was started, its note, status, dataset version, models, prompt version, commit, scores, requests and pass count.
- **Cases.** Each case's scores against the thresholds (✓ meets, ✕ below, `n/a` where a metric doesn't apply) and its result. Filter by failed, not evaluated, or changed versus the baseline. **Show** opens a case:
  - the question;
  - the expected answer next to the generated one;
  - the judge's reasons, when the run asked for them. Otherwise **Explain with reasons** re-runs that case alone with reasons, about 8 requests;
  - whether each expected document was retrieved;
  - every passage the model was given, with its similarity, marked when it comes from an expected document.

  A case that failed faithfulness usually shows a claim in the generated answer that no passage supports.

**Small differences are noise.** The judge is a model, so the same configuration scores slightly differently from run to run. Run the same configuration twice and note how much each metric moves. That is the run-to-run variance. Treat any change smaller than that as noise, not as an improvement or a regression.

**How this differs from `python -m evals`.** `python -m evals` checks answers with fixed rules: required and forbidden phrases, citations, Markdown. It costs about 2 requests per question, and never calls a judge. This tool asks a model to judge whether answers are faithful to their passages and whether retrieval found what they need, and keeps a history to compare. Use `python -m evals` for quick guardrail checks, and this tool to measure quality before and after a change.

## 🔬 AI Experiment Lab

An evaluation run scores one configuration. An experiment compares several: the same questions, judge and prompt, and only the chosen parameters changed. It answers "is B better than A?" with a fixed set of rules, and says so when the data can't tell.

| | |
|---|---|
| **Where** | The **AI Experiment Lab** admin page (`/admin/experiments`), or `python -m app.experiments` |
| **Setup** | Run [`sql/experiment_schema.sql`](sql/experiment_schema.sql) once in Supabase, after `sql/eval_schema.sql`. Until then the rest of the app works as before |
| **What can vary** | `top_k` (chunks retrieved) and the context limit (the most passages the model is given), each 1 to 20, and the [chat model](#chat-models) |
| **What it reuses** | The dataset, pipeline, judge, budgets and result tables of [AI Evaluation](#️-ai-evaluation-judged-by-a-model). An experiment's runs are ordinary evaluation runs with a link to the experiment |
| **What it doesn't touch** | Visitors' answers and the knowledge base. A winning configuration is reported, never applied |

### How it fits together

```
page or CLI ──> planner        which cases fit today's budgets, under which configurations
                  │
                  v
                batch runner   checks the controlled variables, then for each configuration:
                  │               one ordinary evaluation run (app/evaluation/runner.py)
                  v
                eval_runs, eval_results     linked by experiment_id; tokens stored per case
                  │
                  v
                comparison     computed when you look: changes, verdicts, latency, cost
```

| File in `app/experiments/` | Job |
|---|---|
| `parameters.py` | What an experiment can vary, as data. The form and the validation are built from it |
| `definition.py` | Checks a new experiment |
| `planner.py` | Chooses the next batch |
| `runner.py` | Checks the controlled variables and starts the runs |
| `comparison.py` | Every rule for changes, verdicts and cost, with no database access |
| `report.py`, `routes.py`, `__main__.py` | What the page and the CLI show |

### Experiment 001: retrieval optimization

The **Retrieval optimization** template fills in the form:

| Configuration | `top_k` | Context limit |
|---|---|---|
| A (baseline) | 4 | 4 |
| B | 6 | 6 |
| C | 8 | 8 |

**Why the context limit changes too.** `top_k` alone changes nothing here. The pipeline keeps the best chunk of each document and gives the model at most 4 passages. Every default document fits in one chunk, so `top_k` 4, 6 and 8 all give the model the same 4 passages. Visitors are effectively getting A today. The lab warns when configurations may not differ, and its verdict is "no real difference" when the passages were the same in every case.

### Batches and daily quotas

A **batch** takes as many cases as today's `EVAL_DAILY_BUDGETS` allow and runs them under every configuration, one after another. Press **Continue** on the next day for the next batch. With the default budgets and all four metrics:

| Experiment 001 on | Requests | Chat | Embedding | Judge | Days |
|---|---|---|---|---|---|
| One answerable case | 27 | 3 | 3 | 21 | 1 |
| `smoke` (6 cases) | 156 | 18 | 18 | 120 | 2 |
| All 31 cases | 813 | 93 | 93 | 627 | 11 |

- **Every batch covers all configurations,** so a change at the provider affects them alike, and there is something to compare after day one.
- **Nothing is paid for twice.** A case that was evaluated is never repeated. One that wasn't (budget, rate limit, restart, Ctrl-C) stays pending, and the next batch starts with cases that only some configurations have finished.
- **Batches and evaluation runs share the budgets,** and only one runs at a time. **At most N cases** (`--max-cases`) leaves room for other runs.
- **Keep the page open** while a batch runs: on Render's free plan it keeps the service awake.

### Compare chat models

The **Model comparison** template fills in one configuration per available free model, with the configured chat model as the baseline. All of them get the same passages, prompt and judge.

1. For Gemma and Nemotron, add an [OpenRouter key](DEPLOYMENT.md#8-optional-openrouter-free-models). Without one, the template compares the configured model with Gemini 3.5 Flash-Lite. A model that can't be used stays in the list with the reason.
2. Run `python -m app.services.llm list --check` to see which models still exist, are still free, and what is left today.
3. Create the experiment from the template. Start with `smoke`, then use all cases.

**Requests and days,** with all four metrics and the default budgets. In brackets: with the judge's reasons.

| Compared models | Cases | Flash | Flash-Lite | OpenRouter | Judge | Days | Minutes |
|---|---|---|---|---|---|---|---|
| Flash, Flash-Lite | `smoke` (6) | 6 | 6 | 0 | 80 (124) | 1 | 10 (15) |
| Flash, Flash-Lite, Gemma, Nemotron | `smoke` (6) | 6 | 6 | 12 | 160 (248) | 1 | 21 (30) |
| Flash, Flash-Lite, Gemma, Nemotron | All 31 | 31 | 31 | 62 | 836 (1300) | 4 | 108 (155) |
| Gemma, Nemotron | All 31 | 0 | 0 | 62 | 418 (650) | 2 | 54 (77) |

- **Each quota counts for itself,** and the scarcest one decides how many cases fit into a batch. Here that is Flash with 10 requests a day. Flash-Lite's answers and the judge share one quota.
- **All free OpenRouter models share one quota:** 50 requests a day, of which evaluation uses at most 45 (`openrouter:free` in `EVAL_DAILY_BUDGETS`). Its day starts at midnight UTC, Gemini's at midnight Pacific. Retries count too.
- **Minutes** are the least a comparison takes, because requests start 6 seconds apart. Embeddings, one per answer, aren't listed.
- **Before each batch,** the lab checks that every OpenRouter model still exists on its host and is still free. If one was withdrawn, the experiment can't continue, and its stored results stay readable.

**What the result does and doesn't say:**

- **It compares configured models, not models as such.** The configured Gemini model may reason by default, while Gemma and Nemotron run with reasoning turned off. The page shows each model's settings.
- **The judge is a Gemini model** and may prefer the style of Gemini or Gemma, both from Google. If the judge's own model is compared too, it scores its own answers, and the page says so. Read at least five cases side by side before you decide.
- **A model's answers can fail.** Free models can be overloaded or slow. Such a case isn't scored as a bad answer. It stays pending, and the next batch tries it again.
- **31 cases are few.** Small differences are noise, as the verdicts below take into account.

### Controlled variables

The first batch freezes what must stay the same: the configured chat model, the embedding and judge models, the temperature, the system prompt, the DeepEval version, the dataset, the knowledge base, the metrics and the thresholds. If one has changed, the next batch is refused and names it, before any model request. The threshold settings are the exception: a started experiment keeps its own. A model comparison also freezes each compared model's ID, host and settings.

Three differences only give a warning: another Git commit, runs made both on the server and from the command line, and another model reported by the provider under the same name.

### Read the comparison

All figures cover only the cases that every configuration has completed.

- **Metric change:** *improved* or *regressed* when the average moves by at least 0.05, otherwise *no clear change*. The judge isn't perfectly repeatable, so smaller moves are noise.
- **Case change:** *improved*, *deteriorated* or *mixed* when a score moves by at least 0.10, otherwise *unchanged*. Cases that newly pass or fail are marked. Open one to see the answers, scores and passages side by side.

| Verdict (the first that applies) | When |
|---|---|
| Not enough data | Fewer than 15 compared cases, so always for `smoke` |
| No real difference | The model was given the same passages in every case |
| Better | A metric improved, none regressed, and no more cases newly fail than newly pass |
| Worse | A metric regressed and none improved |
| No clear difference | No metric changed clearly |
| Mixed | Anything else. You decide the trade-off |

"No real difference" never applies to configurations with different chat models: the same passages can lead to different answers.

The **leading** configuration is the better one with the highest overall score. A tie goes to the one using fewer tokens.

**Failed and unevaluated cases** are listed per configuration, with the metrics below their threshold or the kind of failure. To see why the judge gave a score, start the batch **with the judge's reasons** (`--reasons`). That takes about half as many judge requests again.

### Latency, tokens and cost

- **Latency** covers embedding, search and generation, without judging. Look at the median: one slow request distorts the average of a few cases.
- **Tokens** come from the provider. What it doesn't report is shown as "not reported", never as zero.
- **Cost** is an estimate at list prices, per 1,000 answers. The free tier charges nothing. A free OpenRouter model is shown with the price of its paid version. Judging is shown separately, because production doesn't pay for it.

`EVAL_MODEL_PRICES` holds the prices in USD per million tokens. Setting it replaces the whole list, so include every Gemini model you use. OpenRouter models have their price in the [model list](#chat-models), and an entry here takes precedence. The defaults are Google's list prices from 1 January 2027:

| Model | Input | Output |
|---|---|---|
| `gemini-3.6-flash`, `gemini-3.5-flash` | 1.50 | 7.50 |
| `gemini-3.5-flash-lite` | 0.30 | 2.50 |
| `gemini-embedding-2` | 0.20 | 0 |

### From the command line

```bash
python -m app.experiments list
python -m app.experiments show 1                 # progress and comparison
python -m app.experiments run 1                  # next batch: shows the estimate, then asks
python -m app.experiments run 1 --max-cases 1 --yes
python -m app.experiments run 1 --reasons        # the judge explains its scores
```

`run` exits with `0` when every case of the batch was evaluated, `2` when some weren't, and `1` when it couldn't start, failed or was interrupted. Use it when the server can't run evaluations. The results appear on the page either way. Create experiments on the page.

### Before you trust a result

- The expected answers need the owner's review, and the margins above are starting points until a calibration run shows how much scores vary by themselves (tasks 2.3 and 9.1 to 9.3 of [`deepeval-ai-evaluation`](openspec/changes/deepeval-ai-evaluation/tasks.md)).
- Try one case first, and check that A, B and C gave the model 4, 6 and 8 passages.
- C gives the model 8 of the 10 documents. A larger knowledge base may behave differently.

**Later experiments** (prompts, chunking, hybrid search, reranking) each need a new parameter and the pipeline step that honors it. The tables, batches and comparison stay. The [design](openspec/changes/ai-experiment-lab/design.md) explains each decision.

## 👥 Agents

Three agents answer one question together, on the admin page `/admin/agents`. Visitors keep the normal chat, where one model answers once and nothing checks it.

```
question -> Researcher -> Answerer -> Reviewer -> answer
                ^            ^           |
                |            +--rewrite--+
                +------more evidence-----+      (at most one retry)
```

| Agent | What it does | Model |
|---|---|---|
| **Researcher** | Searches with the exact question and keeps the same passages as the chat. Then it may make up to 3 more lookups, always through the [MCP tools](#-mcp-tools) | Gemini 3.5 Flash-Lite |
| **Answerer** | Writes the draft from the passages, at most 8, with the same rules as the chat | The one you choose |
| **Reviewer** | Checks the draft against the passages. It approves it, or sends it back once with its reasons | Gemini 3.5 Flash-Lite |

LangGraph connects them (`app/agents/graph.py`). Every limit is enforced by code, not left to a model.

**What one question costs:**

| | Answering model | Flash-Lite | Tool calls |
|---|---|---|---|
| Approved at once | 1 request | 2 requests | 1 to 4 |
| At most | 2 requests | 4 requests | 7 |

A request to the answering model that fails for the moment may be sent once more. Each search also makes one embedding request. These requests aren't counted in the budgets of AI Evaluation, but they use the same daily quotas.

**The review status:**
- **Approved:** the Reviewer found every claim supported.
- **Not approved:** the second draft was rejected too, couldn't be written, or the first one was rejected after 45 seconds. You still get the last draft, with the reasons.
- **Not reviewed:** the Reviewer's model gave no verdict.

A model that fails doesn't lose the answer. Without the Researcher's model, the first search is used. Without the Answerer's, you get the passages.

**From the command line,** which shows the cost and asks first:

```bash
python -m app.agents "What can Kai do?"
python -m app.agents "What can Kai do?" --model gemma-4-31b --yes
```

**Setting:** `AGENT_MODEL` names the model of the Researcher and the Reviewer, a key of the [model list](#chat-models) that supports tools and JSON. The default is `gemini-3.5-flash-lite`.

Nothing is stored. With [Datadog](#observability-optional) on, each question is one trace, with a span for every agent and tool call. LangSmith, which comes with LangGraph, is always switched off.

## 🔌 MCP tools

The Model Context Protocol (MCP) is a standard way for AI apps to call tools. The MeetKai MCP server in `app/mcp_server/` offers three tools that look things up in the knowledge base:

| Tool | What it does | Input |
|---|---|---|
| `search_knowledge_base` | Finds the passages closest to a query, each with the chunk ID to cite | `query`, `top_k` (1 to 20, default 6) |
| `get_document_metadata` | Lists the documents, or describes one, without their text | `document_id` (optional) |
| `get_document_chunks` | Reads a document's passages in order | `document_id`, `first_passage` (default 1), `count` (1 to 5, default 5) |

- **Read-only.** The tools use `SUPABASE_ANON_KEY`, which the database only lets read the passages. [Check this once](DEPLOYMENT.md#9-optional-check-the-mcp-tools-access) before you use them.
- **Limited.** Unknown or out-of-range input is refused before any work. A result has at most 50,000 characters of passages, and a call ends after 15 seconds.
- **Not on the internet.** The deployed site has no address for the server. The [agents](#-agents) use it inside the app.

**Use it from a desktop MCP client**, such as Claude Desktop. Add this to the client's configuration, with your own paths:

```json
{
  "mcpServers": {
    "meetkai": {
      "command": "C:\\path\\to\\yt-rag\\venv_yt_rag\\Scripts\\python.exe",
      "args": ["-m", "app.mcp_server"],
      "env": {"PYTHONPATH": "C:\\path\\to\\yt-rag"}
    }
  }
}
```

The client starts the server itself, and the server reads its settings from the project's `.env`. Each search makes one embedding request; the other two tools make none. The client sends what the tools return to its own AI model.

## 🤖 Agent Orchestrator

A separate learning example in [`orchestrator/`](orchestrator/README.md). A back-end agent writes a small FastAPI app, a front-end agent writes the page that calls it, and a reviewer agent checks both. An orchestrator routes each review issue to the agent that owns it until the reviewer approves. It uses the same `OPENAI_*` settings as the app, so it runs on Gemini's free tier, and it needs no Supabase settings.

```bash
python -m orchestrator "a to-do list app"
```

See [orchestrator/README.md](orchestrator/README.md) for the flow, the options, what each run saves and how to run the generated app.

## 🛠️ Development

### Running checks locally

CI (GitHub Actions, [.github/workflows/ci.yml](.github/workflows/ci.yml)) runs these same checks on every push and pull request to `main`. You don't need API keys to run them. The tests use placeholder settings and replace OpenAI, Anthropic and Supabase with test doubles, even if your machine has a real `.env`.

```bash
# Install runtime + development dependencies (pytest, ruff)
pip install -r requirements-dev.txt

# Lint (same pinned ruff version and rule set as CI)
ruff check .

# Tests (offline, no credentials needed)
pytest

# Optional: check that the Docker image still builds
docker build -t yt-rag:ci .
```

`test_setup.py`, `verify_rag.py` and `check_dimensions.py` are manual scripts that talk to real services. `pytest` does not run them.

## 🤝 Contributing

1. Fork the repository
2. Create a feature branch (`git checkout -b feature/amazing-feature`)
3. Commit changes (`git commit -m 'Add amazing feature'`)
4. Push to branch (`git push origin feature/amazing-feature`)
5. Open a Pull Request

## 📄 License

This project is licensed under the MIT License - see the [LICENSE](LICENSE) file for details.

## 🙋‍♂️ Support
---

**Built with ❤️ for the developer community**

*This project demonstrates modern RAG architecture patterns and is perfect for learning, prototyping, or building production applications.*

<!-- sponsors --><!-- sponsors -->
