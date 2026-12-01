-- Migration 033 (DRAFT, NOT applied yet; for the owner to approve): the ledger of the "Recalculation candidates" choices on the Git-R-Done page
-- (docs/RECALC_CANDIDATES_SPEC.md, docs/RECALC_CANDIDATES_PLAN.md).
-- Adds ONE table (recalc_decisions). Additive only: nothing is renamed or dropped and no existing table is touched. Holds IDs, table and field names inside formula text, the
-- formula text itself (metadata, never a record value), a SHA-256 hash, a class, the choice, and who, when and why. No record value, no token, no header.
--
-- Why: a field that is out of scope by proxy (scopecascade.py) is never built, so what it computed is lost. For each such formula, lookup, rollup or count the page shows what
-- could be rebuilt from the inputs that remain, and a person chooses: Drop (the default, ticked) or rebuild later (unticked, a reason required). Every candidate's choice is
-- recorded, the defaults included, so the record never depends on a row being absent (owner, 30 November 2026). A plain broken link has no choice and is never stored here.
--
-- An ACTION LOG, like migrations 031 and 032: a row is added, never changed or deleted by the tool. The latest row per (base_id, field_id) is the current choice. The first save
-- writes a row for every candidate; a later save writes only the candidates whose choice, reason or formula changed (owner, 30 November 2026). A saved choice whose
-- formula_hash no longer matches the current formula is shown as "decision predates a change" and is not counted as open.
--
-- It does not depend on migration 032 (the prune ledger): there is no foreign key to the prune tables, and prune_run_id is plain text that matches prune_runs.run_id when the
-- choices were saved with an open prune audit. Departure from the spec's draft (section 8), proposed with the owner's checkbox decision of 30 November 2026: prune_item_id is
-- left out (a prune item row only exists once its delete was tried, and most candidates were never created in Planning); the link to an item is (prune_run_id, field_id) =
-- prune_items(run_id, source_field_id). decided_by_level is added: 'default' when the person left the box as it was, 'table' or 'field' when they changed it.
--
-- Until the owner confirms it is applied, it is NOT folded into DatabaseSchemaLibrary.sql, the embedded DDL in server.py or sql/apply_migrations.py (a test requires the library
-- file to equal the embedded DDL, and the app refuses a database that lacks an expected table). Until then the page shows the candidates, the boxes are disabled, and it says
-- the choices are not being saved.
--
-- Safe to run again: every statement is CREATE ... IF NOT EXISTS. Back the database up before applying.

CREATE TABLE IF NOT EXISTS recalc_decisions (
    decision_id INTEGER PRIMARY KEY AUTOINCREMENT,
    decided_at TIMESTAMP NOT NULL,         -- when the choice was saved (UTC)
    actor_name TEXT NOT NULL CHECK(trim(actor_name) != ''),        -- who, from Setup (the app has no logins)
    actor_initials TEXT NOT NULL CHECK(trim(actor_initials) != ''),
    base_id TEXT NOT NULL,
    table_id TEXT NOT NULL,                -- the Airtable table of the field
    field_id TEXT NOT NULL,                -- the Airtable field that is out of scope by proxy
    environment TEXT NOT NULL CHECK(environment IN ('dev', 'uat')),   -- the Planning stage chosen on the page; production is refused, as for the prune
    workspace_key TEXT NOT NULL,           -- the Planning Workspace ID
    prune_run_id TEXT,                     -- the open prune audit (prune_runs.run_id, P<UTC>) when there was one; NULL otherwise
    class TEXT NOT NULL CHECK(class IN ('ADDITIVE', 'CHANGED_MEANING', 'NOT_REDUCIBLE')),
    decision TEXT NOT NULL CHECK(decision IN ('drop', 'rebuild_later')),
    decided_by_level TEXT NOT NULL CHECK(decided_by_level IN ('default', 'table', 'field')),
    reason TEXT NOT NULL CHECK(trim(reason) != ''),                  -- the default sentence for an untouched Drop, otherwise what the person typed
    formula_hash TEXT NOT NULL,            -- SHA-256 over the source formula (or a lookup's path) and the sorted lost input IDs
    source_formula TEXT,                   -- the Airtable formula text (NULL for a lookup, rollup or count)
    source_readable TEXT,                  -- the formula, or a lookup's path, as Table[Field] text
    remainder_readable TEXT,               -- what could be rebuilt, as Table[Field] text (NULL when not reducible)
    remainder_planning TEXT,               -- the same as Planning would be sent it ({Display Name}; PROVISIONAL), NULL when there is none
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_recalc_decisions_field ON recalc_decisions(base_id, field_id, decision_id);

-- ----------------------------------------------------------------------------------------------------------------------------------------------------------------
-- DRAFT library text: once the owner confirms this migration is applied, the lines below (without the leading '-- ') go at the end of sql/DatabaseSchemaLibrary.sql
-- and, identically, into the DDL embedded in src/server.py, and apply_migrations.py learns migration 033. Not done yet.
-- ----------------------------------------------------------------------------------------------------------------------------------------------------------------
-- -- 29. The choices for the recalculation candidates on the Git-R-Done page (migration 033): per field that is out of scope by proxy, Drop or rebuild later, with who, when
-- -- and why, the formula hash and what could be rebuilt. Only ever added to; the latest row per field is the current choice. No record value, no credential.
-- CREATE TABLE recalc_decisions (
--     decision_id INTEGER PRIMARY KEY AUTOINCREMENT,
--     decided_at TIMESTAMP NOT NULL,         -- when the choice was saved (UTC)
--     actor_name TEXT NOT NULL CHECK(trim(actor_name) != ''),        -- who, from Setup (the app has no logins)
--     actor_initials TEXT NOT NULL CHECK(trim(actor_initials) != ''),
--     base_id TEXT NOT NULL,
--     table_id TEXT NOT NULL,                -- the Airtable table of the field
--     field_id TEXT NOT NULL,                -- the Airtable field that is out of scope by proxy
--     environment TEXT NOT NULL CHECK(environment IN ('dev', 'uat')),   -- the Planning stage chosen on the page; production is refused, as for the prune
--     workspace_key TEXT NOT NULL,           -- the Planning Workspace ID
--     prune_run_id TEXT,                     -- the open prune audit (prune_runs.run_id, P<UTC>) when there was one; NULL otherwise
--     class TEXT NOT NULL CHECK(class IN ('ADDITIVE', 'CHANGED_MEANING', 'NOT_REDUCIBLE')),
--     decision TEXT NOT NULL CHECK(decision IN ('drop', 'rebuild_later')),
--     decided_by_level TEXT NOT NULL CHECK(decided_by_level IN ('default', 'table', 'field')),
--     reason TEXT NOT NULL CHECK(trim(reason) != ''),                  -- the default sentence for an untouched Drop, otherwise what the person typed
--     formula_hash TEXT NOT NULL,            -- SHA-256 over the source formula (or a lookup's path) and the sorted lost input IDs
--     source_formula TEXT,                   -- the Airtable formula text (NULL for a lookup, rollup or count)
--     source_readable TEXT,                  -- the formula, or a lookup's path, as Table[Field] text
--     remainder_readable TEXT,               -- what could be rebuilt, as Table[Field] text (NULL when not reducible)
--     remainder_planning TEXT,               -- the same as Planning would be sent it ({Display Name}; PROVISIONAL), NULL when there is none
--     created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
-- );
-- CREATE INDEX idx_recalc_decisions_field ON recalc_decisions(base_id, field_id, decision_id);
