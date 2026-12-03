"""A fake Planning and a fabricated base for the Run everything (orchestrator) tests. Fabricated names and values only; a fake token; no network.

The base: Alpha links to Beta and Beta back to Alpha (a cycle), Alpha links to itself (a self-link), Alpha, Beta and Gamma link to Hub (a hub table). build(..., hard=True) adds what
cannot finish: Gamma also links to Outside (an out-of-scope table), Delta has an undecided link pair and a record type already full of reference fields, Beta has a field Planning
refuses in every type, and Zeta's record links to a Hub record that loads and to one that is in no saved file (one link can be set, the other waits for ever: the record stays
partial). Every record value holds SECRET, so a leak check can look for it."""
import io, json, os, sqlite3, sys, urllib.error

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "src"))
import linkdirections as ld  # noqa: E402

TOKEN = "fakePLANtoken0123456789orch"
BASE = "appOrch00001"
SECRET = "SECRETVALUE"


class Resp(object):
    def __init__(self, status, body, headers=None):
        self.status, self._b, self.headers = status, json.dumps(body).encode(), headers or {}

    def read(self):
        return self._b

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class Fake(object):
    """A fake Planning. Knobs: refuse_names (field display names refused with a 400 in every type), extra_refs {record type name: n reference fields it already has},
    fail_records {record type name: [statuses to answer the next bulk record creates with, or "unmatched" for a reply with no results list]}, fail_links {record type name: [statuses for the next bulk link updates]}."""
    def __init__(self):
        self.reqs, self.n, self.r = [], 0, 0
        self.fields, self.types, self.primary, self.records, self.links = {}, {}, {}, {}, {}
        self.refuse_names, self.extra_refs, self.fail_records, self.fail_links = set(), {}, {}, {}

    def _err(self, full, status, code):
        raise urllib.error.HTTPError(full, status, "bad", {"X-Request-Id": "req-%d" % self.n}, io.BytesIO(json.dumps({"code": code, "message": SECRET + " echoed"}).encode()))

    def open(self, req, timeout=None):
        body = json.loads(req.data) if req.data else None
        m, full = req.get_method(), req.full_url
        self.reqs.append((m, full, body))
        u = full.split("?")[0]
        self.n += 1
        if m == "GET" and "/v2/workspaces/" in u:
            return Resp(200, {"id": u.rsplit("/", 1)[1], "name": "Fake Workspace"})
        if m == "POST" and u.endswith("/record-types"):
            rid = "RT%d" % self.n
            name = body["displayName"]
            self.types[rid] = name
            self.fields[rid] = [{"id": "DEF%d_%d" % (self.n, i), "displayName": d, "type": "text"} for i, d in enumerate(["Name", "Description", "Start Date", "End Date", "Status"])]
            self.primary[rid] = "DEF%d_0" % self.n
            self.records[rid] = []
            return Resp(201, {"id": rid, "displayName": name})
        if m == "GET" and u.endswith("/records") and "/record-types/" in u:
            rt = u.split("/record-types/")[1].split("/")[0]
            q = dict(x.split("=") for x in full.split("?")[1].split("&")) if "?" in full else {}
            page, size = int(q.get("page", 0)), int(q.get("size", 100))
            ids = sorted(self.records.get(rt, []))
            return Resp(200, {"content": [{"id": i} for i in ids[page * size:(page + 1) * size]], "totalElements": len(ids)})
        if m == "GET" and "/record-types/" in u and not u.endswith("/fields"):
            rid = u.split("/record-types/")[1]
            return Resp(200, {"id": rid, "displayName": self.types[rid], "primaryFieldId": self.primary[rid], "primaryWorkspaceId": "wsDev"})
        if m == "GET" and "/v2/permissions/fields/" in u:
            return Resp(200, {"canView": True, "canEdit": True, "canDelete": True, "canAdd": True})
        if m == "PATCH" and u.endswith("/records/bulk"):
            rt = u.split("/record-types/")[1].split("/")[0]
            queue = self.fail_links.get(self.types.get(rt), [])
            if queue:
                st = queue.pop(0)
                self._err(full, st, "WRITE_CONFLICT" if st == 409 else "SERVER_ERROR")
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
            for rid in self.fields:
                self.fields[rid] = [f for f in self.fields[rid] if f["id"] != fid]
            return Resp(204, {})
        if m == "POST" and u.endswith("/fields"):
            rt = u.split("/record-types/")[1].split("/")[0]
            name = body["displayName"]
            if name != "AirtableRecordId" and self.extra_refs.get(self.types.get(rt)) and not any(f["id"].startswith("XREF") for f in self.fields.get(rt, [])):
                # the reference fields a person added by hand, there once the record type is prepared (so the preparatory step does not delete them)
                self.fields[rt] += [{"id": "XREF%s_%d" % (rt, i), "displayName": "Old ref %d" % i, "type": "reference"} for i in range(self.extra_refs[self.types[rt]])]
            if name in self.refuse_names or (name.startswith("PRE-") and name[4:] in self.refuse_names):
                self._err(full, 400, "INVALID_FIELD_VALUE")
            if body["type"] in ("formula", "lookup"):
                self._err(full, 400, "INVALID_FIELD_TYPE")
            row = {"id": "FLD%d" % self.n, "displayName": name, "type": body["type"], "options": []}
            if body["type"] == "reference":
                row["referenceOptions"] = body.get("referenceOptions")
            self.fields.setdefault(rt, []).append(row)
            return Resp(201, row)
        if m == "GET" and u.endswith("/fields"):
            rt = u.split("/record-types/")[1].split("/")[0]
            return Resp(200, {"content": self.fields.get(rt, []), "cursor": {"hasMore": False}})
        if m == "POST" and u.endswith("/records/bulk"):
            rt = u.split("/record-types/")[1].split("/")[0]
            queue = self.fail_records.get(self.types.get(rt), [])
            if queue:
                st = queue.pop(0)
                if st == "unmatched":
                    return Resp(201, {})
                self._err(full, st, "WRITE_CONFLICT" if st == 409 else "SERVER_ERROR")
            out = []
            for i, _ in enumerate(body):
                self.r += 1
                rid = "REC%04d" % self.r
                out.append({"requestIndex": i, "id": rid})
                self.records.setdefault(rt, []).append(rid)
            return Resp(201, {"status": "success", "total": len(out), "results": out})
        return Resp(404, {})

    def deletes(self):
        return [x for x in self.reqs if x[0] == "DELETE"]

    def link_patches(self):
        return [x for x in self.reqs if x[0] == "PATCH" and x[1].split("?")[0].endswith("/records/bulk")]


TABLES = (("tAlp", "Alpha"), ("tBet", "Beta"), ("tGam", "Gamma"), ("tHub", "Hub"))
HARD_TABLES = (("tDel", "Delta"), ("tZet", "Zeta"), ("tOut", "Outside"))


def build(dbp, extract, order=None, hard=False, decide=True, merged=False):
    """Make the fabricated base in a new database `dbp` (from the schema library) with saved record files under `extract`. `order` sets the saved load order (table IDs).
    `merged` gives Gamma a second link to Hub that a consolidation group merges into Gamma Hub (the links pass never makes it, so it must not keep Gamma from done)."""
    c = sqlite3.connect(dbp)
    c.row_factory = sqlite3.Row
    c.executescript(open(os.path.join(ROOT, "sql", "DatabaseSchemaLibrary.sql"), encoding="utf-8").read())
    tables = TABLES + (HARD_TABLES if hard else ())
    names = dict(tables)
    for tid, nm in tables:
        c.execute("insert into airtable_tables(table_id, base_id, table_name, primary_field_id) values (?,?,?,?)", (tid, BASE, nm, "f%sName" % tid[1:]))

    def fld(tid, fid, name, typ, rows, **kw):
        cols = dict(base_id=BASE, table_id=tid, table_name=names[tid], field_id=fid, field_name=name, data_type=typ, row_count=rows, null_count=0, updated_at="2026-01-01 10:00:00.000000", **kw)
        c.execute("insert into airtable_fields(%s) values (%s)" % (",".join(cols), ",".join("?" * len(cols))), list(cols.values()))

    def link(tid, fid, name, target, inverse=None, rows=2):
        fld(tid, fid, name, "multipleRecordLinks", rows, linked_table_id=target, inverse_link_field_id=inverse, prefers_single_record_link=0)
    for tid, nm in tables:
        fld(tid, "f%sName" % tid[1:], nm + " Name", "singleLineText", 2, is_primary_field=1)
    link("tAlp", "fAlpBet", "To Beta", "tBet", "fBetAlp")
    link("tBet", "fBetAlp", "To Alpha", "tAlp", "fAlpBet")
    link("tAlp", "fAlpSelf", "Parent Alpha", "tAlp")
    link("tAlp", "fAlpHub", "Alpha Hub", "tHub")
    link("tBet", "fBetHub", "Beta Hub", "tHub")
    link("tGam", "fGamHub", "Gamma Hub", "tHub", rows=1)
    fld("tAlp", "fAlpLook", "Hub Names", "multipleLookupValues", 2, source_link_field_id="fAlpHub", source_field_id="fHubName", result_type="singleLineText")
    if hard:
        fld("tBet", "fBetBad", "Bad Field", "singleLineText", 2)
        link("tGam", "fGamOut", "Gamma Outside", "tOut", rows=1)
        link("tDel", "fDelHub", "Delta Hub", "tHub", "fHubDel", rows=1)
        link("tHub", "fHubDel", "Hub Delta", "tDel", "fDelHub")
        link("tDel", "fDelAlp", "Delta Alpha", "tAlp", rows=1)
        link("tZet", "fZetHub", "Zeta Hub", "tHub", rows=1)
        c.execute("insert into table_scope(base_id, table_id, decision, decided_by, reason) values (?,?,?,?,?)", (BASE, "tOut", "out", "T", "test: out of scope"))
    if merged:
        link("tGam", "fGamHub2", "Gamma Hub Again", "tHub", rows=1)
        c.execute("insert into field_groups(group_id, base_id, table_id, survivor_field_id, conflict_rule, reason, decided_by) values (1,?,?,?,?,?,?)", (BASE, "tGam", "fGamHub", "review", "test: one link twice", "T"))
        c.executemany("insert into field_group_members(group_id, field_id, member_order) values (1,?,?)", [("fGamHub", 0), ("fGamHub2", 1)])
    if order:
        for n, tid in enumerate(order, 1):
            c.execute("insert into dependency_matrix(table_id, table_name, parent_table_ids, load_order_sequence, dependency_depth) values (?,?,?,?,?)", (tid, names[tid], "", n, 0))
    c.commit()
    ld.sync(c, [r for r in c.execute("select * from airtable_fields")])
    c.commit()
    if decide:
        for fid in ("fAlpBet", "fAlpHub", "fBetHub", "fGamHub") + (("fGamOut", "fDelAlp", "fZetHub") if hard else ()):
            ld.decide(c, "T", fid, "many_to_many" if fid == "fAlpBet" else "many_to_one", "automatic" if fid == "fAlpBet" else None, "test")
        c.commit()
    c.close()
    os.makedirs(os.path.join(extract, BASE), exist_ok=True)

    def save(tid, recs):
        with open(os.path.join(extract, BASE, tid + ".json"), "w") as f:
            json.dump({"format": "airtable-table-extract/1", "base_id": BASE, "table_id": tid, "table_name": names[tid], "records": recs}, f)
    v = lambda s: SECRET + " " + s
    save("tAlp", [{"id": "recA1", "fields": {"fAlpName": v("a1"), "fAlpBet": ["recB1"], "fAlpSelf": ["recA2"], "fAlpHub": ["recH1"], "fAlpLook": [v("h1")]}},
                  {"id": "recA2", "fields": {"fAlpName": v("a2"), "fAlpBet": ["recB2"], "fAlpHub": ["recH1"]}}])
    save("tBet", [{"id": "recB1", "fields": {"fBetName": v("b1"), "fBetAlp": ["recA1"], "fBetHub": ["recH2"], "fBetBad": v("x")}},
                  {"id": "recB2", "fields": {"fBetName": v("b2"), "fBetAlp": ["recA2"], "fBetBad": v("y")}}])
    save("tGam", [{"id": "recG1", "fields": dict({"fGamName": v("g1"), "fGamHub": ["recH1", "recH2"]}, **({"fGamOut": ["recO1"]} if hard else {}), **({"fGamHub2": ["recH2"]} if merged else {}))}])
    save("tHub", [{"id": "recH1", "fields": dict({"fHubName": v("h1")}, **({"fHubDel": ["recD1"]} if hard else {}))}, {"id": "recH2", "fields": {"fHubName": v("h2")}}])
    if hard:
        save("tDel", [{"id": "recD1", "fields": {"fDelName": v("d1"), "fDelHub": ["recH1"], "fDelAlp": ["recA1"]}}])
        save("tZet", [{"id": "recZ1", "fields": {"fZetName": v("z1"), "fZetHub": ["recH2", "recH9"]}}])          # recH9 is in no saved file: the record stays partial for ever
        save("tOut", [{"id": "recO1", "fields": {"fOutName": v("o1")}}])


def config(path, stage="dev"):
    with open(path, "w") as f:
        json.dump({"token": "patFAKEairtable.0000000000000000000000orch", "workfront": {"planning": {
            "dev": {"base_url": "https://acme.my.workfront.com", "bearer_token": TOKEN, "workspace_id": "wsDev", "record_batch_size": 50},
            "uat": {"base_url": "https://acme.my.workfront.com", "bearer_token": TOKEN + "u", "workspace_id": "wsUat"},
            "prod": {"base_url": "https://acme.my.workfront.com", "bearer_token": TOKEN + "p", "workspace_id": "wsProd"}}}}, f)
