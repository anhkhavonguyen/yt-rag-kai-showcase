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
    async def slow_answer(question, top_k=6):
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
    async def broken(question, top_k=6):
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
