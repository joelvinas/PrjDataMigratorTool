"""HTTP test of the Emergency mode endpoints (/api/emergency/...) against the running app and a FAKE Workfront served from this script. Fabricated tables and records; a fake
bearer token. Covers the setup answer, the confirmation rules, a Go run end to end (record type, fields, records, the three report files), the report download and its file
name guard, the dev-only rule, and that the token and the record values never appear in a response, a report, the database or the server's log."""
import email, json, os, sys, time, urllib.error, urllib.request
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
B = "http://127.0.0.1:8765"
ok = True
seen = []
def check(n, c, x=""):
    global ok; ok &= bool(c); print(("PASS " if c else "FAIL ") + n, "" if c else str(x)[:500])
def call(method, p, b=None, raw=False):
    req = urllib.request.Request(B + p, method=method, data=None if b is None else json.dumps(b).encode(), headers={"Content-Type": "application/json"} if method == "POST" else {})
    try:
        with urllib.request.urlopen(req) as r: data, code, heads = r.read(), r.status, dict(r.headers)
    except urllib.error.HTTPError as e: data, code, heads = e.read(), e.code, {}
    seen.append(data.decode("utf-8", "replace"))
    return (code, data, heads) if raw else (code, json.loads(data))
post = lambda p, b=None: call("POST", p, b)

import loadtable_fixture as fx
from loadtable_fixture import fake, BASE, TOKEN, DBF
srv = fx.start()
fx.build()
post("/api/db/connect", {"path": DBF})

def poll(secs=30):
    end = time.time() + secs
    while time.time() < end:
        s, r = call("GET", "/api/emergency/status")
        j = r.get("job")
        if j and j["status"] in ("done", "cancelled", "failed"): return j
        time.sleep(0.05)
    return None
def conf(t, ws="wsDev"): return {"table_id": t, "workspace_id": ws}

s, r = call("GET", "/api/emergency/setup?base_id=" + BASE)
check("with no Workfront settings the page is told so plainly", s == 200 and r["configured"] is False and "No Planning stage is configured" in r["problem"] and r["stage"] == "dev" and r["stages"] == [], r)
s, r = post("/api/emergency/start", {"base_id": BASE, "table_id": "tC", "confirm": conf("tC")})
check("a Go with no settings is refused with the reason and no job exists", s == 400 and call("GET", "/api/emergency/status")[1] == {"job": None}, (s, r))

orig = fx.set_config()
try:
    s, r = call("GET", "/api/emergency/setup?base_id=" + BASE)
    check("setup says configured and shows only the dev Workspace ID (no token), with the in-scope tables", s == 200 and r["configured"] and r["workspace_id"] == "wsDev" and r["stage"] == "dev" and TOKEN not in json.dumps(r)
          and "tD" not in [t["table_id"] for t in r["tables"]] and "tC" in [t["table_id"] for t in r["tables"]], r)
    # ---- the Planning stage picker: every stage defined in config.json, dev by default, each with its own Workspace; a real send to production needs the typed phrase
    check("setup offers every stage defined in config.json, in order, with its Workspace ID and the production phrases, and picks dev by default",
          r["stages"] == ["dev", "uat", "production"] and r["stage_info"]["production"]["workspace_id"] == "wsProd" and r["production_phrase"] == "CREATE IN PRODUCTION"
          and r["reset_phrase"] == "DELETE RECORDS IN PRODUCTION", r)
    s, r = call("GET", "/api/emergency/setup?base_id=" + BASE + "&stage=production")
    check("choosing the production stage shows its own Workspace ID", s == 200 and r["configured"] and r["stage"] == "production" and r["workspace_id"] == "wsProd" and TOKEN not in json.dumps(r), r)
    s, r = call("GET", "/api/emergency/setup?base_id=" + BASE + "&stage=PROD")
    check("prod is another name for production (the name the database stores)", s == 200 and r["stage"] == "production" and r["workspace_id"] == "wsProd", r)
    s, r = call("GET", "/api/emergency/setup?base_id=" + BASE + "&stage=test")
    check("test is another name for uat", s == 200 and r["stage"] == "uat" and r["workspace_id"] == "wsMissing", r)
    s, r = call("GET", "/api/emergency/setup?base_id=" + BASE + "&stage=qa")
    check("a stage config.json does not define is not configured, and the page is told which are", s == 200 and not r["configured"] and "qa" in r["problem"] and "dev, uat, production" in r["problem"], r)
    s, r = call("GET", "/api/emergency/formulas?base_id=" + BASE + "&table_id=tC&stage=production")
    check("the pre-check works in the chosen stage's Workspace", s == 200 and r["workspace_id"] == "wsProd", (s, r))
    n0 = len(fake.reqs)
    s, r = post("/api/emergency/start", {"base_id": BASE, "table_id": "tC", "stage": "production", "confirm": conf("tC", "wsProd")})
    check("a Go to production without the typed phrase is refused and sends nothing", s == 400 and "CREATE IN PRODUCTION" in r["error"] and len(fake.reqs) == n0 and call("GET", "/api/emergency/status")[1] == {"job": None}, (s, r))
    s, r = post("/api/emergency/start", {"base_id": BASE, "table_id": "tC", "stage": "production", "production_phrase": "create in production", "confirm": conf("tC", "wsProd")})
    check("the phrase must be exact", s == 400 and len(fake.reqs) == n0, (s, r))
    s, r = post("/api/emergency/start", {"base_id": BASE, "table_id": "tC", "stage": "production", "production_phrase": "CREATE IN PRODUCTION", "confirm": conf("tC")})
    check("a production Go confirmed with the dev Workspace ID is refused (the confirmation must name the chosen stage's Workspace)", s == 400 and "Confirm" in r["error"] and len(fake.reqs) == n0, (s, r))
    s, r = post("/api/emergency/links", {"base_id": BASE, "table_id": "tC", "stage": "production", "send": True, "confirm": conf("tC", "wsProd")})
    check("a links pass to production without the phrase is refused", s == 400 and "CREATE IN PRODUCTION" in r["error"] and len(fake.reqs) == n0, (s, r))
    s, r = post("/api/emergency/reset", {"base_id": BASE, "table_id": "tC", "stage": "production", "send": True, "production_phrase": "CREATE IN PRODUCTION", "confirm": conf("tC", "wsProd")})
    check("a reset in production needs its own phrase, DELETE RECORDS IN PRODUCTION", s == 400 and "DELETE RECORDS IN PRODUCTION" in r["error"] and len(fake.reqs) == n0, (s, r))
    s, r = post("/api/emergency/forget", {"base_id": BASE, "table_id": "tC", "stage": "production", "confirm": conf("tC", "wsProd")})
    check("so does forgetting a table's IDs in production", s == 400 and "DELETE RECORDS IN PRODUCTION" in r["error"], (s, r))
    s, r = post("/api/emergency/reset", {"base_id": BASE, "table_id": "tC", "stage": "production", "send": False})
    check("a reset dry run in production needs no phrase, sends nothing and looks only at the production stage", s == 409 and "PRODUCTION stage" in r["error"] and len(fake.reqs) == n0, (s, r))
    s, r = call("GET", "/api/emergency/setup?base_id=" + BASE)
    # ---- the table list: load order and "already loaded" (rows written straight into the fabricated database, removed again below)
    import sqlite3
    def lm(tid, ws, status, wfid, base=BASE, kind="record_type", env="dev"):
        return ("P-T-%s-%s" % (tid, ws), env, ws, ws, "planning", kind, base, tid, "Name " + tid, wfid, status)
    dbc = sqlite3.connect(DBF)
    dbc.executemany("INSERT INTO dependency_matrix(table_id, table_name, parent_table_ids, load_order_sequence, dependency_depth) VALUES (?,?,?,?,0)",
                    [("tB", "Customers", "[]", 1), ("tC", "Notes", "[]", 2), ("tA", "Orders", "[]", 3)])           # tE has no stored order
    dbc.executemany("INSERT INTO load_id_map(temp_id, environment, workspace_id, workspace_key, system, kind, base_id, table_id, name, workfront_id, status) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    [lm("tB", "wsDev", "created", "rtB"),                      # loaded
                     lm("tA", "wsDev", "pending", None),                       # not created yet
                     lm("tC", "wsOther", "created", "rtC"),                    # created in another Workspace
                     lm("tE", "wsDev", "created", "rtE", base="appOTHER"),     # created for another base
                     lm("tC", "wsDev", "created", "fldC", kind="field")])      # a field is not a record type
    dbc.commit(); dbc.close()
    s, r = call("GET", "/api/emergency/setup?base_id=" + BASE)
    tabs = r["tables"]
    check("the table list comes in load order, except that a table run but needing another pass moves to just after the table its links wait for (tB links to tC, so 1, 2 becomes 2, 1), and a table with no stored order goes last",
          [t["table_id"] for t in tabs] == ["tC", "tB", "tA", "tE"] and [t["load_order"] for t in tabs] == [2, 1, 3, None] and [t["position"] for t in tabs] == [1, 2, 3, 4], [(t["table_id"], t["load_order"], t["position"]) for t in tabs])
    check("each table says whether it is not run yet, done, or needs another pass, why, and which table it waits for", {t["table_id"]: t["state"] for t in tabs} == {"tC": "new", "tB": "again", "tA": "new", "tE": "new"}
          and any("reference field" in x for x in tabs[1]["state_reasons"]) and tabs[1]["waits_on"] == ["Notes"] and tabs[1]["original_position"] == 1, tabs[1])
    check("only a created record type in the dev Workspace for this base counts as loaded", {t["table_id"]: t["loaded"] for t in tabs} == {"tB": True, "tC": False, "tA": False, "tE": False}, tabs)
    dbc = sqlite3.connect(DBF)
    dbc.execute("DELETE FROM load_id_map WHERE temp_id LIKE 'P-T-%'"); dbc.execute("DELETE FROM dependency_matrix"); dbc.commit(); dbc.close()
    s, r = call("GET", "/api/emergency/setup?base_id=" + BASE)
    check("with nothing stored no table is loaded and none has a load order", all(t["loaded"] is False and t["load_order"] is None for t in r["tables"]) and len(r["tables"]) == 4, r["tables"])

    s, r = call("GET", "/api/emergency/formulas?base_id=" + BASE + "&table_id=tC")
    check("the calculated-field pre-check answers with counts and advice, sends nothing and holds no token", s == 200 and r["table_id"] == "tC" and set(r["counts"]) >= {"total", "ready", "waiting", "blocked"}
          and isinstance(r["advice"], list) and TOKEN not in json.dumps(r) and r["workspace_id"] == "wsDev", (s, r))
    check("the pre-check refuses a missing or unknown table", call("GET", "/api/emergency/formulas?base_id=" + BASE + "&table_id=")[0] == 400 and call("GET", "/api/emergency/formulas?base_id=" + BASE + "&table_id=tNOPE")[0] == 404)
    n0 = len(fake.reqs)
    for label, body in (("no confirmation", {}), ("the wrong table", {"confirm": conf("tA")}), ("the wrong Workspace", {"confirm": conf("tC", "wsProd")})):
        s, r = post("/api/emergency/start", dict({"base_id": BASE, "table_id": "tC"}, **body))
        check("a Go with %s is refused and sends nothing" % label, s == 400 and len(fake.reqs) == n0 and "Confirm" in r["error"], (s, r))
    s, r = post("/api/emergency/start", {"base_id": BASE, "table_id": "tD", "confirm": conf("tD")})
    check("a table that is out of scope is refused", s == 404 and len(fake.reqs) == n0, (s, r))
    s, r = post("/api/emergency/start", {"base_id": BASE, "table_id": "bad id!", "confirm": conf("tC")})
    check("a malformed table ID is refused", s == 400, (s, r))

    s, r = post("/api/emergency/start", {"base_id": BASE, "table_id": "tC", "confirm": conf("tC")})
    j = poll()
    check("a confirmed Go runs to the end in the dev Workspace", s == 200 and j and j["status"] == "done" and j["workspace_id"] == "wsDev", (s, r, j))
    res = j["result"]
    check("the result holds the counts the page shows and the three file names", res["counts"]["clean"] == 1 and res["counts"]["records_loaded"] == 2 and res["counts"]["records_failed"] == 0 and sorted(res["files"]) == ["apilog", "csv", "fields"], res)
    check("the record type and the field were created with the Airtable names, nothing else was sent but the records", len(fake.posts("/record-types")) == 1 and fake.made("Notes") and fake.made("Note Text"), fake.reqs)
    check("the call count and the workspace stay in the result; the calls themselves are only in the reports", res["call_count"] >= 3 and "calls" not in res)
    folder = os.path.join("out", "emergency")
    check("the three files are in out/emergency with the same stem", all(os.path.isfile(os.path.join(folder, f)) for f in res["files"].values()) and len({f.rsplit("_", 1)[0] for f in res["files"].values()}) == 1, res["files"])
    for kind, ctype in (("fields", "application/x-mimearchive"), ("apilog", "application/x-mimearchive"), ("csv", "text/csv")):
        s, data, heads = call("GET", "/api/emergency/report?file=" + res["files"][kind], raw=True)
        check("the %s file downloads by name" % kind, s == 200 and heads.get("Content-Type", "").startswith(ctype) and len(data) > 100, (s, heads))
    for bad in ("../config.json", "..%5Cconfig.json", "config.json", "x.txt", "nosuchfile_fields.csv", ""):
        s, r = call("GET", "/api/emergency/report?file=" + bad)
        check("a report request for %r is refused" % bad, s == 404, (s, r))
    s, r = post("/api/emergency/cancel", {})
    check("cancel with nothing running says so", s == 400 and "No Git-R-Done run" in r["error"], r)

    # a second Go reuses everything
    rts, flds, bulks = len(fake.posts("/record-types")), len(fake.posts("/fields")), len(fake.posts("/records/bulk"))
    s, r = post("/api/emergency/start", {"base_id": BASE, "table_id": "tC", "confirm": conf("tC")})
    j2 = poll()
    check("a second Go creates no second record type or field and sends no record again", j2["status"] == "done" and len(fake.posts("/record-types")) == rts and len(fake.posts("/fields")) == flds
          and len(fake.posts("/records/bulk")) == bulks and j2["result"]["counts"]["records_already_loaded"] == 2, (j2["status"], j2.get("error"), j2["result"]["counts"] if j2["result"] else None))

    # ---- the links pass (second visit): the list, the confirmation, a dry run that sends nothing, a real run with its two reports
    s, r = call("GET", "/api/emergency/revisit?base_id=" + BASE + "&table_id=tC")
    check("the second-visit list answers for a loaded table with its link fields, what it waits on and plain advice, and holds no token", s == 200 and r["table_id"] == "tC" and r["in_planning"] is True
          and isinstance(r["link_fields"], list) and isinstance(r["held_back"], list) and isinstance(r["advice"], list) and TOKEN not in json.dumps(r), (s, r))
    check("the list refuses a missing or unknown table", call("GET", "/api/emergency/revisit?base_id=" + BASE + "&table_id=")[0] == 400 and call("GET", "/api/emergency/revisit?base_id=" + BASE + "&table_id=tNOPE")[0] == 404)
    n0 = len(fake.reqs)
    for label, body in (("no confirmation", {"send": True}), ("the wrong table", {"send": True, "confirm": conf("tA")}), ("the wrong Workspace", {"send": True, "confirm": conf("tC", "wsProd")})):
        s, r = post("/api/emergency/links", dict({"base_id": BASE, "table_id": "tC"}, **body))
        check("a links run with %s is refused and sends nothing" % label, s == 400 and "Confirm" in r["error"] and len(fake.reqs) == n0, (s, r))
    s, r = post("/api/emergency/links", {"base_id": BASE, "table_id": "tD", "send": False})
    check("a links run on a table that is out of scope is refused", s == 404 and len(fake.reqs) == n0, (s, r))
    s, r = post("/api/emergency/links", {"base_id": BASE, "table_id": "tB", "send": False})
    check("a links run on a table that is not in Planning yet is refused and says to run Go first", s == 409 and "Run it with Go first" in r["error"] and len(fake.reqs) == n0, (s, r))
    s, r = post("/api/emergency/links", {"base_id": BASE, "table_id": "tC", "send": False})
    jl = poll()
    check("a dry run answers with counts and sends nothing, and writes no report", s == 200 and r["dry_run"] and jl and jl["status"] == "done" and jl["kind"] == "links" and jl["dry_run"] and jl["result"]["dry_run"]
          and jl["result"]["files"] is None and len(fake.reqs) == n0 and TOKEN not in json.dumps(jl), (s, r, jl))
    s, r = post("/api/emergency/links", {"base_id": BASE, "table_id": "tC", "send": True, "confirm": conf("tC")})
    jl2 = poll()
    check("a confirmed links run finishes as a links job, with the counts the page shows", s == 200 and jl2 and jl2["status"] == "done" and jl2["kind"] == "links" and not jl2["dry_run"]
          and set(jl2["result"]["counts"]) >= {"links_set", "links_waiting", "records_failed", "reference_created"}, (s, r, jl2))
    lf = jl2["result"]["files"]
    check("the two links reports are written and download by plain name", sorted(lf) == ["apilog", "links"] and all(os.path.isfile(os.path.join("out", "emergency", f)) for f in lf.values())
          and call("GET", "/api/emergency/report?file=" + lf["links"], raw=True)[0] == 200 and call("GET", "/api/emergency/report?file=" + lf["apilog"], raw=True)[0] == 200, lf)
    s, r = call("GET", "/api/emergency/status")
    check("the status carries the kind of the last job", r["job"]["kind"] == "links")

    # ---- flush the table's records: the record type and fields stay, the records go, Go loads them again
    def fbody(send, **k): return dict({"base_id": BASE, "table_id": "tC", "send": send}, **k)
    n0 = len(fake.reqs)
    s, r = post("/api/emergency/flush", fbody(False))
    check("the flush preview gives this tool's counts and the record type, and sends nothing", s == 200 and r["dry_run"] and r["before"]["mapped"] == 2 and r["record_type"] and r.get("wipe") is None
          and len(fake.reqs) == n0 and TOKEN not in json.dumps(r), (s, r))
    rt_c = r["record_type"]
    for label, body in (("no confirmation", {}), ("the wrong Workspace", {"confirm": conf("tC", "wsProd")})):
        s, r = post("/api/emergency/flush", fbody(True, **body))
        check("a flush with %s is refused and sends nothing" % label, s == 400 and "Confirm" in r["error"] and len(fake.reqs) == n0, (s, r))
    s, r = post("/api/emergency/flush", fbody(True, stage="production", production_phrase="CREATE IN PRODUCTION", confirm=conf("tC", "wsProd")))
    check("a flush in production needs DELETE RECORDS IN PRODUCTION", s == 400 and "DELETE RECORDS IN PRODUCTION" in r["error"] and len(fake.reqs) == n0, (s, r))
    fields_c = list(fake.rtfields[rt_c])
    s, r = post("/api/emergency/flush", fbody(True, confirm=conf("tC")))
    jf = poll()
    check("the flush runs as a job: the records are deleted, the record type and fields stay, the map is forgotten", s == 200 and r["started"] and jf and jf["kind"] == "flush" and jf["status"] == "done"
          and jf["result"]["wipe"]["deleted"] == 2 and jf["result"]["cleared"]["mappings"] == 2 and fake.store.get(rt_c) == [] and fake.rtfields[rt_c] == fields_c and rt_c not in fake.rt_deleted
          and TOKEN not in json.dumps(jf), (s, r, jf))
    rts, flds = len(fake.posts("/record-types")), len(fake.posts("/fields"))
    s, r = post("/api/emergency/start", {"base_id": BASE, "table_id": "tC", "confirm": conf("tC")})
    jg = poll()
    check("Go after a flush loads the records again into the same record type, creating no record type or field", jg["status"] == "done" and jg["result"]["counts"]["records_loaded"] == 2
          and len(fake.posts("/record-types")) == rts and len(fake.posts("/fields")) == flds and len(fake.store.get(rt_c)) == 2, (jg["status"], jg.get("error"), jg["result"] and jg["result"]["counts"]))

    # ---- reset the table and try again (not gated by the Load a table steps)
    def rbody(send, **k): return dict({"base_id": BASE, "table_id": "tC", "send": send}, **k)
    n0 = len(fake.reqs)
    s, r = post("/api/emergency/reset", rbody(False))
    check("the reset preview gives this tool's own counts (the record type, AirtableRecordId and the field, the record IDs) and sends nothing", s == 200 and r["dry_run"] and r["before"]["map_total"] == 3 and r["before"]["mapped_records"] == 2 and r["before"]["record_type"]
          and r["attempt"] is None and r["cleared"] is None and r["workspace_id"] == "wsDev" and len(fake.reqs) == n0 and TOKEN not in json.dumps(r), (s, r))
    for label, body in (("no confirmation", {}), ("the wrong table", {"confirm": conf("tA")}), ("the wrong Workspace", {"confirm": conf("tC", "wsProd")})):
        s, r = post("/api/emergency/reset", rbody(True, **body))
        check("a reset with %s is refused and sends nothing" % label, s == 400 and "Confirm" in r["error"] and len(fake.reqs) == n0, (s, r))
    s, r = post("/api/emergency/forget", rbody(True))
    check("forgetting the IDs needs the same confirmation", s == 400 and "Confirm" in r["error"] and len(fake.reqs) == n0, (s, r))
    fake.rt_refuse = 403
    s, r = post("/api/emergency/reset", rbody(True, confirm=conf("tC")))
    check("when Workfront refuses the record type delete the answer says why, with no token, and nothing is forgotten", s == 200 and r["attempt"]["deleted"] is False and r["attempt"]["status"] == 403 and "RECORD_TYPE_IN_HIERARCHY" in r["attempt"]["reason"]
          and r["cleared"] is None and TOKEN not in json.dumps(r) and post("/api/emergency/reset", rbody(False))[1]["before"]["map_total"] == 3, (s, r))
    n1 = len(fake.reqs)
    s, r = post("/api/emergency/forget", rbody(True, confirm=conf("tC")))
    check("forgetting anyway clears the dev map without calling Workfront", s == 200 and r["cleared"]["load_id_map"] == 3 and r["cleared"]["mappings"] == 2 and len(fake.reqs) == n1, (s, r))
    s, r = post("/api/emergency/reset", rbody(False))
    check("with nothing held for the table the reset says so", s == 409 and "nothing to reset" in r["error"], (s, r))
    fake.rt_refuse = None
    rts, bulks = len(fake.posts("/record-types")), len(fake.posts("/records/bulk"))
    s, r = post("/api/emergency/start", {"base_id": BASE, "table_id": "tC", "confirm": conf("tC")})
    j3 = poll()
    check("Go after a reset builds the table again from scratch: a new record type, and every record is sent again", j3["status"] == "done" and len(fake.posts("/record-types")) == rts + 1 and len(fake.posts("/records/bulk")) > bulks
          and j3["result"]["counts"]["records_loaded"] == 2 and j3["result"]["counts"]["records_already_loaded"] == 0, (j3["status"], j3.get("error"), j3["result"]["counts"] if j3["result"] else None))
    s, r = post("/api/emergency/reset", rbody(True, confirm=conf("tC")))
    check("when Workfront deletes the record type the same call forgets the map", s == 200 and r["attempt"] == {"deleted": True, "already_gone": False} and len(fake.rt_deleted) == 1 and r["cleared"]["load_id_map"] == 3 and r["cleared"]["mappings"] == 2, (s, r))
    rts = len(fake.posts("/record-types"))
    s, r = post("/api/emergency/start", {"base_id": BASE, "table_id": "tC", "confirm": conf("tC")})
    j4 = poll()
    check("and Go works again straight after (create, reset, try again)", j4["status"] == "done" and len(fake.posts("/record-types")) == rts + 1 and j4["result"]["counts"]["records_loaded"] == 2, (j4["status"], j4.get("error")))

    # ---- a Go in another stage goes to that stage's Workspace and is recorded under it
    s, r = post("/api/emergency/start", {"base_id": BASE, "table_id": "tC", "stage": "prod", "production_phrase": "CREATE IN PRODUCTION", "confirm": conf("tC", "wsProd")})
    jp = poll()
    check("a Go to production with the phrase runs in the production Workspace", s == 200 and jp and jp["status"] == "done" and jp["stage"] == "production" and jp["workspace_id"] == "wsProd"
          and fake.posts("/v2/workspaces/wsProd/record-types"), (s, jp and (jp["status"], jp.get("error"))))
    s, r = call("GET", "/api/emergency/setup?base_id=" + BASE + "&stage=production")
    check("the table shows as loaded in the production stage", {t["table_id"]: t["loaded"] for t in r["tables"]}.get("tC") is True, r["tables"])

    # ---- failed records: the list after a Go, one record sent alone, then one field at a time
    post("/api/emergency/reset", rbody(True, confirm=conf("tC")))
    fake.poison = "note 2"
    post("/api/emergency/start", {"base_id": BASE, "table_id": "tC", "confirm": conf("tC")})
    j5 = poll()
    check("a record Planning refuses in a 207 is counted as failed and the other loads", j5["result"]["counts"]["records_failed"] == 1 and j5["result"]["counts"]["records_loaded"] == 1, j5["result"] and j5["result"]["counts"])
    s, r = call("GET", "/api/emergency/failures?base_id=" + BASE + "&table_id=tC")
    def answered(j):
        """The server responses report of a job, decoded. Read from disk: it is the one report allowed to hold values, so it stays out of the no-value checks below."""
        raw = open(os.path.join(folder, j["responses_file"]), "rb").read()
        return "".join(p.get_payload(decode=True).decode("utf-8") for p in email.message_from_bytes(raw).walk() if not p.is_multipart())
    rep = answered(j5) if j5.get("responses_file") else ""
    check("the Go writes a server responses report with Planning's own words and the refused record", j5.get("responses_file", "").startswith("Git-R-Done-responses_") and "SECRETVALUE" in rep and "Refused: record recC2" in rep
          and "INVALID_DATA" in rep and "Note Text" in rep and TOKEN not in rep, (j5.get("responses_file"), j5.get("responses_problem"), rep[:300]))
    check("none of those words are in what the page is sent", "SECRETVALUE" not in json.dumps(j5), "value in the status answer")
    check("the failed record is listed and can be picked", s == 200 and r["allowed"] and [(x["record_id"], x["status"], x["selectable"]) for x in r["records"]] == [("recC2", "refused", True)] and "INVALID_DATA" in r["records"][0]["reason"], r)
    def dbody(mode, **k): return dict({"base_id": BASE, "table_id": "tC", "mode": mode, "record_id": "recC2", "actor_name": "Pat Example", "actor_initials": "PE", "confirm": conf("tC")}, **k)
    n0 = len(fake.reqs)
    for label, body in (("no name", dbody("alone", actor_name="")), ("no confirmation", dbody("alone", confirm=None)), ("production", dbody("alone", stage="production", confirm=conf("tC", "wsProd"))),
                        ("an unknown record", dbody("alone", record_id="recC1")), ("no mode", dbody("both"))):
        s, r = post("/api/emergency/diagnose", body)
        check("a diagnosis with %s is refused and sends nothing" % label, s >= 400 and len(fake.reqs) == n0, (s, r))
    s, r = post("/api/emergency/diagnose", dbody("alone"))
    j6 = poll()
    check("sending the record alone sends one record and says it was refused", s == 200 and j6["kind"] == "diagnose" and j6["status"] == "done" and j6["result"]["status"] == "refused" and len(fake.reqs) == n0 + 1 and len(fake.reqs[-1][2]) == 1, (s, r, j6))
    check("sending alone writes its own server responses report", j6.get("responses_file") not in (None, j5.get("responses_file")) or "SECRETVALUE" in answered(j6), j6.get("responses_file"))
    time.sleep(1.1)                                             # the report name carries the second the job started
    s, r = post("/api/emergency/diagnose", dbody("fields"))
    j7 = poll()
    rep = answered(j7) if j7.get("responses_file") else ""
    check("one field at a time shows the full answer for the refused field, naming it", "Field set: Note Text" in rep and "SECRETVALUE" in rep and "HTTP 400" in rep and TOKEN not in rep, rep[:400])
    check("one field at a time keeps the record and names the refused field", s == 200 and j7["status"] == "done" and j7["result"]["status"] == "loaded_with_gaps"
          and [(f["field_name"], f["outcome"]) for f in j7["result"]["fields"]] == [("Note Text", "refused")], (s, r, j7))
    check("its report is written and downloads by name", call("GET", "/api/emergency/report?file=" + j7["result"]["files"]["report"], raw=True)[0] == 200, j7["result"]["files"])
    s, r = call("GET", "/api/emergency/failures?base_id=" + BASE + "&table_id=tC")
    check("the record can no longer be picked", r["records"][0]["status"] == "loaded_with_gaps" and not r["records"][0]["selectable"] and post("/api/emergency/diagnose", dbody("fields"))[0] == 409, r)
    bulks = len(fake.posts("/records/bulk"))
    post("/api/emergency/start", {"base_id": BASE, "table_id": "tC", "confirm": conf("tC")})
    j8 = poll()
    check("the next Go does not send the diagnosed record again", j8["result"]["counts"]["records_already_loaded"] == 2 and len(fake.posts("/records/bulk")) == bulks, j8["result"]["counts"])
    check("a Go with nothing refused writes no server responses report", j8["responses_file"] is None and j8["responses_problem"] is None, j8)
    fake.poison = None

    text = "\n".join(seen) + "".join(open(os.path.join(folder, f), encoding="utf-8", errors="replace").read() for f in os.listdir(folder) if not f.startswith("Git-R-Done-responses_"))
    check("the Workfront token is in no response and no report", TOKEN not in text and fake.bad_auth == 0)
    check("no record value is in any response or report", "SECRETVALUE" not in text)
    s, log = call("GET", "/api/calllog")
    check("the API call log holds neither the token nor a record value", TOKEN not in json.dumps(log) and "SECRETVALUE" not in json.dumps(log))
    check("the database holds neither", TOKEN.encode() not in open(DBF, "rb").read() and b"SECRETVALUE" not in open(DBF, "rb").read())
    slog = open("server.log", encoding="utf-8", errors="replace").read() if os.path.exists("server.log") else ""
    check("the server's own log holds neither", TOKEN not in slog and "SECRETVALUE" not in slog)
    s, page = call("GET", "/emergency", raw=True)[0:2]
    check("the page is served, and the navigation lists it with the siren", s == 200 and b"Git-R-Done" in page and "\\u{1F6A8}" in open(os.path.join("web", "js", "common.js"), encoding="utf-8").read())
finally:
    open("config.json", "w", encoding="utf-8").write(orig)
    srv.shutdown()
sys.exit(0 if ok else 1)
