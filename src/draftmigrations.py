#!/usr/bin/env python3
"""Migrations 021, 022 and 023 (the data type mapping), 024 (lookup lists), 025 (Git-R-Done field results), 026 (the Core bulk field crosswalk) 027 (calculated fields) 028 (the list of valid calculated fields forms), 029 (the re-key decisions) and 031 (the Run everything action log): check for them and apply them. Standard library only.

Why this is separate: these migrations are drafts until the owner confirms they are applied, so they are not in DatabaseSchemaLibrary.sql, the embedded DDL
or sql/apply_migrations.py, and the app does not refuse a database that lacks them. This module is how the app (database connect) and the owner's script
(sql/apply_migrations.py) know what is still missing. Once the owner confirms the migrations are applied and folds them in, delete this module and its callers.
Schema only: no record value is read or written.
"""
import os

SQL = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "sql")
FILES = {21: "migration_021_add_data_type_mapping.sql", 22: "migration_022_add_core_display_type.sql", 23: "migration_023_add_rule_text_and_new_types.sql", 24: "migration_024_add_lookup_lists.sql", 25: "migration_025_add_emergency_field_results.sql", 26: "migration_026_add_core_field_crosswalk.sql", 27: "migration_027_add_calculated_fields.sql", 28: "migration_028_add_calc_valid_forms.sql", 29: "migration_029_add_rekey_decisions.sql", 30: "migration_030_add_link_results.sql", 31: "migration_031_add_orchestrator_ledger.sql", 32: "migration_032_add_prune_ledger.sql", 33: "migration_033_add_recalc_decisions.sql", 34: "migration_034_add_planning_connection.sql", 35: "migration_035_add_field_max_length.sql"}
TABLES_024 = ("lookup_lists", "field_lookup_decisions", "lookup_list_events")
TABLES_025 = ("emergency_field_results",)
TABLES_026 = ("core_field_crosswalk",)
TABLES_027 = ("calc_preflight_runs", "calc_preflight_items", "calc_formula_crosswalk", "calc_push_items", "calc_push_log")
TABLES_028 = ("calc_valid_forms",)
TABLES_029 = ("rekey_decisions",)
TABLES_030 = ("emergency_link_runs", "emergency_link_results")
TABLES_032 = ("prune_runs", "prune_events", "prune_items")
TABLES_033 = ("recalc_decisions",)
TABLES_031 = ("orchestrator_runs", "orchestrator_events", "orchestrator_steps", "orchestrator_retry_requests")
TABLES_021 = ("data_type_defaults", "field_type_decisions", "data_type_events")


def _tables(conn):
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view')")}


def _columns(conn, table):
    return {r[1] for r in conn.execute('PRAGMA table_info("%s")' % table)}


def pending(conn):
    """[{migration, missing}] for each draft migration the database still lacks, in order. Empty when all of them are in place."""
    have = _tables(conn)
    out = []
    m21 = [t for t in TABLES_021 if t not in have]
    if m21:
        out.append({"migration": 21, "missing": m21})
    m22 = []
    if "field_names" in have and "core_display_type" not in _columns(conn, "field_names"):
        m22.append("field_names.core_display_type")
    if "field_names" in have and "field_data_types" not in have:
        m22.append("view field_data_types")
    if m22:
        out.append({"migration": 22, "missing": m22})
    if "data_type_defaults" not in have or "rule_text" not in _columns(conn, "data_type_defaults"):
        out.append({"migration": 23, "missing": ["data_type_defaults.rule_text"]})
    m24 = [t for t in TABLES_024 if t not in have]
    if m24:
        out.append({"migration": 24, "missing": m24})
    m25 = [t for t in TABLES_025 if t not in have]
    if m25:
        out.append({"migration": 25, "missing": m25})
    m26 = [t for t in TABLES_026 if t not in have]
    if m26:
        out.append({"migration": 26, "missing": m26})
    m27 = [t for t in TABLES_027 if t not in have]
    if m27:
        out.append({"migration": 27, "missing": m27})
    m28 = [t for t in TABLES_028 if t not in have]
    if m28:
        out.append({"migration": 28, "missing": m28})
    m29 = [t for t in TABLES_029 if t not in have]
    if m29:
        out.append({"migration": 29, "missing": m29})
    m30 = [t for t in TABLES_030 if t not in have]
    if "emergency_field_results" in have and "implemented_planning_type" not in _columns(conn, "emergency_field_results"):
        m30.append("emergency_field_results.implemented_planning_type")
    if m30:
        out.append({"migration": 30, "missing": m30})
    m31 = [t for t in TABLES_031 if t not in have]
    if m31:
        out.append({"migration": 31, "missing": m31})
    for n, tables in ((32, TABLES_032), (33, TABLES_033)):
        m = [t for t in tables if t not in have]
        if m:
            out.append({"migration": n, "missing": m})
    if "field_names" in have and "planning_connection" not in _columns(conn, "field_names"):
        out.append({"migration": 34, "missing": ["field_names.planning_connection"]})
    if "airtable_fields" in have and "max_length" not in _columns(conn, "airtable_fields"):
        out.append({"migration": 35, "missing": ["airtable_fields.max_length"]})
    return out


def describe(items):
    """One plain sentence for the Setup page and the command line, or '' when nothing is pending."""
    if not items:
        return ""
    return ("These migrations are not set up in this database yet: %s (%s). On the Setup page, the update button backs the file up and applies them (additive only: nothing is renamed or dropped); "
            "or back it up yourself and run: python sql/apply_migrations.py <this database file>. Until then the pages that need them can show values but not save them "
            "(Data types, Lookup lists, Core fields, calculated fields, Git-R-Done results and Run everything's log, Run prune, the recalculation choices)."
            % (", ".join("%03d" % i["migration"] for i in items), "; ".join("%03d: %s" % (i["migration"], ", ".join(i["missing"])) for i in items)))


VIEW_022 = "CREATE VIEW IF NOT EXISTS field_data_types AS SELECT airtable_field_id, target_type AS planning_target_type, core_target_type, core_display_type FROM field_names;"


def _data_statements(n):
    """The INSERT and UPDATE statements of one migration file (the seed rows and the reference values), in order."""
    import sqlite3
    out, buf = [], ""
    for line in open(os.path.join(SQL, FILES[n]), encoding="utf-8").read().splitlines(keepends=True):
        buf += line
        if sqlite3.complete_statement(buf):
            body = "\n".join(l for l in buf.splitlines() if not l.lstrip().startswith("--")).strip()
            if body.upper().startswith(("INSERT", "UPDATE")):
                out.append(body)
            buf = ""
    return out


def seed(conn):
    """For a database built from the schema library (tables and columns already there): create the view field_data_types and fill the default type mapping
    (migrations 021 and 023). Does nothing to a mapping that already has rows, so a person's edits are never overwritten. Returns True when it seeded."""
    conn.execute(VIEW_022)
    if conn.execute("SELECT COUNT(*) FROM data_type_defaults").fetchone()[0]:
        conn.commit()
        return False
    for n in (21, 23):
        for stmt in _data_statements(n):
            conn.execute(stmt)
    conn.commit()
    return True


def backup_before_update(conn, db_path):
    """Copy the database (sqlite's online backup, consistent even while open) into a `backups` folder beside it BEFORE anything is applied. The name is
    <database name>_before_update_<yyyymmdd_hhmmss>.db (to the second; a number is added if that name is taken). Returns the path of the copy."""
    import sqlite3
    import time
    folder = os.path.join(os.path.dirname(os.path.abspath(db_path)), "backups")
    os.makedirs(folder, exist_ok=True)
    stem, stamp, n = os.path.splitext(os.path.basename(db_path))[0], time.strftime("%Y%m%d_%H%M%S"), 0
    path = os.path.join(folder, "%s_before_update_%s.db" % (stem, stamp))
    while os.path.exists(path):
        n += 1
        path = os.path.join(folder, "%s_before_update_%s_%d.db" % (stem, stamp, n))
    dest = sqlite3.connect(path)
    try:
        conn.backup(dest)
    finally:
        dest.close()
    return path


def apply(conn):
    """Apply whatever is pending, in order, and return the migrations that ran. Repeatable: ADD COLUMN is guarded, everything else is IF NOT EXISTS / INSERT OR IGNORE.
    Raises ValueError (nothing changed) when field_names does not exist: run sql/apply_migrations.py first."""
    if "field_names" not in _tables(conn):
        raise ValueError("This database has no field_names table. Run python sql/apply_migrations.py on it first.")
    ran = []

    def run(n):
        conn.executescript(open(os.path.join(SQL, FILES[n]), encoding="utf-8").read())
        ran.append(n)
    todo = {i["migration"] for i in pending(conn)}
    if 21 in todo:
        run(21)
    if 22 in todo:
        if "core_display_type" not in _columns(conn, "field_names"):
            run(22)
        else:   # the column exists (a partial earlier run): only the view is missing, and ADD COLUMN cannot be repeated
            conn.executescript("CREATE VIEW IF NOT EXISTS field_data_types AS SELECT airtable_field_id, target_type AS planning_target_type, core_target_type, core_display_type FROM field_names;")
            ran.append(22)
    if 23 in todo:
        run(23)
    if 24 in todo:
        run(24)
    if 25 in todo:
        run(25)
    if 26 in todo:
        run(26)
    if 27 in todo:
        run(27)
    if 28 in todo:
        run(28)
    if 29 in todo:
        run(29)
    if 30 in todo:   # its one ALTER TABLE ADD COLUMN cannot be repeated, so it runs only while the column is missing
        text = open(os.path.join(SQL, FILES[30]), encoding="utf-8").read()
        alter = "ALTER TABLE emergency_field_results ADD COLUMN implemented_planning_type TEXT;"
        conn.executescript(text.replace(alter, ""))
        if "implemented_planning_type" not in _columns(conn, "emergency_field_results"):
            conn.execute(alter)
        ran.append(30)
    if 31 in todo:
        run(31)
    if 32 in todo:
        run(32)
    if 33 in todo:
        run(33)
    if 34 in todo:   # its one ALTER TABLE ADD COLUMN cannot be repeated, so it runs only while the column is missing
        if "planning_connection" not in _columns(conn, "field_names"):
            run(34)
        else:
            ran.append(34)
    if 35 in todo:   # its one ALTER TABLE ADD COLUMN cannot be repeated, so it runs only while the column is missing
        if "max_length" not in _columns(conn, "airtable_fields"):
            run(35)
        else:
            ran.append(35)
    conn.commit()
    seed(conn)   # a database built from the library has the tables but not the default mapping rows or the view
    return ran


if __name__ == "__main__":
    import sqlite3
    import sys
    if len(sys.argv) != 2 or not os.path.isfile(sys.argv[1]):
        sys.exit("Usage: python src/draftmigrations.py path/to/your.db   (or: python sql/apply_migrations.py path/to/your.db)")
    c = sqlite3.connect(sys.argv[1])
    try:
        done = apply(c)
    except ValueError as e:
        sys.exit(str(e))
    finally:
        c.close()
    print("Applied migration(s): %s" % ", ".join("%03d" % n for n in done) if done else "Already up to date.")
