"""HTTP test of diagnosing failed links (/api/emergency/link-failures and /api/emergency/link-diagnose) against the running app and a FAKE Workfront served from this script
(loadtable_fixture). Fabricated tables and records; a fake bearer token. The fake answers the bulk update of records with 404, so the links run fails every record and the list is
built; the single-record update works. Covers: the list after a links run (records, the carried link field, the cap), the refusals (no name, no confirmation, production, an unknown
field, an unknown mode, no list), a one-field test, a one-record-at-a-time test that marks the records as done, the status kind, the report download, and that no token and no
record value reaches a response, a report, the database or the server's log."""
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
post("/api/db/connect", {"path": DBF})

def poll(secs=30):
    end = time.time() + secs
    while time.time() < end:
        j = call("GET", "/api/emergency/status")[1].get("job")
        if j and j["status"] in ("done", "cancelled", "failed"): return j
        time.sleep(0.05)
    return None
conf = lambda t, ws="wsDev": {"table_id": t, "workspace_id": ws}
LIST = "/api/emergency/link-failures?base_id=" + BASE + "&table_id=tA"
def dbody(mode, **k): return dict({"base_id": BASE, "table_id": "tA", "mode": mode, "field_id": "fA4", "actor_name": "Pat Example", "actor_initials": "PE", "confirm": conf("tA")}, **k)

orig = fx.set_config()
try:
    for t in ("tB", "tA"):
        post("/api/emergency/start", {"base_id": BASE, "table_id": t, "confirm": conf(t)}); poll()
    s, r = call("GET", LIST)
    check("before any links run the list is empty and the cap is 10", s == 200 and r["allowed"] and r["records"] == [] and r["fields"] == [] and r["cap"] == 10, (s, r))
    n0 = len(fake.reqs)
    s, r = post("/api/emergency/link-diagnose", dbody("field"))
    check("a link test before any links run is refused and says to run the links again", s == 409 and "Set links for this table" in r["error"] and len(fake.reqs) == n0, (s, r))

    s, r = post("/api/emergency/links", {"base_id": BASE, "table_id": "tA", "send": True, "confirm": conf("tA")}); j = poll()
    check("the links run fails every record (the fake refuses the bulk update)", j and j["status"] == "done" and j["result"]["counts"]["records_failed"] == 5, j and j["result"]["counts"])
    s, r = call("GET", LIST)
    check("the failed list names the five records and the link field their update carried, all refused and pickable", s == 200 and [x["record_id"] for x in r["records"]] == ["recA%d" % i for i in range(1, 6)]
          and all(x["status"] == "refused" and x["selectable"] and x["status_text"] and [f["field_id"] for f in x["fields"]] == ["fA4"] for x in r["records"])
          and r["fields"] == [{"field_id": "fA4", "field_name": "Customer", "records": 5}], r)
    s, r = call("GET", LIST + "&stage=production")
    check("on production the list is not allowed and empty", s == 200 and r["allowed"] is False and r["records"] == [], r)

    n0 = len(fake.reqs)
    for label, body in (("no name", dbody("field", actor_name="")), ("no initials", dbody("field", actor_initials="")), ("no confirmation", dbody("field", confirm=None)),
                        ("the wrong Workspace", dbody("field", confirm=conf("tA", "wsProd"))), ("production", dbody("field", stage="production", confirm=conf("tA", "wsProd"))),
                        ("a field that is not in the list", dbody("field", field_id="fB2")), ("no mode", dbody("both"))):
        s, r = post("/api/emergency/link-diagnose", body)
        check("a link test with %s is refused and sends nothing" % label, s >= 400 and len(fake.reqs) == n0, (s, r))

    # ---- one field on up to 10 records: all five are tested, none is marked
    s, r = post("/api/emergency/link-diagnose", dbody("field"))
    j1 = poll()
    one = [x for x in fake.reqs[n0:] if x[0] == "PATCH"]
    check("the one-field test starts as a linkdiagnose job and finishes", s == 200 and j1 and j1["kind"] == "linkdiagnose" and j1["status"] == "done" and j1["result"]["mode"] == "field", (s, r, j1))
    check("it sent one update per record, each with only that field, to the single-record route", len(one) == 5 and all("/v2/records/" in x[1] and list(x[2]) == ["data"] and len(x[2]["data"]) == 1 for x in one), one[:2])
    check("every update was accepted and no record was marked", j1["result"]["counts"]["set"] == 5 and j1["result"]["marked"] == [] and [r["record_id"] for r in j1["result"]["rows"]] == ["recA%d" % i for i in range(1, 6)], j1["result"]["counts"])
    check("the answer names the field and its connection", "[Customer] (fA4)" in j1["result"]["summary"] and j1["result"]["field"]["connection"] == "single", j1["result"]["summary"])
    check("the report is written and downloads by name", j1["result"]["files"]["report"].startswith("Git-R-Done-linkdiagnose_") and call("GET", "/api/emergency/report?file=" + j1["result"]["files"]["report"], raw=True)[0] == 200, j1["result"]["files"])
    check("no server responses report is written for it (Planning's words are not captured here)", j1["responses_file"] is None, j1.get("responses_file"))
    s, r = call("GET", LIST)
    check("the list is unchanged after a one-field test", [x["status"] for x in r["records"]] == ["refused"] * 5, r)

    # ---- the records one field at a time: all accepted, so every record is marked as done
    time.sleep(1.1)
    n0 = len(fake.reqs)
    s, r = post("/api/emergency/link-diagnose", dbody("records", field_id=""))
    j2 = poll()
    check("the records test finishes and marks all five records as done", s == 200 and j2 and j2["status"] == "done" and j2["result"]["mode"] == "records" and len(j2["result"]["marked"]) == 5
          and len([x for x in fake.reqs[n0:] if x[0] == "PATCH"]) == 5, (s, r, j2 and j2["result"]["counts"]))
    s, r = call("GET", LIST)
    check("the list now says fixed for every record and no field is left to pick", [x["status"] for x in r["records"]] == ["fixed"] * 5 and not any(x["selectable"] for x in r["records"]) and r["fields"] == [], r)
    s, r = post("/api/emergency/link-diagnose", dbody("records", field_id=""))
    check("a second test is refused: no refused record is left", s == 409, (s, r))
    s, r = call("GET", "/api/emergency/revisit?base_id=" + BASE + "&table_id=tA")
    check("the links of the table are done: nothing is pending", r["links_pending"] == 0, r.get("links_pending"))
    s, r = call("GET", "/api/emergency/status")
    check("the status carries the kind of the last job", r["job"]["kind"] == "linkdiagnose")

    text = "\n".join(seen) + "".join(open(os.path.join("out", "emergency", f), encoding="utf-8", errors="replace").read() for f in [f for f in os.listdir(os.path.join("out", "emergency")) if not f.startswith("Git-R-Done-responses_")])      # a server responses report (another test's Go) may hold values: the owner's exception
    check("the Workfront token is in no response and no report", TOKEN not in text and fake.bad_auth == 0)
    where = [i for i, t in enumerate(seen) if "SECRETVALUE" in t] + [f for f in os.listdir(os.path.join("out", "emergency")) if not f.startswith("Git-R-Done-responses_") and "SECRETVALUE" in open(os.path.join("out", "emergency", f), encoding="utf-8", errors="replace").read()]
    check("no record value is in any response or report", "SECRETVALUE" not in text, (where, [seen[i][:200] for i in where if isinstance(i, int)]))
    check("the database holds neither", TOKEN.encode() not in open(DBF, "rb").read() and b"SECRETVALUE" not in open(DBF, "rb").read())
    slog = open("server.log", encoding="utf-8", errors="replace").read() if os.path.exists("server.log") else ""
    check("the server's own log holds neither", TOKEN not in slog and "SECRETVALUE" not in slog)
finally:
    open("config.json", "w", encoding="utf-8").write(orig)
    srv.shutdown()
sys.exit(0 if ok else 1)
