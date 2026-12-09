-- Migration 035 (approved and applied by the owner, and folded into the library, the embedded DDL and apply_migrations.py, on 9 December 2026): the longest value of a field.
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
-- It is in DatabaseSchemaLibrary.sql and the embedded DDL in server.py (a new database has the column) and handled for older databases by src/draftmigrations.py,
-- which sql/apply_migrations.py and the Setup page's update button use. On a database without the column the profile still runs and the length suggestions are absent.
--
-- ADD COLUMN cannot be repeated, so run it once (check PRAGMA table_info(airtable_fields) first). Back the database up before applying.

ALTER TABLE airtable_fields ADD COLUMN max_length INTEGER;
