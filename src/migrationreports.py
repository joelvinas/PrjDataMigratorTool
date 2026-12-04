#!/usr/bin/env python3
"""Migration reports: what Git-R-Done put into one Planning Workspace, as CSV maps and one overview page, bundled with the Stage 1 reports in a zip. Standard library only.

A report covers one Planning stage (dev, uat or production) and one Workspace ID, because the ID map (load_id_map, target_mappings, record_pass_markers) is kept per stage and Workspace.
Everything comes from the database and, for the implemented Planning type of a field, from the field CSV a Git-R-Done run wrote to out/emergency/ (the database keeps the type it
tried, not the one it ended with). When the Workspace has Run everything runs (the action log of migration 031), the overview says how the latest one ended and which steps are not
done, and the bundle adds the runs and steps as CSV and the latest run's report from out/orchestrator/. Nothing here calls Workfront or Airtable, so the Workspace is shown by its ID only (its name is not stored).

Rules kept (CLAUDE.md): the files hold names, IDs, types, statuses and counts, never a record value (record IDs are IDs, not values). Every text passes the caller's redact() on
the way out. Deterministic: every list is sorted; the only thing that changes between two builds of the same database is the generation time.
"""
import csv
import io
import os
import re
import zipfile

import fieldnames_io as fio
import fieldnames_store as fs
import namedrefs as nr
import recalcstore
import scopecascade as sc
from html import escape

STAGE_ORDER = ("dev", "uat", "production")
PRE = "PRE-"
LINK, ATTACH = "multipleRecordLinks", "multipleAttachments"
THROUGH_LINK = frozenset({"multipleLookupValues", "rollup", "count", "lookup"})
OUTCOMES = ("clean", "pre-converted", "skipped", "failed")

BASE_COLUMNS = ["base_id", "base_name", "stage", "workspace_id", "airtable_tables", "record_types_created", "record_types_failed", "airtable_fields", "planning_fields_created",
                "airtable_records", "records_mapped", "records_pass_done", "links_pass_done"]
TABLE_COLUMNS = ["base_id", "base_name", "table_id", "table_name", "scope", "load_order", "record_type_id", "record_type_name", "record_type_status", "airtable_records",
                 "records_registered", "records_mapped", "records_pass_done", "links_pass_done", "airtable_fields", "fields_created", "fields_pre_converted", "fields_reference",
                 "fields_not_created", "fields_failed", "added_by_migration", "last_run_id", "last_run_at", "rekeyed"]
FIELD_COLUMNS = ["base_id", "table_id", "table_name", "record_type_id", "airtable_field_id", "airtable_field_name", "airtable_type", "planning_field_id", "planning_field_name",
                 "map_status", "result", "run_outcome", "attempted_planning_type", "implemented_planning_type", "implemented_type_source", "error_code", "run_id"]
RECORD_COLUMNS = ["base_id", "table_id", "table_name", "record_type_id", "airtable_record_id", "planning_record_id", "mapped_at", "records_pass", "links_pass"]
TYPE_COLUMNS = ["base_id", "table_id", "table_name", "airtable_field_id", "airtable_field_name", "airtable_type", "default_planning_type", "planned_planning_type",
                "attempted_planning_type", "implemented_planning_type", "implemented_type_source", "result", "default_core_data_type", "default_core_display_type",
                "planned_core_data_type", "planned_core_display_type"]
TYPE_SUMMARY_COLUMNS = ["airtable_type", "implemented_planning_type", "result", "fields"]

# The files of the bundle, in order, with what each one is (the overview lists them).
FILE_NOTES = (
    ("00_Overview.html", "This overview."),
    ("1_Ingestion/field-options_*.csv", "Every Airtable field with its type and options (Stage 1)."),
    ("1_Ingestion/tables_*.csv", "Every Airtable table, kept or discarded, with who discarded it and why."),
    ("1_Ingestion/views_*.csv", "Every Airtable view and its visible fields."),
    ("1_Ingestion/Bases_Tables_Profile_*.csv", "The data profile: records, empty values and distinct values per field."),
    ("1_Ingestion/attachment_stats_*.csv", "Attachment counts, sizes and file types per field (no file names)."),
    ("2_Load_order/load-order-report_*.mhtml", "The suggested load order report (open it in Edge or Chrome)."),
    ("3_Maps/base_workspace_map.csv", "Each Airtable base and the Planning Workspace it was loaded into."),
    ("3_Maps/table_recordtype_map.csv", "Each Airtable table and its Planning record type, with record and field counts."),
    ("3_Maps/field_field_map.csv", "Each Airtable field and the Planning field it became, or why it did not."),
    ("3_Maps/record_record_map.csv", "Each Airtable record ID and the Planning record ID it became."),
    ("4_Field_types/field_type_mapping.csv", "Per field: the Airtable type, the default and planned Planning and Core types, and the Planning type used."),
    ("4_Field_types/field_type_summary.csv", "How many fields of each Airtable type became each Planning type."),
    ("4_Field_types/names_and_types.csv", "The names and data types held for every field of every in-scope table, loaded or not (abandoned and consolidated fields "
                                          "are left out), in the format of the Field names import."),
    ("5_Run_everything/run_everything_runs.csv", "Every Run everything run on this Workspace: who started it, how it ended, rounds, time and tables done."),
    ("5_Run_everything/run_everything_steps.csv", "Every step of those runs: table, step, round, phase, outcome class, time, calls, counts and error codes."),
    ("5_Run_everything/*_report.mhtml", "The report of the latest Run everything run (open it in Edge or Chrome)."),
    ("6_Recalculation_candidates/recalc_candidates.csv", "Every field out of scope by proxy: what it computed, what could be rebuilt from the inputs that remain, what that "
                                                         "would mean, and the person's choice (Drop or rebuild later, who, when, why)."),
    ("6_Recalculation_candidates/rebuild_later_open.csv", "The open rebuild-later list: fields whose latest choice is rebuild later and whose formula has not changed since."),
)
RUNALL_TABLES = ("orchestrator_runs", "orchestrator_events", "orchestrator_steps")
RUNALL_RUN_COLUMNS = ["run_id", "run_at", "base_id", "resumed_from_run_id", "actor_name", "actor_initials", "ignore_memory", "status", "rounds_run", "round_cap", "seconds",
                      "tables_done", "tables_not_done", "steps_run", "steps_skipped", "last_event_at"]
RUNALL_STEP_COLUMNS = ["run_id", "step_id", "round", "phase", "table_id", "table_name", "action", "outcome_class", "started_at", "finished_at", "seconds", "calls", "calls_failed",
                       "records_done", "records_waiting", "records_failed", "links_set", "links_waiting", "references_created", "error_codes", "detail", "skipped_because_run_id"]
RUNALL_SEVERITY = ("needs_decision", "structural", "data", "transient", "partial", "waiting", "cancelled")
RUNALL_ACTION = {"run_table": "Go (record type, fields, records)", "run_links": "Links pass"}
RECALC_FOLDER = "6_Recalculation_candidates/"
RECALC_COLUMNS = ["base_id"] + recalcstore.CSV_COLUMNS
RECALC_CLASS_NAME = {"REDUCIBLE_ADDITIVE": "Reducible: partial total", "REDUCIBLE_CHANGED_MEANING": "Reducible: meaning changes", "NOT_REDUCIBLE": "Not reducible"}


def _has(conn, name):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type IN ('table', 'view') AND name=?", (name,)).fetchone() is not None


def _stage_key(stage):
    return (STAGE_ORDER.index(stage) if stage in STAGE_ORDER else len(STAGE_ORDER), stage)


def workspaces(conn):
    """The (stage, Workspace) pairs Git-R-Done loaded record types into, with counts. [{stage, workspace_id, bases, record_types}], dev first."""
    if not _has(conn, "load_id_map"):
        return []
    rows = conn.execute("SELECT environment, workspace_key, COUNT(DISTINCT base_id), COUNT(*) FROM load_id_map WHERE system='planning' AND kind='record_type' AND status='created' "
                        "AND workfront_id IS NOT NULL GROUP BY environment, workspace_key").fetchall()
    out = [{"stage": r[0], "workspace_id": r[1], "bases": r[2], "record_types": r[3]} for r in rows]
    return sorted(out, key=lambda w: (_stage_key(w["stage"]), w["workspace_id"]))


# ------------------------------------------------------------------ the implemented type, from the field CSV of the run (out/emergency)
def run_csv_name(base_id, table_id, run_at, seconds=True):
    """The field CSV a Git-R-Done run wrote (emergency_report.stem): Git-R-Done_<base>_<table>_<yyyymmdd-hhmmss>_fields.csv. With seconds=False, the name files had before
    28 November 2026 (<yyyymmdd-hhmm>, minutes only)."""
    ts = re.sub(r"[^0-9]", "", run_at or "")
    safe = lambda x: re.sub(r"[^A-Za-z0-9_-]", "", x or "")
    return "Git-R-Done_%s_%s_%s-%s_fields.csv" % (safe(base_id), safe(table_id), ts[:8], ts[8:14] if seconds else ts[8:12])


def read_run_types(folder, base_id, table_id, run_at):
    """{Airtable field ID: implemented Planning type} from a run's field CSV, or {} when the file is gone. The CSV holds no record value (emergency_report.csv_rows)."""
    if not folder or not run_at:
        return {}
    path = next((x for x in (os.path.join(folder, run_csv_name(base_id, table_id, run_at)), os.path.join(folder, run_csv_name(base_id, table_id, run_at, seconds=False)))
                 if os.path.isfile(x)), None)
    if path is None:
        return {}
    out = {}
    with open(path, encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            fid, typ = (row.get("airtable_field_id") or "").strip(), (row.get("implemented_data_type") or "").strip()
            if fid and typ:
                out[fid] = typ
    return out


# ------------------------------------------------------------------ collecting the facts
def _latest_runs(conn, table_ids, ws_field_ids):
    """{table ID: (run_id, run_at)}: per table, the latest Git-R-Done run that produced a field of THIS Workspace (a run's rows do not name the Workspace, so the run is matched
    through the Planning field IDs it returned)."""
    if not _has(conn, "emergency_field_results"):
        return {}
    best = {}
    for r in conn.execute("SELECT table_id, run_id, run_at, planning_field_id FROM emergency_field_results WHERE planning_field_id IS NOT NULL ORDER BY run_at, run_id"):
        if r[0] in table_ids and r[3] in ws_field_ids:
            if r[0] not in best or (r[2], r[1]) > best[r[0]][::-1]:
                best[r[0]] = (r[1], r[2])
    return best


def _skip_reason(ftype, abandoned, outcome):
    if abandoned:
        return "not created: abandoned by a person"
    if ftype == LINK:
        return "not created: link (the links pass makes the reference field)"
    if ftype == ATTACH:
        return "not created: attachment (not loaded by Git-R-Done)"
    if ftype in THROUGH_LINK:
        return "held back: its value comes through a link (a person creates the lookup in Planning)"
    if outcome == "failed":
        return "failed: Planning refused both attempts"
    if outcome == "skipped":
        return "not created: held back or skipped (see the Git-R-Done field report)"
    return "not created: no Git-R-Done result for this field"


def _rows(conn, sql, args=()):
    cur = conn.execute(sql, args)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def runall_facts(conn, stage, ws, table_names):
    """The Run everything runs and steps of one stage and Workspace, from the action log (migration 031). {available, runs (oldest first), steps, open, latest}. `open` is every
    step whose LATEST outcome on this Workspace is not done (a skip counts as the failure it repeats), sorted by severity then table name. Names, counts, classes and codes only."""
    out = {"available": all(_has(conn, t) for t in RUNALL_TABLES), "runs": [], "steps": [], "open": [], "latest": None}
    if not out["available"]:
        return out
    for r in _rows(conn, "SELECT * FROM orchestrator_runs WHERE environment=? AND workspace_key=? ORDER BY run_at, run_id", (stage, ws)):
        ev = _rows(conn, "SELECT * FROM orchestrator_events WHERE run_id=? ORDER BY event_id", (r["run_id"],))
        end = next((e for e in reversed(ev) if e["event"] == "run_ended"), None) or {}
        out["runs"].append({"run_id": r["run_id"], "run_at": r["run_at"], "base_id": r["base_id"], "resumed_from_run_id": r["resumed_from_run_id"], "actor_name": r["actor_name"],
                            "actor_initials": r["actor_initials"], "ignore_memory": r["ignore_memory"], "status": end.get("status") or "unfinished", "rounds_run": end.get("rounds_run"),
                            "round_cap": r["round_cap"], "seconds": end.get("seconds"), "tables_done": end.get("tables_done"), "tables_not_done": end.get("tables_not_done"),
                            "steps_run": end.get("steps_run"), "steps_skipped": end.get("steps_skipped"), "last_event_at": ev[-1]["at"] if ev else r["run_at"]})
    if not out["runs"]:
        return out
    out["latest"] = out["runs"][-1]
    last = {}
    for s in _rows(conn, "SELECT * FROM orchestrator_steps WHERE environment=? AND workspace_key=? ORDER BY step_id", (stage, ws)):
        s["table_name"] = table_names.get(s["table_id"], s["table_id"])
        out["steps"].append({c: s.get(c) for c in RUNALL_STEP_COLUMNS})
        if s["outcome_class"] != "skipped":
            last[(s["table_id"], s["action"])] = s
    for (t, a), s in last.items():
        if s["outcome_class"] != "done":
            out["open"].append({"table_id": t, "table_name": s["table_name"], "action": a, "outcome_class": s["outcome_class"], "run_id": s["run_id"], "detail": s["detail"] or ""})
    rank = {c: i for i, c in enumerate(RUNALL_SEVERITY)}
    out["open"].sort(key=lambda x: (rank.get(x["outcome_class"], len(rank)), x["table_name"].lower(), x["table_id"], x["action"]))
    return out


def runall_files(facts, redact=lambda t: t, report_dir=None):
    """[(path inside the zip, bytes)] of the Run everything part: nothing when the Workspace has no run. The latest run's report is added when its file is still in report_dir."""
    ra = facts.get("runall") or {}
    if not ra.get("runs"):
        return []
    out = [("5_Run_everything/run_everything_runs.csv", csv_bytes(RUNALL_RUN_COLUMNS, ra["runs"], redact)),
           ("5_Run_everything/run_everything_steps.csv", csv_bytes(RUNALL_STEP_COLUMNS, ra["steps"], redact))]
    latest = ra["latest"]
    safe = lambda x: re.sub(r"[^A-Za-z0-9_-]", "", str(x or ""))
    name = "%s_%s_report.mhtml" % (safe(latest["base_id"]), safe(latest["run_id"]))
    if report_dir and os.path.isfile(os.path.join(report_dir, name)):
        with open(os.path.join(report_dir, name), "rb") as f:
            out.append(("5_Run_everything/" + name, f.read()))
    return out


def recalc_files(facts, redact=lambda t: t):
    """[(path inside the zip, bytes)] of the recalculation part: nothing unless the Workspace's bases have a candidate or a saved choice. `facts["recalc"]` is filled by the
    server ({available, rows: recalcstore.status rows with base_id, open, counts, decided}); this module only writes it out."""
    rc = facts.get("recalc") or {}
    if not rc.get("rows") and not rc.get("decided"):
        return []
    rows = [dict(d, base_id=r["base_id"]) for r, d in zip(rc["rows"], recalcstore.csv_dicts(rc["rows"]))]
    opened = [dict(d, base_id=r["base_id"]) for r, d in zip(rc["open"], recalcstore.csv_dicts(rc["open"]))]
    return [(RECALC_FOLDER + recalcstore.CSV_NAME, csv_bytes(RECALC_COLUMNS, rows, redact)), (RECALC_FOLDER + recalcstore.OPEN_CSV_NAME, csv_bytes(RECALC_COLUMNS, opened, redact))]


def collect(conn, stage, workspace_id, base_names=None, runs_dir=None):
    """Every fact the bundle and the overview need, for one stage and Workspace. Returns a dict of lists of rows (dicts), each sorted."""
    base_names = base_names or {}
    ws = workspace_id or ""
    q = lambda sql, args=(): conn.execute(sql, args).fetchall()
    idmap = q("SELECT temp_id, kind, base_id, table_id, airtable_field_id, name, workfront_id, status FROM load_id_map WHERE system='planning' AND environment=? AND workspace_key=? "
              "ORDER BY temp_id", (stage, ws)) if _has(conn, "load_id_map") else []
    rts = {r["table_id"]: r for r in idmap if r["kind"] == "record_type" and r["table_id"]}
    bases = sorted({r["base_id"] for r in idmap})
    marks = ",".join("?" * len(bases)) or "''"

    # Airtable side: tables and fields that are not stale (a field is stale when the base's latest ingest no longer has it)
    fields = [dict(r) for r in q("SELECT f.base_id, f.table_id, f.table_name, f.field_id, f.field_name, f.data_type, f.row_count FROM airtable_fields f WHERE f.base_id IN (%s) AND "
                                 "f.updated_at >= (SELECT MAX(x.updated_at) FROM airtable_fields x WHERE x.base_id=f.base_id) ORDER BY f.base_id, lower(f.table_name), f.table_id, "
                                 "lower(f.field_name), f.field_id" % marks, bases)]
    tnames = {r["table_id"]: r["table_name"] for r in q("SELECT table_id, table_name FROM airtable_tables WHERE base_id IN (%s)" % marks, bases)}
    tbase = {}
    for f in fields:
        tnames.setdefault(f["table_id"], f["table_name"])
        tbase[f["table_id"]] = f["base_id"]
    for t, r in rts.items():
        tbase.setdefault(t, r["base_id"])
        tnames.setdefault(t, r["name"])
    scope = {r[0]: r[1] for r in q("SELECT table_id, decision FROM table_scope")} if _has(conn, "table_scope") else {}
    order = {r[0]: r[1] for r in q("SELECT table_id, load_order_sequence FROM dependency_matrix")} if _has(conn, "dependency_matrix") else {}
    abandoned = {r[0] for r in q("SELECT airtable_field_id FROM field_names WHERE abandoned=1")} if _has(conn, "field_names") else set()
    planned = {r[0]: r for r in q("SELECT airtable_field_id, target_type, core_target_type, core_display_type FROM field_names")} if _has(conn, "field_names") else {}
    defaults = {}
    if _has(conn, "data_type_defaults"):
        for r in q("SELECT system, airtable_type, default_type, default_display_type FROM data_type_defaults"):
            defaults[(r[0], r[1])] = (r[2] or "", r[3] or "")
    rekeyed = set()
    if _has(conn, "rekey_decisions"):
        rekeyed = {r[0] for r in q("SELECT table_id FROM rekey_decisions WHERE outcome='rekeyed' AND environment=? AND workspace_key=?", (stage, ws))}

    # the Planning fields of this Workspace, per Airtable field (P-F-) and the ones the migration adds itself (P-K-: AirtableRecordId)
    fmap = {r["airtable_field_id"]: r for r in idmap if r["kind"] == "field" and r["airtable_field_id"]}
    added = [r for r in idmap if r["kind"] == "field" and not r["airtable_field_id"]]
    ws_field_ids = {r["workfront_id"] for r in idmap if r["kind"] == "field" and r["workfront_id"]}
    loaded_tables = set(rts)
    runs = _latest_runs(conn, loaded_tables, ws_field_ids)
    run_types = {t: read_run_types(runs_dir, tbase.get(t, ""), t, at) for t, (_rid, at) in sorted(runs.items())}
    results = {}
    for t, (run_id, _at) in runs.items():
        for r in q("SELECT airtable_field_id, outcome, attempted_planning_type, error_code FROM emergency_field_results WHERE run_id=?", (run_id,)):
            results[r[0]] = r

    # records: registered (per base), mapped and passed (per stage and Workspace)
    recs = {}
    if _has(conn, "source_records"):
        for r in q("SELECT s.table_id, s.record_id, t.target_record_id, t.created_at, "
                   "EXISTS (SELECT 1 FROM record_pass_markers m WHERE m.source_record_uid=s.source_record_uid AND m.pass='records' AND m.environment=? AND m.workspace_key=?), "
                   "EXISTS (SELECT 1 FROM record_pass_markers m WHERE m.source_record_uid=s.source_record_uid AND m.pass='links' AND m.environment=? AND m.workspace_key=?) "
                   "FROM source_records s LEFT JOIN target_mappings t ON t.source_record_uid=s.source_record_uid AND t.system='planning' AND t.environment=? AND t.workspace_key=? "
                   "WHERE s.base_id IN (%s) ORDER BY s.base_id, s.table_id, s.record_id, t.target_record_id" % marks, [stage, ws, stage, ws, stage, ws] + bases):
            recs.setdefault(r[0], []).append(r)

    # ---- field map and type mapping (tables with a record type in this Workspace)
    field_rows, type_rows = [], []
    by_table = {}
    for f in fields:
        if f["table_id"] not in loaded_tables:
            continue
        fid, ftype = f["field_id"], f["data_type"]
        m, res = fmap.get(fid), results.get(fid)
        outcome = res["outcome"] if res else ""
        attempted = (res["attempted_planning_type"] or "") if res else ""
        run_id = runs.get(f["table_id"], ("", ""))[0] if res else ""
        name = (m["name"] if m else "") or ""
        created = bool(m and m["status"] == "created" and m["workfront_id"])
        if created and ftype == LINK:
            result = "reference field (links pass)"
        elif created and name.startswith(PRE):
            result = "created as PRE- text"
        elif created:
            result = "created"
        elif m and m["status"] == "failed":
            result = "failed: Planning refused it"
        else:
            result = _skip_reason(ftype, fid in abandoned, outcome)
        implemented, source = "", ""
        if created:
            typ = run_types.get(f["table_id"], {}).get(fid) if res else None
            if ftype == LINK:
                implemented, source = "reference", "links pass"
            elif typ:
                implemented, source = typ, "Git-R-Done field report"
            elif name.startswith(PRE):
                implemented, source = "text or long-text", "derived (the field report is not in out/emergency)"
            elif attempted and not attempted.startswith("("):
                implemented, source = attempted, "derived from the type tried (the field report is not in out/emergency)"
        field_rows.append({"base_id": f["base_id"], "table_id": f["table_id"], "table_name": f["table_name"], "record_type_id": rts[f["table_id"]]["workfront_id"] or "",
                           "airtable_field_id": fid, "airtable_field_name": f["field_name"], "airtable_type": ftype, "planning_field_id": (m["workfront_id"] if m else "") or "",
                           "planning_field_name": name, "map_status": m["status"] if m else "not in map", "result": result, "run_outcome": outcome,
                           "attempted_planning_type": attempted, "implemented_planning_type": implemented, "implemented_type_source": source,
                           "error_code": (res["error_code"] if res else "") or "", "run_id": run_id})
        p = planned.get(fid)
        type_rows.append({"base_id": f["base_id"], "table_id": f["table_id"], "table_name": f["table_name"], "airtable_field_id": fid, "airtable_field_name": f["field_name"],
                          "airtable_type": ftype, "default_planning_type": defaults.get(("planning", ftype), ("", ""))[0], "planned_planning_type": (p["target_type"] if p else "") or "",
                          "attempted_planning_type": attempted, "implemented_planning_type": implemented, "implemented_type_source": source, "result": result,
                          "default_core_data_type": defaults.get(("core", ftype), ("", ""))[0], "default_core_display_type": defaults.get(("core", ftype), ("", ""))[1],
                          "planned_core_data_type": (p["core_target_type"] if p else "") or "", "planned_core_display_type": (p["core_display_type"] if p else "") or ""})
        t = by_table.setdefault(f["table_id"], {"created": 0, "pre": 0, "reference": 0, "not_created": 0, "failed": 0})
        key = {"created": "created", "created as PRE- text": "pre", "reference field (links pass)": "reference"}.get(result)
        if key:
            t[key] += 1
        elif result.startswith("failed"):
            t["failed"] += 1
        else:
            t["not_created"] += 1
    for m in sorted(added, key=lambda r: (r["base_id"], (tnames.get(r["table_id"]) or "").lower(), r["table_id"] or "", r["name"].lower(), r["temp_id"])):
        tid = m["table_id"] or ""
        field_rows.append({"base_id": m["base_id"], "table_id": tid, "table_name": tnames.get(tid, ""), "record_type_id": (rts[tid]["workfront_id"] if tid in rts else "") or "",
                           "airtable_field_id": "", "airtable_field_name": "(added by the migration)", "airtable_type": "", "planning_field_id": m["workfront_id"] or "",
                           "planning_field_name": m["name"], "map_status": m["status"], "result": "added by the migration (holds the Airtable record ID)",
                           "run_outcome": "", "attempted_planning_type": "", "implemented_planning_type": "text", "implemented_type_source": "Git-R-Done always creates it as text",
                           "error_code": "", "run_id": ""})
    field_rows.sort(key=lambda r: (r["base_id"], r["table_name"].lower(), r["table_id"], r["airtable_field_id"] == "", r["airtable_field_name"].lower(), r["airtable_field_id"], r["planning_field_name"]))
    max_rows = {}
    for f in fields:
        max_rows[f["table_id"]] = max(max_rows.get(f["table_id"], 0), f["row_count"] or 0)

    # ---- record map
    record_rows = []
    for tid in sorted(recs, key=lambda t: (tbase.get(t, ""), (tnames.get(t) or "").lower(), t)):
        if tid not in loaded_tables:
            continue
        for r in recs[tid]:
            record_rows.append({"base_id": tbase.get(tid, ""), "table_id": tid, "table_name": tnames.get(tid, ""), "record_type_id": rts[tid]["workfront_id"] or "",
                                "airtable_record_id": r[1], "planning_record_id": r[2] or "", "mapped_at": r[3] or "", "records_pass": "done" if r[4] else "",
                                "links_pass": "done" if r[5] else ""})

    # ---- table map: every table of the bases in this Workspace, loaded or not, so a gap shows
    table_rows = []
    all_tables = sorted(set(tbase) | loaded_tables, key=lambda t: (tbase.get(t, ""), order.get(t) is None, order.get(t) or 0, (tnames.get(t) or "").lower(), t))
    for tid in all_tables:
        rt, rr = rts.get(tid), recs.get(tid, [])
        bt = by_table.get(tid, {})
        if rt:
            status = "created" if rt["status"] == "created" and rt["workfront_id"] else ("failed" if rt["status"] == "failed" else "pending")
        else:
            status = "out of scope" if scope.get(tid) == "out" else "not loaded"
        run = runs.get(tid, ("", ""))
        table_rows.append({"base_id": tbase.get(tid, ""), "base_name": base_names.get(tbase.get(tid, ""), ""), "table_id": tid, "table_name": tnames.get(tid, ""),
                           "scope": {"in": "in", "out": "out"}.get(scope.get(tid), "undecided"), "load_order": order.get(tid, ""),
                           "record_type_id": (rt["workfront_id"] if rt else "") or "", "record_type_name": (rt["name"] if rt else "") or "", "record_type_status": status,
                           "airtable_records": max_rows.get(tid, 0), "records_registered": len({r[1] for r in rr}),
                           "records_mapped": len({r[1] for r in rr if r[2]}), "records_pass_done": len({r[1] for r in rr if r[4]}), "links_pass_done": len({r[1] for r in rr if r[5]}),
                           "airtable_fields": sum(1 for f in fields if f["table_id"] == tid), "fields_created": bt.get("created", 0), "fields_pre_converted": bt.get("pre", 0),
                           "fields_reference": bt.get("reference", 0), "fields_not_created": bt.get("not_created", 0), "fields_failed": bt.get("failed", 0),
                           "added_by_migration": sum(1 for m in added if m["table_id"] == tid), "last_run_id": run[0], "last_run_at": run[1],
                           "rekeyed": ("yes" if tid in rekeyed else "no") if rt else ""})

    # ---- base map
    base_rows = []
    for b in bases:
        ts = [t for t in table_rows if t["base_id"] == b]
        base_rows.append({"base_id": b, "base_name": base_names.get(b, ""), "stage": stage, "workspace_id": ws, "airtable_tables": len(ts),
                          "record_types_created": sum(1 for t in ts if t["record_type_status"] == "created"),
                          "record_types_failed": sum(1 for t in ts if t["record_type_status"] == "failed"), "airtable_fields": sum(t["airtable_fields"] for t in ts),
                          "planning_fields_created": sum(1 for r in field_rows if r["base_id"] == b and r["map_status"] == "created" and r["planning_field_id"]),
                          "airtable_records": sum(t["airtable_records"] for t in ts if t["record_type_status"] == "created"),
                          "records_mapped": sum(t["records_mapped"] for t in ts), "records_pass_done": sum(t["records_pass_done"] for t in ts),
                          "links_pass_done": sum(t["links_pass_done"] for t in ts)})

    summary = {}
    for r in type_rows:
        k = (r["airtable_type"], r["implemented_planning_type"] or "(none)", r["result"])
        summary[k] = summary.get(k, 0) + 1
    type_summary = [{"airtable_type": k[0], "implemented_planning_type": k[1], "result": k[2], "fields": n} for k, n in sorted(summary.items(), key=lambda kv: (kv[0][0].lower(), kv[0][1], kv[0][2]))]
    return {"stage": stage, "workspace_id": ws, "bases": base_rows, "tables": table_rows, "fields": field_rows, "records": record_rows, "types": type_rows, "type_summary": type_summary,
            "reports_found": sum(1 for v in run_types.values() if v), "runs": len(runs), "runall": runall_facts(conn, stage, ws, tnames)}


# ------------------------------------------------------------------ CSV
def csv_bytes(columns, rows, redact=lambda t: t):
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(columns)
    for r in rows:
        w.writerow(["" if r.get(c) is None else r.get(c) for c in columns])
    return ("﻿" + redact(buf.getvalue())).encode("utf-8")      # a byte order mark so Excel reads the names as UTF-8


def map_files(facts, redact=lambda t: t):
    """[(path inside the zip, bytes)] of the maps and the type mapping."""
    return [("3_Maps/base_workspace_map.csv", csv_bytes(BASE_COLUMNS, facts["bases"], redact)),
            ("3_Maps/table_recordtype_map.csv", csv_bytes(TABLE_COLUMNS, facts["tables"], redact)),
            ("3_Maps/field_field_map.csv", csv_bytes(FIELD_COLUMNS, facts["fields"], redact)),
            ("3_Maps/record_record_map.csv", csv_bytes(RECORD_COLUMNS, facts["records"], redact)),
            ("4_Field_types/field_type_mapping.csv", csv_bytes(TYPE_COLUMNS, facts["types"], redact)),
            ("4_Field_types/field_type_summary.csv", csv_bytes(TYPE_SUMMARY_COLUMNS, facts["type_summary"], redact))]


def names_facts(conn, base_ids):
    """The Field names export of every base of the Workspace: {"fields": [one review field list per base], "out": [the signed 'out' decisions, whose tables' fields the
    export leaves out]}. A base with no stored field adds nothing."""
    fields, out = [], []
    for base in sorted(set(base_ids)):
        try:
            fields.append(fs.review(conn, base, gate=False)["fields"])      # no gate: the export must not be empty just because tables are not approved yet
        except fs.StoreError as e:
            if e.status != 404:
                raise
        out += [dict(d, base_id=base) for d in sorted(sc.out_decisions(conn, base).values(), key=lambda d: (d["table_name"].lower(), d["table_id"]))]
    return {"fields": fields, "out": out}


def names_files(facts, redact=lambda t: t):
    """[(path inside the zip, bytes)] of the names and data types, byte for byte what the Field names page exports when the Workspace holds one base."""
    return [("4_Field_types/names_and_types.csv", redact(fio.export_csv(*facts["names"]["fields"])).encode("utf-8"))]


# ------------------------------------------------------------------ the overview (one self-contained HTML page)
OVERVIEW_CSS = """
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:10px;margin:14px 0}
.tile{border:1px solid #d5d9e2;border-radius:6px;padding:10px 12px;background:#f8f9fc}
.tile .v{font-size:22px;font-weight:600}
.tile .l{font-size:12px;color:#5d667a}
.bar{position:relative;height:10px;min-width:90px;background:#e9ecf3;border-radius:5px;overflow:hidden}
.bar span{position:absolute;left:0;top:0;bottom:0;background:#1f7a4d}
.bar.part span{background:#c98a12}
td.ok{color:#1f7a4d}td.gap{color:#a3460b;font-weight:600}
"""


def _e(x):
    return escape("" if x is None else str(x), quote=True)


def _n(x):
    return "{:,}".format(x) if isinstance(x, int) else _e(x)


def _bar(done, total):
    if not total:
        return ""
    pct = min(100.0, 100.0 * done / total)
    return '<div class="bar%s" title="%d of %d"><span style="width:%.1f%%"></span></div>' % ("" if done >= total else " part", done, total, pct)


def _table(headers, rows, numeric=()):
    h = ["<table><tr>%s</tr>" % "".join('<th%s>%s</th>' % (' class="n"' if c in numeric else "", _e(c)) for c in headers)]
    for r in rows:
        h.append("<tr>%s</tr>" % "".join(r))
    h.append("</table>")
    return "".join(h)


def _td(x, cls=""):
    return '<td%s>%s</td>' % (' class="%s"' % cls if cls else "", x)


def overview_html(facts, css, generated_at, db_name="", files=(), redact=lambda t: t):
    """The overview page: Workspace and record type maps in full, the field and record maps as counts. `files` lists the bundle's files (path, note)."""
    bases, tables, fields = facts["bases"], facts["tables"], facts["fields"]
    loaded = [t for t in tables if t["record_type_status"] == "created"]
    created = sum(1 for f in fields if f["airtable_field_id"] and f["map_status"] == "created" and f["planning_field_id"])
    af = sum(1 for f in fields if f["airtable_field_id"])
    at_recs = sum(t["airtable_records"] for t in loaded)
    mapped = sum(t["records_mapped"] for t in loaded)
    stage, ws = facts["stage"], facts["workspace_id"]
    h = ['<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
         '<title>Migration overview: %s Workspace %s</title><style>%s%s%s</style></head><body><main>' % (_e(stage), _e(ws), css, OVERVIEW_CSS, nr.CSS)]
    h.append("<h1>Airtable to Workfront Planning: migration overview</h1>")
    h.append('<p class="meta">Planning stage <strong>%s</strong>, Workspace <code>%s</code>. Generated %s from database file %s. Built from the migration database only: '
             'nothing was read from Workfront or Airtable to make it, and it holds names, IDs, types and counts, never a record value.</p>' % (_e(stage), _e(ws), _e(generated_at), _e(db_name or "unknown")))
    h.append('<div class="tiles">')
    for v, label in ((len(bases), "Airtable bases"), ("%d / %d" % (len(loaded), len(tables)), "tables with a record type"), ("%s / %s" % (_n(created), _n(af)), "fields created in Planning"),
                     ("%s / %s" % (_n(mapped), _n(at_recs)), "records mapped (of the records Airtable reported)")):
        h.append('<div class="tile"><div class="v">%s</div><div class="l">%s</div></div>' % (v if isinstance(v, str) else _n(v), _e(label)))
    h.append("</div>")
    gaps = [t for t in loaded if t["records_mapped"] < t["airtable_records"]]
    if gaps:
        h.append('<div class="box warn"><strong>Check:</strong> %d table(s) have fewer records mapped than Airtable reported when it was profiled: %s. A record added in Airtable after '
                 'profiling also changes the count.</div>' % (len(gaps), _e(", ".join(t["table_name"] for t in gaps))))
    notloaded = [t for t in tables if t["record_type_status"] not in ("created", "out of scope")]
    if notloaded:
        h.append('<div class="box warn"><strong>Not loaded:</strong> %d table(s) of these bases have no record type in this Workspace: %s.</div>'
                 % (len(notloaded), _e(", ".join(t["table_name"] for t in notloaded))))

    h.append("<h2>1. Base to Workspace</h2>")
    h.append(_table(["Base", "Base ID", "Stage", "Workspace ID", "Tables", "Record types", "Fields created", "Records mapped", ""],
                    [[_td(_e(b["base_name"] or "(no name in config.json)")), _td(_code(b["base_id"])), _td(_e(b["stage"])), _td(_code(b["workspace_id"])),
                      _td(_n(b["airtable_tables"]), "n"), _td(_n(b["record_types_created"]), "n"), _td(_n(b["planning_fields_created"]), "n"),
                      _td("%s of %s" % (_n(b["records_mapped"]), _n(b["airtable_records"])), "n"), _td(_bar(b["records_mapped"], b["airtable_records"]))] for b in bases],
                    ("Tables", "Record types", "Fields created", "Records mapped")))

    h.append("<h2>2. Table to record type</h2>")
    h.append("<p>In load order. Records: mapped to a Planning record, of the records Airtable reported. Links: records whose links pass is done.</p>")
    rows = []
    for t in tables:
        ok = t["record_type_status"] == "created"
        rows.append([_td(_n(t["load_order"]), "n"), _td(_e(t["table_name"]) + "<br>" + _code(t["table_id"])),
                     _td((_e(t["record_type_name"]) + "<br>" + _code(t["record_type_id"])) if t["record_type_id"] else ""),
                     _td(_e(t["record_type_status"]), "ok" if ok else "gap" if t["record_type_status"] != "out of scope" else ""),
                     _td("%s / %s" % (_n(t["records_mapped"]), _n(t["airtable_records"])) if ok else "", "n"), _td(_bar(t["records_mapped"], t["airtable_records"]) if ok else ""),
                     _td(_n(t["links_pass_done"]) if ok else "", "n"),
                     _td("%s / %s" % (_n(t["fields_created"] + t["fields_pre_converted"] + t["fields_reference"]), _n(t["airtable_fields"])) if ok else "", "n"),
                     _td(_e(t["rekeyed"]))])
    h.append(_table(["#", "Airtable table", "Planning record type", "Status", "Records", "", "Links done", "Fields", "Re-keyed"], rows, ("#", "Records", "Links done", "Fields")))

    h.append("<h2>3. Field to field (overview)</h2>")
    h.append("<p>Every Airtable field of a loaded table and what it became. The full list, with every ID, is <code>3_Maps/field_field_map.csv</code>.</p>")
    res = {}
    for f in fields:
        k = f["result"].split(":")[0] if f["result"].startswith(("not created", "held back", "failed")) else f["result"]
        res[k] = res.get(k, 0) + 1
    h.append(_table(["Result", "Fields"], [[_td(_e(k)), _td(_n(n), "n")] for k, n in sorted(res.items(), key=lambda kv: (-kv[1], kv[0]))], ("Fields",)))
    h.append("<h3>Per table</h3>")
    h.append(_table(["Airtable table", "Fields", "Created", "As PRE- text", "Reference (links)", "Not created or held back", "Failed", "Added by the migration"],
                    [[_td(_e(t["table_name"])), _td(_n(t["airtable_fields"]), "n"), _td(_n(t["fields_created"]), "n"), _td(_n(t["fields_pre_converted"]), "n"),
                      _td(_n(t["fields_reference"]), "n"), _td(_n(t["fields_not_created"]), "n"), _td(_n(t["fields_failed"]), "gap" if t["fields_failed"] else "n"),
                      _td(_n(t["added_by_migration"]), "n")] for t in loaded],
                    ("Fields", "Created", "As PRE- text", "Reference (links)", "Not created or held back", "Failed", "Added by the migration")))
    h.append("<h3>Field types: Airtable type to Planning type</h3>")
    pivot = {}
    for s in facts["type_summary"]:
        if s["implemented_planning_type"] != "(none)":
            pivot[(s["airtable_type"], s["implemented_planning_type"])] = pivot.get((s["airtable_type"], s["implemented_planning_type"]), 0) + s["fields"]
    h.append(_table(["Airtable type", "Planning type", "Fields"], [[_td(_code(k[0])), _td(_code(k[1])), _td(_n(n), "n")] for k, n in sorted(pivot.items(), key=lambda kv: (kv[0][0].lower(), kv[0][1]))],
                    ("Fields",)))
    if facts["runs"] and facts["reports_found"] < facts["runs"]:
        h.append('<div class="box">The Git-R-Done field report of %d of %d table run(s) is not in <code>out/emergency</code>, so the Planning type of those fields is derived '
                 '(see the column <code>implemented_type_source</code>).</div>' % (facts["runs"] - facts["reports_found"], facts["runs"]))

    nm = facts.get("names")
    if nm is not None:
        h.append("<h3>Names and data types</h3><p><code>4_Field_types/names_and_types.csv</code> holds the names and data types of every field of every in-scope table of these "
                 "bases, loaded or not. A name is the approved one when there is one, otherwise the current candidate, which is not yet approved. Abandoned and "
                 "consolidated fields are not in it.</p>")
        if nm["out"]:
            h.append("<p>Its fields do not include these tables, which are out of scope:</p>")
            h.append(_table(["Base ID", "Table", "Set out by", "Decided at", "Reason given"],
                            [[_td(_code(d["base_id"])), _td(_e(d["table_name"]) + "<br>" + _code(d["table_id"])), _td(_e(d["decided_by"])), _td(_e(d["decided_at"])),
                              _td(_e(d["reason"]))] for d in nm["out"]]))

    h.append("<h2>4. Record to record (overview)</h2>")
    h.append("<p>Each Airtable record ID and the Planning record ID it became are in <code>3_Maps/record_record_map.csv</code>. Counts per table:</p>")
    h.append(_table(["Airtable table", "Airtable reported", "Registered", "Mapped", "Records pass", "Links pass", "Not mapped"],
                    [[_td(_e(t["table_name"])), _td(_n(t["airtable_records"]), "n"), _td(_n(t["records_registered"]), "n"), _td(_n(t["records_mapped"]), "n"),
                      _td(_n(t["records_pass_done"]), "n"), _td(_n(t["links_pass_done"]), "n"),
                      _td(_n(max(t["records_registered"], t["airtable_records"]) - t["records_mapped"]),
                          "gap" if max(t["records_registered"], t["airtable_records"]) > t["records_mapped"] else "n")] for t in loaded],
                    ("Airtable reported", "Registered", "Mapped", "Records pass", "Links pass", "Not mapped")))
    h.append("<p>Not mapped: the records Airtable reported (or registered, when more) that have no Planning record ID. The links pass counts only tables with link fields; "
             "a table without links never needs it.</p>")

    ra = facts.get("runall") or {}
    h.append("<h2>5. Run everything</h2>")
    if not ra.get("available"):
        h.append("<p>This database has no Run everything log (migration 031), so no run can be shown.</p>")
    elif not ra.get("runs"):
        h.append("<p>No Run everything run is recorded for this Workspace.</p>")
    else:
        lt = ra["latest"]
        h.append("<p>%d run(s) on this Workspace. The latest, <code>%s</code>, was started %s UTC by %s (%s)%s and ended <strong>%s</strong>: %s round(s), %s seconds, %s table(s) done "
                 "and %s not done. Its report and every step are in <code>5_Run_everything/</code>.</p>"
                 % (len(ra["runs"]), _e(lt["run_id"]), _e(lt["run_at"]), _e(lt["actor_name"]), _e(lt["actor_initials"]),
                    (", resuming " + _code(lt["resumed_from_run_id"])) if lt["resumed_from_run_id"] else "", _e(lt["status"].replace("_", " ")), _n(lt["rounds_run"]),
                    _e(lt["seconds"]), _n(lt["tables_done"]), _n(lt["tables_not_done"])))
        if ra["open"]:
            h.append("<h3>Steps not done</h3><p>The latest outcome of each step that is not done on this Workspace, most severe first. A step that ended needs decision, data or "
                     "structural is skipped by the next run until its inputs change.</p>")
            h.append(_table(["Table", "Step", "Class", "Last run", "Cause"], [[_td(_e(x["table_name"])), _td(_e(RUNALL_ACTION.get(x["action"], x["action"]))),
                                                                            _td(_e(x["outcome_class"].replace("_", " ")), "gap"), _td(_code(x["run_id"])), _td(nr.html(x["detail"]))] for x in ra["open"]]))
        else:
            h.append('<p class="ok">Every step that ran on this Workspace is done.</p>')

    rc = facts.get("recalc")
    if rc is not None:
        h.append("<h2>6. Recalculation candidates</h2>")
        if not rc.get("rows") and not rc.get("decided"):
            h.append("<p>No field of these bases is out of scope by proxy, so nothing needs recalculating.</p>")
        else:
            c = rc["counts"]
            h.append("<p>Fields that rely on a table a person set out of scope are not built. For each one the tool shows what could be rebuilt from the inputs that remain "
                     "and what that would mean (a partial total always says so); a person chooses Drop or rebuild later. Nothing was sent to Workfront. Every row is in "
                     "<code>6_Recalculation_candidates/</code>.</p>")
            h.append(_table(["Class", "Fields"], [[_td(_e(RECALC_CLASS_NAME[k])), _td(_n(v), "n")] for k, v in sorted(c["classes"].items())]
                            + [[_td("Broken link, safe to lose"), _td(_n(c["links"]), "n")]], ("Fields",)))
            h.append(_table(["Choice", "Fields"], [[_td("Drop"), _td(_n(c["decisions"]["drop"]), "n")], [_td("Rebuild later"), _td(_n(c["decisions"]["rebuild_later"]), "n")],
                                                   [_td("Open rebuild-later list"), _td(_n(c["open"]), "n")], [_td("Saved choice predates a change"), _td(_n(c["predates"]), "gap" if c["predates"] else "n")]],
                            ("Fields",)))
            if not rc.get("available"):
                h.append("<p>The choices ledger (migration 033) is not in this database, so every choice shown is the default (Drop) and none was saved.</p>")

    if files:
        h.append("<h2>7. What is in this bundle</h2>")
        h.append(_table(["File", "What it is"], [[_td(_code(p)), _td(_e(n))] for p, n in files]))
    h.append("</main></body></html>")
    return redact("".join(h))


def _code(x):
    return "<code>%s</code>" % _e(x)


# ------------------------------------------------------------------ the zip
def zip_bytes(entries, date_time):
    """One zip of [(path, bytes)], in the given order, every entry stamped with the same date_time (a 6-tuple) so two builds differ only where the content does."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for path, data in entries:
            info = zipfile.ZipInfo(path, date_time=date_time)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            z.writestr(info, data)
    return buf.getvalue()
