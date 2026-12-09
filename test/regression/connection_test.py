"""Tests for the connection type of a Planning reference field (single or multiple): the default from Airtable, the saved choice, the names-and-types CSV (table name
and table ID for tracking only, connection type read back), the single-with-many-links warning, and the payload sent to Planning. Fabricated names only; a throwaway database."""
import base64, csv, io, os, sqlite3, sys, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import connection as cx, datatypes_store as dts, fieldnames_io as fio, fieldnames_store as st, planningtransport as ptr, typesfixture as tf
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

CRLF = chr(13) + chr(10)
ok = True
def check(n, c, x=""):
    global ok; ok &= bool(c); print(("PASS " if c else "FAIL ") + n, "" if c else str(x)[:300])
def refused(fn, *a, **k):
    try:
        fn(*a, **k); return None
    except st.StoreError as e:
        return e

# ---- the rules
check("a link limited to one record defaults to single, every other link to multiple", cx.default(1) == "single" and cx.default(0) == "multiple" and cx.default(None) == "multiple")
check("a connection type exists only for a reference field", cx.describe("reference", None, 1)["value"] == "single" and cx.describe("reference", None, 0)["value"] == "multiple"
      and cx.describe("text", "single", 1)["value"] is None and cx.describe(None, None, 1)["value"] is None and cx.describe("reference", "multiple", 1)["value"] == "multiple")
check("clean accepts single and multiple in any case, blank, and nothing else", [cx.clean(x) for x in (" Single ", "MULTIPLE", "", None, "many")] == ["single", "multiple", "", "", None])
check("cells with more than one linked record are counted, nothing else is kept", cx.multi_cell_counts([{"id": "r1", "fields": {"a": ["x", "y"], "b": ["x"]}}, {"id": "r2", "fields": {"a": ["x", "y", "z"]}}, {"id": "r3", "fields": {}}], ["a", "b"]) == {"a": 2, "b": 0})

# ---- a fabricated database
tmp = tempfile.mkdtemp(prefix="connection_")
c = sqlite3.connect(os.path.join(tmp, "c.db")); c.row_factory = sqlite3.Row; c.execute("PRAGMA foreign_keys = ON")
c.executescript(open(os.path.join(ROOT, "sql", "DatabaseSchemaLibrary.sql"), encoding="utf-8").read())
B = "appConn001"
for tid, nm in (("tA", "Orders"), ("tB", "Customers")):
    c.execute("insert into airtable_tables(table_id, base_id, table_name) values (?,?,?)", (tid, B, nm))
F = [("f1", "tA", "Orders", "Title", "singleLineText", None, None), ("f2", "tA", "Orders", "Customer", "multipleRecordLinks", "tB", 1), ("f3", "tA", "Orders", "Helpers", "multipleRecordLinks", "tB", 0),
     ("f4", "tB", "Customers", "Name", "singleLineText", None, None)]
for fid, tid, tn, nm, ty, linked, prefers in F:
    c.execute("insert into airtable_fields(base_id, table_id, table_name, field_id, field_name, data_type, linked_table_id, prefers_single_record_link, updated_at) values (?,?,?,?,?,?,?,?,'2026-01-01 10:00:00.000000')",
              (B, tid, tn, fid, nm, ty, linked, prefers))
c.commit()
st.approve_tables(c, B, "JV", mode="unchanged")
tf.strip_drafts(c)       # an older database: migrations 021 to 034 not applied yet
tf.apply_migrations(c)
dts.apply(c, B, "JV", "t", "planning", "defaults")

# ---- before migration 034: the default shows, nothing can be saved, the loader uses the default
rv = dts.review(c, B)
F2 = {f["field_id"]: f for f in rv["fields"]}
check("every link field defaults to reference; single for a single-record link and multiple for the other", F2["f2"]["planning"]["type"] == "reference" and F2["f2"]["planning"]["connection"]["value"] == "single"
      and F2["f3"]["planning"]["connection"]["value"] == "multiple")
check("a field that is not a reference has no connection type", F2["f1"]["planning"]["connection"]["value"] is None and F2["f1"]["planning"]["connection"]["applies"] is False)
check("before migration 034 the review says a connection cannot be saved, and saving is refused", rv["connection_ready"] is False
      and "migration 034" in (refused(dts.set_connection, c, B, "JV", "why", [{"field_id": "f2", "connection": "multiple"}]) or Exception("")).message)
check("the loader facts use the default", st.loader_inputs(c, B)["field_facts"]["f2"]["single"] is True and st.loader_inputs(c, B)["field_facts"]["f3"]["single"] is False)

tf.apply_connection_migration(c)
rv = dts.review(c, B)
check("after migration 034 a connection type can be saved", rv["connection_ready"] is True)

# ---- saving
r = dts.set_connection(c, B, "JV", "one customer only in practice", [{"field_id": "f3", "connection": "single"}, {"field_id": "f2", "connection": "multiple"}])
F2 = {f["field_id"]: f for f in dts.review(c, B)["fields"]}
check("the choice is saved and wins over the default", F2["f3"]["planning"]["connection"]["value"] == "single" and F2["f2"]["planning"]["connection"]["value"] == "multiple" and r["changed"] == 2, r)
c.close()
c = sqlite3.connect(os.path.join(tmp, "c.db")); c.row_factory = sqlite3.Row      # a restart: a new connection reads it back
F2 = {f["field_id"]: f for f in dts.review(c, B)["fields"]}
check("the choice is still there after the database is opened again", F2["f3"]["planning"]["connection"]["stored"] == "single" and F2["f2"]["planning"]["connection"]["stored"] == "multiple")
ev = c.execute("select * from data_type_events where airtable_field_id='f3' and new_type='reference' order by event_id desc").fetchone()
check("who, why and the old and new value are in the history", ev and ev["actor"] == "JV" and ev["reason"] == "one customer only in practice" and ev["old_display_type"] == "multiple" and ev["new_display_type"] == "single", dict(ev) if ev else None)
check("a value that is not single or multiple is refused", refused(dts.set_connection, c, B, "JV", "why", [{"field_id": "f2", "connection": "many"}]) is not None)
check("a field whose Planning type is not reference is refused", "reference" in refused(dts.set_connection, c, B, "JV", "why", [{"field_id": "f1", "connection": "single"}]).message)
check("a reason is required", refused(dts.set_connection, c, B, "JV", "", [{"field_id": "f2", "connection": "single"}]) is not None)
check("the loader facts follow the saved choice", st.loader_inputs(c, B)["field_facts"]["f3"]["single"] is True and st.loader_inputs(c, B)["field_facts"]["f2"]["single"] is False)

# ---- the payload sent to Planning
def body(single):
    t = ptr.PlanningTransport.__new__(ptr.PlanningTransport)
    t.workspace_id = "ws1"
    item = {"kind": "field", "name": "Customer", "data_type": "reference", "description": None, "spec": {"single": single}}
    return t.request_for(item, "rt1", {"tB": "rtTarget"})[2]["referenceOptions"]
check("multiple sends multiple = true and single sends multiple = false, with the target record type", body(False) == {"recordTypeId": "rtTarget", "multiple": True, "createBackReference": False}
      and body(True) == {"recordTypeId": "rtTarget", "multiple": False, "createBackReference": False})

# ---- the warning
docs = {"tA": {"records": [{"id": "r1", "fields": {"f3": ["a", "b"]}}, {"id": "r2", "fields": {"f3": ["a"]}}]}}
def reader(tid):
    if tid in docs: return docs[tid]
    raise RuntimeError("no saved file for " + tid)
w = dts.connection_warnings(c, B, reader)
check("a field set to single whose records hold two links is warned about, with a count only", w.get("f3") == {"cells": 1}, w)
check("a field set to multiple is not checked", "f2" not in w, w)
docs.clear()
check("a missing record file means not checked, never a failure", "unchecked" in dts.connection_warnings(c, B, reader).get("f3", {}))

# ---- the CSV
rev = st.review(c, B, gate=False)
text = fio.export_csv(rev["fields"])
rows = list(csv.DictReader(io.StringIO(text.lstrip("﻿"))))
head = list(rows[0].keys())
byid = {r["field_id"]: r for r in rows}
check("the export has table name and table ID before the field ID, and a connection type column", head[:3] == ["table_name", "table_id", "field_id"] and "connection_type" in head, head)
check("table name and ID are filled", byid["f2"]["table_name"] == "Orders" and byid["f2"]["table_id"] == "tA")
check("only a reference field has a connection type in the export", byid["f3"]["connection_type"] == "single" and byid["f2"]["connection_type"] == "multiple" and byid["f1"]["connection_type"] == "" and byid["f4"]["connection_type"] == "")

def do_import(csv_text):
    return st.import_names(c, B, "JV", csv_base64=base64.b64encode(csv_text.encode("utf-8")).decode())
def snapshot():
    return [tuple(r) for r in c.execute("select airtable_field_id, planning_name, core_name, core_label, planning_name_status, target_type, core_target_type, core_display_type, planning_connection from field_names order by airtable_field_id")]
do_import(text.lstrip(chr(0xFEFF)))      # the export itself goes in first, so only the edit is measured
before = snapshot()
rd0 = list(csv.reader(io.StringIO(text.lstrip("﻿"))))
tn, ti = rd0[0].index("table_name"), rd0[0].index("table_id")
for r in rd0[1:]:
    r[tn], r[ti] = "Renamed " + r[tn], "tblWrong"
o0 = io.StringIO(); csv.writer(o0, lineterminator=CRLF).writerows(rd0)
res = do_import(o0.getvalue())
after = snapshot()
check("editing the table name and table ID in the CSV and importing it changes nothing", before == after and res["connections_imported"] == 0, (res["names_imported"], res["held_count"]))
check("no problem is raised about the table columns", not any("table" in p["detail"].lower() and p["kind"] != "MISSING_FROM_IMPORT" for p in res["problems"]), res["problems"][:3])

# ---- importing a connection type
c.execute("update field_names set planning_connection=NULL where airtable_field_id='f3'"); c.commit()
lines = text.lstrip("﻿")
rd = list(csv.reader(io.StringIO(lines)))
ci = rd[0].index("connection_type"); fi = rd[0].index("field_id")
def with_conn(f2, f3):
    out = [list(r) for r in rd]
    for r in out[1:]:
        if r[fi] == "f2": r[ci] = f2
        if r[fi] == "f3": r[ci] = f3
        if r[fi] == "f1": r[ci] = "single"          # not a reference: ignored with a note
    o = io.StringIO(); csv.writer(o, lineterminator="\r\n").writerows(out)
    return o.getvalue()
res = do_import(with_conn("", "single"))
check("a blank cell does not undo a person's saved choice", c.execute("select planning_connection from field_names where airtable_field_id='f2'").fetchone()[0] == "multiple")
c.execute("update field_names set planning_connection=NULL where airtable_field_id='f2'"); c.commit()
res = do_import(with_conn("", "single"))
check("a blank cell stores nothing, and the default stays", c.execute("select planning_connection from field_names where airtable_field_id='f2'").fetchone()[0] is None)
res = do_import(with_conn("multiple", "single"))
check("a connection type on a non-reference field is ignored with a note", any(p["kind"] == "CONNECTION_NOT_REFERENCE" and p["field_id"] == "f1" for p in res["problems"]), res["problems"])
c.execute("update field_names set planning_connection=NULL where airtable_field_id='f3'"); c.commit()
c.execute("update field_names set planning_connection=NULL where airtable_field_id in ('f2','f3')"); c.commit()
res = do_import(with_conn("single", "multiple"))      # f2 default is single (prefers 1), f3 default is multiple
check("a connection type that equals the default needs no storing", c.execute("select planning_connection from field_names where airtable_field_id='f2'").fetchone()[0] is None and res["connections_imported"] == 0, res["connections_imported"])
res = do_import(with_conn("multiple", "single"))
check("a connection type that differs from the default is stored", c.execute("select planning_connection from field_names where airtable_field_id='f2'").fetchone()[0] == "multiple"
      and c.execute("select planning_connection from field_names where airtable_field_id='f3'").fetchone()[0] == "single" and res["connections_imported"] == 2, res["connections_imported"])
res = do_import(with_conn("single", "single"))
check("a person's saved choice that differs from the file is held, not overwritten", c.execute("select planning_connection from field_names where airtable_field_id='f2'").fetchone()[0] == "multiple"
      and any(h["what"] == "connection type" and h["field_id"] == "f2" for h in res["held"]), res["held"])
rd[1][ci] = "sideways"
o = io.StringIO(); csv.writer(o, lineterminator="\r\n").writerows(rd)
res = do_import(o.getvalue())
check("a value that is not single or multiple is reported and not stored", any(p["kind"] == "CONNECTION_NOT_ON_LIST" for p in res["problems"]))

print("ALL PASS" if ok else "FAILURES")
sys.exit(0 if ok else 1)
