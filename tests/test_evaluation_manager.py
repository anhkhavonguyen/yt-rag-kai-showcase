"""The web process's single background run: start returns at once, one run at a time, shutdown interrupts."""

import asyncio

import pytest

from app.evaluation import runner
from app.evaluation.manager import EvaluationManager
from app.evaluation.runner import RunRequest
from test_evaluation_runner import ROWS, FakeBackend, eval_settings, seed_defaults


@pytest.fixture
def pipeline(rag, fake_db):
    seed_defaults(fake_db)
    fake_db.search_results = list(ROWS)
    return rag


class GatedBackend(FakeBackend):
    """Waits in `load` until released, so the run stays in progress."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.release = None

    def load(self):
        import time
        while self.release is not None and not self.release.is_set():
            time.sleep(0.01)
        super().load()


def test_start_returns_before_the_run_finishes(pipeline, fake_store):
    async def scenario():
        manager = EvaluationManager()
        backend = GatedBackend()
        import threading
        backend.release = threading.Event()
        prepared = await manager.start(RunRequest(tags=["smoke"]), store=fake_store, rag=pipeline,
                                       settings=eval_settings(), backend=backend)
        running_then = manager.is_running()
        stored_then = fake_store.runs[prepared.id]["status"]
        backend.release.set()
        final = await manager.wait()
        return prepared, running_then, stored_then, final

    prepared, running_then, stored_then, final = asyncio.run(scenario())

    assert running_then is True
    assert stored_then == "running"
    assert final == "completed"
    assert fake_store.runs[prepared.id]["status"] == "completed"
    assert fake_store.runs[prepared.id]["trigger"] == "admin"


def test_a_second_start_while_running_is_refused(pipeline, fake_store):
    async def scenario():
        import threading
        manager = EvaluationManager()
        backend = GatedBackend()
        backend.release = threading.Event()
        await manager.start(RunRequest(tags=["smoke"]), store=fake_store, rag=pipeline,
                            settings=eval_settings(), backend=backend)
        try:
            with pytest.raises(runner.RunActive):
                await manager.start(RunRequest(case_ids=["rates"]), store=fake_store, rag=pipeline,
                                    settings=eval_settings(), backend=FakeBackend())
        finally:
            backend.release.set()
            await manager.wait()

    asyncio.run(scenario())

    assert len(fake_store.runs) == 1


def test_shutdown_leaves_the_run_interrupted(pipeline, fake_store, monkeypatch):
    async def slow_answer(question, top_k=6, config=None):
        await asyncio.sleep(30)

    monkeypatch.setattr(pipeline, "answer_with_passages", slow_answer)

    async def scenario():
        manager = EvaluationManager()
        prepared = await manager.start(RunRequest(tags=["smoke"]), store=fake_store, rag=pipeline,
                                       settings=eval_settings(), backend=FakeBackend())
        await asyncio.sleep(0.05)  # the task is now waiting on the pipeline
        await manager.shutdown(timeout=2)
        return prepared

    prepared = asyncio.run(scenario())

    run = fake_store.runs[prepared.id]
    assert run["status"] == "interrupted"
    assert run["error"] == "Cancelled"


def test_an_exception_inside_the_task_fails_the_run_by_type(pipeline, fake_store, monkeypatch):
    async def broken(question, top_k=6, config=None):
        raise ValueError("provider detail secret-xyz")

    monkeypatch.setattr(pipeline, "answer_with_passages", broken)

    async def scenario():
        manager = EvaluationManager()
        prepared = await manager.start(RunRequest(case_ids=["who-is-kai"]), store=fake_store, rag=pipeline,
                                       settings=eval_settings(), backend=FakeBackend())
        return prepared, await manager.wait()

    prepared, final = asyncio.run(scenario())

    run = fake_store.runs[prepared.id]
    assert final == "failed"
    assert run["status"] == "failed" and run["error"] == "ValueError"
    assert "secret-xyz" not in repr(run)


def test_shutdown_with_no_run_does_nothing():
    asyncio.run(EvaluationManager().shutdown())


# --- Several runs in a row (an experiment's batch) -----------------------------------------


class Sequence:
    """Runs `case_ids` one run after another, as app/experiments/runner.py does."""

    def __init__(self, store, rag, case_ids, backend=None):
        self.store, self.rag, self.case_ids = store, rag, case_ids
        self.backend = backend or FakeBackend()
        self.run_id, self.started = None, []

    async def _create(self, case_id):
        prepared = await runner.preflight(RunRequest(case_ids=[case_id]), store=self.store, rag=self.rag,
                                          settings=eval_settings(), trigger="admin")
        self.store.create_run(prepared.row())
        self.started.append(prepared.id)
        return prepared

    async def begin(self):
        self.first = await self._create(self.case_ids[0])
        self.run_id = self.first.id
        return self

    async def run(self, track):
        for position, case_id in enumerate(self.case_ids):
            track(None)
            prepared = self.first if position == 0 else await self._create(case_id)
            track(prepared.id)
            await runner.execute(prepared, store=self.store, rag=self.rag, settings=eval_settings(),
                                 backend=self.backend)
        return "done"


def test_a_sequence_runs_every_run_and_blocks_others_meanwhile(pipeline, fake_store):
    async def scenario():
        import threading
        manager = EvaluationManager()
        backend = GatedBackend()
        backend.release = threading.Event()
        sequence = Sequence(fake_store, pipeline, ["who-is-kai", "rates"], backend)
        await manager.start_sequence(sequence.begin, store=fake_store)
        try:
            assert manager.active_run_id == sequence.run_id
            with pytest.raises(runner.RunActive):
                await manager.start(RunRequest(case_ids=["rates"]), store=fake_store, rag=pipeline,
                                    settings=eval_settings(), backend=FakeBackend())
            with pytest.raises(runner.RunActive):
                await manager.start_sequence(Sequence(fake_store, pipeline, ["rates"]).begin, store=fake_store)
        finally:
            backend.release.set()
        return await manager.wait()

    assert asyncio.run(scenario()) == "done"
    assert [run["status"] for run in fake_store.runs.values()] == ["completed", "completed"]


def test_an_ordinary_run_blocks_a_sequence(pipeline, fake_store):
    async def scenario():
        import threading
        manager = EvaluationManager()
        backend = GatedBackend()
        backend.release = threading.Event()
        await manager.start(RunRequest(case_ids=["rates"]), store=fake_store, rag=pipeline,
                            settings=eval_settings(), backend=backend)
        try:
            with pytest.raises(runner.RunActive):
                await manager.start_sequence(Sequence(fake_store, pipeline, ["rates"]).begin, store=fake_store)
        finally:
            backend.release.set()
            await manager.wait()

    asyncio.run(scenario())
    assert len(fake_store.runs) == 1


def test_a_refused_sequence_leaves_the_manager_idle(pipeline, fake_store):
    async def scenario():
        manager = EvaluationManager()
        with pytest.raises(runner.SelectionRefused):
            await manager.start_sequence(Sequence(fake_store, pipeline, ["nope"]).begin, store=fake_store)
        return manager.is_running()

    assert asyncio.run(scenario()) is False
    assert fake_store.runs == {}


def test_shutdown_during_the_second_run_interrupts_it_and_starts_no_third(pipeline, fake_store, monkeypatch):
    answer = pipeline.answer_with_passages
    second_started = []

    async def slow_second(question, top_k=6, config=None):
        if question == "What are Kai's rates?":
            second_started.append(question)
            await asyncio.sleep(30)
        return await answer(question, top_k, config=config)

    monkeypatch.setattr(pipeline, "answer_with_passages", slow_second)

    async def scenario():
        manager = EvaluationManager()
        sequence = Sequence(fake_store, pipeline, ["who-is-kai", "rates", "dxc-project"])
        await manager.start_sequence(sequence.begin, store=fake_store)
        for _ in range(200):
            if second_started:
                break
            await asyncio.sleep(0.01)
        await manager.shutdown(timeout=2)
        return sequence

    sequence = asyncio.run(scenario())

    assert [fake_store.runs[run_id]["status"] for run_id in sequence.started] == ["completed", "interrupted"]
