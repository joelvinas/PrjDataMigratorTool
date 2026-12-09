-- Migration 035 (approved by the owner on 9 December 2026; NOT yet folded into the library, the embedded DDL or apply_migrations.py): the longest value of a field.
-- Adds ONE nullable column to ONE table. Additive only: nothing is renamed or dropped.
--
-- Why: the Stage 1 profile counts empty and distinct values but not how long a text value is. Planning and Core limit how much a text field holds, so the longest value
-- (in characters) helps decide the data type (a "text" field with a value over 255 characters should probably be long text) and flags a field to consider leaving out
-- (a value over 10,000 characters will not load properly). Both are SUGGESTIONS only (src/fieldlength.py): nothing is changed or removed without a person.
--
--   NULL   not measured: the field was never profiled, is not a text field, or was profiled before this column existed
--   0      measured: every value is empty
--   n      the longest value, in characters (a number only; the values themselves are never stored)
--
-- The column lives in airtable_fields beside row_count, null_count and cardinality. The profile run replaces it every time; a schema re-ingest leaves it alone.
-- Until the owner confirms it is applied, it is NOT in DatabaseSchemaLibrary.sql, the embedded DDL in server.py or sql/apply_migrations.py; src/draftmigrations.py
-- checks for it and applies it (sql/apply_migrations.py and the Setup page's update button use that). On a database without the column the profile still runs and the
-- length suggestions are simply absent.
--
-- ADD COLUMN cannot be repeated, so run it once (check PRAGMA table_info(airtable_fields) first). Back the database up before applying.

ALTER TABLE airtable_fields ADD COLUMN max_length INTEGER;
