"""HTTP test of Prune stale fields (/api/prune/...) against the running app and a FAKE Workfront served from this script (loadtable_fixture). Fabricated tables and records; a fake
bearer token. Covers: setup says whether the ledger exists and refuses production; the Workspace proof; the audit sends GETs only and proposes the reference field to a table set out
of scope after it was built; Run is refused without the ledger, without a name and initials, without the sign-off tick, with a wrong Workspace ID, with a kept field that has no reason,
and on production; a run deletes only the approved field, runs as a Git-R-Done job that Go and a second run cannot start beside, writes the report (served by plain name only); an audit
is used once; no token or record value in any response, report or the server's log."""
import json, os, sqlite3, sys, time, urllib.error, urllib.request
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
B = "http://127.0.0.1:8765"
ok = True
seen = []
def check(n, c, x=""):
    global ok; ok &= bool(c); print(("PASS " if c else "FAIL ") + n, "" if c else str(x)[:600])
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
post("/api/db/connect", {"path": DBF})   # the fixture database lacks 032 and 033: this test starts without them
_d = sqlite3.connect(DBF)
for _t in ("prune_items", "prune_events", "prune_runs"): _d.execute("drop table if exists " + _t)
_d.commit(); _d.close()


def poll(secs=30):
    end = time.time() + secs
    while time.time() < end:
        j = call("GET", "/api/emergency/status")[1].get("job")
        if j and j["status"] in ("done", "cancelled", "failed"): return j
        time.sleep(0.05)
    return None
conf = lambda t: {"table_id": t, "workspace_id": "wsDev"}
ACTOR = {"actor_name": "Test Person", "actor_initials": "TP"}

orig = fx.set_config()
try:
    # ---- the base: Customers and Orders loaded, the Orders link to Customers made; then Customers is set out of scope
    for t in ("tB", "tA"):
        post("/api/emergency/start", {"base_id": BASE, "table_id": t, "confirm": conf(t)}); poll()
    s, r = post("/api/emergency/links", {"base_id": BASE, "table_id": "tA", "send": True, "confirm": conf("tA")}); j = poll()
    db = sqlite3.connect(DBF)
    ref = db.execute("select workfront_id from load_id_map where temp_id='P-F-fA4' and status='created'").fetchone()
    check("setup: the Orders reference field to Customers was made", ref is not None and j and j["status"] == "done", j)
    db.execute("update table_scope set decision='out', decided_by='JV', reason='fabricated: customers retired' where table_id='tB'"); db.commit(); db.close()

    s, r = call("GET", "/api/prune/setup?base_id=" + BASE)
    check("setup: dev may prune; the ledger is missing and the page is told why", s == 200 and r["stage"] == "dev" and r["stage_refused"] is None and r["ledger_ready"] is False
          and "migration 032" in r["ledger_note"] and TOKEN not in json.dumps(r), r)
    s, r = call("GET", "/api/prune/setup?base_id=" + BASE + "&stage=production")
    check("setup refuses production in plain words", r["stage_refused"] and "production" in r["stage_refused"], r)
    s, r = post("/api/prune/audit", {"base_id": BASE, "stage": "production"})
    check("an audit on production is refused", s == 400 and "production" in r["error"], (s, r))
    s, r = post("/api/prune/workspace", {"stage": "dev"})
    check("the Workspace proof reads the Workspace once", s == 200 and r["ok"] and r["name"] == "Rehearsal Workspace", r)

    n0 = len(fake.reqs)
    s, a = post("/api/prune/audit", {"base_id": BASE, "stage": "dev"})
    sent = fake.reqs[n0:]
    check("the audit sends GETs only", s == 200 and sent and all(m == "GET" for m, _p, _b in sent), [(m, p) for m, p, _b in sent if m != "GET"])
    check("the audit proposes the Orders link to the out table, with the decision it traces to", [c["source_field_id"] for c in a.get("candidates", [])] == ["fA4"]
          and "[Customers] (tB) is out of scope (decided by JV" in a["candidates"][0]["rationale_text_default"] and a["candidates"][0]["is_reference"], a)
    check("the Customers record type remains and is named, not offered for deletion", [x["table_id"] for x in a["record_types_remaining"]] == ["tB"], a.get("record_types_remaining"))
    check("without the ledger the audit is not stored and the answer says so", a["ledger_ready"] is False and a["ledger_written"] is False and "migration 032" in a["ledger_note"])
    dec = [{"planning_field_id": a["candidates"][0]["planning_field_id"], "decision": "delete", "level": "table"}]
    body = dict({"base_id": BASE, "stage": "dev", "run_id": a["run_id"], "decisions": dec, "approved": True, "workspace_id": "wsDev"}, **ACTOR)
    n0 = len(fake.reqs)
    s, r = post("/api/prune/run", body)
    check("Run is refused without the ledger, with the reason; nothing is sent", s == 409 and "migration 032" in r["error"] and len(fake.reqs) == n0, (s, r))

    db = sqlite3.connect(DBF); db.executescript(open(os.path.join("sql", "migration_032_add_prune_ledger.sql"), encoding="utf-8").read()); db.commit(); db.close()
    s, r = call("GET", "/api/prune/setup?base_id=" + BASE)
    check("with migration 032 applied the setup says the ledger is ready", r["ledger_ready"] is True and r["ledger_note"] is None, r)
    s, a = post("/api/prune/audit", {"base_id": BASE, "stage": "dev"})
    body["run_id"] = a["run_id"]
    check("the audit is stored in the ledger", a["ledger_written"] is True)
    n0 = len(fake.reqs)
    for what, b, frag in (("without a name and initials", dict(body, actor_name=""), "name and initials"), ("without the sign-off tick", dict(body, approved=False), "I reviewed this list"),
                          ("with another Workspace ID", dict(body, workspace_id="wsOther"), "Workspace ID"),
                          ("with a kept field that has no reason", dict(body, decisions=[dict(dec[0], decision="keep")]), "needs a reason"),
                          ("on production", dict(body, stage="production"), "production"), ("for an audit that is not open", dict(body, run_id="P19990101T000000Z"), "Run the audit again")):
        s, r = post("/api/prune/run", b)
        check("Run is refused %s; nothing is sent" % what, s in (400, 409) and frag in r.get("error", "") and len(fake.reqs) == n0, (s, r))

    fake.field_delete_delay = 0.6
    s, r = post("/api/prune/run", body)
    check("Run starts as a background job", s == 200 and r["started"], r)
    s1, r1 = post("/api/emergency/start", {"base_id": BASE, "table_id": "tA", "confirm": conf("tA")})
    s2, r2 = post("/api/prune/run", body)
    check("Go and a second run are refused while the prune runs", s1 == 409 and s2 == 409, (r1, r2))
    j = poll()
    fake.field_delete_delay = 0.0
    res = j["result"] if j else {}
    check("the job deleted the approved field and nothing else", j and j["kind"] == "prune" and j["status"] == "done" and res["status"] == "completed" and res["counts"]["deleted"] == 1
          and [(m, p.rsplit("/", 1)[1]) for m, p, _b in fake.reqs[n0:] if m != "GET"] == [("DELETE", a["candidates"][0]["planning_field_id"])], (j, fake.reqs[n0:]))
    db = sqlite3.connect(DBF)
    check("the ledger has the item and the map row is gone", db.execute("select outcome from prune_items where run_id=?", (a["run_id"],)).fetchall() == [("deleted",)]
          and db.execute("select count(*) from load_id_map where temp_id='P-F-fA4'").fetchone()[0] == 0)
    db.close()
    s, r = post("/api/prune/run", body)
    check("an audit is used for one run only", s == 409 and "already used" in r["error"], (s, r))
    name = res["files"][0]
    s, data, heads = call("GET", "/api/prune/report?file=" + name, raw=True)
    check("the report is served by plain name", s == 200 and b"Prune stale fields: report of run" in data and "attachment" in heads.get("Content-Disposition", ""), s)
    s, r = call("GET", "/api/prune/report?file=../config.json")
    check("a path is not a report name", s == 404, (s, r))
    folder = os.path.join("out", "prune")
    text = "\n".join(seen) + "".join(open(os.path.join(folder, f), encoding="utf-8", errors="replace").read() for f in os.listdir(folder))
    check("no token and no record value in any response or report", TOKEN not in text and "SECRETVALUE" not in text)
    slog = open("server.log", encoding="utf-8", errors="replace").read() if os.path.exists("server.log") else ""
    check("no token in the server's log", TOKEN not in slog)
finally:
    open("config.json", "w", encoding="utf-8").write(orig)
    srv.shutdown()

print("ALL OK" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
