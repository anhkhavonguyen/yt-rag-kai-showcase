"""
The single evaluation run of the web process, started from the dashboard.

`start()` runs the pre-flight checks inside the request, creates the run and
returns at once; the cases are evaluated in a background task. One run at a
time: a local task, or a running run in the database (started by the CLI or
another instance), refuses a new one. At shutdown the task is cancelled and the
run marked interrupted. Design: openspec/changes/deepeval-ai-evaluation/design.md,
Decision 9.

`start_sequence()` does the same for several runs in a row (an experiment's
batch, app/experiments/), under the same lock and task.
"""

import asyncio
import logging
from typing import Any, Awaitable, Callable, Optional

from . import runner

logger = logging.getLogger(__name__)

SHUTDOWN_WAIT_S = 5.0


class EvaluationManager:
    def __init__(self):
        self._task: Optional[asyncio.Task] = None
        self._run_id: Optional[str] = None
        self._store = None
        self._lock = asyncio.Lock()

    @property
    def active_run_id(self) -> Optional[str]:
        return self._run_id if self.is_running() else None

    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self, request: runner.RunRequest, *, store, rag, settings, trigger: str = "admin",
                    backend: Optional[runner.MetricBackend] = None) -> runner.PreparedRun:
        """Check, create and schedule a run; return before any case is evaluated. Raises PreflightError."""
        async with self._lock:
            if self.is_running():
                raise runner.RunActive("Another evaluation run is active")
            prepared = await runner.preflight(request, store=store, rag=rag, settings=settings, trigger=trigger)
            store.create_run(prepared.row())
            self._store, self._run_id = store, prepared.id
            self._task = asyncio.create_task(
                runner.execute(prepared, store=store, rag=rag, settings=settings, backend=backend),
                name=f"evaluation-{prepared.id}",
            )
            logger.info("Evaluation run %s started: %s cases", prepared.id, len(prepared.cases))
            return prepared

    async def start_sequence(self, begin: Callable[[], Awaitable[Any]], *, store) -> Any:
        """Schedule several runs that follow one another; return before any case is evaluated.

        `begin` makes the pre-flight checks and creates the first run, raising
        PreflightError to refuse. It returns an object with that run's `run_id`
        and a coroutine method `run(track)`, which calls `track` with the ID of
        each run as it starts, and with None between runs.
        """
        async with self._lock:
            if self.is_running():
                raise runner.RunActive("Another evaluation run is active")
            sequence = await begin()
            self._store = store
            self._track(sequence.run_id)
            self._task = asyncio.create_task(sequence.run(self._track), name=f"evaluations-{sequence.run_id}")
            return sequence

    def _track(self, run_id: Optional[str]) -> None:
        self._run_id = run_id

    async def wait(self) -> Optional[str]:
        """Wait for the current run to finish; its final status, or None when idle."""
        if self._task is None:
            return None
        return await self._task

    async def shutdown(self, timeout: float = SHUTDOWN_WAIT_S) -> None:
        """Cancel the running task and make sure its run ends `interrupted`. Best effort."""
        task = self._task
        if task is None or task.done():
            return
        task.cancel()
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout)
        except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
            pass
        if not task.done() and self._store is not None and self._run_id is not None:
            # The task didn't finish in time: record the interruption ourselves.
            try:
                self._store.finish_run(self._run_id, "interrupted", None, {}, error="Shutdown")
            except Exception as exc:
                logger.error("Could not mark evaluation run %s interrupted: %s", self._run_id, type(exc).__name__)


manager = EvaluationManager()
