-- Migration 031 (approved by the owner and treated as applied, 28 November 2026): the action log of the "Run everything" orchestrator (/runall).
-- Adds FOUR tables (orchestrator_runs, orchestrator_events, orchestrator_steps, orchestrator_retry_requests). Additive only: nothing is renamed or dropped and no existing table is touched. Holds IDs,
-- counts, hashes, classes, error codes and short scrubbed text. No record value, no file name, no link, no token and no header.
--
-- Why: the orchestrator runs Git-R-Done's two steps (run_table, then run_links) for every in-scope table in rounds until nothing more can be done. To stop repeating a step that
-- cannot succeed, it remembers the outcome class of every step and a fingerprint of the step's inputs: a step that ended needs_decision, data or structural is skipped on a later
-- run while its fingerprint is unchanged, and runs again as soon as something it depends on changes. The same rows give the timing of each step, phase, round and run, and the
-- known-good sequence (derived from orchestrator_steps each time; it has no table of its own).
--
-- An ACTION LOG (owner, 28 November 2026): every row is added, none is ever changed or deleted by the tool.
--   * orchestrator_runs: one row per run, written when it STARTS, holding only what is fixed for the run (who, where, the round cap, Ignore failure memory, and the run it resumes).
--   * orchestrator_events: one row per thing that happened to the run, in order: run_started, round_started, phase_started, phase_finished, round_finished, cancel_requested,
--     run_ended. A run_ended row carries the final status and the totals. The current state of a run is its LAST event; a run without run_ended is unfinished.
--   * orchestrator_steps: one row per step (one action on one table in one round and phase), written when the step ends, including a skipped step.
-- Stale rule: an unfinished run whose last event is more than 12 hours old is stale. The first action of the next Go or Resume on that Workspace adds its run_ended event
-- (status stale) before doing anything else. A person may also end an unfinished run at once (status ended_by_person, with who and why).
--
-- Folded into DatabaseSchemaLibrary.sql, the embedded DDL in server.py and sql/apply_migrations.py (through draftmigrations.py), so a new database has the tables. An older database
-- without them still runs: the orchestrator keeps its log in memory for that run only and says so on the page and in the report (no failure memory across runs, no replay, and no
-- Resume after the app restarts). Independent of migration 030, which is still a draft.
--
-- Safe to run again: every statement is CREATE ... IF NOT EXISTS. Back the database up before applying.

CREATE TABLE IF NOT EXISTS orchestrator_runs (
    run_id TEXT NOT NULL PRIMARY KEY,      -- R<UTC start as yyyymmddThhmmssZ>
    run_at TIMESTAMP NOT NULL,             -- when the run started (UTC)
    base_id TEXT NOT NULL,
    environment TEXT NOT NULL CHECK(environment IN ('dev', 'uat', 'production')),   -- the Planning stage
    workspace_key TEXT NOT NULL,           -- the Planning Workspace ID
    resumed_from_run_id TEXT,              -- Resume only: the run this one continues (its finished steps are not repeated)
    round_cap INTEGER NOT NULL,            -- the constant in force for this run (5 today)
    ignore_memory INTEGER NOT NULL DEFAULT 0 CHECK(ignore_memory IN (0, 1)),       -- 1: "Ignore failure memory" was ticked, every step ran once
    actor_name TEXT NOT NULL,              -- who pressed Go, as entered on the page (the app has no logins)
    actor_initials TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_orchestrator_runs_ws ON orchestrator_runs(environment, workspace_key, run_at);

CREATE TABLE IF NOT EXISTS orchestrator_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    event TEXT NOT NULL CHECK(event IN ('run_started', 'round_started', 'phase_started', 'phase_finished', 'round_finished', 'cancel_requested', 'run_ended')),
    at TIMESTAMP NOT NULL,                 -- when it happened (UTC)
    round INTEGER,                         -- round and phase events
    phase TEXT CHECK(phase IS NULL OR phase IN ('A', 'B')),                       -- phase events
    seconds REAL,                          -- *_finished and run_ended: the duration, from a monotonic clock (never the wall clock)
    status TEXT CHECK(status IS NULL OR status IN ('converged', 'stopped_no_progress', 'round_cap', 'cancelled', 'failed', 'stale', 'ended_by_person')),   -- run_ended only
    progress INTEGER CHECK(progress IS NULL OR progress IN (0, 1)),               -- round_finished: 1 when the round loaded, linked, created or finished anything new
    rounds_run INTEGER,                    -- run_ended: the totals
    tables_done INTEGER,
    tables_not_done INTEGER,
    steps_run INTEGER,
    steps_skipped INTEGER,
    actor_name TEXT,                       -- cancel_requested and ended_by_person: who
    actor_initials TEXT,
    detail TEXT,                           -- short scrubbed text (the reason a person gave, the failure of a failed run); at most 500 characters
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (run_id) REFERENCES orchestrator_runs(run_id)
);
CREATE INDEX IF NOT EXISTS idx_orchestrator_events_run ON orchestrator_events(run_id, event_id);

CREATE TABLE IF NOT EXISTS orchestrator_steps (
    step_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    base_id TEXT NOT NULL,
    environment TEXT NOT NULL CHECK(environment IN ('dev', 'uat', 'production')),  -- here as well as on the run, for the bypass index
    workspace_key TEXT NOT NULL,
    round INTEGER NOT NULL CHECK(round >= 1),
    phase TEXT NOT NULL CHECK(phase IN ('A', 'B')),                                -- A: run_table (record type, fields, records); B: run_links
    table_id TEXT NOT NULL,                -- the Airtable table
    action TEXT NOT NULL CHECK(action IN ('run_table', 'run_links')),
    started_at TIMESTAMP NOT NULL,         -- UTC
    finished_at TIMESTAMP,                 -- UTC
    seconds REAL,                          -- from a monotonic clock
    outcome_class TEXT NOT NULL CHECK(outcome_class IN ('done', 'transient', 'waiting', 'partial', 'needs_decision', 'data', 'structural', 'cancelled', 'skipped')),
    fingerprint TEXT NOT NULL,             -- SHA-256 (hex) over the named components below
    fingerprint_parts_json TEXT NOT NULL,  -- JSON object, sorted keys: component name -> hash or count (never a value)
    calls INTEGER NOT NULL DEFAULT 0,      -- Workfront calls the step made
    calls_failed INTEGER NOT NULL DEFAULT 0,
    records_done INTEGER NOT NULL DEFAULT 0,
    records_waiting INTEGER NOT NULL DEFAULT 0,
    records_failed INTEGER NOT NULL DEFAULT 0,
    links_set INTEGER NOT NULL DEFAULT 0,
    links_waiting INTEGER NOT NULL DEFAULT 0,
    references_created INTEGER NOT NULL DEFAULT 0,
    error_codes TEXT,                      -- comma list of error codes only (HTTP statuses and Planning codes), sorted
    detail TEXT,                           -- short scrubbed text: the causes, field and table names and counts only (at most 500 characters)
    skipped_because_run_id TEXT,           -- 'skipped' only: the run whose failure had the same fingerprint
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (run_id) REFERENCES orchestrator_runs(run_id)
);
CREATE INDEX IF NOT EXISTS idx_orchestrator_steps_bypass ON orchestrator_steps(environment, workspace_key, table_id, action, step_id);
CREATE INDEX IF NOT EXISTS idx_orchestrator_steps_run ON orchestrator_steps(run_id, step_id);

-- A person's "try this step again": the fix was made where the fingerprint cannot see it (a clashing name removed in Planning, a reference field deleted by hand). The latest
-- request for a stage, Workspace, table and action is one component of that step's fingerprint, so a new request changes the fingerprint and the step runs once more. Narrower than
-- "Ignore failure memory", which reruns every step. Who, when and why are kept (a human decision, CLAUDE.md).
CREATE TABLE IF NOT EXISTS orchestrator_retry_requests (
    request_id INTEGER PRIMARY KEY AUTOINCREMENT,
    requested_at TIMESTAMP NOT NULL,       -- UTC
    base_id TEXT NOT NULL,
    environment TEXT NOT NULL CHECK(environment IN ('dev', 'uat', 'production')),
    workspace_key TEXT NOT NULL,
    table_id TEXT NOT NULL,
    action TEXT NOT NULL CHECK(action IN ('run_table', 'run_links')),
    actor_name TEXT NOT NULL,
    actor_initials TEXT NOT NULL,
    reason TEXT NOT NULL,                  -- what the person fixed (scrubbed, at most 500 characters)
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_orchestrator_retry_step ON orchestrator_retry_requests(environment, workspace_key, table_id, action, request_id);
