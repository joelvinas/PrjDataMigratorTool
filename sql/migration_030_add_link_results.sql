-- Migration 030 (DRAFT, approved by the owner on 28 November 2026, not applied yet): the results of the Git-R-Done links pass, and the Planning type a Git-R-Done field ended with.
-- Adds TWO tables (emergency_link_runs, emergency_link_results) and ONE column to ONE table (emergency_field_results.implemented_planning_type). Additive only: nothing is renamed
-- or dropped, existing rows keep their values (the new column is NULL for them). Holds IDs, counts, types, an outcome and a short scrubbed error. No record value and no token.
--
-- Why (links pass): the links pass (src/emergency_links.py) saves the reference fields it creates (load_id_map) and a 'links' marker for each record whose links are all set
-- (record_pass_markers). Everything else lived only in the job result and the links report in out/emergency/: whether an unfinished record is WAITING (a record it links to is
-- not in Planning yet; loading that table fixes it) or FAILED (Planning refused it; a person looks), the error, the counts of the run, and any history of retries. These two
-- tables keep them, so the migration reports (/reports) can show done, waiting and failed per table from the database alone.
--   * emergency_link_runs: one row per links-pass run (a real send only; a dry run sends nothing and stores nothing), with the counts the page shows.
--   * emergency_link_results: one row per record the run could NOT finish. A finished record is already in record_pass_markers, so it is not repeated here.
-- Both are only ever added to: a later run adds its own rows, and a row is never changed or deleted by the tool.
--
-- Why (implemented type): emergency_field_results keeps the Planning type a Git-R-Done run TRIED (attempted_planning_type), not the one the field ENDED with (for example
-- text or long-text for a PRE- field, after Planning refused the real type). The migration reports read the latter from the run's field CSV in out/emergency/, which can be
-- deleted. The new column keeps it with the rest of the field's result.
--
-- Until the owner applies it, the app skips these writes and says so (as for migrations 025 and 029). Not folded into DatabaseSchemaLibrary.sql, the embedded DDL in server.py
-- or sql/apply_migrations.py until the owner confirms it is applied (a test requires the library file to equal the embedded DDL, and the app refuses a database that lacks an
-- expected table).
--
-- Safe to run again, except the last statement: CREATE ... IF NOT EXISTS can be repeated, ADD COLUMN cannot. Run it once; once it is folded in, apply_migrations.py checks
-- PRAGMA table_info first. Needs migration 025 (emergency_field_results) applied first. Back the database up before applying.

CREATE TABLE IF NOT EXISTS emergency_link_runs (
    run_id TEXT NOT NULL PRIMARY KEY,      -- one links-pass run: L<UTC start as yyyymmddThhmmssZ>-<Airtable table ID>
    run_at TIMESTAMP NOT NULL,             -- when the run started (UTC)
    finished_at TIMESTAMP,                 -- when it ended (UTC); NULL if it never finished
    base_id TEXT NOT NULL,
    table_id TEXT NOT NULL,                -- the Airtable table whose links were set
    environment TEXT NOT NULL CHECK(environment IN ('dev', 'uat', 'production')),   -- the Planning stage
    workspace_key TEXT NOT NULL,           -- the Planning Workspace ID
    record_type_id TEXT,                   -- the Planning record type of the table
    records_done INTEGER NOT NULL DEFAULT 0,        -- records whose links are all set (or that have none) after this run
    records_waiting INTEGER NOT NULL DEFAULT 0,     -- records with a link to a record not in Planning yet
    records_failed INTEGER NOT NULL DEFAULT 0,      -- records Planning refused, or that could not be sent
    links_set INTEGER NOT NULL DEFAULT 0,           -- connections sent and accepted
    links_waiting INTEGER NOT NULL DEFAULT 0,       -- connections waiting for the other record
    reference_created INTEGER NOT NULL DEFAULT 0,   -- reference fields created by this run
    reference_existing INTEGER NOT NULL DEFAULT 0,  -- reference fields an earlier run had created
    reference_failed INTEGER NOT NULL DEFAULT 0,
    fields_blocked INTEGER NOT NULL DEFAULT 0,      -- link fields left out because nobody has decided the pair's direction
    cancelled INTEGER NOT NULL DEFAULT 0 CHECK(cancelled IN (0, 1)),
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_link_runs_table ON emergency_link_runs(base_id, table_id, environment, workspace_key, run_at);

CREATE TABLE IF NOT EXISTS emergency_link_results (
    run_id TEXT NOT NULL,                  -- the run (emergency_link_runs.run_id)
    airtable_record_id TEXT NOT NULL,      -- the Airtable record (recXXXX) that was not finished
    outcome TEXT NOT NULL CHECK(outcome IN ('waiting', 'failed')),
    waiting_on_table_ids TEXT,             -- 'waiting' only: JSON list of the Airtable tables whose records are not in Planning yet, sorted
    error_code TEXT,                       -- 'failed' only: Planning's error code, when it gave one
    error_text TEXT,                       -- 'failed' only: a short message with any credential removed (at most 500 characters); never a record value
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (run_id, airtable_record_id),
    FOREIGN KEY (run_id) REFERENCES emergency_link_runs(run_id)
);
CREATE INDEX IF NOT EXISTS idx_link_results_outcome ON emergency_link_results(run_id, outcome);

-- The Planning type the field ended with in Planning (text, long-text, the real type, formula, ...); NULL when it was not created. attempted_planning_type keeps the type tried first.
ALTER TABLE emergency_field_results ADD COLUMN implemented_planning_type TEXT;
