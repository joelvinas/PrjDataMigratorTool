"""Tests for Flush records and the record check of Git-R-Done (tableflush.py, the check in emergency.run_table, planningtransport.all_record_ids). Fabricated names and values, a fake
token, a FAKE Planning: no network. Covers: the dry run sends nothing; a flush deletes the records and keeps the record type and its fields; the map of the flushed table is forgotten and
the links that pointed at it are reopened, only for the records that linked to it; Go after a flush loads every record again and creates no record type or field; the links pass then sets
the reopened links again with the new Planning IDs, and only those; a record deleted by hand is found by Go, loaded again alone, and the links to it are reopened; a listing that does not add
up changes nothing; a flush that stops part way forgets only what Planning no longer has; and no record value or token reaches a result or the database."""
import io, json, os, sqlite3, sys, tempfile, urllib.error, urllib.parse
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "src"))
import emergency as em, emergency_links as el, linkdirections as ld, tableflush as tf, tableload as tl
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ok = True
def check(n, c, x=""):
    global ok; ok &= bool(c); print(("PASS " if c else "FAIL ") + n, "" if c else str(x)[:700])

TOKEN = "fakePLANtoken0123456789"
BASE = "appFlush0001"
SECRET = "SECRETNAME"
tmp = tempfile.mkdtemp(prefix="emflush_")
dbp = os.path.join(tmp, "base.db")
extract = os.path.join(tmp, "extract")


class Resp(object):
    def __init__(self, status, body):
        self.status, self._b, self.headers = status, json.dumps(body).encode(), {}
    def read(self): return self._b
    def __enter__(self): return self
    def __exit__(self, *a): return False


class Fake(object):
    """A fake Planning: record types, fields, bulk record create, update and delete, and a paged record list (page and size)."""
    def __init__(self):
        self.reqs, self.n, self.r, self.fields, self.types, self.primary = [], 0, 0, {}, {}, {}
        self.records = {}                 # record type -> [record IDs]
        self.links = {}                   # record ID -> {field: [IDs]}
        self.refuse_delete, self.bad_total, self.page_size_cap = set(), None, None
    def open(self, req, timeout=None):
        body = json.loads(req.data) if req.data else None
        m, full = req.get_method(), req.full_url
        self.reqs.append((m, full, body))
        u, qs = full.split("?")[0], urllib.parse.parse_qs(urllib.parse.urlsplit(full).query)
        self.n += 1
        if m == "GET" and u.endswith("/records") and "/record-types/" in u:
            rt = u.split("/record-types/")[1].split("/")[0]
            rows = sorted(self.records.get(rt, []))
            page, size = int(qs.get("page", ["0"])[0]), int(qs.get("size", ["100"])[0])
            size = min(size, self.page_size_cap or size)
            return Resp(200, {"content": [{"id": r, "data": {"x": SECRET + " value"}} for r in rows[page * size:(page + 1) * size]],
                              "totalElements": self.bad_total if self.bad_total is not None else len(rows)})
        if m == "DELETE" and u.endswith("/records/bulk"):
            rt = u.split("/record-types/")[1].split("/")[0]
            out, status = [], 200
            for i, rid in enumerate(body["ids"]):
                if rid in self.refuse_delete:
                    status = 207; out.append({"requestIndex": i, "id": rid, "status": "error", "error": {"code": "FORBIDDEN", "message": SECRET}}); continue
                self.records[rt].remove(rid); self.links.pop(rid, None)
                out.append({"requestIndex": i, "id": rid, "status": "success"})
            return Resp(status, {"results": out})
        if m == "POST" and u.endswith("/record-types"):
            rid = "RT%d" % self.n
            self.types[rid] = body["displayName"]
            self.fields[rid] = [{"id": "DEF%d_%d" % (self.n, i), "displayName": d, "type": "text"} for i, d in enumerate(["Name", "Description", "Start Date", "End Date", "Status"])]
            self.primary[rid] = "DEF%d_0" % self.n
            return Resp(201, {"id": rid, "displayName": body["displayName"]})
        if m == "GET" and "/record-types/" in u and not u.endswith("/fields"):
            rid = u.split("/record-types/")[1]
            return Resp(200, {"id": rid, "displayName": self.types[rid], "primaryFieldId": self.primary[rid], "primaryWorkspaceId": "wsDev"})
        if m == "PATCH" and u.endswith("/records/bulk"):
            out = []
            for i, item in enumerate(body):
                self.links.setdefault(item["id"], {}).update(item["data"])
                out.append({"requestIndex": i, "id": item["id"]})
            return Resp(200, {"total": len(out), "results": out})
        if m == "PATCH" and "/record-types/" in u:
            rid = u.split("/record-types/")[1]
            self.primary[rid] = body["primaryFieldId"]
            return Resp(200, {"id": rid})
        if m == "DELETE" and "/v2/fields/" in u:
            fid = u.split("/v2/fields/")[1]
            for rid in self.fields: self.fields[rid] = [f for f in self.fields[rid] if f["id"] != fid]
            return Resp(204, {})
        if m == "POST" and u.endswith("/fields"):
            rt = u.split("/record-types/")[1].split("/")[0]
            row = {"id": "FLD%d" % self.n, "displayName": body["displayName"], "type": body["type"], "options": []}
            if body["type"] == "reference": row["referenceOptions"] = body["referenceOptions"]
            self.fields.setdefault(rt, []).append(row)
            return Resp(201, row)
        if m == "GET" and u.endswith("/fields"):
            rt = u.split("/record-types/")[1].split("/")[0]
            return Resp(200, {"content": self.fields.get(rt, []), "cursor": {"hasMore": False}})
        if m == "POST" and u.endswith("/records/bulk"):
            rt = u.split("/record-types/")[1].split("/")[0]
            out = []
            for i, _ in enumerate(body):
                self.r += 1; rid = "REC%04d" % self.r
                self.records.setdefault(rt, []).append(rid); out.append({"requestIndex": i, "id": rid})
            return Resp(201, {"status": "success", "total": len(out), "results": out})
        if m == "GET" and "/v2/permissions/fields/" in u:
            return Resp(200, {"canView": True, "canEdit": True, "canDelete": True, "canAdd": True})
        return Resp(404, {})
    def count(self, method, tail): return len([x for x in self.reqs if x[0] == method and x[1].split("?")[0].endswith(tail)])
    def patches(self): return [x for x in self.reqs if x[0] == "PATCH" and x[1].split("?")[0].endswith("/records/bulk")]
    def rt_of(self, name): return [k for k, v in self.types.items() if v == name][0]


# ------------------------------------------------------------------ a fabricated base: Orders link to Customers, Customers link back
c = sqlite3.connect(dbp); c.row_factory = sqlite3.Row
c.executescript(open(os.path.join(ROOT, "sql", "DatabaseSchemaLibrary.sql"), encoding="utf-8").read())
for tid, nm in (("tOrd", "Orders"), ("tCus", "Customers")):
    c.execute("insert into airtable_tables(table_id, base_id, table_name, primary_field_id) values (?,?,?,?)", (tid, BASE, nm, "fOName" if tid == "tOrd" else "fCName"))
def fld(tid, tname, fid, name, typ, **kw):
    cols = dict(base_id=BASE, table_id=tid, table_name=tname, field_id=fid, field_name=name, data_type=typ, row_count=4, null_count=0, updated_at="2026-01-01 10:00:00.000000", **kw)
    c.execute("insert into airtable_fields(%s) values (%s)" % (",".join(cols), ",".join("?" * len(cols))), list(cols.values()))
fld("tOrd", "Orders", "fOName", "Order Name", "singleLineText", is_primary_field=1)
fld("tOrd", "Orders", "fOCus", "Customer", "multipleRecordLinks", linked_table_id="tCus", inverse_link_field_id="fCOrd", prefers_single_record_link=0)
fld("tCus", "Customers", "fCName", "Customer Name", "singleLineText", is_primary_field=1)
fld("tCus", "Customers", "fCOrd", "Orders", "multipleRecordLinks", linked_table_id="tOrd", inverse_link_field_id="fOCus", prefers_single_record_link=0)
c.commit(); c.close()
os.makedirs(os.path.join(extract, BASE))
def save(tid, recs):
    json.dump({"format": "airtable-table-extract/1", "base_id": BASE, "table_id": tid, "table_name": tid, "records": recs}, open(os.path.join(extract, BASE, tid + ".json"), "w"))
save("tOrd", [{"id": "recO1", "fields": {"fOName": SECRET + " one", "fOCus": ["recC1", "recC2"]}},
              {"id": "recO2", "fields": {"fOName": SECRET + " two", "fOCus": ["recC2"]}},
              {"id": "recO3", "fields": {"fOName": SECRET + " three"}}])                       # no links at all
save("tCus", [{"id": "recC1", "fields": {"fCName": SECRET + " ann", "fCOrd": ["recO1"]}},
              {"id": "recC2", "fields": {"fCName": SECRET + " bob", "fCOrd": ["recO1", "recO2"]}},
              {"id": "recC3", "fields": {"fCName": SECRET + " cy"}}])
cfgp = os.path.join(tmp, "config.json")
json.dump({"token": "patFAKEairtable.0000000000000000000000", "workfront": {"planning": {"dev": {"base_url": "https://acme.my.workfront.com", "bearer_token": TOKEN, "workspace_id": "wsDev"}}}}, open(cfgp, "w"))


def session(fk):
    conn = sqlite3.connect(dbp); conn.row_factory = sqlite3.Row
    ctx = tl.planning_context(cfgp, em.STAGE, True)
    tr = tl.transport(ctx, opener=fk)
    calls = em.CallLog()
    tr.http.recorder = calls
    return conn, ctx, tr, calls


def go(fk, table):
    conn, ctx, tr, calls = session(fk)
    try:
        return em.run_table(conn, BASE, table, ctx, tr, extract, calls)
    finally:
        conn.commit(); conn.close()


def links(fk, table):
    conn, ctx, tr, calls = session(fk)
    try:
        return el.run_links(conn, BASE, table, ctx, tr, extract, calls, send=True)
    finally:
        conn.commit(); conn.close()


def flush(fk, table, send=True, **kw):
    conn, ctx, tr, calls = session(fk)
    try:
        return tf.flush(conn, BASE, table, "dev", "wsDev", tr, send, extract, **kw)
    finally:
        conn.commit(); conn.close()


def q(sql, *a):
    conn = sqlite3.connect(dbp)
    try:
        return conn.execute(sql, a).fetchall()
    finally:
        conn.close()


def linked(table=None):
    return {r[0] for r in q("select s.record_id from record_pass_markers m join source_records s on s.source_record_uid=m.source_record_uid where m.pass='links'" + (" and s.table_id=?" if table else ""), *([table] if table else []))}


def pid(rid):
    r = q("select t.target_record_id from target_mappings t join source_records s on s.source_record_uid=t.source_record_uid where s.record_id=?", rid)
    return r[0][0] if r else None


fk = Fake()
go(fk, "tOrd"); go(fk, "tCus")
conn = sqlite3.connect(dbp); conn.row_factory = sqlite3.Row
ld.sync(conn, [r for r in conn.execute("select * from airtable_fields")]); conn.commit()
ld.decide(conn, "JV", "fOCus", "many_to_many", "automatic", "test"); conn.commit(); conn.close()
links(fk, "tOrd"); links(fk, "tCus")
check("setup: both tables are loaded and every record has its links set", linked() == {"recO1", "recO2", "recO3", "recC1", "recC2", "recC3"} and len(fk.records[fk.rt_of("Customers")]) == 3, linked())
rt_cus, rt_ord = fk.rt_of("Customers"), fk.rt_of("Orders")
old_c1, old_c2 = pid("recC1"), pid("recC2")

# ---- 1. the dry run sends nothing and gives counts and the linking tables
n0 = len(fk.reqs)
d = flush(fk, "tCus", send=False)
check("the dry run sends nothing and writes nothing", len(fk.reqs) == n0 and d["wipe"] is None and d["cleared"] is None and len(q("select * from target_mappings")) == 6)
check("the dry run gives this tool's counts, the record type and the tables whose links point here", d["before"]["mapped"] == 3 and d["record_type"] == rt_cus and [x["name"] for x in d["inbound"]] == ["Orders"], d)

# ---- 2. the flush: every record deleted, the record type and fields kept, the map forgotten, the links that pointed at it reopened
fields_before = [f["id"] for f in fk.fields[rt_cus]]
n_flush = len(fk.reqs)
r = flush(fk, "tCus")
check("every Customers record is deleted in Planning and Orders keeps its records", fk.records[rt_cus] == [] and len(fk.records[rt_ord]) == 3 and r["wipe"]["deleted"] == 3 and r["wipe"]["left"] == 0, r["wipe"])
check("the record type and its fields are kept: only bulk record deletes were sent", {x[1].split("?")[0].split("/v2/")[1] for x in fk.reqs[n_flush:] if x[0] == "DELETE"} == {"record-types/%s/records/bulk" % rt_cus}
      and [f["id"] for f in fk.fields[rt_cus]] == fields_before and rt_cus in fk.types)
check("the map of the flushed table is forgotten (record IDs and every marker); the record type and fields stay in the ID map", r["cleared"] == {"mappings": 3, "markers": 6}
      and q("select count(*) from target_mappings t join source_records s on s.source_record_uid=t.source_record_uid where s.table_id='tCus'")[0][0] == 0
      and q("select count(*) from load_id_map where table_id='tCus' and status='created'")[0][0] >= 3 and q("select count(*) from source_records where table_id='tCus'")[0][0] == 3, r["cleared"])
check("only the Orders records that linked to a flushed record lose their links marker; the one with no links keeps it", linked("tOrd") == {"recO3"} and r["reopened"] == [{"table_id": "tOrd", "name": "Orders", "reopened": 2, "note": None}], (linked("tOrd"), r["reopened"]))
conn = sqlite3.connect(dbp); conn.row_factory = sqlite3.Row
st = el.table_states(conn, BASE, "dev", "wsDev", ["tOrd", "tCus"]); conn.close()
check("the table picker shows both tables as needing another pass", st["tCus"]["state"] == "again" and st["tOrd"]["state"] == "again" and any("not loaded" in w for w in st["tCus"]["reasons"]), st)

# ---- 3. Go after a flush: the records are loaded again, nothing structural is created
rts, flds = fk.count("POST", "/record-types"), fk.count("POST", "/fields")
g = go(fk, "tCus")
check("Go reloads every flushed record and creates no record type and no field", g["records"]["loaded"] == 3 and g["records"]["already_loaded"] == 0 and fk.count("POST", "/record-types") == rts
      and fk.count("POST", "/fields") == flds and len(fk.records[rt_cus]) == 3, (g["records"], g["notes"]))
check("the reloaded records have new Planning IDs in the map", pid("recC1") not in (None, old_c1) and pid("recC2") not in (None, old_c2))
check("the check before the load saw nothing mapped (the flush forgot it all)", g["records"]["reconcile"]["method"] == "nothing mapped", g["records"].get("reconcile"))

# ---- 4. the links pass sets the reopened links again with the new IDs, and only those
n_patch = len(fk.patches())
lo = links(fk, "tOrd")
sent = [i for p in fk.patches()[n_patch:] for i in p[2]]
ref = lo["reference_fields"][0]["reference_field_id"]
check("the Orders links pass resends only the two reopened records, with the NEW Customers IDs", sorted(i["id"] for i in sent) == sorted([pid("recO1"), pid("recO2")])
      and any(i["id"] == pid("recO1") and i["data"] == {ref: sorted([pid("recC1"), pid("recC2")])} for i in sent) and lo["reference_fields"][0]["status"] == "existing", sent)
lc = links(fk, "tCus")
check("the Customers links pass sets its own links again (its markers were forgotten with the records)", lc["counts"]["records_complete"] == 2 and lc["counts"]["records_no_links"] == 1 and linked() == {"recO1", "recO2", "recO3", "recC1", "recC2", "recC3"}, lc["counts"])

# ---- 5. a record deleted by hand in Planning: Go finds it, loads it again alone, and reopens the links to it
fk.records[rt_ord].remove(pid("recO1"))
n_post = fk.count("POST", "/records/bulk")
g2 = go(fk, "tOrd")
rc = g2["records"]["reconcile"]
check("Go sees the counts differ, reads the list, and forgets only the missing record", rc["method"] == "listing" and rc["missing"] == 1 and rc["missing_record_ids"] == ["recO1"] and rc["forgotten"] == {"mappings": 1, "markers": 2}, rc)
check("only that record is loaded again", g2["records"]["loaded"] == 1 and g2["records"]["already_loaded"] == 2 and fk.count("POST", "/records/bulk") == n_post + 1 and len(fk.records[rt_ord]) == 3, g2["records"])
check("the Customers records that linked to it are reopened for the links pass, the others not", linked("tCus") == {"recC3"} and rc["reopened"] == [{"table_id": "tCus", "name": "Customers", "reopened": 2, "note": None}], (linked("tCus"), rc["reopened"]))
check("the run says so in a note", any("no longer in Planning" in n and "links pass" in n for n in g2["notes"]), g2["notes"])
g3 = go(fk, "tOrd")
check("a rerun finds the counts equal, makes no listing and loads nothing", g3["records"]["reconcile"]["method"] == "count" and g3["records"]["loaded"] == 0 and fk.count("POST", "/records/bulk") == n_post + 1, g3["records"])

# ---- 6. a listing that does not add up changes nothing
fk.records[rt_ord].remove(pid("recO2"))
fk.bad_total = 7
g4 = go(fk, "tOrd")
check("when Planning's list does not add up nothing is forgotten and no record is loaded twice", g4["records"]["reconcile"]["missing"] == 0 and "did not add up" in (g4["records"]["reconcile"]["note"] or "")
      and g4["records"]["loaded"] == 0 and pid("recO2") is not None and any("did not add up" in n for n in g4["notes"]), g4["records"])
fk.bad_total = None

# ---- 7. paging: the listing reads every page
fk.page_size_cap = 1
conn, ctx, tr, calls = session(fk)
ids, total, complete = tr.all_record_ids(rt_cus)
conn.close()
check("the record listing reads page after page until it has them all", ids == sorted(fk.records[rt_cus]) and total == 3 and complete and fk.count("GET", "/records") >= 3)
fk.page_size_cap = None

# ---- 8. a flush that stops part way forgets only what Planning no longer has
go(fk, "tOrd")                                                   # recO2 is loaded again (the earlier manual delete)
keep = pid("recC2")
fk.refuse_delete = {keep}
r2 = flush(fk, "tCus")
check("a refused record stays in Planning, and the flush says the wipe did not finish", fk.records[rt_cus] == [keep] and r2["wipe"]["failed"] >= 1 and r2["wipe"]["deleted"] == 2 and r2["wipe"]["left"] == 1 and r2["cleared"] is None, r2["wipe"])
check("only the records Planning no longer has are forgotten; the refused one keeps its map", r2["reconcile"]["missing"] == 2 and pid("recC2") == keep and pid("recC1") is None and pid("recC3") is None, r2["reconcile"])
check("the Orders record that linked only to the gone record is reopened (recO1 linked to recC1)", "recO1" not in linked("tOrd"), linked("tOrd"))
fk.refuse_delete = set()

# ---- 9. a table with no record type cannot be flushed
conn = sqlite3.connect(dbp); conn.row_factory = sqlite3.Row
try:
    tf.flush(conn, BASE, "tCus", "dev", "wsOther", None, False, extract)
    check("a flush in a Workspace with no record type refuses", False)
except tf.rs.ResetError as e:
    check("a flush in a Workspace with no record type refuses with a plain reason", "nothing to reset" in str(e) or "different Workspace" in str(e), str(e))
conn.close()

blob = json.dumps(r) + json.dumps(r2) + json.dumps({k: v for k, v in g2.items() if k != "calls"})
check("no record value or token is in a result", SECRET not in blob and TOKEN not in blob)
dbtext = "\n".join(sqlite3.connect(dbp).iterdump())
check("no record value or token is in the database", SECRET not in dbtext and TOKEN not in dbtext)
print("DONE" if ok else "SOME CHECKS FAILED")
sys.exit(0 if ok else 1)
