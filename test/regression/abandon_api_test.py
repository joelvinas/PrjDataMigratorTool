"""HTTP test of abandoning an empty field from a Run everything result (/api/runall/abandon, /unabandon) against the running app and a FAKE Planning served from this script
(loadtable_fixture). Fabricated tables and records; a fake token. Covers: only a field named in the held result can be decided; name and initials are needed; nothing while a run is
going; the decision is recorded with who and why and the held result shows it; restoring needs a reason; no token or record value in any answer."""
import json, os, sqlite3, sys, time, urllib.error, urllib.request
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
B = "http://127.0.0.1:8765"
ok = True
seen = []
def check(n, c, x=""):
    global ok; ok &= bool(c); print(("PASS " if c else "FAIL ") + n, "" if c else str(x)[:700])
def call(method, p, b=None):
    req = urllib.request.Request(B + p, method=method, data=None if b is None else json.dumps(b).encode(), headers={"Content-Type": "application/json"} if method == "POST" else {})
    try:
        with urllib.request.urlopen(req) as r: data, code = r.read(), r.status
    except urllib.error.HTTPError as e: data, code = e.read(), e.code
    seen.append(data.decode("utf-8", "replace"))
    return code, json.loads(data)
get = lambda p: call("GET", p)
post = lambda p, b=None: call("POST", p, b)

import loadtable_fixture as fx
from loadtable_fixture import fake, BASE, TOKEN, DBF
srv = fx.start()
fx.build()
c = sqlite3.connect(DBF)
c.execute("insert into airtable_fields(base_id, table_id, table_name, field_id, field_name, data_type, row_count, null_count, updated_at) values (?,'tC','Notes','fC2','Empty Bad','singleLineText',2,2,'2026-01-01 10:00:00.000000')", (BASE,))
c.execute("insert into api_call_log(source_system, purpose, http_method, endpoint, base_id, table_id, success) values ('Airtable','profile_page','GET','/x',?,'tC',1)", (BASE,))
c.commit(); c.close()
fake.refuse_fields = {"Empty Bad", "PRE-Empty Bad"}
post("/api/db/connect", {"path": DBF})
ME = {"actor_name": "Test Person", "actor_initials": "TP"}


def poll(secs=60):
    end = time.time() + secs
    while time.time() < end:
        j = get("/api/runall/status")[1]["job"]
        if j and j["status"] in ("done", "cancelled", "failed"): return j
        time.sleep(0.05)
    return None


def decisions():
    c = sqlite3.connect(DBF)
    try:
        return c.execute("select airtable_field_id, abandoned_by, abandoned_reason from field_names where abandoned=1").fetchall()
    finally:
        c.close()


def offered(job):
    return [o for t in job["result"]["tables"] for o in t["abandon"] if o["field_id"] == "fC2"]


orig = fx.set_config()
try:
    fake.delay = 0.4
    s, r = post("/api/runall/start", dict(ME, base_id=BASE, stage="dev", workspace_id="wsDev"))
    check("Go starts a job", s == 200 and r["started"], (s, r))
    s, r = post("/api/runall/abandon", dict(ME, run_id="any", field_id="fC2"))
    check("nothing can be abandoned while a run is going", s == 409 and "Run everything is going" in r["error"] and decisions() == [], (s, r))
    j = poll()
    fake.delay = 0.0
    rid = j["result"]["run_id"]
    check("the result offers the empty refused field", offered(j) and offered(j)[0]["can_abandon"] and decisions() == [], offered(j))
    s, r = post("/api/runall/abandon", {"run_id": rid, "field_id": "fC2"})
    check("a name and initials are needed", s == 400 and "name and initials" in r["error"] and decisions() == [], (s, r))
    s, r = post("/api/runall/abandon", dict(ME, run_id="otherrun", field_id="fC2"))
    check("a run whose result the app does not hold is refused", s == 409 and "no longer held" in r["error"] and decisions() == [], (s, r))
    s, r = post("/api/runall/abandon", dict(ME, run_id=rid, field_id="fA1"))
    check("a field the result does not name is refused", s == 404 and decisions() == [], (s, r))
    s, r = post("/api/runall/abandon", dict(ME, run_id=rid, field_id="fC2", reason=""))
    check("an empty typed reason is refused", s == 400 and decisions() == [], (s, r))
    s, r = post("/api/runall/abandon", dict(ME, run_id=rid, field_id="fC2"))
    check("abandoning records who and why", s == 200 and decisions() == [("fC2", "Test Person (TP)", "Empty in the profile (null count 2 of 2 rows). Abandoned from Run everything run %s." % rid)], (s, r, decisions()))
    check("the held result shows the decision", offered(get("/api/runall/status")[1]["job"])[0]["abandoned"]["by"] == "Test Person (TP)")
    s, p = get("/api/runall/plan?base_id=" + BASE + "&stage=dev")
    check("Plan runs the field's table on the next Go, naming the change", [x for x in p["steps"] if x["table_id"] == "tC" and x["run"] and any("abandon decisions" in y for y in x["changed"])], p["steps"])
    s, r = post("/api/runall/unabandon", dict(ME, run_id=rid, field_id="fC2"))
    check("restoring needs a reason", s == 400 and decisions()[0][0] == "fC2", (s, r))
    s, r = post("/api/runall/unabandon", dict(ME, run_id=rid, field_id="fC2", reason="it is needed after all"))
    check("restoring records it and the result offers the field again", s == 200 and decisions() == [] and offered(get("/api/runall/status")[1]["job"])[0]["can_abandon"], (s, r))
    text = "".join(seen)
    check("no token and no record value in any answer", TOKEN not in text and "SECRETVALUE" not in text)
finally:
    open("config.json", "w", encoding="utf-8").write(orig)
print("ALL PASS" if ok else "FAILURES")
sys.exit(0 if ok else 1)
