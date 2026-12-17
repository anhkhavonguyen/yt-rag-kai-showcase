"""sql/eval_schema.sql: only the evaluation tables, idempotent, service-role only."""

import re
from pathlib import Path

SQL = (Path(__file__).resolve().parent.parent / "sql" / "eval_schema.sql").read_text(encoding="utf-8")
STATEMENTS = [line for line in SQL.splitlines() if line.strip() and not line.strip().startswith("--")]
CODE = "\n".join(STATEMENTS)


def test_never_mentions_the_knowledge_base_table():
    assert "rag_chunks" not in SQL


def test_has_no_policies():
    assert "CREATE POLICY" not in SQL.upper()


def test_creates_only_the_two_tables_and_one_index():
    assert re.findall(r"CREATE TABLE IF NOT EXISTS (\w+)", CODE) == ["eval_runs", "eval_results"]
    assert re.findall(r"CREATE INDEX IF NOT EXISTS (\w+)", CODE) == ["eval_runs_started_idx"]
    assert "DROP" not in CODE.upper()
    assert not re.search(r"^\s*(INSERT|UPDATE|DELETE|TRUNCATE)\b", CODE, re.IGNORECASE | re.MULTILINE)


def test_every_create_is_idempotent():
    creates = re.findall(r"CREATE\s+(?:TABLE|INDEX)\s+(?!IF NOT EXISTS)\w+", CODE)
    assert creates == []


def test_row_level_security_is_on_for_both_tables():
    assert "ALTER TABLE eval_runs ENABLE ROW LEVEL SECURITY" in CODE
    assert "ALTER TABLE eval_results ENABLE ROW LEVEL SECURITY" in CODE


def test_runs_record_request_counts_and_results_cascade():
    assert re.search(r"requests\s+JSONB NOT NULL DEFAULT '\{\}'", CODE)
    assert "REFERENCES eval_runs(id) ON DELETE CASCADE" in CODE
    assert "UNIQUE (run_id, case_id)" in CODE
