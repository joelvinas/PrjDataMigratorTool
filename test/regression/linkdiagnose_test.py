"""Tests for diagnosing failed links one field at a time (linkdiagnose.py, and the `keep` of emergency_links.run_links). Fabricated names, a fake token, a FAKE Planning: no network.
Covers: the links run keeps the full failed list and the link fields (names and IDs, no value); one field tested on the failed records that carry it; a field created as single that holds
several links is named as the likely cause; every link field of each failed record sent on its own, a refusal not stopping the walk; the cap on records; a record marked as done only when
all its fields were accepted; a refused sign-in halting the walk; dev and uat only; a changed record type refused; and that no value, token, linked record ID or Planning message text reaches
a result, a report or the database."""
import io, json, os, sqlite3, sys, tempfile, urllib.error
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "src"))
import emergency as em, emergency_links as el, linkdiagnose as lk, linkdirections as ldir, recordmap as rm, tableload as tl
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ok = True
def check(n, c, x=""):
    global ok; ok &= bool(c); print(("PASS " if c else "FAIL ") + n, "" if c else str(x)[:700])

TOKEN = "fakePLANtoken0123456789"
BASE = "appLinkDiag01"
SECRET = "SECRETNAME"
tmp = tempfile.mkdtemp(prefix="linkdiag_")
dbp = os.path.join(tmp, "base.db")
extract = os.path.join(tmp, "extract")


class Resp(object):
    def __init__(self, status, body, headers=None):
        self.status, self._b, self.headers = status, json.dumps(body).encode(), headers or {}
    def read(self): return self._b
    def __enter__(self): return self
    def __exit__(self, *a): return False


class Fake(object):
    """A fake Planning: record types and fields, bulk record create, bulk record update (PATCH), the primary-field switch."""
    def __init__(self):
        self.reqs, self.n, self.r, self.fields, self.types, self.primary = [], 0, 0, {}, {}, {}
        self.fail_ids, self.refuse_ref, self.links, self.rt_of, self.single, self.unauth = set(), False, {}, {}, set(), False
    def open(self, req, timeout=None):
        body = json.loads(req.data) if req.data else None
        m, full = req.get_method(), req.full_url
        self.reqs.append((m, full, body))
        u = full.split("?")[0]
        self.n += 1
        def refuse(code, status=400):
            raise urllib.error.HTTPError(full, status, "bad", {"X-Request-Id": "req-%d" % self.n}, io.BytesIO(json.dumps({"code": code, "message": "refused"}).encode()))
        if m == "POST" and u.endswith("/record-types"):
            rid = "RT%d" % self.n
            self.types[rid] = body["displayName"]
            self.fields[rid] = [{"id": "DEF%d_%d" % (self.n, i), "displayName": d, "type": "text"} for i, d in enumerate(["Name", "Description", "Start Date", "End Date", "Status"])]
            self.primary[rid] = "DEF%d_0" % self.n
            return Resp(201, {"id": rid, "displayName": body["displayName"]})
        if m == "GET" and "/record-types/" in u and not u.endswith("/fields"):
            rid = u.split("/record-types/")[1]
            return Resp(200, {"id": rid, "displayName": self.types[rid], "primaryFieldId": self.primary[rid], "primaryWorkspaceId": "wsDev"})
        if m == "GET" and "/v2/permissions/fields/" in u:
            return Resp(200, {"canView": True, "canEdit": True, "canDelete": True, "canAdd": True})
        if m == "PATCH" and "/v2/records/" in u:
            rid = u.split("/v2/records/")[1]
            if self.unauth: refuse("UNAUTHORIZED", 401)
            if self.fail_ids and rid in self.fail_ids: refuse("RECORD_REFUSED")
            bad = self.too_many(body["data"])
            if bad: refuse("RECORD_CONNECTION_LIMIT_EXCEEDED")
            self.links.setdefault(rid, {}).update(body["data"])
            return Resp(200, {"id": rid})
        if m == "PATCH" and u.endswith("/records/bulk"):
            rt = u.split("/record-types/")[1].split("/")[0]
            out, status = [], 200
            for i, item in enumerate(body):
                assert item.get("recordTypeId") == rt and "data" in item and item.get("id"), item
                if item["id"] in self.fail_ids or self.too_many(item["data"]):
                    status = 207; out.append({"requestIndex": i, "status": "error", "error": {"code": "RECORD_CONNECTION_LIMIT_EXCEEDED", "message": SECRET + " echoed"}}); continue
                self.links.setdefault(item["id"], {}).update(item["data"])
                out.append({"requestIndex": i, "id": item["id"]})
            return Resp(status, {"total": len(out), "results": out})
        if m == "PATCH" and "/record-types/" in u:
            rid = u.split("/record-types/")[1]
            self.primary[rid] = body["primaryFieldId"]
            if body.get("displayName"): self.types[rid] = body["displayName"]
            return Resp(200, {"id": rid})
        if m == "DELETE" and "/v2/fields/" in u:
            fid = u.split("/v2/fields/")[1]
            for rid in self.fields: self.fields[rid] = [f for f in self.fields[rid] if f["id"] != fid]
            return Resp(204, {})
        if m == "POST" and u.endswith("/fields"):
            rt = u.split("/record-types/")[1].split("/")[0]
            if body["type"] == "reference" and self.refuse_ref: refuse("REFERENCE_REFUSED")
            if body["type"] in ("formula", "lookup"): refuse("INVALID_FIELD_TYPE")
            row = {"id": "FLD%d" % self.n, "displayName": body["displayName"], "type": body["type"], "options": []}
            if body["type"] == "reference":
                row["referenceOptions"] = body["referenceOptions"]
                if body["referenceOptions"].get("multiple") is False: self.single.add(row["id"])
            self.fields.setdefault(rt, []).append(row)
            return Resp(201, row, {"X-Request-Id": "req-%d" % self.n})
        if m == "GET" and u.endswith("/fields"):
            rt = u.split("/record-types/")[1].split("/")[0]
            return Resp(200, {"content": self.fields.get(rt, []), "cursor": {"hasMore": False}})
        if m == "POST" and u.endswith("/records/bulk"):
            rt = u.split("/record-types/")[1].split("/")[0]
            out = []
            for i, _ in enumerate(body):
                self.r += 1; out.append({"requestIndex": i, "id": "REC%04d" % self.r}); self.rt_of["REC%04d" % self.r] = rt
            return Resp(201, {"status": "success", "total": len(out), "results": out})
        return Resp(404, {})
    def too_many(self, data): return any(f in self.single and isinstance(v, list) and len(v) > 1 for f, v in data.items())
    def count(self, method, tail): return len([x for x in self.reqs if x[0] == method and x[1].split("?")[0].endswith(tail)])
    def patches(self): return [x for x in self.reqs if x[0] == "PATCH" and x[1].split("?")[0].endswith("/records/bulk")]
    def ref_posts(self): return [x for x in self.reqs if x[0] == "POST" and x[1].split("?")[0].endswith("/fields") and isinstance(x[2], dict) and x[2].get("type") == "reference"]



# ------------------------------------------------------------------ a fabricated base: Orders hold two one-way link fields to Customers; "Customer" is a SINGLE link in Airtable
c = sqlite3.connect(dbp); c.row_factory = sqlite3.Row
c.executescript(open(os.path.join(ROOT, "sql", "DatabaseSchemaLibrary.sql"), encoding="utf-8").read())
for tid, nm, pk in (("tOrd", "Orders", "fOName"), ("tCus", "Customers", "fCName")):
    c.execute("insert into airtable_tables(table_id, base_id, table_name, primary_field_id) values (?,?,?,?)", (tid, BASE, nm, pk))
def fld(tid, tname, fid, name, typ, **kw):
    cols = dict(base_id=BASE, table_id=tid, table_name=tname, field_id=fid, field_name=name, data_type=typ, row_count=4, null_count=0, updated_at="2026-01-01 10:00:00.000000", **kw)
    c.execute("insert into airtable_fields(%s) values (%s)" % (",".join(cols), ",".join("?" * len(cols))), list(cols.values()))
fld("tOrd", "Orders", "fOName", "Order Name", "singleLineText", is_primary_field=1)
fld("tOrd", "Orders", "fOCus", "Customer", "multipleRecordLinks", linked_table_id="tCus", prefers_single_record_link=1)
fld("tOrd", "Orders", "fOAlt", "Alt Customer", "multipleRecordLinks", linked_table_id="tCus", prefers_single_record_link=0)
fld("tCus", "Customers", "fCName", "Customer Name", "singleLineText", is_primary_field=1)
c.commit(); c.close()
os.makedirs(os.path.join(extract, BASE))
def save(tid, recs):
    json.dump({"format": "airtable-table-extract/1", "base_id": BASE, "table_id": tid, "table_name": tid, "records": recs}, open(os.path.join(extract, BASE, tid + ".json"), "w"))
save("tOrd", [{"id": "recO1", "fields": {"fOName": SECRET + " one", "fOCus": ["recC1", "recC2"], "fOAlt": ["recC1"]}},
              {"id": "recO2", "fields": {"fOName": SECRET + " two", "fOCus": ["recC1"], "fOAlt": ["recC1", "recC2"]}},
              {"id": "recO3", "fields": {"fOName": SECRET + " three", "fOCus": ["recC2", "recC1"]}},
              {"id": "recO4", "fields": {"fOName": SECRET + " four", "fOCus": ["recC1"], "fOAlt": ["recC2"]}}])
save("tCus", [{"id": "recC1", "fields": {"fCName": SECRET + " ann"}}, {"id": "recC2", "fields": {"fCName": SECRET + " bob"}}])
cfgp = os.path.join(tmp, "config.json")
json.dump({"token": "patFAKEairtable.0000000000000000000000", "workfront": {"planning": {"dev": {"base_url": "https://acme.my.workfront.com", "bearer_token": TOKEN, "workspace_id": "wsDev", "record_batch_size": 2}}}},
          open(cfgp, "w"))


def session(fk):
    conn = sqlite3.connect(dbp); conn.row_factory = sqlite3.Row
    ctx = tl.planning_context(cfgp, em.STAGE, True)
    tr = tl.transport(ctx, opener=fk)
    calls = em.CallLog()
    tr.http.recorder = calls
    return conn, ctx, tr, calls


fk = Fake()
for t in ("tCus", "tOrd"):
    conn, ctx, tr, calls = session(fk)
    em.run_table(conn, BASE, t, ctx, tr, extract, calls); conn.commit(); conn.close()
conn = sqlite3.connect(dbp); conn.row_factory = sqlite3.Row
ldir.sync(conn, [r for r in conn.execute("select * from airtable_fields")]); conn.commit()
for f in ("fOCus", "fOAlt"):
    ldir.decide(conn, "JV", f, "many_to_many", "automatic", "test")
conn.commit(); conn.close()
keep = {}
conn, ctx, tr, calls = session(fk)
r1 = el.run_links(conn, BASE, "tOrd", ctx, tr, extract, calls, keep=keep); conn.commit(); conn.close()
keep["failures"] = lk.failed_list(keep["failures"])

# ---- 1. what the links run keeps
ref_cus = next(f["reference_field_id"] for f in keep["fields"] if f["field_id"] == "fOCus")
ref_alt = next(f["reference_field_id"] for f in keep["fields"] if f["field_id"] == "fOAlt")
check("the single link field was created single and the other multiple", ref_cus in fk.single and ref_alt not in fk.single and {f["field_id"]: f["single"] for f in keep["fields"]} == {"fOCus": True, "fOAlt": False}, keep["fields"])
check("the links run kept the full failed list: the two records that hold two links in the single field, sorted, with the fields they carried",
      [(x["record_id"], x["status"], [f["field_id"] for f in x["fields"]]) for x in keep["failures"]] == [("recO1", "refused", ["fOAlt", "fOCus"]), ("recO3", "refused", ["fOCus"])], keep["failures"])
check("the kept data names the record type, stage and Workspace", keep["record_type"] and keep["stage"] == "dev" and keep["workspace_id"] == "wsDev" and keep["table_name"] == "Orders")
check("the dropdown choices are the fields the refused records carried, sorted by name, with how many records carried each",
      lk.field_choices(keep["failures"]) == [{"field_id": "fOAlt", "field_name": "Alt Customer", "records": 1}, {"field_id": "fOCus", "field_name": "Customer", "records": 2}], lk.field_choices(keep["failures"]))
k2 = {}
conn, ctx, tr, calls = session(fk)
el.run_links(conn, BASE, "tOrd", ctx, tr, extract, calls, send=False, keep=k2); conn.close()
check("a dry run leaves keep empty", k2 == {} or "record_type" not in k2, k2)
pub = lk.public(keep)
check("the page copy carries the status text and which records can be picked", all(r["status_text"] and r["selectable"] for r in pub["records"]) and pub["cap"] == lk.CAP == 10)

def run_field(fid, **kw):
    conn, ctx, tr, calls = session(fk); calls.phase = "diagnose"
    try:
        return lk.test_field(conn, keep, fid, tr, extract, **kw), calls
    finally:
        conn.commit(); conn.close()

def run_records(fkx=None, **kw):
    conn, ctx, tr, calls = session(fkx or fk); calls.phase = "diagnose"
    try:
        return lk.test_records(conn, keep, tr, extract, **kw), calls
    finally:
        conn.commit(); conn.close()

def pending():
    conn = sqlite3.connect(dbp)
    try:
        return sorted(r for _u, r in rm.pending_records(conn, BASE, "tOrd", "links", "dev", "planning", "wsDev"))
    finally:
        conn.close()

# ---- 2. one field on the failed records that carry it
n0 = len(fk.reqs)
t1, calls1 = run_field("fOCus")
sent = [x for x in fk.reqs[n0:] if x[0] == "PATCH"]
check("one update per record, each carrying only the picked field", len(sent) == 2 and all(list(x[2]["data"]) == [ref_cus] for x in sent) and all("/v2/records/" in x[1] for x in sent), sent)
check("both records were refused and the single link field is named as the likely cause", [r["outcome"] for r in t1["rows"]] == ["refused", "refused"] and t1["counts"]["refused"] == 2
      and "created as a single link" in t1["rows"][0]["detail"] and "[Customer] (fOCus)" in t1["rows"][0]["detail"] and "RECORD_CONNECTION_LIMIT_EXCEEDED" in t1["rows"][0]["detail"]
      and "likely cause" in t1["message"] and "[Customer] (fOCus)" in t1["summary"] and "single link field" in t1["summary"], (t1["rows"], t1["message"]))
check("the rows say how many links were sent and whether the field is single", [(r["record_id"], r["links"], r["connection"]) for r in t1["rows"]] == [("recO1", 2, "single"), ("recO3", 2, "single")])
check("nothing was marked and the list is unchanged", pending() == ["recO1", "recO3"] and t1["marked"] == [])
t2, _c = run_field("fOAlt")
check("the multiple field is accepted for the one record that carried it, and it says another field is the likely cause", [r["outcome"] for r in t2["rows"]] == ["set"] and t2["rows"][0]["record_id"] == "recO1"
      and "another field" in t2["message"], (t2["rows"], t2["message"]))
check("an accepted field is not enough to mark the record as done", pending() == ["recO1", "recO3"])
before = [dict(x) for x in keep["failures"]]
lk.apply_to_list(keep, t1); lk.apply_to_list(keep, t2)
check("a one-field test leaves the kept list as it was", keep["failures"] == before and [r["outcome"] for r in t1["records"]] == ["refused", "refused"] and [r["outcome"] for r in t2["records"]] == ["open"], t1["records"])
try:
    run_field("fNope")
    check("a field with no Planning reference field is refused", False)
except lk.DiagnoseError as e:
    check("a field with no Planning reference field is refused", e.status == 409)

# ---- 3. the cap
old = lk.CAP
lk.CAP = 1
t3, _c = run_field("fOCus")
check("only CAP records are tested and the rest are counted", len(t3["rows"]) == 1 and t3["not_tested"] == 1 and "1 more record(s) were not tested" in t3["message"], t3)
lk.CAP = old

# ---- 4. every field of each failed record on its own; a refusal does not stop the walk
n0 = len(fk.reqs)
t4, calls4 = run_records()
sent = [x for x in fk.reqs[n0:] if x[0] == "PATCH"]
check("each link field of each failed record went out alone, in field name order", len(sent) == 3 and all(len(x[2]["data"]) == 1 for x in sent), sent)
check("the grid has one row per record and field: O1 Alt set, O1 Customer refused, O3 Alt empty, O3 Customer refused",
      [(r["record_id"], r["field_id"], r["outcome"]) for r in t4["rows"]] == [("recO1", "fOAlt", "set"), ("recO1", "fOCus", "refused"), ("recO3", "fOAlt", "empty"), ("recO3", "fOCus", "refused")], [(r["record_id"], r["field_id"], r["outcome"]) for r in t4["rows"]])
check("the refused field is named in the message and nothing is marked", "[Customer] (fOCus)" in t4["message"] and t4["marked"] == [] and pending() == ["recO1", "recO3"], t4["message"])
check("the first record was walked to the end although its second field was refused", t4["records"][0]["outcome"] == "refused" and t4["records"][1]["outcome"] == "refused")

# ---- 5. a field that is now accepted: both records are marked as done and the list says so
fk.single.clear()
t5, _c = run_records()
check("with the field no longer single, every field is accepted and both records are marked as done", t5["marked"] == ["recO1", "recO3"] and pending() == [] and [r["outcome"] for r in t5["records"]] == ["fixed", "fixed"], (t5["records"], pending()))
lk.apply_to_list(keep, t5)
check("the kept list now says fixed and cannot be picked again", [x["status"] for x in keep["failures"]] == ["fixed", "fixed"] and not any(lk.selectable(x) for x in keep["failures"]) and lk.field_choices(keep["failures"]) == [])
fk.links.clear()

# ---- 6. a refused sign-in halts the walk; a cancel stops it
keep["failures"] = lk.failed_list([{"record_id": "recO1", "reason": "x", "fields": []}, {"record_id": "recO3", "reason": "x", "fields": []}])
conn = sqlite3.connect(dbp)
for r in ("recO1", "recO3"):
    conn.execute("delete from record_pass_markers where pass='links' and source_record_uid in (select source_record_uid from source_records where record_id=?)", (r,))
conn.commit(); conn.close()
fk.unauth = True
t6, _c = run_records()
check("a refused sign-in is recorded once and the other fields are not tried", [r["outcome"] for r in t6["rows"]][:2] == ["refused", "not tried"] and "sign-in was refused" in t6["rows"][1]["detail"] and t6["marked"] == [], [(r["outcome"], r["detail"]) for r in t6["rows"]])
fk.unauth = False
t7, _c = run_records(should_stop=lambda: True)
check("cancelling before the first send tries nothing and marks nothing", t7["cancelled"] and not any(r["outcome"] in ("set", "refused") for r in t7["rows"]) and t7["marked"] == [] and pending() == ["recO1", "recO3"], t7["rows"])

# ---- 7. guards
for st in ("production", "uat2", ""):
    try:
        lk.check_stage(st); check("stage %r is refused" % st, False)
    except lk.DiagnoseError:
        check("stage %r is refused" % st, True)
lk.check_stage("dev"); lk.check_stage("uat")
stale = dict(keep, record_type="RT_OTHER")
conn, ctx, tr, calls = session(fk)
try:
    lk.test_records(conn, stale, tr, extract); check("a changed record type is refused", False)
except lk.DiagnoseError as e:
    check("a changed record type is refused and nothing is sent", e.status == 409 and "record type has changed" in e.message)
finally:
    conn.close()
check("the status of each kind of failure is read from its reason", [lk._status(x) for x in ("the record is not in the saved file", "the record has no Planning ID in the map", "a link field holds more than 500 links, the most", "HTTP 400")]
      == ["not_in_file", "no_planning_id", "too_many", "refused"])

# ---- 8. the report, the result and the database hold no value, token, linked record ID or Planning text
fk.single.add(ref_cus)
keep["failures"] = lk.failed_list([{"record_id": "recO1", "reason": "x", "fields": []}, {"record_id": "recO3", "reason": "x", "fields": []}])
t8, calls8 = run_records()
t8.update(started_at="2026-12-08T10:00:00Z", actor_name="Pat Fake", actor_initials="PF")
html = lk.report_html(t8, "", "", calls8.entries)
name = lk.write_report(t8, os.path.join(tmp, "out"), lambda h, t: h.encode("utf-8"), "", "", calls8.entries)
body = open(os.path.join(tmp, "out", name), encoding="utf-8").read()
blob = json.dumps(t8) + body + open(dbp, "rb").read().decode("latin-1")
check("the report names the fields and the codes", "linkdiagnose" in name and "RECORD_CONNECTION_LIMIT_EXCEEDED" in body and "Customer" in body and "Pat Fake" in body)
check("no record value, token or Planning message text is in the result, the report or the database", SECRET not in blob and TOKEN not in blob and "echoed" not in blob)
cus_ids = {fk.rt_of and k for k, v in fk.rt_of.items() if fk.types[v] == "Customers"}
check("no Planning record ID of a linked record (a Customer) is in the result or the report", cus_ids and not any(i in json.dumps(t8) + body for i in cus_ids), cus_ids)
check("the report window is keyboard-focusable", 'tabindex="0"' in html)
print("ALL PASSED" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
