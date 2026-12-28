-- Directory: yt-rag/sql/experiment_schema.sql
--
-- Storage for the AI Experiment Lab (README.md, "AI Experiment Lab"). Optional:
-- chat and AI Evaluation work without it; only the lab needs it.
--
-- Instructions:
-- 1. Run sql/eval_schema.sql first, if you haven't already.
-- 2. Open your Supabase project's SQL Editor.
-- 3. Create a new query, paste this ENTIRE script, and click "Run".
--
-- Safe to run more than once: every statement checks whether its object exists.
-- It creates one table and one index, and adds four empty columns to the
-- evaluation tables. Stored evaluation runs are kept as they are, and the
-- knowledge base table is never touched.
--
-- An experiment's runs are ordinary rows of eval_runs that name the experiment,
-- so there is no separate table of experiment runs or results.
--
-- Access: row level security is on with NO policies, as for the evaluation
-- tables. The backend uses the service-role key, which bypasses it.

-- =============================================================================
-- STEP 1: One row per experiment
-- =============================================================================

CREATE TABLE IF NOT EXISTS experiments (
    id              UUID PRIMARY KEY,
    number          INT GENERATED ALWAYS AS IDENTITY UNIQUE,   -- shown as "001"
    name            TEXT NOT NULL,
    hypothesis      TEXT,
    status          TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'active', 'completed')),
    selection       JSONB NOT NULL,              -- {case_ids, tags, limit} as requested
    case_ids        TEXT[] NOT NULL,             -- the selected case IDs, in order
    metrics         TEXT[] NOT NULL,
    configurations  JSONB NOT NULL,              -- [{key, label, params}], in display order
    baseline_key    TEXT NOT NULL,
    controlled      JSONB,                       -- frozen by the first batch; null for a draft
    conclusion      TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at      TIMESTAMPTZ,
    completed_at    TIMESTAMPTZ,
    archived_at     TIMESTAMPTZ
);

-- =============================================================================
-- STEP 2: Link evaluation runs to experiments, and record model use per case
-- =============================================================================
-- All four columns are empty for ordinary evaluation runs made before this script.

ALTER TABLE eval_runs ADD COLUMN IF NOT EXISTS experiment_id UUID REFERENCES experiments(id) ON DELETE RESTRICT;
ALTER TABLE eval_runs ADD COLUMN IF NOT EXISTS configuration_key TEXT;
ALTER TABLE eval_runs ADD COLUMN IF NOT EXISTS experiment_batch INT;
ALTER TABLE eval_results ADD COLUMN IF NOT EXISTS usage JSONB;   -- {role: [{model, served_model, requests, input_tokens, output_tokens}]}

CREATE INDEX IF NOT EXISTS eval_runs_experiment_idx ON eval_runs (experiment_id) WHERE experiment_id IS NOT NULL;

-- =============================================================================
-- STEP 3: Row level security on, with no policies
-- =============================================================================

ALTER TABLE experiments ENABLE ROW LEVEL SECURITY;

-- Let the API see the new table and columns at once.
NOTIFY pgrst, 'reload schema';

-- =============================================================================
-- VERIFY (optional): run these one at a time
-- =============================================================================
--
-- The table exists with row level security on (expect one row, rowsecurity true):
--   SELECT tablename, rowsecurity FROM pg_tables
--   WHERE schemaname = 'public' AND tablename = 'experiments';
--
-- No policies on it (expect no rows):
--   SELECT * FROM pg_policies WHERE tablename = 'experiments';
--
-- The new columns exist (expect four rows):
--   SELECT table_name, column_name FROM information_schema.columns
--   WHERE column_name IN ('experiment_id', 'configuration_key', 'experiment_batch', 'usage')
--   AND table_name IN ('eval_runs', 'eval_results');
