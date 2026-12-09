#!/usr/bin/env python3
"""The connection type of a Planning reference field: one record (single) or many (multiple). Standard library only.

An Airtable link field becomes a Planning field of type "reference"; Planning's reference option "multiple" is true for many records and false for one. The default
comes from Airtable's own setting (airtable_fields.prefers_single_record_link: 1 = single, anything else = multiple). A person's choice (or the names and types CSV)
is stored in field_names.planning_connection (migration 034) and wins over the default. It matters only when the Planning type is "reference": for every other
type nothing is shown, exported or sent.

Pure and deterministic. The warning for a field set to single reads the saved record file in memory and returns COUNTS only; no value is kept.
"""
import sqlite3

SINGLE, MULTIPLE = "single", "multiple"
VALUES = (SINGLE, MULTIPLE)
COLUMN = "planning_connection"
REFERENCE = "reference"
LINK_TYPE = "multipleRecordLinks"


def clean(value):
    """'single' or 'multiple' (case and spaces ignored), '' for blank, None for anything else."""
    v = str(value or "").strip().lower()
    return v if v in VALUES or v == "" else None


def default(prefers_single):
    """The default derived from Airtable: a link limited to one record is single, every other link is multiple."""
    return SINGLE if prefers_single == 1 or prefers_single is True else MULTIPLE


def applies(planning_type):
    return planning_type == REFERENCE


def has_column(conn):
    try:
        return COLUMN in {r[1] for r in conn.execute("PRAGMA table_info(field_names)")}
    except sqlite3.Error:
        return False


def stored_map(conn, base_id):
    """{field_id: 'single' | 'multiple'} for the chosen ones in this base. Empty until migration 034 is applied."""
    if not has_column(conn):
        return {}
    return {r[0]: r[1] for r in conn.execute(
        "SELECT n.airtable_field_id, n.%s FROM field_names n JOIN airtable_fields f ON f.field_id=n.airtable_field_id WHERE f.base_id=? AND n.%s IN ('single','multiple')"
        % (COLUMN, COLUMN), (base_id,))}


def effective(stored, prefers_single):
    return stored if stored in VALUES else default(prefers_single)


def describe(planning_type, stored, prefers_single):
    """What a row shows: {applies, stored, default, value}. value is None when the Planning type is not reference (nothing is shown or sent)."""
    d = default(prefers_single)
    s = stored if stored in VALUES else None
    ok = applies(planning_type)
    return {"applies": ok, "stored": s, "default": d, "value": (s or d) if ok else None}


def multi_cell_counts(records, field_ids):
    """{field_id: number of cells holding more than one linked record}. records = [{id, fields: {field_id: [record IDs]}}]. Counts only."""
    out = {fid: 0 for fid in field_ids}
    for rec in records:
        fv = (rec or {}).get("fields") or {}
        for fid in out:
            v = fv.get(fid)
            if isinstance(v, list) and len(v) > 1:
                out[fid] += 1
    return out


def single_warnings(fields, read_table):
    """The warning for every field set to single whose saved records show a cell with more than one linked record.
    fields = [{field_id, table_id}] (fields whose value is single); read_table(table_id) -> the saved record file (a dict with 'records') or raises an exception with a plain message.
    -> {field_id: {"cells": n}} when a cell holds many, {"cells": 0} when checked and fine, {"unchecked": reason} when the file could not be read. Sorted by table."""
    out, by_table = {}, {}
    for f in fields:
        by_table.setdefault(f["table_id"], []).append(f["field_id"])
    for table_id in sorted(by_table):
        try:
            doc = read_table(table_id)
        except Exception as e:                                   # a missing or unreadable file only means "not checked"
            for fid in by_table[table_id]:
                out[fid] = {"unchecked": str(e)}
            continue
        for fid, n in multi_cell_counts(doc.get("records") or [], by_table[table_id]).items():
            out[fid] = {"cells": n}
    return out
