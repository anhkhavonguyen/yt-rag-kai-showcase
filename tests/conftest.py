"""
Shared test setup.

The application reads its settings and builds its service objects when modules
are imported, so placeholder settings must be in the environment before
anything under `app` is imported. Environment variables take precedence over a
developer's local `.env`, so real credentials are never used by the tests.
"""

import importlib
import os

PLACEHOLDER_SETTINGS = {
    "SUPABASE_URL": "https://placeholder.supabase.co",
    "SUPABASE_ANON_KEY": "placeholder-anon-key",
    "SUPABASE_SERVICE_ROLE_KEY": "placeholder-service-role-key",
    "OPENAI_API_KEY": "placeholder-openai-key",
    "OPENAI_BASE_URL": "",  # empty = default OpenAI endpoint
    "OPENAI_CHAT_MODEL": "test-chat-model",
    "OPENAI_EMBED_MODEL": "test-embed-model",
    "EMBEDDING_DIMENSIONS": "1536",
    "EMBEDDING_BATCH_SIZE": "100",
    "EMBEDDING_SEND_DIMENSIONS": "true",
    "ANTHROPIC_API_KEY": "placeholder-anthropic-key",
    "AI_PROVIDER": "openai",
    # More chat models: no key, nothing paid, and only the built-in entries.
    "OPENROUTER_API_KEY": "",
    "OPENROUTER_ALLOW_PAID": "false",
    "LLM_MODELS": "{}",
    # The built-in value. It needs the Gemini endpoint, so it is skipped unless a test sets that.
    "CHAT_FALLBACK_MODELS": "gemini-3.5-flash-lite",
    "AGENT_MODEL": "gemini-3.5-flash-lite",
    "EVAL_CHAT_MODEL": "",  # empty = the configured chat model
    "SEED_TOKEN": "",  # empty = /seed open; tests that need a token set it explicitly
    "ENVIRONMENT": "test",
    # Datadog tracing stays off: no key, and switched off as a second guard.
    "DD_API_KEY": "",
    "OBSERVABILITY_ENABLED": "false",
    # Datadog application key for `python -m evals` experiments: never used by tests.
    "DD_APP_KEY": "",
    # DeepEval (app/evaluation/): no telemetry, no .env loading, no file writes.
    "DEEPEVAL_TELEMETRY_OPT_OUT": "1",
    "DEEPEVAL_DISABLE_DOTENV": "1",
    "DEEPEVAL_FILE_SYSTEM": "READ_ONLY",
}

# Direct assignment (not setdefault): overwrite anything already in the shell.
os.environ.update(PLACEHOLDER_SETTINGS)

import openai  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import app.core.database  # noqa: E402
import app.evaluation.judge  # noqa: E402
import app.main  # noqa: E402
from app.core import observability  # noqa: E402
from app.services.chat import ChatUnavailableError, chat_service  # noqa: E402
from app.services.embedding import embedding_service  # noqa: E402
from app.services.llm import openai_compatible, openrouter  # noqa: E402
from app.services.rag import rag_service  # noqa: E402


# The HTTP library of the installed OpenAI SDK: httpx, or a successor with the same interface.
sdk_http = importlib.import_module(openai.DefaultHttpxClient.__mro__[1].__module__.split(".")[0])
SDK_REQUEST = sdk_http.Request("POST", "https://example.invalid/chat/completions")


def sdk_status_error(status, text, headers=None, body=None):
    """The OpenAI SDK's exception for a response with this status, as its client raises it.

    Made from a real request and response, because newer SDK versions read both.
    """
    client = openai.OpenAI(api_key="x", base_url="https://example.invalid")
    response = sdk_http.Response(status, headers=headers, request=SDK_REQUEST)
    return client._make_status_error(text, body=body or {"message": text}, response=response)


class _ForbiddenClient:
    """Stands in for a real API client; any use fails the test."""

    def __init__(self, name: str):
        self._name = name

    def __getattr__(self, attr):
        raise AssertionError(f"Test tried to use the real {self._name} client ({attr})")


@pytest.fixture(autouse=True)
def block_external_services(monkeypatch):
    """Guarantee no test reaches OpenAI, Anthropic, OpenRouter or Supabase."""

    def forbid_supabase(*args, **kwargs):
        raise AssertionError("Test tried to create a Supabase client")

    def forbid_judge_client(*args, **kwargs):
        raise AssertionError("Test tried to create a real judge client")

    # The model layer turns errors into failures a caller may handle, so an attempt
    # is also remembered and fails the test at its end.
    attempts: list[str] = []

    def forbid_listed_models(*args, **kwargs):
        attempts.append("create a real client for a listed chat model")
        raise AssertionError("Test tried to create a real client for a listed chat model")

    def forbid_checks(*args, **kwargs):
        attempts.append("read from OpenRouter")
        raise AssertionError("Test tried to read from OpenRouter")

    monkeypatch.setattr(openai_compatible, "AsyncOpenAI", forbid_listed_models)
    monkeypatch.setattr(openrouter, "_client", forbid_checks)
    monkeypatch.setattr(app.core.database, "create_client", forbid_supabase)
    monkeypatch.setattr(embedding_service, "openai_client", _ForbiddenClient("OpenAI embeddings"))
    monkeypatch.setattr(chat_service, "client", _ForbiddenClient("chat model"))
    monkeypatch.setattr(app.evaluation.judge, "AsyncOpenAI", forbid_judge_client)
    monkeypatch.setattr(app.evaluation.judge, "OpenAI", forbid_judge_client)
    yield
    assert not attempts, f"Test tried to {attempts[0]}"


@pytest.fixture(autouse=True)
def block_datadog(monkeypatch):
    """Guarantee no test loads the Datadog SDK or sends spans; tracing starts and ends off."""

    attempts: list[str] = []

    # setup() turns its own errors into "tracing off", so record the attempt
    # and fail the test at teardown rather than relying on the raise.
    def forbid_sdk(*args, **kwargs):
        attempts.append("load the Datadog SDK")
        raise AssertionError("Test tried to load the Datadog SDK")

    def forbid_recorder(*args, **kwargs):
        attempts.append("create a DatadogRecorder")
        raise AssertionError("Test tried to create a DatadogRecorder")

    monkeypatch.setattr(observability, "_load_llmobs", forbid_sdk)
    monkeypatch.setattr(observability, "DatadogRecorder", forbid_recorder)
    observability.reset()
    yield
    observability.reset()
    assert not attempts, f"Test tried to {attempts[0]}"


class FakeRecorder:
    """Test double for a tracing backend: keeps every span as a dict, in start order.

    Each span has kind, name, model, provider, parent (the parent span dict or
    None), trace_id, input, output, metadata, metrics, tags, error
    ({"type", "http_status"} or None), finished, and evaluations (a list of
    {"label", "metric_type", "value", "assessment", "after_finish"}).
    """

    def __init__(self):
        self.spans: list[dict] = []
        self.flushes = 0

    def start(self, kind, name, model, provider, parent):
        span = {
            "kind": kind, "name": name, "model": model, "provider": provider, "parent": parent,
            "trace_id": parent["trace_id"] if parent else f"trace-{len(self.spans) + 1}",
            "input": None, "output": None, "metadata": {}, "metrics": {}, "tags": {},
            "error": None, "finished": False, "evaluations": [],
        }
        self.spans.append(span)
        return span

    def annotate(self, raw, *, input, output, metadata, metrics, tags):
        raw.update(input=input, output=output, metadata=dict(metadata), metrics=dict(metrics), tags=dict(tags))

    def fail(self, raw, error_type, http_status):
        raw["error"] = {"type": error_type, "http_status": http_status}

    def finish(self, raw):
        raw["finished"] = True

    def evaluate(self, raw, label, metric_type, value, assessment):
        raw["evaluations"].append({
            "label": label, "metric_type": metric_type, "value": value,
            "assessment": assessment, "after_finish": raw["finished"],
        })

    def evaluations(self, span: dict) -> dict:
        """A span's evaluations by label: {label: (value, assessment)}."""
        return {e["label"]: (e["value"], e["assessment"]) for e in span["evaluations"]}

    def trace_id(self, raw):
        return raw["trace_id"]

    def flush(self):
        self.flushes += 1

    def of_kind(self, kind: str) -> list[dict]:
        return [span for span in self.spans if span["kind"] == kind]

    def roots(self) -> list[dict]:
        return [span for span in self.spans if span["parent"] is None]

    def children(self, span: dict) -> list[dict]:
        return [child for child in self.spans if child["parent"] is span]

    def dump(self) -> str:
        """Every recorded value as one string, for "appears nowhere" checks."""
        return repr([{key: value for key, value in span.items() if key != "parent"} for span in self.spans])


@pytest.fixture
def recorder():
    """Tracing on, into a FakeRecorder, with text capture on."""
    fake = FakeRecorder()
    observability.use_recorder(fake)
    return fake


class FakeEmbeddingService:
    """Returns a fixed-size vector per text and records what it was asked to embed."""

    def __init__(self, dimensions: int = 3):
        self.dimensions = dimensions
        self.embedded_texts: list[str] = []
        self.error: Exception | None = None  # set to make every call raise

    async def embed_texts(self, texts):
        if self.error:
            raise self.error
        self.embedded_texts.extend(texts)
        return [[float(i)] * self.dimensions for i, _ in enumerate(texts)]

    async def embed_query(self, query):
        return (await self.embed_texts([query]))[0]


class FakeDatabase:
    """In-memory stand-in for the Supabase-backed `db` object."""

    def __init__(self, search_results=None, healthy: bool = True):
        self.search_results = list(search_results or [])
        self.healthy = healthy
        self.upserted: list[dict] = []
        self.stored: dict[str, dict] = {}  # the table's chunks, by chunk ID
        self.writes: list[str] = []  # "upsert" / "delete", in call order
        self.search_calls: list[tuple[list[float], int]] = []
        self.upsert_error: Exception | None = None  # set to make upsert_chunks raise
        self.delete_error: Exception | None = None  # set to make delete_chunks_except raise
        self.connect_error: Exception | None = None  # set to make connect raise
        self.connected = False

    async def connect(self):
        if self.connect_error:
            raise self.connect_error
        self.connected = True

    async def disconnect(self):
        self.connected = False

    def store(self, *chunk_ids: str) -> None:
        """Put chunks in the table, as if seeded earlier."""
        for chunk_id in chunk_ids:
            self.stored[chunk_id] = {"chunk_id": chunk_id, "source": "old.md", "text": f"old {chunk_id}"}

    async def upsert_chunks(self, chunks):
        self.writes.append("upsert")
        if self.upsert_error:
            raise self.upsert_error
        self.upserted.extend(chunks)
        for chunk in chunks:
            self.stored[chunk["chunk_id"]] = chunk
        return len(chunks)

    async def delete_chunks_except(self, keep_chunk_ids):
        self.writes.append("delete")
        if self.delete_error:
            raise self.delete_error
        keep = set(keep_chunk_ids)
        stale = [chunk_id for chunk_id in self.stored if chunk_id not in keep]
        for chunk_id in stale:
            del self.stored[chunk_id]
        return len(stale)

    async def vector_search(self, query_embedding, top_k=6):
        self.search_calls.append((query_embedding, top_k))
        return self.search_results[:top_k]

    async def list_chunk_texts(self):
        """Read-only, like the real method: every stored chunk's ID and text."""
        return [{"chunk_id": chunk_id, "text": chunk.get("text", "")} for chunk_id, chunk in self.stored.items()]

    async def health_check(self):
        return self.healthy


class FakeChatService:
    """Returns a canned answer and records the context it was given."""

    def __init__(self, answer: str = "Answer."):
        self.answer = answer
        self.calls: list[tuple[str, list[dict]]] = []
        self.unavailable = False  # set to simulate the model being unavailable

    async def generate_answer(self, query, context_blocks):
        self.calls.append((query, context_blocks))
        if self.unavailable:
            raise ChatUnavailableError("Chat model request failed (RateLimitError)")
        return self.answer


class FakeEvaluationStore:
    """In-memory stand-in for app.evaluation.store.EvaluationStore, with the same methods.

    Runs are dicts keyed by ID; results are lists per run. `calls` lists each
    method called, in order. Set `is_ready = False` to simulate missing tables.
    """

    def __init__(self):
        self.is_ready = True
        self.runs: dict[str, dict] = {}
        self.results: dict[str, list[dict]] = {}
        self.calls: list[str] = []

    @staticmethod
    def _now(now):
        from app.evaluation.store import utc_now
        return now or utc_now()

    @staticmethod
    def _iso(moment):
        from datetime import timezone
        return moment.astimezone(timezone.utc).isoformat()

    def ready(self):
        self.calls.append("ready")
        return self.is_ready

    def mark_stale_interrupted(self, now=None):
        from app.evaluation.store import is_stale
        self.calls.append("mark_stale_interrupted")
        now = self._now(now)
        for run in self.runs.values():
            if is_stale(run, now):
                run.update(status="interrupted", finished_at=self._iso(now))

    def active_run(self, now=None):
        from app.evaluation.store import is_stale
        self.calls.append("active_run")
        now = self._now(now)
        running = [r for r in self.runs.values() if r["status"] == "running" and not is_stale(r, now)]
        return max(running, key=lambda r: r["started_at"]) if running else None

    def create_run(self, run):
        self.calls.append("create_run")
        now = self._iso(self._now(None))
        self.runs[run["id"]] = {"summary": None, "requests": {}, "error": None, "finished_at": None,
                                "started_at": now, "heartbeat_at": now, **run}
        self.results[run["id"]] = []

    def add_result(self, run_id, result, requests, now=None):
        self.calls.append("add_result")
        self.results[run_id].append({**result, "run_id": run_id})
        self.runs[run_id].update(heartbeat_at=self._iso(self._now(now)), requests=dict(requests))

    def heartbeat(self, run_id, requests, now=None):
        self.calls.append("heartbeat")
        self.runs[run_id].update(heartbeat_at=self._iso(self._now(now)), requests=dict(requests))

    def finish_run(self, run_id, status, summary, requests, error=None, now=None):
        self.calls.append("finish_run")
        moment = self._iso(self._now(now))
        self.runs[run_id].update(status=status, summary=summary, requests=dict(requests), error=error,
                                 heartbeat_at=moment, finished_at=moment)

    def requests_since(self, start):
        self.calls.append("requests_since")
        totals: dict[str, int] = {}
        for run in self.runs.values():
            if run["started_at"] >= self._iso(start):
                for model, count in run.get("requests", {}).items():
                    totals[model] = totals.get(model, 0) + count
        return totals

    def results_count(self, run_id):
        self.calls.append("results_count")
        return len(self.results.get(run_id, []))

    def list_runs(self, limit=20):
        self.calls.append("list_runs")
        limit = max(1, min(limit, 100))
        ordinary = [run for run in self.runs.values() if not run.get("experiment_id")]
        return sorted(ordinary, key=lambda r: r["started_at"], reverse=True)[:limit]

    def get_run(self, run_id):
        self.calls.append("get_run")
        run = self.runs.get(str(run_id))
        if run is None:
            return None
        return {**run, "results": sorted(self.results[str(run_id)], key=lambda r: r["position"])}


class FakeExperimentStore:
    """In-memory stand-in for app.experiments.store.ExperimentStore.

    Reads runs and results from the FakeEvaluationStore it is given, as the real
    one reads the evaluation tables.
    """

    def __init__(self, evaluations):
        self.evaluations = evaluations
        self.is_ready = True
        self.experiments: dict[str, dict] = {}

    def ready(self):
        return self.is_ready

    def create(self, experiment):
        from datetime import datetime, timezone
        row = {"number": len(self.experiments) + 1, "hypothesis": None, "status": "draft", "controlled": None,
               "conclusion": None, "created_at": datetime.now(timezone.utc).isoformat(), "started_at": None,
               "completed_at": None, "archived_at": None, **experiment}
        self.experiments[row["id"]] = row
        return dict(row)

    def list(self):
        return [dict(row) for row in sorted(self.experiments.values(), key=lambda r: -r["number"])]

    def get(self, experiment_id):
        row = self.experiments.get(experiment_id)
        return dict(row) if row else None

    def get_by_number(self, number):
        return next((dict(row) for row in self.experiments.values() if row["number"] == number), None)

    def update(self, experiment_id, values):
        self.experiments[experiment_id].update(values)

    def update_draft(self, experiment_id, values):
        if self.experiments[experiment_id]["status"] != "draft":
            return False
        self.update(experiment_id, values)
        return True

    def delete_draft(self, experiment_id):
        if self.experiments[experiment_id]["status"] != "draft":
            return False
        del self.experiments[experiment_id]
        return True

    def runs(self, experiment_id):
        # In the order they were created: runs made within one clock tick share a start time.
        return [dict(run) for run in self.evaluations.runs.values() if run.get("experiment_id") == experiment_id]

    def results(self, run_ids):
        from app.experiments.store import _slim
        texts = {"answer", "question", "expected_answer"}
        return [_slim({k: v for k, v in row.items() if k not in texts})
                for run_id in run_ids for row in self.evaluations.results.get(run_id, [])]

    def case_results(self, run_ids, case_id):
        return [dict(row) for run_id in run_ids for row in self.evaluations.results.get(run_id, [])
                if row["case_id"] == case_id]


@pytest.fixture
def fake_store():
    return FakeEvaluationStore()


@pytest.fixture
def fake_experiments(fake_store):
    return FakeExperimentStore(fake_store)


@pytest.fixture
def fake_embedding():
    return FakeEmbeddingService()


@pytest.fixture
def fake_db():
    return FakeDatabase()


@pytest.fixture
def fake_chat():
    return FakeChatService()


@pytest.fixture
def rag(monkeypatch, fake_embedding, fake_db, fake_chat):
    """The real `rag_service` with its external dependencies replaced by fakes."""
    monkeypatch.setattr(rag_service, "embedding_service", fake_embedding)
    monkeypatch.setattr(rag_service, "db", fake_db)
    monkeypatch.setattr(rag_service, "chat_service", fake_chat)
    return rag_service


@pytest.fixture
def client():
    """HTTP client for the app.

    Deliberately not used as a context manager: that would run the FastAPI
    lifespan, which connects to Supabase.
    """
    return TestClient(app.main.app)
