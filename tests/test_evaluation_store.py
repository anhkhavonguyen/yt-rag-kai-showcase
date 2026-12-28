"""EvaluationStore over an in-memory stand-in for the Supabase client."""

from datetime import datetime, timedelta, timezone

import pytest

from app.evaluation import store as store_module
from app.evaluation.store import EvaluationStore, effective_status

NOW = datetime(2026, 12, 17, 9, 0, tzinfo=timezone.utc)


def iso(moment):
    return moment.astimezone(timezone.utc).isoformat()


class Result:
    def __init__(self, data, count=None):
        self.data = data
        self.count = count


class Query:
    """Chainable query over one in-memory table; records each executed request."""

    def __init__(self, client, table):
        self.client, self.table = client, table
        self.op, self.payload, self.filters = None, None, []
        self.order_by, self.limit_n, self.count, self.head = None, None, None, False
        self.columns, self.window = "", None

    def select(self, columns, count=None, head=False):
        self.op, self.count, self.head = "select", count, head
        self.columns = columns
        return self

    def insert(self, row):
        self.op, self.payload = "insert", row
        return self

    def update(self, values):
        self.op, self.payload = "update", values
        return self

    def eq(self, column, value):
        self.filters.append((column, "eq", value))
        return self

    def is_(self, column, value):
        assert value == "null"
        self.filters.append((column, "eq", None))
        return self

    def in_(self, column, values):
        self.filters.append((column, "in", list(values)))
        return self

    def delete(self):
        self.op = "delete"
        return self

    def range(self, start, end):
        self.window = (start, end)
        return self

    def lt(self, column, value):
        self.filters.append((column, "lt", value))
        return self

    def gte(self, column, value):
        self.filters.append((column, "gte", value))
        return self

    def order(self, column, desc=False):
        self.order_by = (column, desc)
        return self

    def limit(self, n):
        self.limit_n = n
        return self

    def _matches(self, row):
        for column, op, value in self.filters:
            have = row.get(column)
            if op == "eq" and have != value:
                return False
            if op == "in" and have not in value:
                return False
            if op == "lt" and not (have is not None and have < value):
                return False
            if op == "gte" and not (have is not None and have >= value):
                return False
        return True

    def execute(self):
        if self.table in self.client.failing:
            raise RuntimeError("relation does not exist")
        named = set(self.columns.split(",")) if self.op == "select" else set(self.payload or {})
        if named & self.client.missing_columns:
            raise RuntimeError("column does not exist")
        self.client.log.append((self.table, self.op))
        self.client.filters.append((self.table, self.op, [column for column, _, _ in self.filters]))
        rows = self.client.tables.setdefault(self.table, [])
        if self.op == "delete":
            matched = [row for row in rows if self._matches(row)]
            self.client.tables[self.table] = [row for row in rows if not self._matches(row)]
            return Result(matched)
        if self.op == "insert":
            rows.append(dict(self.payload))
            return Result([self.payload])
        matched = [row for row in rows if self._matches(row)]
        if self.op == "update":
            for row in matched:
                row.update(self.payload)
            return Result(matched)
        if self.order_by:
            column, desc = self.order_by
            matched.sort(key=lambda row: row.get(column), reverse=desc)
        if self.limit_n is not None:
            matched = matched[:self.limit_n]
        if self.window is not None:
            start, end = self.window
            assert end - start < 1000, "PostgREST returns at most 1000 rows per read"
            matched = matched[start:end + 1]
        self.client.limits.append(self.limit_n)
        if self.head:
            return Result([], count=len(matched))
        return Result([dict(row) for row in matched])


class FakeSupabase:
    def __init__(self):
        self.tables: dict[str, list[dict]] = {}
        self.log: list[tuple[str, str]] = []
        self.limits: list = []
        self.failing: set[str] = set()
        self.missing_columns: set[str] = set()
        self.filters: list[tuple] = []

    def table(self, name):
        return Query(self, name)


@pytest.fixture
def supabase():
    return FakeSupabase()


@pytest.fixture
def store(supabase):
    database = type("Db", (), {"get_client": lambda self, admin=True: supabase})()
    return EvaluationStore(database)


def run_row(run_id, status="running", started=NOW, heartbeat=NOW, requests=None):
    return {"id": run_id, "status": status, "trigger": "cli", "started_at": iso(started),
            "heartbeat_at": iso(heartbeat), "requests": requests or {}}


def test_ready_is_true_when_both_tables_answer(store, supabase):
    assert store.ready() is True
    assert supabase.log == [("eval_runs", "select"), ("eval_results", "select")]


def test_ready_is_false_when_a_table_query_raises(store, supabase):
    supabase.failing.add("eval_results")

    assert store.ready() is False


def test_create_run_writes_the_run_fields(store, supabase):
    store.create_run({"id": "r1", "status": "running", "trigger": "cli", "note": "baseline"})

    assert supabase.tables["eval_runs"] == [{"id": "r1", "status": "running", "trigger": "cli", "note": "baseline"}]


def test_add_result_writes_the_snapshot_and_bumps_heartbeat_and_requests(store, supabase):
    supabase.tables["eval_runs"] = [run_row("r1", heartbeat=NOW - timedelta(minutes=3))]

    store.add_result("r1", {"case_id": "rates", "position": 0, "question": "What are Kai's rates?",
                            "status": "evaluated", "passed": True},
                     {"gemini-3.5-flash": 1, "gemini-3.5-flash-lite": 3}, now=NOW)

    [result] = supabase.tables["eval_results"]
    assert result["run_id"] == "r1" and result["case_id"] == "rates" and result["question"] == "What are Kai's rates?"
    [run] = supabase.tables["eval_runs"]
    assert run["heartbeat_at"] == iso(NOW)
    assert run["requests"] == {"gemini-3.5-flash": 1, "gemini-3.5-flash-lite": 3}


def test_requests_since_sums_per_model_only_from_the_start(store, supabase):
    start = datetime(2026, 12, 17, 8, 0, tzinfo=timezone.utc)
    supabase.tables["eval_runs"] = [
        run_row("old", started=start - timedelta(minutes=1), requests={"gemini-3.5-flash": 9}),
        run_row("a", started=start, requests={"gemini-3.5-flash": 6, "gemini-3.5-flash-lite": 23}),
        run_row("b", started=start + timedelta(hours=1), requests={"gemini-3.5-flash-lite": 4}),
    ]

    assert store.requests_since(start) == {"gemini-3.5-flash": 6, "gemini-3.5-flash-lite": 27}


def test_results_count_uses_a_head_only_count(store, supabase):
    supabase.tables["eval_results"] = [{"run_id": "r1"}, {"run_id": "r1"}, {"run_id": "r2"}]

    assert store.results_count("r1") == 2


def test_mark_stale_interrupted_touches_only_old_running_runs(store, supabase):
    supabase.tables["eval_runs"] = [
        run_row("stale", heartbeat=NOW - timedelta(minutes=12)),
        run_row("fresh", heartbeat=NOW - timedelta(minutes=2)),
        run_row("done", status="completed", heartbeat=NOW - timedelta(hours=2)),
    ]

    store.mark_stale_interrupted(NOW)

    statuses = {row["id"]: row["status"] for row in supabase.tables["eval_runs"]}
    assert statuses == {"stale": "interrupted", "fresh": "running", "done": "completed"}


def test_active_run_ignores_stale_runs(store, supabase):
    supabase.tables["eval_runs"] = [run_row("stale", heartbeat=NOW - timedelta(minutes=12))]
    assert store.active_run(NOW) is None

    supabase.tables["eval_runs"].append(run_row("fresh", heartbeat=NOW - timedelta(minutes=1)))
    assert store.active_run(NOW)["id"] == "fresh"


def test_list_runs_newest_first_default_20_capped_at_100(store, supabase):
    supabase.tables["eval_runs"] = [
        run_row(f"r{i}", status="completed", started=NOW - timedelta(minutes=i)) for i in range(120)
    ]

    runs = store.list_runs()
    assert [r["id"] for r in runs[:3]] == ["r0", "r1", "r2"]
    assert len(runs) == 20
    assert len(store.list_runs(500)) == 100
    assert supabase.limits[-1] == 100


def test_get_run_orders_results_by_position(store, supabase):
    supabase.tables["eval_runs"] = [run_row("r1", status="completed")]
    supabase.tables["eval_results"] = [
        {"run_id": "r1", "case_id": "b", "position": 1},
        {"run_id": "r1", "case_id": "a", "position": 0},
        {"run_id": "r2", "case_id": "x", "position": 0},
    ]

    run = store.get_run("r1")

    assert [r["case_id"] for r in run["results"]] == ["a", "b"]
    assert store.get_run("missing") is None


def test_finish_run_records_status_summary_and_requests(store, supabase):
    supabase.tables["eval_runs"] = [run_row("r1")]

    store.finish_run("r1", "partial", {"overall": 0.8}, {"gemini-3.5-flash": 6}, error=None, now=NOW)

    [run] = supabase.tables["eval_runs"]
    assert run["status"] == "partial"
    assert run["summary"] == {"overall": 0.8}
    assert run["requests"] == {"gemini-3.5-flash": 6}
    assert run["finished_at"] == iso(NOW)


def test_no_call_touches_the_knowledge_base_table(store, supabase):
    supabase.tables["eval_runs"] = [run_row("r1")]
    store.ready()
    store.mark_stale_interrupted(NOW)
    store.active_run(NOW)
    store.add_result("r1", {"case_id": "a", "position": 0}, {}, now=NOW)
    store.heartbeat("r1", {}, now=NOW)
    store.requests_since(NOW)
    store.results_count("r1")
    store.list_runs()
    store.get_run("r1")
    store.finish_run("r1", "completed", {}, {}, now=NOW)

    assert {table for table, _ in supabase.log} == {"eval_runs", "eval_results"}


def test_effective_status_reports_stale_running_runs_as_interrupted():
    assert effective_status(run_row("r", heartbeat=NOW - timedelta(minutes=11)), NOW) == "interrupted"
    assert effective_status(run_row("r", heartbeat=NOW - timedelta(minutes=9)), NOW) == "running"
    assert effective_status(run_row("r", status="completed", heartbeat=NOW - timedelta(days=1)), NOW) == "completed"
    assert store_module.STALE_AFTER == timedelta(minutes=10)


# --- Before and after sql/experiment_schema.sql ---------------------------------------------

EXPERIMENT_COLUMNS = {"experiment_id", "configuration_key", "experiment_batch", "usage"}
RESULT = {"case_id": "rates", "position": 0, "status": "evaluated", "usage": {"answer": []}}


def test_ordinary_runs_are_stored_before_the_experiment_script_is_run(store, supabase):
    supabase.missing_columns = set(EXPERIMENT_COLUMNS)
    supabase.tables["eval_runs"] = [run_row("r1")]

    assert store.ready() is True
    store.add_result("r1", RESULT, {"m": 1}, now=NOW)

    assert supabase.tables["eval_results"] == [
        {"case_id": "rates", "position": 0, "status": "evaluated", "run_id": "r1"}]
    assert [r["id"] for r in store.list_runs()] == ["r1"]
    assert ("eval_runs", "select", ["experiment_id"]) not in supabase.filters


def test_after_the_script_usage_is_stored_and_experiment_runs_leave_the_history(store, supabase):
    supabase.tables["eval_runs"] = [run_row("ordinary"), {**run_row("experiment"), "experiment_id": "e1"}]

    assert store.ready() is True
    store.add_result("ordinary", RESULT, {}, now=NOW)

    assert supabase.tables["eval_results"][0]["usage"] == {"answer": []}
    assert [r["id"] for r in store.list_runs()] == ["ordinary"]


def test_the_columns_are_noticed_once_the_script_is_run(store, supabase):
    supabase.missing_columns = set(EXPERIMENT_COLUMNS)
    store.ready()
    supabase.missing_columns = set()
    store.ready()
    supabase.tables["eval_runs"] = [run_row("r1")]
    store.add_result("r1", RESULT, {}, now=NOW)

    assert "usage" in supabase.tables["eval_results"][0]


def test_experiment_runs_still_count_toward_budgets_and_as_the_active_run(store, supabase):
    supabase.tables["eval_runs"] = [{**run_row("e", requests={"flash": 9}), "experiment_id": "e1"}]
    store.ready()

    assert store.requests_since(NOW - timedelta(hours=1)) == {"flash": 9}
    assert store.active_run(NOW)["id"] == "e"
