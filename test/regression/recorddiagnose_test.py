"""Diagnosing failed records (src/recorddiagnose.py): one record sent alone, or created bare and filled one field at a time. A stub transport that refuses chosen values and
echoes them in its error text; fabricated tables and records. Checks the outcomes, that a created record is recorded at once and never created twice, that a record which may
exist is never offered, and that no value reaches a result, a report or the database."""
import json, os, sqlite3, sys, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "src"))
import planningtransport as pt, recorddiagnose as dg, recordload as rl, recordmap as rm
from workfronthttp import HttpError
ok = True
def check(n, c, x=""):
    global ok; ok &= bool(c); print(("PASS " if c else "FAIL ") + n, "" if c else str(x)[:600])
def refused(fn, *a, **k):
    try:
        fn(*a, **k)
    except dg.DiagnoseError as e:
        return e.message
    return None

tmp = tempfile.mkdtemp(prefix="diag_")
dbf = os.path.join(tmp, "d.db")
conn = sqlite3.connect(dbf); conn.row_factory = sqlite3.Row
conn.executescript(open(os.path.join(ROOT, "sql", "DatabaseSchemaLibrary.sql"), encoding="utf-8").read())
conn.execute("insert into airtable_tables(table_id, base_id, table_name) values ('tX','appDiag','Widgets')")
conn.execute("insert into load_id_map(temp_id, environment, workspace_id, workspace_key, system, kind, base_id, table_id, name, workfront_id, status) values ('P-T-tX','dev','ws1','ws1','planning','record_type','appDiag','tX','Widgets','RT1','created')")
conn.commit()
IDS = ["rec%02d" % i for i in range(1, 7)]
rm.register(conn, "appDiag", "tX", IDS)

def fld(fid, pid, kind="text", **k):
    return dict({"field_id": fid, "planning_id": pid, "kind": kind, "options": {}, "linked_table_id": None, "single": False, "pass": "records", "raw": False}, **k)
FIELDS = [fld("(record id)", "PK", raw=True, record_id=True), fld("fA", "PA"), fld("fB", "PB"), fld("fC", "PC", "number"), fld("fD", "PD"), fld("fE", "PE")]
NAMES = {f: {"name": n, "type": "text"} for f, n in (("fA", "Alpha"), ("fB", "Bravo"), ("fC", "Charlie"), ("fD", "Delta"), ("fE", "Echo"))}
CTXT = {"base_id": "appDiag", "table_id": "tX", "table_name": "Widgets", "stage": "dev", "workspace_id": "ws1", "record_type": "RT1", "fields": FIELDS, "names": NAMES}
REC = {"fA": "SECRETVALUE fine", "fB": "SECRETVALUE POISON", "fC": "SECRETVALUE not a number", "fE": "SECRETVALUE CONFLICT"}      # fD is empty, fC cannot be converted
def reader(*_a):
    return {"records": [{"id": r, "fields": dict(REC)} for r in IDS]}

class Stub(object):
    def __init__(self):
        self.creates, self.updates, self.mode, self.bare_mode, self.conflicts = [], [], None, None, 1
    def create_records(self, bodies):
        self.creates.append(bodies)
        data = bodies[0]["fields"]
        mode = self.bare_mode if list(data) == ["PK"] else self.mode
        if mode == "unmatched":
            raise pt.UnmatchedReply("no results list")
        if mode == "http400":
            raise HttpError('HTTP 400: {"code": "INVALID_DATA", "message": "SECRETVALUE POISON"}', 400)
        if mode == "down":
            raise HttpError("Could not reach the server: SECRETVALUE", None)
        if any("POISON" in str(v) for v in data.values()):
            return [{"error": "Planning refused this record (INVALID_DATA)"}]
        return [{"id": "REC-NEW-%d" % len(self.creates)}]
    def update_record(self, rid, fields):
        self.updates.append((rid, fields))
        v = str(next(iter(fields.values())))
        if "POISON" in v:
            raise HttpError('HTTP 400: {"code": "INVALID_DATA", "message": "bad value SECRETVALUE POISON"}', 400)
        if "CONFLICT" in v and self.conflicts:
            self.conflicts -= 1
            raise HttpError('HTTP 409: {"code": "WRITE_CONFLICT"}', 409)

def pending():
    return [r for _u, r in rm.pending_records(conn, "appDiag", "tX", "records", "dev", "planning", "ws1")]

lst = dg.failed_list([("rec03", "Planning refused this record (INVALID_DATA)"), ("rec01", 'HTTP 400: {"code":"BAD_THING","message":"SECRETVALUE"}'), ("rec02", "Could not reach the server: SECRETVALUE"),
                      ("rec04", "the reply has no result for this record; it may exist in Planning, so check there before running again"), ("rec05", "the record is not in the saved file"),
                      ("rec06", 'HTTP 502: <html>SECRETVALUE</html>')], ["rec04"])
by = {r["record_id"]: r for r in lst}
check("the failed list is sorted by record ID and only a record certainly not in Planning can be picked", [r["record_id"] for r in lst] == IDS and [r for r in by if dg.selectable(by[r])] == ["rec03", "rec01"][::-1], lst)
check("a server's error text is cut to the status and code, so no value is shown", "SECRETVALUE" not in json.dumps(lst) and "HTTP 400, BAD_THING" in by["rec01"]["reason"] and by["rec02"]["status"] == by["rec06"]["status"] == by["rec04"]["status"] == "may_exist", lst)
check("production is refused", "dev and uat" in (refused(dg.send_alone, conn, dict(CTXT, stage="production"), "rec01", Stub(), tmp, reader=reader) or ""))
check("a changed record type is refused and nothing is sent", "Run Go again" in (refused(dg.send_alone, conn, dict(CTXT, record_type="RT-OLD"), "rec01", Stub(), tmp, reader=reader) or ""))

t = Stub()
r = dg.send_alone(conn, CTXT, "rec01", t, tmp, reader=reader)
check("sent alone and refused: one record in the call, the code is named, and it stays not loaded", r["status"] == "refused" and "INVALID_DATA" in r["message"] and len(t.creates) == 1 and len(t.creates[0]) == 1 and "rec01" in pending(), r)
check("a value that cannot be converted is listed by field name without the value", [(f["field_name"], f["outcome"]) for f in r["fields"]] == [("Charlie", "not sent")] and "SECRETVALUE" not in json.dumps(r), r)
for mode, want in (("http400", "refused"), ("unmatched", "may_exist"), ("down", "may_exist")):
    t = Stub(); t.mode = mode
    r = dg.send_alone(conn, CTXT, "rec01", t, tmp, reader=reader)
    check("sent alone, %s: %s, with no server text" % (mode, want), r["status"] == want and "SECRETVALUE" not in json.dumps(r) and "rec01" in pending(), r)
good = lambda *_a: {"records": [{"id": "rec02", "fields": {"fA": "fine"}}]}
r = dg.send_alone(conn, CTXT, "rec02", Stub(), tmp, reader=good)
check("sent alone and accepted: it is mapped and marked loaded", r["status"] == "loaded" and r["planning_record_id"] and "rec02" not in pending(), r)
t = Stub()
check("a record already loaded is never sent again", "already recorded" in (refused(dg.send_alone, conn, CTXT, "rec02", t, tmp, reader=good) or "") and t.creates == [])

t = Stub()
r = dg.field_by_field(conn, CTXT, "rec03", t, tmp, reader=reader)
out = {f["field_name"]: f["outcome"] for f in r["fields"]}
check("the bare record is created with AirtableRecordId only", len(t.creates) == 1 and t.creates[0][0]["fields"] == {"PK": "rec03"}, t.creates)
check("every field is tried in name order and the walk goes on past a refusal", [f["field_name"] for f in r["fields"]] == ["Alpha", "Bravo", "Charlie", "Delta", "Echo"]
      and out == {"Alpha": "set", "Bravo": "refused", "Charlie": "not sent", "Delta": "empty", "Echo": "set"}, r)
check("a write conflict is tried once more", len([u for u in t.updates if "PE" in u[1]]) == 2)
check("one field per update", all(len(u[1]) == 1 for u in t.updates))
check("the record stays, is marked loaded, and the result counts the refusals", r["status"] == "loaded_with_gaps" and r["counts"]["refused"] == 1 and "rec03" not in pending() and "HTTP 400, INVALID_DATA" in json.dumps(r), r)
check("no value is in the result", "SECRETVALUE" not in json.dumps(r))
t = Stub(); t.bare_mode = "http400"
r = dg.field_by_field(conn, CTXT, "rec04", t, tmp, reader=reader)
check("when even the bare record is refused it says no field value is the cause and sets nothing", r["status"] == "refused" and "no field value" in r["message"] and t.updates == [] and "rec04" in pending(), r)
t = Stub(); calls = []
r = dg.field_by_field(conn, CTXT, "rec05", t, tmp, reader=reader, should_stop=lambda: bool(t.updates))
check("a cancel stops the walk but the record stays recorded", r["cancelled"] and r["status"] == "partial" and len(t.updates) == 1 and r["counts"]["not tried"] == 2 and "rec05" not in pending(), r)

r.update(started_at="2026-01-01T10:00:00Z", actor_name="Pat Example", actor_initials="PE")
name = dg.write_report(r, tmp, lambda h, t: h.encode(), "", "", [{"number": 1, "timestamp": "x", "method": "PATCH", "path": "/v2/records/1", "status": 400, "error_code": "INVALID_DATA", "field_id": "fA"}])
text = open(os.path.join(tmp, name), encoding="utf-8").read()
check("the report names the fields, who ran it and the calls, and holds no value", name.startswith("Git-R-Done-diagnose_appDiag_tX_rec05_") and "Pat Example" in text and "Bravo" in text and "/v2/records/1" in text and "SECRETVALUE" not in text, name)
conn.close()
check("the database holds no value", b"SECRETVALUE" not in open(dbf, "rb").read())

row = {"failed": 0, "failures": []}
class Mixed(object):
    def create_records(self, bodies):
        return [{"error": "Planning refused this record (X)"}, {"error": "the reply holds no ID for this record"}]
list(rl._send_batch(Mixed(), [(1, "recA", {}), (2, "recB", {})], row))
check("the record load notes which failed records may exist", row.get("may_exist_ids") == ["recB"], row)
import shutil; shutil.rmtree(tmp, ignore_errors=True)
sys.exit(0 if ok else 1)
