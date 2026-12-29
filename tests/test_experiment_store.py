"""ExperimentStore over the in-memory stand-in for the Supabase client."""

import pytest

from app.experiments.store import ExperimentStore
from test_evaluation_store import FakeSupabase, run_row

PASSAGE = {"chunk_id": "kai_dxc_v1#1", "text": "SECRET-PASSAGE-TEXT", "similarity": 0.6}


@pytest.fixture
def supabase():
    return FakeSupabase()


@pytest.fixture
def store(supabase):
    return ExperimentStore(type("Db", (), {"get_client": lambda self, admin=True: supabase})())


def result_row(row_id, run_id, case_id="rates"):
    return {"id": row_id, "run_id": run_id, "case_id": case_id, "status": "evaluated", "passages": [PASSAGE]}


def test_ready_needs_the_table_and_the_new_columns(store, supabase):
    assert store.ready() is True

    supabase.missing_columns = {"usage"}
    assert store.ready() is False

    supabase.missing_columns, supabase.failing = set(), {"experiments"}
    assert store.ready() is False


def test_create_get_list_and_update(store, supabase):
    assert store.create({"id": "e1", "number": 1, "name": "First", "status": "draft"})["number"] == 1
    store.create({"id": "e2", "number": 2, "name": "Second", "status": "draft"})
    store.update("e1", {"conclusion": "Keep A"})

    assert [e["id"] for e in store.list()] == ["e2", "e1"]
    assert store.get("e1")["conclusion"] == "Keep A"
    assert store.get_by_number(2)["name"] == "Second"
    assert store.get("missing") is None


def test_only_drafts_can_be_edited_or_deleted(store, supabase):
    supabase.tables["experiments"] = [{"id": "draft", "status": "draft"}, {"id": "active", "status": "active"}]

    assert store.update_draft("active", {"name": "x"}) is False
    assert store.delete_draft("active") is False
    assert store.update_draft("draft", {"name": "x"}) is True
    assert store.delete_draft("draft") is True
    assert supabase.tables["experiments"] == [{"id": "active", "status": "active"}]


def test_runs_are_only_the_experiments_own(store, supabase):
    supabase.tables["eval_runs"] = [{**run_row("a"), "experiment_id": "e1"}, {**run_row("b"), "experiment_id": "e2"},
                                    run_row("ordinary")]

    assert [r["id"] for r in store.runs("e1")] == ["a"]


def test_results_are_read_past_1000_rows_and_in_groups_of_runs(store, supabase):
    supabase.tables["eval_results"] = [result_row(i, "r0") for i in range(2300)]
    supabase.tables["eval_results"] += [result_row(5000 + i, f"r{i}") for i in range(1, 120)]
    supabase.tables["eval_results"].append(result_row(9999, "another"))

    rows = store.results([f"r{i}" for i in range(120)])

    assert len(rows) == 2300 + 119
    assert len({row["id"] for row in rows}) == len(rows)


def test_results_hold_passage_ids_but_never_their_text(store, supabase):
    supabase.tables["eval_results"] = [result_row(1, "r1")]

    [row] = store.results(["r1"])

    assert row["passage_ids"] == ["kai_dxc_v1#1"]
    assert "SECRET-PASSAGE-TEXT" not in repr(row)


def test_case_results_are_full_and_for_one_case(store, supabase):
    supabase.tables["eval_results"] = [result_row(1, "r1"), result_row(2, "r1", "who-is-kai"), result_row(3, "r2")]

    rows = store.case_results(["r1", "r2"], "rates")

    assert [row["id"] for row in rows] == [1, 3]
    assert rows[0]["passages"] == [PASSAGE]


def test_no_runs_means_no_request(store, supabase):
    assert store.results([]) == [] and store.case_results([], "rates") == []
    assert supabase.log == []


def test_no_call_touches_the_knowledge_base_or_writes_evaluations(store, supabase):
    store.ready()
    store.create({"id": "e1", "number": 1, "status": "draft"})
    store.list(), store.get("e1"), store.get_by_number(1), store.runs("e1"), store.results(["r"])
    store.case_results(["r"], "c"), store.update("e1", {}), store.update_draft("e1", {}), store.delete_draft("e1")

    assert {table for table, _ in supabase.log} == {"experiments", "eval_runs", "eval_results"}
    assert {op for table, op in supabase.log if table != "experiments"} == {"select"}
