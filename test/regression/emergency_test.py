"""Tests for Emergency mode (emergency.py, emergency_report.py): one table into a FAKE Workfront Planning, whatever works. Fabricated names and values; fake token; no network.
Covers: real types that work, a refused type becoming PRE- text (text or long text by the longest value), arrays as raw JSON text, links and attachments skipped, the 20
long-text cap, a rerun that creates nothing twice, a failing field that never stops the run, the unaltered Airtable names, the ID map, the optional database table (draft
migration 025), the three report files, and that no record value, token or header reaches a result, a report or the database."""
import io, json, os, shutil, sqlite3, sys, tempfile, urllib.error
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "src"))
import emergency as em, emergency_report as er, tableload as tl, typesfixture
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ok = True
def check(n, c, x=""):
    global ok; ok &= bool(c); print(("PASS " if c else "FAIL ") + n, "" if c else str(x)[:600])

TOKEN = "fakePLANtoken0123456789"
BASE = "appEmerg0001"
SECRET = "SECRETVALUE"
tmp = tempfile.mkdtemp(prefix="emergency_")
dbp = os.path.join(tmp, "base.db")
extract = os.path.join(tmp, "extract")


class Resp(object):
    def __init__(self, status, body, headers=None):
        self.status, self._b, self.headers = status, json.dumps(body).encode(), headers or {}
    def read(self): return self._b
    def __enter__(self): return self
    def __exit__(self, *a): return False


class Fake(object):
    """A fake Planning. It refuses the field types in `refuse_types` (400 with an error code), lists the fields it created, and bulk-creates records."""
    def __init__(self):
        self.reqs, self.n, self.r, self.fields, self.refuse_types, self.refuse_names, self.fail_index = [], 0, 0, {}, {"date", "formula"}, set(), set()
        self.primary, self.types, self.refuse_delete, self.refuse_primary, self.refuse_rename = {}, {}, set(), False, set()
    def open(self, req, timeout=None):
        body = json.loads(req.data) if req.data else None
        m, full = req.get_method(), req.full_url
        self.reqs.append((m, full, body))
        u = full.split("?")[0]
        self.n += 1
        def refuse(code, extra=""):
            raise urllib.error.HTTPError(full, 400, "bad", {"X-Request-Id": "req-%d" % self.n}, io.BytesIO(json.dumps({"code": code, "message": "refused " + extra}).encode()))
        if m == "POST" and u.endswith("/record-types"):
            rid = "RT%d" % self.n
            self.types[rid] = body["displayName"]
            self.fields[rid] = [{"id": "DEF%d_%d" % (self.n, i), "displayName": d, "type": "text"} for i, d in enumerate(["Name", "Description", "Start Date", "End Date", "Status"])]   # what Planning adds itself
            self.primary[rid] = "DEF%d_0" % self.n
            return Resp(201, {"id": rid, "displayName": body["displayName"]})
        if m == "GET" and "/record-types/" in u and not u.endswith("/fields"):
            rid = u.split("/record-types/")[1]
            return Resp(200, {"id": rid, "displayName": self.types[rid], "primaryFieldId": self.primary[rid], "primaryWorkspaceId": "wsDev"})
        if m == "GET" and "/v2/permissions/fields/" in u:
            return Resp(200, {"canView": True, "canEdit": True, "canDelete": False, "canAdd": True})
        if m == "PATCH" and "/v2/fields/" in u:
            fid = u.split("/v2/fields/")[1]
            if fid in self.refuse_rename: refuse("RENAME_REFUSED")
            for rid in self.fields:
                for f in self.fields[rid]:
                    if f["id"] == fid: f["displayName"] = body["displayName"]
            return Resp(200, {"id": fid})
        if m == "PATCH" and "/record-types/" in u:
            rid = u.split("/record-types/")[1]
            if self.refuse_primary: refuse("PRIMARY_REFUSED")
            self.primary[rid] = body["primaryFieldId"]
            return Resp(200, {"id": rid})
        if m == "DELETE" and "/v2/fields/" in u:
            fid = u.split("/v2/fields/")[1]
            if fid in self.refuse_delete: refuse("FIELD_IN_USE")
            for rid in self.fields: self.fields[rid] = [f for f in self.fields[rid] if f["id"] != fid]
            return Resp(204, {})
        if m == "POST" and u.endswith("/fields"):
            rt = u.split("/record-types/")[1].split("/")[0]
            if body["type"] in self.refuse_types: refuse("INVALID_FIELD_TYPE", "Bearer " + TOKEN)
            if body["displayName"] in self.refuse_names: refuse("VALIDATION_FAILED")
            row = {"id": "FLD%d" % self.n, "displayName": body["displayName"], "type": body["type"], "options": [{"displayName": o["displayName"], "name": "key" + o["displayName"]} for o in body.get("options", [])]}
            self.fields.setdefault(rt, []).append(row)
            return Resp(201, row, {"X-Request-Id": "req-%d" % self.n})
        if m == "GET" and u.endswith("/fields"):
            rt = u.split("/record-types/")[1].split("/")[0]
            return Resp(200, {"content": self.fields.get(rt, []), "cursor": {"hasMore": False}})
        if m == "POST" and u.endswith("/records/bulk"):
            out, status = [], 201
            for i, _ in enumerate(body):
                if i in self.fail_index:
                    status = 207; out.append({"requestIndex": i, "status": "error", "error": {"code": "FIELD_INVALID", "message": SECRET + " echoed"}}); continue
                self.r += 1; out.append({"requestIndex": i, "id": "REC%04d" % self.r})
            return Resp(status, {"status": "success", "total": len(out), "requestId": "bulk-%d" % self.n, "results": out})
        return Resp(404, {})
    def posts(self, tail): return [x for x in self.reqs if x[0] == "POST" and x[1].split("?")[0].endswith(tail)]


# ------------------------------------------------------------------ the fabricated base: no name is approved, no data type mapping applied
c = sqlite3.connect(dbp); c.row_factory = sqlite3.Row
c.executescript(open(os.path.join(ROOT, "sql", "DatabaseSchemaLibrary.sql"), encoding="utf-8").read())
c.execute("insert into airtable_tables(table_id, base_id, table_name) values ('tX', ?, 'Gadget Orders')", (BASE,))
c.execute("insert into airtable_tables(table_id, base_id, table_name) values ('tY', ?, 'Many Notes')", (BASE,))
F = [("fName", "Order Name", "singleLineText"), ("fDate", "Due Date", "date"), ("fNote", "Long Note", "multilineText"), ("fTags", "Tags", "multipleSelects"), ("fForm", "Summary Formula", "formula"),
     ("fFormBig", "Long Formula", "formula"), ("fLink", "Customer", "multipleRecordLinks"), ("fAtt", "Files", "multipleAttachments"), ("fNum", "Amount", "number"), ("fOdd", "Strange Thing", "aiText")]
for fid, nm, ty in F:
    c.execute("insert into airtable_fields(base_id, table_id, table_name, field_id, field_name, data_type, row_count, null_count, cardinality, choices_json, formula_text, result_type, updated_at) values (?,?,?,?,?,?,3,1,2,?,?,?,'2026-01-01 10:00:00.000000')",
              (BASE, "tX", "Gadget Orders", fid, nm, ty, json.dumps([{"id": "s1", "name": "Red"}, {"id": "s2", "name": "Blue"}]) if ty == "multipleSelects" else None,
               "CONCATENATE({Order Name}, \"x\")" if ty == "formula" else None, "singleLineText" if ty == "formula" else None))
for i in range(1, 23):                                       # 22 formulas whose values are long: the cap of 20 long-text fields must hold
    c.execute("insert into airtable_fields(base_id, table_id, table_name, field_id, field_name, data_type, updated_at) values (?,?,?,?,?,?,'2026-01-01 10:00:00.000000')",
              (BASE, "tY", "Many Notes", "fY%02d" % i, "Memo %02d" % i, "formula"))
c.execute("insert into airtable_tables(table_id, base_id, table_name) values ('tD', ?, 'Dup Options')", (BASE,))
for fid, nm, ty, ch in (("fD1", "Single Pick", "singleSelect", ["A", "A", "B"]), ("fD2", "Clash Pick", "multipleSelects", ["Red", "red", "Blue"]), ("fD3", "North Pick", "multipleSelects", ["North", "South", "North", " "]),
                        ("fD4", "Clash Single", "singleSelect", ["Open", "OPEN"])):
    c.execute("insert into airtable_fields(base_id, table_id, table_name, field_id, field_name, data_type, row_count, null_count, choices_json, updated_at) values (?,?,?,?,?,?,2,0,?,'2026-01-01 10:00:00.000000')",
              (BASE, "tD", "Dup Options", fid, nm, ty, json.dumps([{"id": "o%d" % i, "name": n} for i, n in enumerate(ch)])))
c.execute("insert into airtable_tables(table_id, base_id, table_name) values ('tL', ?, 'Lookup Snapshots')", (BASE,))
for fid, nm, rtype, ch in (("fL1", "Region Pick", "singleSelect", ["Red", "red", "Blue", "Red", "red 2"]), ("fL2", "Tag Pick", "multipleSelects", ["North", "South"]),
                           ("fL3", "Owner Name", "singleLineText", None)):
    c.execute("insert into airtable_fields(base_id, table_id, table_name, field_id, field_name, data_type, row_count, null_count, source_link_field_id, source_field_id, result_type, result_options_json, updated_at) "
              "values (?,?,?,?,?,'multipleLookupValues',2,0,'fLink','fSrc',?,?,'2026-01-01 10:00:00.000000')",
              (BASE, "tL", "Lookup Snapshots", fid, nm, rtype, json.dumps({"choices": [{"id": "sel%d" % i, "name": n} for i, n in enumerate(ch)]}) if ch else None))
c.execute("insert into airtable_tables(table_id, base_id, table_name) values ('tS', ?, 'Sparse Notes')", (BASE,))
for fid, nm in (("fZNull", "Always Empty"), ("fZNoFile", "Empty Per Profile"), ("fZLong", "Wordy Formula")):   # fZNoFile has no record file entry: only the profile says it is empty
    c.execute("insert into airtable_fields(base_id, table_id, table_name, field_id, field_name, data_type, row_count, null_count, updated_at) values (?,?,?,?,?,?,3,?,'2026-01-01 10:00:00.000000')",
              (BASE, "tS", "Sparse Notes", fid, nm, "formula", 3 if fid != "fZLong" else 0))
c.commit(); c.close()
os.makedirs(os.path.join(extract, BASE))
def save(tid, recs):
    json.dump({"format": "airtable-table-extract/1", "base_id": BASE, "table_id": tid, "table_name": tid, "records": recs}, open(os.path.join(extract, BASE, tid + ".json"), "w"))
long_text = SECRET + " " + "x" * 300
save("tX", [{"id": "recX%d" % i, "fields": {"fName": SECRET + " order %d" % i, "fDate": "2026-03-0%d" % i, "fNote": long_text, "fTags": ["Red", "Blue"], "fForm": SECRET + " short", "fFormBig": long_text,
                                            "fLink": ["recZ1"], "fAtt": [{"id": "att1", "url": "http://x/y"}], "fNum": i * 10, "fOdd": SECRET + " odd"}} for i in range(1, 4)])
save("tY", [{"id": "recY1", "fields": {"fY%02d" % i: long_text for i in range(1, 23)}}])
save("tS", [{"id": "recS%d" % i, "fields": {"fZNull": None if i == 1 else "", "fZNoFile": None, "fZLong": long_text}} for i in range(1, 4)])
save("tL", [{"id": "recL1", "fields": {"fL1": ["Red", "red", "Red", "Blue"], "fL2": [["North", "South"], "North"], "fL3": ["Ann"]}},
             {"id": "recL2", "fields": {"fL1": ["red 2"], "fL2": ["South"], "fL3": []}}])
save("tD", [{"id": "recD%d" % i, "fields": {"fD1": "A", "fD2": ["Red", "red"], "fD3": ["North", "North", "South"], "fD4": "Open"}} for i in range(1, 3)])
cfgp = os.path.join(tmp, "config.json")
json.dump({"token": "patFAKEairtable.0000000000000000000000", "workfront": {"planning": {"dev": {"base_url": "https://acme.my.workfront.com", "bearer_token": TOKEN, "workspace_id": "wsDev", "record_batch_size": 2,
                                                                                              "default_currency": "USD"}}}}, open(cfgp, "w"))


def go(fk, table, db=dbp, **kw):
    conn = sqlite3.connect(db); conn.row_factory = sqlite3.Row
    ctx = tl.planning_context(cfgp, em.STAGE, True)
    tr = tl.transport(ctx, opener=fk)
    calls = em.CallLog()
    tr.http.recorder = calls
    try:
        return em.run_table(conn, BASE, table, ctx, tr, extract, calls, **kw), conn
    finally:
        conn.commit()


fk = Fake()
res, conn = go(fk, "tX")
by = {f["field_id"]: f for f in res["fields"]}
check("the run is on the dev stage and the Workspace comes from config.json", res["stage"] == "dev" and res["workspace_id"] == "wsDev" and em.STAGE == "dev")
check("the record type is created with the Airtable table name, unaltered", res["record_type"]["outcome"] == "created" and fk.posts("/record-types")[0][2] == {"displayName": "Gadget Orders"}, fk.posts("/record-types"))
check("fields are processed in sorted order by name", [f["field_name"] for f in res["fields"]] == sorted([f["field_name"] for f in res["fields"]], key=str.lower))
check("a text field is created with its real type and the unaltered Airtable name", by["fName"]["outcome"] == "clean" and by["fName"]["final_name"] == "Order Name" and by["fName"]["final_type"] == "text")
check("a number and a long text are clean as their real types", by["fNum"]["outcome"] == "clean" and by["fNum"]["final_type"] == "number" and by["fNote"]["outcome"] == "clean" and by["fNote"]["final_type"] == "long-text")
check("a refused date type becomes PRE- text with BOTH attempts recorded (short values: text)", by["fDate"]["outcome"] == "pre-converted" and by["fDate"]["final_name"] == "PRE-Due Date" and by["fDate"]["final_type"] == "text"
      and by["fDate"]["attempted_type"] == "date" and by["fDate"]["attempt1"] == "refused" and by["fDate"]["attempt1_error_code"] == "INVALID_FIELD_TYPE" and by["fDate"]["attempt2"] == "created" and by["fDate"]["attempt2_type"] == "text", by["fDate"])
check("a refused formula with a short longest value becomes PRE- text, one with a value over 255 characters becomes PRE- long text", by["fForm"]["final_type"] == "text" and by["fFormBig"]["final_type"] == "long-text"
      and by["fFormBig"]["final_name"] == "PRE-Long Formula" and by["fFormBig"]["max_length"] > 255 and by["fForm"]["max_length"] <= 255)
check("the real attempt used the type text even for a formula, as given", by["fForm"]["attempted_type"] == "formula" and any(isinstance(x[2], dict) and x[2].get("type") == "formula" for x in fk.reqs))
check("a multiple select is created as a real multi-select field with its options, not a PRE- field", by["fTags"]["outcome"] == "clean" and by["fTags"]["final_name"] == "Tags" and by["fTags"]["final_type"] == "multi-select"
      and any(isinstance(x[2], dict) and x[2].get("type") == "multi-select" and x[2].get("options") == [{"displayName": "Red"}, {"displayName": "Blue"}] for x in fk.reqs), by["fTags"])
check("a type nobody maps is sent as given (here Planning accepts it), the Airtable type text goes out unchanged", by["fOdd"]["attempted_type"] == "aiText" and any(isinstance(x[2], dict) and x[2].get("type") == "aiText" for x in fk.reqs), by["fOdd"])
check("links and attachments are skipped with their reason, with no field and no call", by["fLink"]["outcome"] == "skipped" and by["fLink"]["reason"] == "skipped (links later)" and by["fAtt"]["reason"] == "skipped (attachments later)"
      and not any(isinstance(x[2], dict) and x[2].get("displayName") in ("Customer", "PRE-Customer", "Files", "PRE-Files") for x in fk.reqs))
check("the counts add up: clean, PRE-converted, skipped, failed", res["counts"]["clean"] + res["counts"]["pre-converted"] + res["counts"]["skipped"] + res["counts"]["failed"] == len(res["fields"]) == 10, res["counts"])
check("the records were loaded: every record, none failed, and only fields Planning has are in the body", res["records"]["loaded"] == 3 and res["records"]["failed"] == 0)
bodies = [x[2] for x in fk.posts("/records/bulk")]
sent = [rec["data"] for b in bodies for rec in b]
ids = {f["field_id"]: f["planning_field_id"] for f in res["fields"]}
check("a multi-select holds the array of option names Planning returned, not the labels", all(d.get(ids["fTags"]) == ["keyRed", "keyBlue"] for d in sent), sent[:1])
check("a PRE- field keeps the value untouched (a date stays the same text)", sent[0].get(ids["fDate"]) == "2026-03-01" and sent[0].get(ids["fNum"]) == 10)
check("the skipped link and attachment fields are not in any record", not any(k in ids.values() for d in sent for k in d if k == ids["fLink"]) and ids["fLink"] == "" and ids["fAtt"] == "")

# ---- the ID map
dbc = sqlite3.connect(dbp); dbc.row_factory = sqlite3.Row
rows = {r["temp_id"]: dict(r) for r in dbc.execute("select * from load_id_map where base_id=?", (BASE,))}
check("the ID map holds the record type and every created field against its Airtable ID, in the dev stage and Workspace", rows["P-T-tX"]["workfront_id"] == res["record_type"]["planning_id"] and rows["P-T-tX"]["environment"] == "dev"
      and rows["P-T-tX"]["workspace_id"] == "wsDev" and rows["P-F-fDate"]["airtable_field_id"] == "fDate" and rows["P-F-fDate"]["name"] == "PRE-Due Date" and rows["P-F-fDate"]["workfront_id"] == ids["fDate"] and rows["P-F-fDate"]["status"] == "created")
check("the registry and the mapping hold every record, with its pass marker", dbc.execute("select count(*) from source_records where table_id='tX'").fetchone()[0] == 3
      and dbc.execute("select count(*) from target_mappings where system='planning' and environment='dev'").fetchone()[0] == 3 and dbc.execute("select count(*) from record_pass_markers where pass='records' and environment='dev'").fetchone()[0] == 3)

# ---- a rerun creates nothing twice
n_rt, n_fields, n_bulk = len(fk.posts("/record-types")), len(fk.posts("/fields")), len(fk.posts("/records/bulk"))
res2, _c = go(fk, "tX")
by2 = {f["field_id"]: f for f in res2["fields"]}
check("a rerun reuses the record type and every field and creates nothing twice", len(fk.posts("/record-types")) == n_rt and len(fk.posts("/fields")) == n_fields and res2["record_type"]["reused"], res2["counts"])
check("a rerun sends no record again", len(fk.posts("/records/bulk")) == n_bulk and res2["records"]["loaded"] == 0 and res2["records"]["already_loaded"] == 3)
check("a rerun reads what each reused field became (PRE- or clean) from Planning", by2["fDate"]["outcome"] == "pre-converted" and by2["fName"]["outcome"] == "clean" and by2["fDate"]["final_type"] == "text" and by2["fTags"]["outcome"] == "clean" and by2["fTags"]["final_type"] == "multi-select")

# ---- the duplicate check before a select field is created (single and multiple alike)
fkd = Fake()
resd, _c = go(fkd, "tD")
bd = {f["field_id"]: f for f in resd["fields"]}
selects = [x[2] for x in fkd.posts("/fields") if isinstance(x[2], dict) and x[2].get("type") in ("single-select", "multi-select")]
check("exact repeated options (and a blank one) are sent once; the select field is real, single and multiple", bd["fD1"]["final_type"] == "single-select" and bd["fD3"]["final_type"] == "multi-select"
      and {"displayName": "Single Pick", "type": "single-select", "options": [{"displayName": "A"}, {"displayName": "B"}]} in selects
      and {"displayName": "North Pick", "type": "multi-select", "options": [{"displayName": "North"}, {"displayName": "South"}]} in selects, selects)
check("the repeats and the blank name are noted on the field", "1 repeated option" in bd["fD1"]["note"] and "1 repeated option" in bd["fD3"]["note"] and "1 blank option" in bd["fD3"]["note"], (bd["fD1"]["note"], bd["fD3"]["note"]))
check("options that differ only by case are never sent as a select: no select call, a PRE- raw field with the reason (single and multiple)", len(selects) == 2
      and all(bd[k]["outcome"] == "pre-converted" and bd[k]["attempt1"] == "not attempted" and "differ only by letter case" in bd[k]["note"] and bd[k]["final_name"].startswith("PRE-") for k in ("fD2", "fD4")), (bd["fD2"], bd["fD4"]))
sentd = [rec["data"] for x in fkd.posts("/records/bulk") for rec in x[2]]
check("a name listed twice in one cell is one selection; a clashing field keeps the raw value", all(d.get(bd["fD3"]["planning_field_id"]) == ["keyNorth", "keySouth"] and d.get(bd["fD2"]["planning_field_id"]) == '["Red","red"]' for d in sentd), sentd[:1])

# ---- a lookup is held back (owner, 23 November 2026, replacing the snapshot): never created, never sent as text, never a multi-select
fkl = Fake()
resl, _c = go(fkl, "tL")
bl = {f["field_id"]: f for f in resl["fields"]}
check("every lookup is held back, whatever its result type: skipped, with the reason and where it reads", all(bl[k]["outcome"] == "skipped" and bl[k]["held"] and bl[k]["reason"].startswith("held back") for k in ("fL1", "fL2", "fL3")), {k: v["outcome"] for k, v in bl.items()})
check("no select field, no PRE- field and no other field was created for them", not [x for x in fkl.posts("/fields") if isinstance(x[2], dict) and x[2].get("displayName") in ("Region Pick", "Tag Pick", "Owner Name", "PRE-Owner Name", "PRE-Region Pick", "PRE-Tag Pick")], [x[2] for x in fkl.posts("/fields")])
sentl = [rec["data"] for x in fkl.posts("/records/bulk") for rec in x[2]]
check("no value of a held field is sent; the records still load", resl["records"]["loaded"] == 2 and all(len(d) == 1 for d in sentl) and resl["counts"]["held_back"] == 3, (sentl, resl["counts"]))
n_f = len(fkl.posts("/fields"))
resl2, _c = go(fkl, "tL")
check("a rerun creates nothing twice and still holds them back", len(fkl.posts("/fields")) == n_f and all(f["outcome"] == "skipped" for f in resl2["fields"]) and resl2["records"]["loaded"] == 0)

# ---- the 20 long-text cap, and a failing field that never stops the run
fk2 = Fake(); fk2.refuse_names = {"Memo 05", "PRE-Memo 05"}
resy, _c = go(fk2, "tY")
longs = [f for f in resy["fields"] if f["final_type"] == "long-text"]
texts = [f for f in resy["fields"] if f["outcome"] == "pre-converted" and f["final_type"] == "text"]
check("at most 20 fields of a record type become long text; the extra is plain text and logged as possibly truncated", len(longs) == 20 and len(texts) == 1 and "possibly truncated" in texts[0]["note"], (len(longs), len(texts)))
check("a field Planning refuses in both attempts is failed, with both errors recorded, and the run still loads the records", [f["outcome"] for f in resy["fields"]].count("failed") == 1 and resy["records"]["loaded"] == 1
      and [f for f in resy["fields"] if f["outcome"] == "failed"][0]["attempt2"] == "refused", resy["counts"])

# ---- a refused type AND all-empty data keeps the PRE- field as plain text, so it does not use a long-text slot
fk3 = Fake()
dbz = os.path.join(tmp, "zcopy.db"); shutil.copyfile(dbp, dbz)               # a second database, so the no-record-file run starts without the first run's state
resz, _c = go(fk3, "tS")
bz = {f["field_id"]: f for f in resz["fields"]}
check("a refused field whose values are all empty becomes PRE- text, not long text", bz["fZNull"]["outcome"] == "pre-converted" and bz["fZNull"]["final_type"] == "text" and bz["fZNoFile"]["final_type"] == "text", bz)
check("a refused field with a long value still becomes PRE- long text", bz["fZLong"]["final_type"] == "long-text")
resz2, _c = go(Fake(), "tS", db=dbz, fetch_doc=None, reader=lambda *a: (_ for _ in ()).throw(em.rl.RecordLoadError("no file")))
bz2 = {f["field_id"]: f for f in resz2["fields"]}
check("with no record file, the Stage 1 null count decides: all empty is text, otherwise long text (length unknown)", bz2["fZNoFile"]["final_type"] == "text" and bz2["fZNull"]["final_type"] == "text" and bz2["fZLong"]["final_type"] == "long-text", bz2)

# ---- a record failing does not stop the others
fk4 = Fake(); fk4.fail_index = {1}
dbp4 = os.path.join(tmp, "base4.db"); shutil.copy(dbp, dbp4)
c4 = sqlite3.connect(dbp4); [c4.execute("delete from " + t) for t in ("load_id_map", "target_mappings", "record_pass_markers", "source_records")]; c4.commit(); c4.close()
res4, _c = go(fk4, "tX", db=dbp4)
check("a failing record is counted and listed by its record ID, and the others load", res4["records"]["failed"] >= 1 and res4["records"]["loaded"] >= 1 and all(f["record_id"].startswith("rec") for f in res4["records"]["failures"]), res4["records"])

# ---- the progress of the field creation counts and names only the fields the run creates: not a removed one, a link or an attachment
dbp6 = os.path.join(tmp, "base6.db"); shutil.copy(dbp, dbp6)
c6 = sqlite3.connect(dbp6); [c6.execute("delete from " + t) for t in ("load_id_map", "target_mappings", "record_pass_markers", "source_records")]
c6.execute("insert into field_names(airtable_field_id, abandoned, abandoned_by, abandoned_at, abandoned_reason) values ('fNum', 1, 'Test Person', '2026-01-02', 'fabricated')"); c6.commit(); c6.close()
ticks, fk6 = [], Fake()
res6, _c = go(fk6, "tX", db=dbp6, progress=ticks.append)
ft = [t for t in ticks if t["phase"] == "fields"]
check("the progress total is the fields to create: ten fields less the removed one, the link and the attachment", len(ft) == 7 and {(t["total"], t["left_out"]) for t in ft} == {(7, 3)} and [t["done"] for t in ft] == list(range(7)), ft)
check("a removed field is never named in the progress or sent, and the result still lists it as skipped", "Amount" not in [t["item"] for t in ft] and not [x for x in fk6.posts("/fields") if isinstance(x[2], dict) and x[2].get("displayName") in ("Amount", "PRE-Amount")]
      and [f["outcome"] for f in res6["fields"] if f["field_id"] == "fNum"] == ["skipped"] and len(res6["fields"]) == 10, [t["item"] for t in ft])

# ---- the missing saved file: a re-read from Airtable is used and said so
dbp5 = os.path.join(tmp, "base5.db"); shutil.copy(dbp, dbp5)
c5 = sqlite3.connect(dbp5); [c5.execute("delete from " + t) for t in ("load_id_map", "target_mappings", "record_pass_markers", "source_records")]; c5.commit(); c5.close()
fetched = []
def fetch(b, t):
    fetched.append((b, t)); return {"format": "airtable-table-extract/1", "table_id": t, "records": [{"id": "recQ1", "fields": {"fName": SECRET + " reread"}}]}
conn5 = sqlite3.connect(dbp5); conn5.row_factory = sqlite3.Row
ctx5 = tl.planning_context(cfgp, "dev", True); tr5 = tl.transport(ctx5, opener=Fake()); calls5 = em.CallLog(); tr5.http.recorder = calls5
res5 = em.run_table(conn5, BASE, "tX", ctx5, tr5, os.path.join(tmp, "nowhere"), calls5, fetch_doc=fetch)
check("with no saved file the table is re-read through the supplied fetcher, and the result says so", fetched == [(BASE, "tX")] and res5.get("reread") and "re-read from Airtable" in res5["scan_source"] and res5["records"]["loaded"] == 1, res5["notes"])

# ---- the optional database table (draft migration 025)
check("a database built from the schema library already has the results table, so the field results are saved", res["db_written"] is True and "emergency_field_results" in res["db_note"], res["db_note"])
dbp6 = os.path.join(tmp, "base6.db"); shutil.copy(dbp, dbp6)
c6 = sqlite3.connect(dbp6); [c6.execute("delete from " + t) for t in ("load_id_map", "target_mappings", "record_pass_markers", "source_records")]
c6.execute("drop table emergency_field_results"); c6.commit()
res6x, conn6x = go(Fake(), "tX", db=dbp6)
check("on an older database without the results table the write is skipped, with a plain note", res6x["db_written"] is False and "emergency_field_results" in res6x["db_note"], res6x["db_note"])
[c6.execute("delete from " + t) for t in ("load_id_map", "target_mappings", "record_pass_markers", "source_records")]
c6.executescript(open(os.path.join(ROOT, "sql", "migration_025_add_emergency_field_results.sql"), encoding="utf-8").read()); c6.executescript(open(os.path.join(ROOT, "sql", "migration_025_add_emergency_field_results.sql"), encoding="utf-8").read()); c6.commit(); c6.close()
res6, conn6 = go(Fake(), "tX", db=dbp6)
conn6.commit()
n6 = conn6.execute("select count(*) from emergency_field_results").fetchone()[0]
check("migration 025 can be run twice, and with it applied one row per field is saved", res6["db_written"] and n6 == 10, (res6["db_note"], n6))
row = conn6.execute("select * from emergency_field_results where airtable_field_id='fDate'").fetchone()
check("a saved row has the outcome, the attempted type, the error code, the max length and the Planning field ID", row["outcome"] == "pre-converted" and row["attempted_planning_type"] == "date" and row["error_code"] == "INVALID_FIELD_TYPE"
      and row["max_length"] == 10 and row["planning_field_id"] and row["airtable_field_name"] == "Due Date" and row["total_records"] == 3)

# ---- the reports
out = os.path.join(tmp, "out", "emergency")
wrap = lambda html, title: ("Subject: %s\r\n\r\n" % title).encode("ascii") + html.encode("utf-8")
red = lambda t: t.replace(TOKEN, "[removed]")
names = er.write_reports(res, out, wrap, "body{}", redact=red)
check("three files with the same folder and name stem", sorted(os.listdir(out)) == sorted(names.values()) and len({n.rsplit("_", 1)[0] for n in names.values()}) == 1 and names["fields"].endswith("_fields.mhtml")
      and names["apilog"].endswith("_apilog.mhtml") and names["csv"].endswith("_fields.csv") and names["fields"].startswith("Git-R-Done_" + BASE + "_tX_"), names)
fields_html = open(os.path.join(out, names["fields"]), encoding="utf-8").read()
api_html = open(os.path.join(out, names["apilog"]), encoding="utf-8").read()
csv_text = open(os.path.join(out, names["csv"]), encoding="utf-8").read()
check("the field report has the summary, the scrolling window and a row per field with the outcome and both attempts", "tablewin" in fields_html and "Summary" in fields_html and fields_html.count("<tr class=\"o-") == 10
      and "INVALID_FIELD_TYPE" in fields_html and "PRE-Due Date" in fields_html and "Gadget Orders" in fields_html)
polish = fields_html[fields_html.find("<h2>To polish by hand before UAT / production"):]
polish = polish[:polish.find("</table>")]
check("PRE- text counts as success: green rows, a succeeded total, and its own list to polish by hand",
      "tr.o-pre-converted td:first-child{border-left:5px solid #2e8b57}" in fields_html and "%d succeeded" % (res["counts"]["clean"] + res["counts"]["pre-converted"]) in fields_html
      and polish.count("<tr><td>") == res["counts"]["pre-converted"] > 0 and "PRE-Due Date" in polish and "Gadget Orders" not in polish, polish[:300])
check("a field list with nothing converted has no polish section", er.polish_html([f for f in res["fields"] if f["outcome"] != "pre-converted"]) == "")
check("a failed or converted field points at its log entries with a relative link into the API log report", ("see log entries" in fields_html or "log entries" in fields_html) and ('href="%s#e' % names["apilog"]) in fields_html)
check("the API log report has three collapsed sections with call and failure counts, and no script", api_html.count("<details") >= 3 and "<details open" not in api_html and "<script" not in api_html.lower()
      and "Record type creation, 1 call, 0 failed" in api_html and "Field creation, " in api_html and "Records load, " in api_html, api_html[api_html.find("<details"):api_html.find("<details") + 300])
failed_calls = [e for e in res["calls"] if e["status"] and e["status"] >= 400]
check("the API log lists every call with number, time, endpoint, status, duration, request ID and error code, successes and failures", len(res["calls"]) >= 12 and failed_calls and failed_calls[0]["error_code"] == "INVALID_FIELD_TYPE"
      and failed_calls[0]["request_id"] and all(e["duration_ms"] is not None and e["timestamp"] for e in res["calls"]) and [e["number"] for e in res["calls"]] == list(range(1, len(res["calls"]) + 1)))
check("the failed field call count shown in the field-creation heading matches the log", ("Field creation, %d calls, %d failed" % (len([e for e in res["calls"] if e["phase"] == "fields"]), len([e for e in res["calls"] if e["phase"] == "fields" and not (e["status"] and 200 <= e["status"] < 300)]))) in api_html)
check("the CSV has a header and one row per field with both attempts", csv_text.splitlines()[0].startswith("base_name,base_id,table_name,table_id,airtable_field_name") and len(list(__import__("csv").reader(io.StringIO(csv_text)))) == 11 and "INVALID_FIELD_TYPE" in csv_text)
check("the option list of a select field is in the report (schema metadata)", "Red" in fields_html and any(r[11] == '["Red", "Blue"]' for r in __import__("csv").reader(io.StringIO(csv_text))))

check("the CSV carries base, table, workspace and record type, the API call counts per field, and the options as JSON", all(h in csv_text.splitlines()[0] for h in ("base_name", "workspace_name", "workspace_id", "record_type_name", "record_type_id", "proposed_data_type", "implemented_data_type", "api_calls", "api_successes", "api_failures", "cardinality_is_capped", "airtable_options_json", "longest_value_length")))
check("each field counts its own calls: a refused then accepted field has 2 calls, 1 success, 1 failure", by["fDate"]["api_calls"] == 2 and by["fDate"]["api_successes"] == 1 and by["fDate"]["api_failures"] == 1 and by["fName"]["api_calls"] == 1 and by["fLink"]["api_calls"] == 0, by["fDate"])

# ---- the preparatory step: AirtableRecordId first, as the primary field; Planning's default fields are never deleted or renamed
rt = res["record_type"]["planning_id"]
pre = res["prepare"]
order = [(x[0], x[1].split("/v2")[1].split("?")[0], x[2] if isinstance(x[2], dict) else None) for x in fk.reqs]
first_field = next(i for i, x in enumerate(order) if x[0] == "POST" and x[1].endswith("/fields"))
DEFAULTS = ["Description", "End Date", "Name", "Start Date", "Status"]
touched = lambda reqs: [x[:2] for x in reqs if x[0] == "DELETE" or (x[0] == "PATCH" and "/v2/fields/" in x[1])]
check("the first field created is AirtableRecordId, as text", order[first_field][2] == {"displayName": "AirtableRecordId", "type": "text"}, order[first_field])
patch_i = next(i for i, x in enumerate(order) if x[0] == "PATCH")
check("it is made the primary field, and that comes right after it is created", order[patch_i][2] == {"displayName": "Gadget Orders", "primaryFieldId": pre["field_id"]} and patch_i > first_field and fk.primary[rt] == pre["field_id"], order[patch_i])
check("no default field is deleted or renamed: no DELETE and no PATCH of a field is sent", not touched(fk.reqs), touched(fk.reqs))
check("the default fields stay, and are listed for a person to remove or rename by hand", sorted(x["name"] for x in pre["defaults"]) == DEFAULTS
      and {f["displayName"] for f in fk.fields[rt]} >= set(DEFAULTS) | {"AirtableRecordId", "Order Name", "PRE-Due Date"} and any("by hand" in n and "CONFLICT-" in n for n in res["notes"]), (pre, res["notes"]))
check("AirtableRecordId is not counted among the Airtable fields of the result", len(res["fields"]) == 10 and all(f["field_name"] != "AirtableRecordId" for f in res["fields"]))
check("each record carries its own Airtable record ID in AirtableRecordId", [d.get(pre["field_id"]) for d in sent] == ["recX1", "recX2", "recX3"], sent[:1])
check("the primary field is recorded in the ID map under the table", rows["P-K-tX"]["workfront_id"] == pre["field_id"] and rows["P-K-tX"]["name"] == "AirtableRecordId" and rows["P-K-tX"]["table_id"] == "tX" and rows["P-K-tX"]["airtable_field_id"] is None)
# a rerun on the same record type: nothing is created twice, nothing is deleted or renamed
n_before = len(fk.reqs)
res_b, conn_b = go(fk, "tX")
again = [x for x in fk.reqs[n_before:]]
check("a rerun creates no second AirtableRecordId and deletes or renames nothing", not any(x[0] == "POST" and isinstance(x[2], dict) and x[2].get("displayName") == "AirtableRecordId" for x in again)
      and not touched(again) and res_b["prepare"]["created"] == "already_created" and res_b["prepare"]["primary"], [x[:2] for x in again if x[0] != "GET"])
# the primary field cannot be set: no Airtable field is added, the run says why
dbp7 = os.path.join(tmp, "base7.db"); shutil.copyfile(dbp, dbp7)
c7 = sqlite3.connect(dbp7); c7.execute("delete from load_id_map"); c7.execute("delete from target_mappings"); c7.execute("delete from record_pass_markers"); c7.commit(); c7.close()
fk7 = Fake(); fk7.refuse_primary = True
res7, _c7 = go(fk7, "tX", db=dbp7)
check("when the primary field cannot be set the run stops: no Airtable field is added",
      not res7["prepare"]["primary"] and "primary" in res7["prepare"]["error"] and not touched(fk7.reqs) and len(fk7.posts("/fields")) == 1 and res7["fields"] == [] and res7["records"]["loaded"] == 0, res7["prepare"])
# an Airtable field named like a default field gets the CONFLICT- prefix
dbp9 = os.path.join(tmp, "base9.db"); shutil.copyfile(dbp, dbp9)
c9 = sqlite3.connect(dbp9); c9.execute("delete from load_id_map"); c9.execute("delete from target_mappings"); c9.execute("delete from record_pass_markers")
c9.execute("insert into airtable_tables(table_id, base_id, table_name) values ('tZ', ?, 'Clash Table')", (BASE,))
for fid, nm in (("fzN", "Name"), ("fzS", "status"), ("fzO", "Other")):
    c9.execute("insert into airtable_fields(base_id, table_id, table_name, field_id, field_name, data_type, updated_at) values (?,?,?,?,?,?,'2026-01-01 10:00:00.000000')", (BASE, "tZ", "Clash Table", fid, nm, "singleLineText"))
c9.commit(); c9.close()
save("tZ", [{"id": "recZ%d" % i, "fields": {"fzN": "n%d" % i, "fzS": "s%d" % i, "fzO": "o%d" % i}} for i in (1, 2)])
fk9 = Fake()
res9, _c9 = go(fk9, "tZ", db=dbp9)
by9 = {f["field_id"]: f for f in res9["fields"]}; rt9 = res9["record_type"]["planning_id"]
check("on a NEW record type an Airtable field called Name uses Planning's own Name field; other clashes stay CONFLICT-<name>", by9["fzN"]["sent_name"] == "Name" and by9["fzN"]["final_name"] == "Name"
      and by9["fzN"]["planning_field_id"] == next(f["id"] for f in fk9.fields[rt9] if f["displayName"] == "Name") and by9["fzS"]["sent_name"] == "CONFLICT-status" and by9["fzO"]["sent_name"] == "Other"
      and {f["displayName"] for f in fk9.fields[rt9]} >= {"CONFLICT-status", "Other", "Name", "Status"} and not any(f["displayName"] in ("CONFLICT-Name", "PRE-Name") for f in fk9.fields[rt9]) and not touched(fk9.reqs),
      [f["displayName"] for f in fk9.fields[rt9]])
check("the adoption is noted, creates nothing, and the records still load into it", "Name" in by9["fzN"]["note"] and "CONFLICT-" not in by9["fzN"]["note"] and by9["fzN"]["outcome"] == "clean" and by9["fzN"]["attempt1"] == "adopted"
      and not [x for x in fk9.posts("/fields") if isinstance(x[2], dict) and x[2].get("displayName") == "Name"] and res9["records"]["loaded"] == 2, (by9["fzN"], res9["notes"]))
check("a field clash that is not adopted is still explained", "CONFLICT-status" in by9["fzS"]["note"] and any("CONFLICT-" in n for n in res9["notes"]))
# a record type that already exists keeps the old rule: CONFLICT-Name
dbp9b = os.path.join(tmp, "base9b.db"); shutil.copyfile(dbp9, dbp9b)
c9b = sqlite3.connect(dbp9b); c9b.execute("delete from load_id_map where kind='field' and temp_id='P-F-fzN'"); c9b.commit(); c9b.close()
res9b, _c9b = go(fk9, "tZ", db=dbp9b)
by9b = {f["field_id"]: f for f in res9b["fields"]}
check("on a reused record type the field called Name is not adopted: it is created as CONFLICT-Name", res9b["record_type"]["reused"] and by9b["fzN"]["sent_name"] == "CONFLICT-Name", by9b["fzN"])

# ---- nothing secret anywhere
everything = json.dumps(res, default=sorted) + json.dumps(resy, default=sorted) + fields_html + api_html + csv_text
check("no record value and no token is in a result, a report or the CSV", SECRET not in everything and TOKEN not in everything, [w for w in (SECRET, TOKEN) if w in everything])
dump = "\n".join(dbc.iterdump()) if False else "".join(str(tuple(r)) for t in ("load_id_map", "source_records", "target_mappings", "record_pass_markers") for r in dbc.execute("select * from " + t))
dump6 = "".join(str(tuple(r)) for r in conn6.execute("select * from emergency_field_results"))
check("no record value and no token is in the database rows the run wrote", SECRET not in dump + dump6 and TOKEN not in dump + dump6)
check("the text of a failing record call is withheld from the log (it could echo a value)", all((e["error_text"] or "").find(SECRET) < 0 for e in res4["calls"]) and any(e["phase"] == "records" for e in res4["calls"]))
# ---- report names carry the start to the second; Migration reports reads the new names and the older minute-only ones
import migrationreports as mr
_r = {"started_at": "2026-11-28T14:05:09Z", "base_id": BASE, "table_id": "tX"}
check("the report name carries the run's start to the second", er.stem(_r) == "Git-R-Done_%s_tX_20261128-140509" % BASE and er.links_stem(_r) == "Git-R-Done-links_%s_tX_20261128-140509" % BASE, er.stem(_r))
check("two runs of one table in the same minute get different names", er.stem(_r) != er.stem(dict(_r, started_at="2026-11-28T14:05:41Z")))
_d = tempfile.mkdtemp(prefix="emnames_")
for _name, _typ in ((mr.run_csv_name(BASE, "tNew", "2026-11-28T14:05:09Z"), "text"), (mr.run_csv_name(BASE, "tOld", "2026-11-27T09:30:00Z", seconds=False), "long-text")):
    with open(os.path.join(_d, _name), "w", encoding="utf-8", newline="") as _f:
        _f.write("airtable_field_id,implemented_data_type\r\nfA,%s\r\n" % _typ)
check("the field CSV is found under its new name, and the name matches the report stem", mr.read_run_types(_d, BASE, "tNew", "2026-11-28T14:05:09Z") == {"fA": "text"}
      and mr.run_csv_name(BASE, "tNew", "2026-11-28T14:05:09Z") == er.stem(dict(_r, table_id="tNew")) + "_fields.csv")
check("a field CSV written before the change (minutes only) is still found", mr.read_run_types(_d, BASE, "tOld", "2026-11-27T09:30:00Z") == {"fA": "long-text"})
shutil.rmtree(_d, ignore_errors=True)
shutil.rmtree(tmp, ignore_errors=True)
print("ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
