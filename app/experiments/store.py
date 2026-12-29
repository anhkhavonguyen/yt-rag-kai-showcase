"""
Experiments in Supabase (table from sql/experiment_schema.sql), and the
evaluation runs and results that belong to them.

Runs and results are written only by the evaluation store; this one reads them.
Uses the backend's service-role client, the same short blocking calls as the
rest of the app. Never touches the knowledge base table.
Design: openspec/changes/ai-experiment-lab/design.md, Decision 5.
"""

import logging
from typing import Any, Dict, List, Mapping, Optional, Sequence

from ..evaluation.store import EXPERIMENT_RUN_COLUMNS, RESULTS, RUNS, USAGE_COLUMN

logger = logging.getLogger(__name__)

EXPERIMENTS = "experiments"
LIST_LIMIT = 100
# PostgREST returns at most 1000 rows per read, so results are paged. Run IDs go
# in the URL, so they are sent in groups.
READ_PAGE_SIZE = 1000
RUN_ID_GROUP = 50

# What a comparison needs of each result. Answers and case texts stay behind.
_SLIM_COLUMNS = ("id,run_id,case_id,position,answerable,status,passed,reason,answer_mode,scores,"
                 "expected_document_hit,latency_ms,judge_ms,usage,passages")


def _slim(row: Mapping[str, Any]) -> Dict[str, Any]:
    """A result with the IDs of its passages instead of their text."""
    slim = {key: value for key, value in row.items() if key != "passages"}
    slim["passage_ids"] = [passage.get("chunk_id", "") for passage in row.get("passages") or []]
    return slim


class ExperimentStore:
    """Reads and writes experiments, and reads their runs and results."""

    def __init__(self, database):
        self._database = database

    def _client(self):
        return self._database.get_client(admin=True)

    def ready(self) -> bool:
        """Whether sql/experiment_schema.sql has been run: its table and all its columns exist."""
        try:
            client = self._client()
            client.table(EXPERIMENTS).select("id").limit(1).execute()
            client.table(RUNS).select(f"id,{EXPERIMENT_RUN_COLUMNS}").limit(1).execute()
            client.table(RESULTS).select(f"id,{USAGE_COLUMN}").limit(1).execute()
            return True
        except Exception as exc:
            logger.warning("Experiment storage isn't ready (%s); run sql/experiment_schema.sql", type(exc).__name__)
            return False

    # --- Experiments ---------------------------------------------------------------

    def create(self, experiment: Mapping[str, Any]) -> Dict[str, Any]:
        """Store a new experiment; returns the row, with the number the database gave it."""
        return self._client().table(EXPERIMENTS).insert(dict(experiment)).execute().data[0]

    def list(self) -> List[Dict[str, Any]]:
        """Experiments, newest first, archived ones included."""
        result = self._client().table(EXPERIMENTS).select("*").order("number", desc=True).limit(LIST_LIMIT).execute()
        return list(result.data or [])

    def _find(self, column: str, value: Any) -> Optional[Dict[str, Any]]:
        rows = self._client().table(EXPERIMENTS).select("*").eq(column, value).limit(1).execute().data or []
        return rows[0] if rows else None

    def get(self, experiment_id: str) -> Optional[Dict[str, Any]]:
        return self._find("id", experiment_id)

    def get_by_number(self, number: int) -> Optional[Dict[str, Any]]:
        return self._find("number", number)

    def update(self, experiment_id: str, values: Mapping[str, Any]) -> None:
        self._client().table(EXPERIMENTS).update(dict(values)).eq("id", experiment_id).execute()

    def update_draft(self, experiment_id: str, values: Mapping[str, Any]) -> bool:
        """Update only while it is a draft; False when a batch has started meanwhile."""
        result = (self._client().table(EXPERIMENTS).update(dict(values))
                  .eq("id", experiment_id).eq("status", "draft").execute())
        return bool(result.data)

    def delete_draft(self, experiment_id: str) -> bool:
        """Delete only a draft; False when it isn't one."""
        result = (self._client().table(EXPERIMENTS).delete()
                  .eq("id", experiment_id).eq("status", "draft").execute())
        return bool(result.data)

    # --- Their runs and results --------------------------------------------------------

    def runs(self, experiment_id: str) -> List[Dict[str, Any]]:
        """The experiment's evaluation runs, oldest first."""
        result = (self._client().table(RUNS).select("*").eq("experiment_id", experiment_id)
                  .order("started_at").limit(READ_PAGE_SIZE).execute())
        return list(result.data or [])

    def results(self, run_ids: Sequence[str]) -> List[Dict[str, Any]]:
        """Every result of these runs, oldest first, without answers or passage texts."""
        rows: List[Dict[str, Any]] = []
        for first in range(0, len(run_ids), RUN_ID_GROUP):
            group = list(run_ids[first:first + RUN_ID_GROUP])
            start = 0
            while True:
                page = (self._client().table(RESULTS).select(_SLIM_COLUMNS).in_("run_id", group)
                        .order("id").range(start, start + READ_PAGE_SIZE - 1).execute().data or [])
                rows.extend(_slim(row) for row in page)
                if len(page) < READ_PAGE_SIZE:
                    break
                start += READ_PAGE_SIZE
        return rows

    def case_results(self, run_ids: Sequence[str], case_id: str) -> List[Dict[str, Any]]:
        """One case's full results in these runs, oldest first, with answers and passages."""
        rows: List[Dict[str, Any]] = []
        for first in range(0, len(run_ids), RUN_ID_GROUP):
            group = list(run_ids[first:first + RUN_ID_GROUP])
            result = (self._client().table(RESULTS).select("*").in_("run_id", group).eq("case_id", case_id)
                      .order("id").limit(READ_PAGE_SIZE).execute())
            rows.extend(result.data or [])
        return rows
