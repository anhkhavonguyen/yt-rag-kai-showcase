"""
Evaluation runs and results in Supabase (tables from sql/eval_schema.sql).

Uses the backend's service-role client, the same short blocking calls as the
rest of the app. Never touches the knowledge base table.
Design: openspec/changes/deepeval-ai-evaluation/design.md, Decision 8.
"""

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional

logger = logging.getLogger(__name__)

RUNS, RESULTS = "eval_runs", "eval_results"
# Added by sql/experiment_schema.sql, which may not have been run: ordinary
# evaluations must work without these columns.
EXPERIMENT_RUN_COLUMNS = "experiment_id,configuration_key,experiment_batch"
USAGE_COLUMN = "usage"
# A running run whose heartbeat is older than this is treated as interrupted.
STALE_AFTER = timedelta(minutes=10)
DEFAULT_LIST_LIMIT, MAX_LIST_LIMIT = 20, 100


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat()


def _parse_time(value: Any) -> Optional[datetime]:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str) and value:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    return None


def is_stale(run: Mapping[str, Any], now: datetime) -> bool:
    """A `running` run that hasn't updated its heartbeat for STALE_AFTER."""
    heartbeat = _parse_time(run.get("heartbeat_at"))
    return run.get("status") == "running" and heartbeat is not None and now - heartbeat > STALE_AFTER


def effective_status(run: Mapping[str, Any], now: datetime) -> str:
    """The run's status, with a stale `running` run reported as `interrupted`."""
    return "interrupted" if is_stale(run, now) else run.get("status", "")


class EvaluationStore:
    """Reads and writes eval_runs and eval_results with the service-role client."""

    def __init__(self, database):
        self._database = database
        # Whether the experiment columns exist, as of the last ready().
        self._experiment_columns = False

    def _client(self):
        return self._database.get_client(admin=True)

    def _can_read(self, run_columns: str, result_columns: str) -> bool:
        client = self._client()
        client.table(RUNS).select(run_columns).limit(1).execute()
        client.table(RESULTS).select(result_columns).limit(1).execute()
        return True

    def ready(self) -> bool:
        """Whether both tables exist and can be read. Also notes whether the experiment columns do."""
        try:
            self._experiment_columns = self._can_read(f"id,{EXPERIMENT_RUN_COLUMNS}", f"id,{USAGE_COLUMN}")
            return True
        except Exception:
            self._experiment_columns = False
        try:
            return self._can_read("id", "id")
        except Exception as exc:
            logger.warning("Evaluation storage isn't ready (%s); run sql/eval_schema.sql", type(exc).__name__)
            return False

    def mark_stale_interrupted(self, now: Optional[datetime] = None) -> None:
        """Set `running` runs with a heartbeat older than STALE_AFTER to `interrupted`."""
        now = now or utc_now()
        (self._client().table(RUNS)
         .update({"status": "interrupted", "finished_at": _iso(now)})
         .eq("status", "running")
         .lt("heartbeat_at", _iso(now - STALE_AFTER))
         .execute())

    def active_run(self, now: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
        """The newest `running` run with a fresh heartbeat, if any."""
        now = now or utc_now()
        result = (self._client().table(RUNS)
                  .select("*")
                  .eq("status", "running")
                  .gte("heartbeat_at", _iso(now - STALE_AFTER))
                  .order("started_at", desc=True)
                  .limit(1)
                  .execute())
        rows = result.data or []
        return rows[0] if rows else None

    def create_run(self, run: Mapping[str, Any]) -> None:
        self._client().table(RUNS).insert(dict(run)).execute()

    def add_result(self, run_id: str, result: Mapping[str, Any], requests: Mapping[str, int],
                   now: Optional[datetime] = None) -> None:
        """Store one case's result, then bump the run's heartbeat and request counts.

        Without sql/experiment_schema.sql there is no column for `usage`, so it is left out.
        """
        client = self._client()
        row = {**result, "run_id": run_id}
        if not self._experiment_columns:
            row.pop(USAGE_COLUMN, None)
        client.table(RESULTS).insert(row).execute()
        client.table(RUNS).update({"heartbeat_at": _iso(now or utc_now()), "requests": dict(requests)}) \
            .eq("id", run_id).execute()

    def heartbeat(self, run_id: str, requests: Mapping[str, int], now: Optional[datetime] = None) -> None:
        self._client().table(RUNS).update({"heartbeat_at": _iso(now or utc_now()), "requests": dict(requests)}) \
            .eq("id", run_id).execute()

    def finish_run(self, run_id: str, status: str, summary: Optional[Mapping[str, Any]],
                   requests: Mapping[str, int], error: Optional[str] = None,
                   now: Optional[datetime] = None) -> None:
        now = now or utc_now()
        self._client().table(RUNS).update({
            "status": status,
            "summary": dict(summary) if summary is not None else None,
            "requests": dict(requests),
            "error": error,
            "heartbeat_at": _iso(now),
            "finished_at": _iso(now),
        }).eq("id", run_id).execute()

    def requests_since(self, start: datetime) -> Dict[str, int]:
        """Requests per model recorded by runs started at or after `start`."""
        result = self._client().table(RUNS).select("requests").gte("started_at", _iso(start)).execute()
        totals: Dict[str, int] = {}
        for row in result.data or []:
            for model, count in (row.get("requests") or {}).items():
                if isinstance(count, int):
                    totals[model] = totals.get(model, 0) + count
        return totals

    def results_count(self, run_id: str) -> int:
        """How many results a run has stored, without fetching them."""
        result = (self._client().table(RESULTS)
                  .select("id", count="exact", head=True)
                  .eq("run_id", run_id)
                  .execute())
        return result.count or 0

    def list_runs(self, limit: int = DEFAULT_LIST_LIMIT) -> List[Dict[str, Any]]:
        """Runs without their results, newest first. Runs that belong to an experiment are left out."""
        limit = max(1, min(limit, MAX_LIST_LIMIT))
        query = self._client().table(RUNS).select("*")
        if self._experiment_columns:
            query = query.is_("experiment_id", "null")
        result = query.order("started_at", desc=True).limit(limit).execute()
        return list(result.data or [])

    def get_run(self, run_id: str) -> Optional[Dict[str, Any]]:
        """A run with its results in selection order, or None."""
        client = self._client()
        rows = client.table(RUNS).select("*").eq("id", run_id).limit(1).execute().data or []
        if not rows:
            return None
        results = client.table(RESULTS).select("*").eq("run_id", run_id).order("position").execute().data or []
        return {**rows[0], "results": list(results)}
