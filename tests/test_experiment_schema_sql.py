"""sql/experiment_schema.sql: one table and four empty columns, idempotent, service-role only."""

import re
from pathlib import Path

SQL = (Path(__file__).resolve().parent.parent / "sql" / "experiment_schema.sql").read_text(encoding="utf-8")
CODE = "\n".join(line.split("--")[0] for line in SQL.splitlines() if not line.strip().startswith("--"))


def test_creates_one_table_and_one_index_idempotently():
    assert re.findall(r"CREATE TABLE IF NOT EXISTS (\w+)", CODE) == ["experiments"]
    assert re.findall(r"CREATE INDEX IF NOT EXISTS (\w+)", CODE) == ["eval_runs_experiment_idx"]
    assert len(re.findall(r"\bCREATE\b", CODE)) == 2


def test_adds_four_nullable_columns_idempotently():
    added = re.findall(r"ALTER TABLE (\w+) ADD COLUMN IF NOT EXISTS (\w+) ([^;]+);", CODE)

    assert [(table, column) for table, column, _ in added] == [
        ("eval_runs", "experiment_id"), ("eval_runs", "configuration_key"), ("eval_runs", "experiment_batch"),
        ("eval_results", "usage"),
    ]
    assert len(re.findall(r"ADD COLUMN", CODE)) == 4
    assert not any("NOT NULL" in definition for _, _, definition in added)


def test_row_level_security_is_on_with_no_policies():
    assert "ALTER TABLE experiments ENABLE ROW LEVEL SECURITY" in CODE
    assert "CREATE POLICY" not in SQL.upper()


def test_destroys_nothing_and_never_mentions_the_knowledge_base():
    assert not re.search(r"\b(DROP|TRUNCATE|INSERT|UPDATE)\b", CODE, re.IGNORECASE)
    assert not re.search(r"\bDELETE\s+FROM\b", CODE, re.IGNORECASE)
    assert "rag_chunks" not in SQL


def test_experiments_with_runs_cannot_be_deleted():
    assert "REFERENCES experiments(id) ON DELETE RESTRICT" in CODE
