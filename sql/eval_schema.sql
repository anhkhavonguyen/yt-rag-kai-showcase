-- Directory: yt-rag/sql/eval_schema.sql
--
-- Storage for AI Evaluation runs (README.md, "AI Evaluation"). Optional: the
-- app works without it; only evaluation runs and the AI Evaluation page need it.
--
-- Instructions:
-- 1. Open your Supabase project's SQL Editor.
-- 2. Create a new query, paste this ENTIRE script, and click "Run".
--
-- Safe to run more than once: every statement checks whether its object exists.
-- It creates two tables and an index, and changes nothing else: the knowledge
-- base table is never touched.
--
-- Access: row level security is on with NO policies, so the public (anon) key
-- can neither read nor write these tables. The backend uses the service-role
-- key, which bypasses row level security.
--
-- Size: a full run of the 31-case dataset adds one row to eval_runs and about
-- 30 to eval_results, under 200 KB in all, well within the free plan.

-- =============================================================================
-- STEP 1: One row per run, with its configuration and summary
-- =============================================================================

CREATE TABLE IF NOT EXISTS eval_runs (
    id              UUID PRIMARY KEY,
    status          TEXT NOT NULL CHECK (status IN ('running', 'completed', 'partial', 'failed', 'interrupted')),
    trigger         TEXT NOT NULL CHECK (trigger IN ('admin', 'cli')),
    note            TEXT,
    dataset_name    TEXT NOT NULL,
    dataset_version TEXT NOT NULL,
    selection       JSONB NOT NULL,                -- {case_ids, tags, limit} as requested
    case_ids        TEXT[] NOT NULL,               -- the selected case IDs, in order
    config          JSONB NOT NULL,                -- models, top_k, prompt version, commit, ...
    thresholds      JSONB NOT NULL,
    summary         JSONB,                         -- scores and counts; null while running
    requests        JSONB NOT NULL DEFAULT '{}',   -- {model: requests attempted}, for daily budgets
    error           TEXT,                          -- error type only, never a message
    started_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    heartbeat_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at     TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS eval_runs_started_idx ON eval_runs (started_at DESC);

-- =============================================================================
-- STEP 2: One row per evaluated case, with a copy of the case
-- =============================================================================

CREATE TABLE IF NOT EXISTS eval_results (
    id                    BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id                UUID NOT NULL REFERENCES eval_runs(id) ON DELETE CASCADE,
    case_id               TEXT NOT NULL,
    position              INT NOT NULL,                  -- order in the selection
    question              TEXT NOT NULL,                 -- the case, as the run used it ...
    expected_answer       TEXT NOT NULL,
    expected_documents    TEXT[] NOT NULL DEFAULT '{}',
    answerable            BOOLEAN NOT NULL,
    tags                  TEXT[] NOT NULL DEFAULT '{}',
    answer                TEXT,                          -- ... and what the pipeline produced
    answer_mode           TEXT,
    citations             TEXT[] NOT NULL DEFAULT '{}',
    passages              JSONB NOT NULL DEFAULT '[]',   -- [{chunk_id, text, similarity}] in rank order
    expected_document_hit BOOLEAN,
    scores                JSONB NOT NULL DEFAULT '{}',   -- {metric: {score, threshold, passed, reason} | {applicable: false} | {error}}
    status                TEXT NOT NULL CHECK (status IN ('evaluated', 'not_evaluated', 'error')),
    passed                BOOLEAN NOT NULL,
    reason                TEXT,
    latency_ms            INT,
    judge_ms              INT,
    created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (run_id, case_id)
);

-- =============================================================================
-- STEP 3: Row level security on, with no policies
-- =============================================================================
-- Anon and authenticated clients see nothing and can write nothing; the
-- service role bypasses row level security.

ALTER TABLE eval_runs ENABLE ROW LEVEL SECURITY;
ALTER TABLE eval_results ENABLE ROW LEVEL SECURITY;

-- =============================================================================
-- VERIFY (optional): run these one at a time
-- =============================================================================
--
-- Both tables exist with row level security on (expect two rows, rowsecurity true):
--   SELECT tablename, rowsecurity FROM pg_tables
--   WHERE schemaname = 'public' AND tablename IN ('eval_runs', 'eval_results');
--
-- No policies on them (expect no rows):
--   SELECT * FROM pg_policies WHERE tablename IN ('eval_runs', 'eval_results');
--
-- Recent runs:
--   SELECT id, status, started_at, summary->'overall' AS overall
--   FROM eval_runs ORDER BY started_at DESC LIMIT 10;
--
-- To remove evaluation storage entirely (deletes every stored run):
--   DROP TABLE eval_results, eval_runs;
