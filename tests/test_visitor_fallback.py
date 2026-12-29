"""The fallback for visitors: which models may answer, in which order, how long, and for whom.

The real ChatService, model layer and pipeline run on fake provider clients and
a fake clock, as with the Blueprint's Gemini settings.
"""

import asyncio
import logging
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

import app.main
from app.core.config import Settings, get_settings
from app.services import rag as rag_module
from app.services.chat import ChatService
from app.services.llm import openai_compatible, registry
from app.services.llm.catalog import CatalogError
from app.services.pipeline_config import PipelineConfig

ROOT = Path(__file__).resolve().parents[1]
GEMINI = "https://generativelanguage.googleapis.com/v1beta/openai/"
QUESTION = "What can Kai do?"
ROWS = [{"chunk_id": "kai_expertise_v1#1", "source": "e.md", "text": "Kai builds AI apps.", "similarity": 0.8}]
FLASH, LITE = "gemini-3.5-flash", "gemini-3.5-flash-lite"
GEMMA, NEMOTRON = "google/gemma-4-31b-it:free", "nvidia/nemotron-3.5-super-vl:free"


class ProviderError(Exception):
    def __init__(self, status, headers=None):
        super().__init__("SECRET-xyz")
        self.status_code = status
        self.response = SimpleNamespace(headers=headers or {})


class APITimeoutError(Exception):
    pass


def reply(model):
    return SimpleNamespace(model=model, usage=None, choices=[SimpleNamespace(
        finish_reason="stop", message=SimpleNamespace(content=f"{model} says [kai_expertise_v1#1].", tool_calls=None))])


class ConfiguredClient:
    """The SDK client of the configured model. Remembers with how many retries it was called."""

    def __init__(self, world, retries):
        self._world, self._retries = world, retries
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def with_options(self, max_retries):
        return ConfiguredClient(self._world, max_retries)

    def _create(self, **request):
        self._world.retries.append(self._retries)
        return self._world.answer(request)


@pytest.fixture
def world(monkeypatch, rag, fake_db, fake_embedding):
    """`failing` maps a model ID to (seconds it takes, error). Every other model answers after a second."""
    state = SimpleNamespace(now=1000.0, failing={}, asked=[], messages=[], retries=[], slept=[], hosts=[])

    def answer(request):
        state.asked.append(request["model"])
        state.messages.append(request["messages"])
        seconds, error = state.failing.get(request["model"], (1, None))
        state.now += seconds
        if error:
            raise error
        return reply(request["model"])

    def client(**options):
        state.hosts.append(options["base_url"])

        async def create(**request):
            return answer(request)

        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))

    async def sleep(seconds):
        state.slept.append(seconds)

    settings = get_settings()
    for name, value in {"ai_provider": "openai", "openai_base_url": GEMINI, "openai_chat_model": FLASH,
                        "openrouter_api_key": "k", "chat_fallback_models": LITE}.items():
        monkeypatch.setattr(settings, name, value)
    monkeypatch.setattr(openai_compatible, "AsyncOpenAI", client)
    monkeypatch.setattr(openai_compatible, "asyncio", SimpleNamespace(
        wait_for=asyncio.wait_for, get_running_loop=asyncio.get_running_loop, sleep=sleep))
    monkeypatch.setattr(rag_module, "time", SimpleNamespace(time=lambda: state.now))
    fake_db.search_results = ROWS
    state.answer, state.settings, state.db, state.embedding = answer, settings, fake_db, fake_embedding
    chat = ChatService()
    chat.client = ConfiguredClient(state, settings.openai_max_retries)
    monkeypatch.setattr(rag, "chat_service", chat)
    state.rag = rag
    return state


def visit(client, question=QUESTION, **fields):
    response = client.post("/answer", json={"query": question, **fields})
    assert response.status_code == 200 and "SECRET" not in response.text
    return response.json()


# --- Visitors get the configured chat model first --------------------------------------------


def test_the_configured_model_answers_with_one_request(world, client):
    body = visit(client)

    assert world.asked == [FLASH]
    assert body["text"].startswith(f"{FLASH} says")


@pytest.mark.parametrize("value", ["nemotron-3.5-super-vl", "nvidia"])  # usable, and a wrong key
def test_the_model_of_evaluation_runs_never_answers_visitors_or_stops_the_start(world, client, monkeypatch, value):
    async def nothing(*args, **kwargs):
        return None

    for name in ("connect", "initialize_schema", "disconnect"):
        monkeypatch.setattr(app.main.db, name, nothing)
    monkeypatch.setattr(world.settings, "eval_chat_model", value)

    async def start():
        async with app.main.lifespan(app.main.app):
            pass

    asyncio.run(start())
    visit(client)

    assert world.asked == [FLASH]


def test_a_model_in_a_public_request_changes_nothing(world, client):
    visit(client, model="gemma-4-31b")

    assert world.asked == [FLASH] and world.hosts == []


# --- A fallback model can answer visitors -------------------------------------------------------


@pytest.mark.parametrize("error", [
    ProviderError(429), ProviderError(503), ProviderError(401), ProviderError(404), ProviderError(400),
    APITimeoutError("SECRET-xyz"), RuntimeError("SECRET-xyz")])
def test_flash_lite_answers_whatever_flash_failed_with(world, client, error):
    world.failing[FLASH] = 1, error

    body = visit(client)

    assert world.asked == [FLASH, LITE]
    assert body["text"].startswith(f"{LITE} says")
    assert body["citations"] == ["kai_expertise_v1#1"]
    assert body["debug"]["answer_mode"] == "generated"


def test_both_models_get_the_same_messages_and_search_runs_once(world, client):
    world.failing[FLASH] = 1, ProviderError(429)

    visit(client)

    assert world.messages[0] == world.messages[1]
    assert world.embedding.embedded_texts == [QUESTION]
    assert len(world.db.search_calls) == 1


def test_models_are_asked_in_the_listed_order_each_once(world, client):
    world.settings.chat_fallback_models = f"{LITE}, nemotron-3.5-super-vl,gemma-4-31b, {LITE}"
    for model in (FLASH, LITE, NEMOTRON):
        world.failing[model] = 1, ProviderError(503)

    body = visit(client)

    assert world.asked == [FLASH, LITE, NEMOTRON, GEMMA]
    assert body["text"].startswith(f"{GEMMA} says")


def test_visitors_get_the_passages_when_every_model_fails(world, client):
    world.failing = {FLASH: (1, ProviderError(429)), LITE: (1, ProviderError(429))}

    body = visit(client)

    assert world.asked == [FLASH, LITE]
    assert body["debug"]["answer_mode"] == "extractive"
    assert "Kai builds AI apps." in body["text"]


# --- A free fallback is on by default -------------------------------------------------------------


def test_the_built_in_fallback_is_flash_lite(monkeypatch, caplog):
    monkeypatch.delenv("CHAT_FALLBACK_MODELS")
    settings = Settings(_env_file=None, openai_base_url=GEMINI, openai_chat_model=FLASH)

    with caplog.at_level(logging.INFO):
        assert registry.announce_fallback(settings) == (LITE,)
    assert f"Fallback for visitors: {LITE}" in caplog.text


def test_the_documented_default_is_the_real_one():
    default = Settings.model_fields["chat_fallback_models"].default
    for name in ("README.md", ".env.example"):
        [first, *_] = re.findall(r"CHAT_FALLBACK_MODELS=(\S+)", (ROOT / name).read_text(encoding="utf-8"))
        assert first == default


@pytest.mark.parametrize("value", ["off", "OFF", "", "  "])
def test_the_fallback_can_be_turned_off(world, client, value):
    world.settings.chat_fallback_models = value
    world.failing[FLASH] = 1, ProviderError(429)

    body = visit(client)

    assert world.asked == [FLASH]
    assert body["debug"]["answer_mode"] == "extractive"


@pytest.mark.parametrize("change, reason", [
    ({"openai_base_url": "https://api.openai.com/v1"}, "another provider"),
    ({"openai_chat_model": LITE}, "it is the configured chat model"),
])
def test_an_unusable_or_identical_model_is_skipped_and_logged_once_at_the_start(world, client, monkeypatch, caplog,
                                                                                change, reason):
    for name, value in change.items():
        monkeypatch.setattr(world.settings, name, value)

    with caplog.at_level(logging.INFO):
        assert registry.announce_fallback(world.settings) == ()
        visit(client)
        visit(client)

    [line] = [r.getMessage() for r in caplog.records if "is skipped" in r.getMessage()]
    assert LITE in line and reason in line
    assert "Fallback for visitors: none" in caplog.text


@pytest.mark.parametrize("value, named", [("gemini-flash", "gemini-flash"), (f"{LITE},off", "off")])
def test_an_unknown_key_stops_the_start(world, value, named):
    world.settings.chat_fallback_models = value

    with pytest.raises(CatalogError, match=f"unknown model {named}"):
        registry.announce_fallback(world.settings)


def test_the_application_doesnt_start_with_an_unknown_key(world, monkeypatch):
    async def forbidden():
        raise AssertionError("the database was connected")

    monkeypatch.setattr(app.main.db, "connect", forbidden)
    monkeypatch.setattr(app.main.observability, "setup", lambda settings: False)
    world.settings.chat_fallback_models = "gemini-flash"

    async def start():
        async with app.main.lifespan(app.main.app):
            pass

    with pytest.raises(CatalogError, match="gemini-flash"):
        asyncio.run(start())


# --- Fallback models are free -----------------------------------------------------------------------


@pytest.mark.parametrize("allow_paid", [True, False])
def test_a_paid_model_is_never_a_fallback(world, monkeypatch, allow_paid):
    monkeypatch.setattr(world.settings, "openrouter_allow_paid", allow_paid)
    monkeypatch.setattr(world.settings, "llm_models", {"llama-4-scout": {"host": "some-host"}})
    world.settings.chat_fallback_models = "llama-4-scout"

    with pytest.raises(CatalogError, match="has to be free"):
        registry.announce_fallback(world.settings)


# --- A fallback doesn't keep visitors waiting ---------------------------------------------------------


def test_the_configured_model_isnt_retried_while_a_fallback_is_there(world, client):
    world.failing[FLASH] = 1, ProviderError(429, {"Retry-After": "45"})

    visit(client)

    assert world.retries == [0]
    assert world.slept == [] and world.asked == [FLASH, LITE]


def test_with_the_fallback_off_the_configured_model_keeps_its_retries(world, client):
    world.settings.chat_fallback_models = "off"

    visit(client)

    assert world.retries == [world.settings.openai_max_retries] == [1]


def test_a_fallback_model_isnt_retried_either(world, client):
    world.settings.chat_fallback_models = "gemma-4-31b"
    world.failing = {FLASH: (1, ProviderError(503)), GEMMA: (1, ProviderError(503))}

    visit(client)

    assert world.asked == [FLASH, GEMMA] and world.slept == []


@pytest.mark.parametrize("seconds, asked", [
    ((30, 20), [FLASH, LITE]),        # 50 seconds have passed: no third model
    ((30, 10), [FLASH, LITE]),        # exactly 40
    ((30, 9), [FLASH, LITE, GEMMA]),
])
def test_no_further_model_after_40_seconds(world, client, seconds, asked):
    world.settings.chat_fallback_models = f"{LITE},gemma-4-31b"
    world.failing = {FLASH: (seconds[0], APITimeoutError()), LITE: (seconds[1], APITimeoutError())}

    body = visit(client)

    assert world.asked == asked
    assert body["debug"]["answer_mode"] == ("generated" if GEMMA in asked else "extractive")


# --- Visitors' questions reach only listed providers ------------------------------------------------------


def test_an_openrouter_key_alone_sends_no_visitors_question_there(world, client):
    world.failing = {FLASH: (1, ProviderError(429)), LITE: (1, ProviderError(429))}

    visit(client)

    assert world.asked == [FLASH, LITE]
    assert world.hosts == [GEMINI]


# --- The fallback is for visitors only -----------------------------------------------------------------------


def answer_with_passages(rag):
    return rag.answer_with_passages(QUESTION, config=PipelineConfig())


def answer_query(rag):  # as `python -m evals` and verify_rag.py call it
    return rag.answer_query(QUESTION, top_k=6)


@pytest.mark.parametrize("ask", [answer_with_passages, answer_query])
def test_evaluation_and_commands_never_use_a_fallback(world, ask):
    world.failing[FLASH] = 1, ProviderError(429)

    asyncio.run(ask(world.rag))

    assert world.asked == [FLASH]
    assert world.retries == [1]  # with the retries of the settings, as before


def test_an_evaluation_next_to_a_visitor_stays_without_a_fallback(world):
    """Both run in one event loop, so the fallback must not leak from one task into the other."""
    world.failing[FLASH] = 1, ProviderError(429)

    async def visitor():
        with registry.visitor_fallback():
            await asyncio.sleep(0)
            return await world.rag.answer_query(QUESTION)

    async def scenario():
        return await asyncio.gather(visitor(), answer_with_passages(world.rag), visitor())

    first, evaluated, second = asyncio.run(scenario())
    assert first["debug"]["answer_mode"] == second["debug"]["answer_mode"] == "generated"
    assert evaluated.response["debug"]["answer_mode"] == "extractive"


def test_only_the_answer_route_switches_the_fallback_on():
    files = [*ROOT.glob("*.py"), *(ROOT / "app").rglob("*.py"), *(ROOT / "evals").rglob("*.py")]
    using = [path.name for path in files if "with visitor_fallback(" in path.read_text(encoding="utf-8")]
    assert using == ["main.py"]


# --- What the log says ------------------------------------------------------------------------------------------


def test_the_log_names_both_models_and_the_kind_of_failure(world, client, caplog):
    world.failing[FLASH] = 1, ProviderError(429)

    with caplog.at_level(logging.INFO):
        visit(client)

    assert f"Chat model {FLASH} failed: busy" in caplog.text
    [line] = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Answer finished")]
    assert f"model={LITE} fallback=true" in line
    assert "SECRET" not in caplog.text
