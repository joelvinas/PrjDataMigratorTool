-- Migration 032 (DRAFT, approved by the owner on 30 November 2026, NOT applied yet): the ledger of "Prune stale fields" on the Git-R-Done page (docs/PRUNE_STALE_FIELDS_SPEC.md).
-- Adds THREE tables (prune_runs, prune_events, prune_items). Additive only: nothing is renamed or dropped and no existing table is touched. Holds IDs, names of tables and fields,
-- Planning types, counts, a SHA-256 fingerprint, decisions with who and why, outcomes and error CODES. No record value, no token, no header and no Planning error message (it can
-- echo a value).
--
-- Why: Prune stale fields deletes Planning fields that the current scope rules would never create (fields out of scope by proxy, created before scopecascade.py existed). A
-- deletion must trace back to a person's earlier decision (the table_scope row that set a table out) and to the owner's sign-off on the exact list. These tables keep both, so a
-- deletion without a ledger row is impossible: until the owner applies this migration the audit and review work, but Run prune stays disabled and the page says why.
--
-- An ACTION LOG, like migration 031: every row is added, none is ever changed or deleted by the tool.
--   * prune_runs: one row per audit, written when the audit ENDS, holding only what is fixed for the run (where, what the audit found). A run that is never signed off stays an audit.
--   * prune_events: one row per thing that happened to the run, in order: signed_off (who, the fingerprint, the counts approved and kept), refused_stale (the re-audit before the
--     first delete did not match the signed-off fingerprint; nothing was deleted), run_started, cancel_requested, run_ended (final status and totals). A run's state is its LAST event.
--   * prune_items: one row per candidate field, written ONCE, when its outcome is final: a kept field at run start (outcome skipped), an approved field after its delete call
--     (deleted, already_gone or failed), an approved field never reached (cancelled) at run end. A refused_stale run writes no item.
-- Departure from the spec's draft layout (section 6), agreed by the owner on 30 November 2026: the spec puts status, signed_off_at, finished_at, the actor and the final counts on prune_runs,
-- which would mean changing that row as the run moves on. Append-only wins (spec and CLAUDE.md), so those facts move to prune_events, as migration 031 does.
-- Kept stable for the follow-on branch (feature/RecalcCandidates): prune_items.item_id, source_field_id, table_id, rationale_ref_type, rationale_ref_id.
--
-- Until the owner confirms it is applied, it is NOT folded into DatabaseSchemaLibrary.sql, the embedded DDL in server.py or sql/apply_migrations.py (a test requires the library
-- file to equal the embedded DDL, and the app refuses a database that lacks an expected table).
--
-- Safe to run again: every statement is CREATE ... IF NOT EXISTS. Back the database up before applying.

CREATE TABLE IF NOT EXISTS prune_runs (
    run_id TEXT NOT NULL PRIMARY KEY,      -- P<UTC audit start as yyyymmddThhmmssZ>
    audited_at TIMESTAMP NOT NULL,         -- when the audit ended (UTC)
    base_id TEXT NOT NULL,
    environment TEXT NOT NULL CHECK(environment IN ('dev', 'uat')),   -- the Planning stage; production is refused
    workspace_key TEXT NOT NULL,           -- the Planning Workspace ID
    plan_fingerprint TEXT NOT NULL,        -- SHA-256 over the sorted table IDs and Planning field IDs of the candidates (decisions are added at sign-off; see prune_events)
    tables_checked INTEGER NOT NULL DEFAULT 0,      -- record types read
    tables_with_candidates INTEGER NOT NULL DEFAULT 0,
    fields_proposed INTEGER NOT NULL DEFAULT 0,     -- prune candidates found
    fields_unrecognized INTEGER NOT NULL DEFAULT 0, -- fields in Planning that this tool did not create (listed read-only, never deletable here)
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_prune_runs_ws ON prune_runs(environment, workspace_key, audited_at);

CREATE TABLE IF NOT EXISTS prune_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    event TEXT NOT NULL CHECK(event IN ('signed_off', 'refused_stale', 'run_started', 'cancel_requested', 'run_ended')),
    at TIMESTAMP NOT NULL,                 -- when it happened (UTC)
    actor_name TEXT,                       -- signed_off, cancel_requested: who, as entered (the app has no logins)
    actor_initials TEXT,
    plan_fingerprint TEXT,                 -- signed_off: SHA-256 over the sorted table and field IDs AND the decisions; refused_stale: the fingerprint the re-audit found
    status TEXT CHECK(status IS NULL OR status IN ('completed', 'completed_with_failures', 'cancelled', 'failed')),   -- run_ended only
    fields_approved INTEGER,               -- signed_off: fields the owner left ticked
    fields_kept INTEGER,                   -- signed_off: fields the owner unticked (each with a reason)
    fields_deleted INTEGER,                -- run_ended: deleted plus already_gone
    fields_failed INTEGER,                 -- run_ended
    fields_cancelled INTEGER,              -- run_ended
    note TEXT,                             -- refused_stale: what changed, in plain words (names and IDs only); run_ended failed: a short scrubbed reason
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (run_id) REFERENCES prune_runs(run_id)
);
CREATE INDEX IF NOT EXISTS idx_prune_events_run ON prune_events(run_id, event_id);

CREATE TABLE IF NOT EXISTS prune_items (
    item_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    environment TEXT NOT NULL CHECK(environment IN ('dev', 'uat')),   -- repeated from the run so the index below needs no join
    workspace_key TEXT NOT NULL,
    table_id TEXT NOT NULL,                -- the Airtable table whose record type holds the field
    record_type_id TEXT NOT NULL,          -- the Planning record type
    source_field_id TEXT NOT NULL,         -- the Airtable field that created it (load_id_map.airtable_field_id)
    planning_field_id TEXT NOT NULL,       -- the Planning field
    field_display_name TEXT NOT NULL,      -- the name Planning shows (a PRE- or CONFLICT- name included)
    field_type TEXT NOT NULL,              -- the Planning type as listed (reference fields are flagged in the report)
    decision TEXT NOT NULL CHECK(decision IN ('delete', 'keep')),
    decided_by_level TEXT NOT NULL CHECK(decided_by_level IN ('table', 'field')),
    rationale_code TEXT NOT NULL CHECK(rationale_code IN ('CASCADE_EXCLUSION', 'DIRECT_EXCLUSION', 'TABLE_EXCLUSION')),
    rationale_text_default TEXT NOT NULL,  -- the sentence the tool proposed, naming the exclusion it traces to
    rationale_text_final TEXT NOT NULL,    -- what the owner left or typed
    rationale_ref_type TEXT NOT NULL CHECK(rationale_ref_type IN ('table_scope')),
    rationale_ref_id TEXT NOT NULL,        -- the Airtable table ID of the table_scope row (base_id is on the run); the first origin by table name when there are several
    rationale_ref_all TEXT,                -- JSON list of every origin table ID, sorted, when the field relies on more than one
    origin_decided_by TEXT,                -- a copy of the table_scope decision as it stood at sign-off (that row keeps only the latest decision)
    origin_decided_at TEXT,
    keep_reason TEXT,                      -- required when decision is keep
    outcome TEXT NOT NULL CHECK(outcome IN ('deleted', 'already_gone', 'failed', 'skipped', 'cancelled')),
    error_code TEXT,                       -- failed only: the HTTP status and Planning's error code, never its message
    started_at TIMESTAMP,                  -- the delete call (NULL for skipped and cancelled)
    finished_at TIMESTAMP,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    CHECK(decision = 'delete' OR (keep_reason IS NOT NULL AND trim(keep_reason) != '')),
    FOREIGN KEY (run_id) REFERENCES prune_runs(run_id)
);
CREATE INDEX IF NOT EXISTS idx_prune_items_run ON prune_items(run_id);
CREATE INDEX IF NOT EXISTS idx_prune_items_ws ON prune_items(environment, workspace_key, table_id);

-- ----------------------------------------------------------------------------------------------------------------------------------------------------------------
-- DRAFT library text: once the owner confirms this migration is applied, the lines below (without the leading '-- ') go at the end of sql/DatabaseSchemaLibrary.sql
-- and, identically, into the DDL embedded in src/server.py, and apply_migrations.py learns migration 032. Not done yet.
-- ----------------------------------------------------------------------------------------------------------------------------------------------------------------
-- -- 28. The ledger of Prune stale fields on the Git-R-Done page (migration 032): the audits, their events (sign-off, refusal, run, end) and one row per candidate field with
-- -- the decision, the rationale that traces to the table_scope decision, and the outcome. Only ever added to. No record value, no credential, no Planning error message.
-- CREATE TABLE prune_runs (
--     run_id TEXT NOT NULL PRIMARY KEY,      -- P<UTC audit start as yyyymmddThhmmssZ>
--     audited_at TIMESTAMP NOT NULL,         -- when the audit ended (UTC)
--     base_id TEXT NOT NULL,
--     environment TEXT NOT NULL CHECK(environment IN ('dev', 'uat')),   -- the Planning stage; production is refused
--     workspace_key TEXT NOT NULL,           -- the Planning Workspace ID
--     plan_fingerprint TEXT NOT NULL,        -- SHA-256 over the sorted table IDs and Planning field IDs of the candidates (decisions are added at sign-off; see prune_events)
--     tables_checked INTEGER NOT NULL DEFAULT 0,      -- record types read
--     tables_with_candidates INTEGER NOT NULL DEFAULT 0,
--     fields_proposed INTEGER NOT NULL DEFAULT 0,     -- prune candidates found
--     fields_unrecognized INTEGER NOT NULL DEFAULT 0, -- fields in Planning that this tool did not create (listed read-only, never deletable here)
--     created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
-- );
-- CREATE INDEX idx_prune_runs_ws ON prune_runs(environment, workspace_key, audited_at);
--
-- CREATE TABLE prune_events (
--     event_id INTEGER PRIMARY KEY AUTOINCREMENT,
--     run_id TEXT NOT NULL,
--     event TEXT NOT NULL CHECK(event IN ('signed_off', 'refused_stale', 'run_started', 'cancel_requested', 'run_ended')),
--     at TIMESTAMP NOT NULL,                 -- when it happened (UTC)
--     actor_name TEXT,                       -- signed_off, cancel_requested: who, as entered (the app has no logins)
--     actor_initials TEXT,
--     plan_fingerprint TEXT,                 -- signed_off: SHA-256 over the sorted table and field IDs AND the decisions; refused_stale: the fingerprint the re-audit found
--     status TEXT CHECK(status IS NULL OR status IN ('completed', 'completed_with_failures', 'cancelled', 'failed')),   -- run_ended only
--     fields_approved INTEGER,               -- signed_off: fields the owner left ticked
--     fields_kept INTEGER,                   -- signed_off: fields the owner unticked (each with a reason)
--     fields_deleted INTEGER,                -- run_ended: deleted plus already_gone
--     fields_failed INTEGER,                 -- run_ended
--     fields_cancelled INTEGER,              -- run_ended
--     note TEXT,                             -- refused_stale: what changed, in plain words (names and IDs only); run_ended failed: a short scrubbed reason
--     created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
--     FOREIGN KEY (run_id) REFERENCES prune_runs(run_id)
-- );
-- CREATE INDEX idx_prune_events_run ON prune_events(run_id, event_id);
--
-- CREATE TABLE prune_items (
--     item_id INTEGER PRIMARY KEY AUTOINCREMENT,
--     run_id TEXT NOT NULL,
--     environment TEXT NOT NULL CHECK(environment IN ('dev', 'uat')),   -- repeated from the run so the index below needs no join
--     workspace_key TEXT NOT NULL,
--     table_id TEXT NOT NULL,                -- the Airtable table whose record type holds the field
--     record_type_id TEXT NOT NULL,          -- the Planning record type
--     source_field_id TEXT NOT NULL,         -- the Airtable field that created it (load_id_map.airtable_field_id)
--     planning_field_id TEXT NOT NULL,       -- the Planning field
--     field_display_name TEXT NOT NULL,      -- the name Planning shows (a PRE- or CONFLICT- name included)
--     field_type TEXT NOT NULL,              -- the Planning type as listed (reference fields are flagged in the report)
--     decision TEXT NOT NULL CHECK(decision IN ('delete', 'keep')),
--     decided_by_level TEXT NOT NULL CHECK(decided_by_level IN ('table', 'field')),
--     rationale_code TEXT NOT NULL CHECK(rationale_code IN ('CASCADE_EXCLUSION', 'DIRECT_EXCLUSION', 'TABLE_EXCLUSION')),
--     rationale_text_default TEXT NOT NULL,  -- the sentence the tool proposed, naming the exclusion it traces to
--     rationale_text_final TEXT NOT NULL,    -- what the owner left or typed
--     rationale_ref_type TEXT NOT NULL CHECK(rationale_ref_type IN ('table_scope')),
--     rationale_ref_id TEXT NOT NULL,        -- the Airtable table ID of the table_scope row (base_id is on the run); the first origin by table name when there are several
--     rationale_ref_all TEXT,                -- JSON list of every origin table ID, sorted, when the field relies on more than one
--     origin_decided_by TEXT,                -- a copy of the table_scope decision as it stood at sign-off (that row keeps only the latest decision)
--     origin_decided_at TEXT,
--     keep_reason TEXT,                      -- required when decision is keep
--     outcome TEXT NOT NULL CHECK(outcome IN ('deleted', 'already_gone', 'failed', 'skipped', 'cancelled')),
--     error_code TEXT,                       -- failed only: the HTTP status and Planning's error code, never its message
--     started_at TIMESTAMP,                  -- the delete call (NULL for skipped and cancelled)
--     finished_at TIMESTAMP,
--     created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
--     CHECK(decision = 'delete' OR (keep_reason IS NOT NULL AND trim(keep_reason) != '')),
--     FOREIGN KEY (run_id) REFERENCES prune_runs(run_id)
-- );
-- CREATE INDEX idx_prune_items_run ON prune_items(run_id);
-- CREATE INDEX idx_prune_items_ws ON prune_items(environment, workspace_key, table_id);
