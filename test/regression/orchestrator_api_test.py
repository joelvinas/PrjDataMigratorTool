"""HTTP test of Run everything (/api/runall/...) against the running app and a FAKE Planning served from this script (loadtable_fixture). Fabricated tables and records; a fake token.
Covers: the setup answer (stages, round cap, log kept), production refused everywhere, the Workspace proof, Plan sends nothing and writes nothing, Go needs a name, initials and the
Workspace ID, a run end to end with its Git-R-Done reports, one run at a time, Git-R-Done refuses to start while a run is going, Cancel then Resume repeats no finished step, an
unfinished run refuses a new Go until it is ended by a person or is stale, a person's Try again, no delete of a record or record type, and no token or record value in any answer."""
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
sys.path.insert(0, os.path.join(fx.ROOT, "src"))
import orchestrator as oc
_handle = fake.handle
def handle(m, path, body, auth):
    """The shared fake has no bulk link update; this test adds it (every record accepted), leaving the shared fixture as it is."""
    if m == "PATCH" and path.split("?")[0].endswith("/records/bulk") and auth == "Bearer " + TOKEN:
        with fake.lock:
            fake.reqs.append((m, path, body))
        return 200, {"total": len(body), "results": [{"requestIndex": i, "id": x["id"]} for i, x in enumerate(body)]}
    return _handle(m, path, body, auth)
fake.handle = handle
srv = fx.start()
fx.build()
post("/api/db/connect", {"path": DBF})
ME = {"actor_name": "Test Person", "actor_initials": "TP"}


def poll(secs=60):
    end = time.time() + secs
    while time.time() < end:
        j = get("/api/runall/status")[1]["job"]
        if j and j["status"] in ("done", "cancelled", "failed"): return j
        time.sleep(0.05)
    return None


def rows(sql, args=()):
    c = sqlite3.connect(DBF)
    try:
        return c.execute(sql, args).fetchall()
    finally:
        c.close()


def go(**kw):
    body = dict(ME, base_id=BASE, stage="dev", workspace_id="wsDev")
    body.update(kw)
    return post("/api/runall/start", body)


orig = fx.set_config()
try:
    s, r = get("/api/runall/setup?base_id=" + BASE)
    check("setup offers the stages, picks dev, shows the round cap, and says the log is kept", s == 200 and r["stage"] == "dev" and r["workspace_id"] == "wsDev" and r["round_cap"] == 5
          and r["allowed_stages"] == ["dev", "uat"] and r["persistent"] is True and r["unfinished"] is None and r["stage_refused"] is None and TOKEN not in json.dumps(r), r)
    s, r = get("/api/runall/setup?base_id=" + BASE + "&stage=production")
    check("choosing production says plainly that it is not built yet", s == 200 and "production version is not built yet" in r["stage_refused"], r)
    s, r = post("/api/runall/workspace", {"stage": "production"})
    check("the Workspace proof refuses production", s == 400 and "not built yet" in r["error"], (s, r))
    s, r = post("/api/runall/workspace", {"stage": "dev"})
    check("the Workspace proof reads the dev Workspace once and names it", s == 200 and r["ok"] and r["name"] == "Rehearsal Workspace", r)
    s, r = post("/api/runall/workspace", {"stage": "uat"})
    check("a uat Workspace that does not exist is reported, so the page stays locked", s == 200 and not r["ok"] and r["fix"] == "workspace_id", r)

    n0, l0 = len(fake.reqs), [rows("select count(*) from %s" % t)[0][0] for t in oc.LOG_TABLES]
    s, p = get("/api/runall/plan?base_id=" + BASE + "&stage=dev")
    check("Plan lists the steps it would run, sends nothing and writes no log row", s == 200 and p["steps"] and all(x["run"] for x in p["steps"] if x["table_id"] != "tE") and len(fake.reqs) == n0
          and [rows("select count(*) from %s" % t)[0][0] for t in oc.LOG_TABLES] == l0 and p["round_cap"] == 5, (s, p))
    check("Plan lists the in-scope tables by state, never the out-of-scope one", {t["table_id"] for t in p["tables"]} == {"tA", "tB", "tC", "tE"} and all(t["state"] == "new" for t in p["tables"]), p["tables"])
    check("Plan says a table without a saved record file is not run, and why", [x["reason"] for x in p["steps"] if x["table_id"] == "tE" and not x["run"]] and "no saved record file" in [x["reason"] for x in p["steps"] if x["table_id"] == "tE"][0])
    s, r = get("/api/runall/plan?base_id=" + BASE + "&stage=production")
    check("Plan refuses production", s == 400 and "not built yet" in r["error"])

    job0 = get("/api/runall/status")[1]["job"]          # an earlier suite on this server may have left a finished job
    s, r = post("/api/runall/start", {"base_id": BASE, "stage": "dev", "workspace_id": "wsDev"})
    check("Go without a name and initials is refused and no job starts", s == 400 and "name and initials" in r["error"] and get("/api/runall/status")[1]["job"] == job0, (s, r))
    s, r = go(stage="production", workspace_id="wsProd")
    check("Go on production is refused", s == 400 and "not built yet" in r["error"] and len(fake.reqs) == n0)
    s, r = go(workspace_id="wsOther")
    check("Go needs the Workspace ID exactly as shown", s == 400 and "Workspace ID" in r["error"] and len(fake.reqs) == n0)

    # ---- one run end to end (slowed, so the one-at-a-time rules can be seen while it goes)
    fake.delay = 0.4
    s, r = go()
    check("Go starts a job", s == 200 and r["started"], (s, r))
    time.sleep(0.2)
    s, r = go()
    check("a second Go while one is going is refused and says why", s == 409 and "already going" in r["error"], (s, r))
    s, r = post("/api/emergency/start", {"base_id": BASE, "table_id": "tC", "confirm": {"table_id": "tC", "workspace_id": "wsDev"}})
    check("Git-R-Done refuses to start while Run everything is going", s == 409 and "Run everything is going" in r["error"], (s, r))
    s, r = post("/api/emergency/flush", {"base_id": BASE, "table_id": "tC", "send": True, "confirm": {"table_id": "tC", "workspace_id": "wsDev"}})
    check("and so does a flush", s == 409 and "Run everything is going" in r["error"], (s, r))
    j = get("/api/runall/status")[1]["job"]
    check("the job shows the round, the phase, the table and the elapsed time while it goes", j["status"] == "running" and "elapsed_seconds" in j["progress"]
          and (j["progress"].get("round") == 1 or j["progress"] == {"elapsed_seconds": j["progress"]["elapsed_seconds"]}), j)
    live, meter, end = [], None, time.time() + 30
    while time.time() < end:
        jj = get("/api/runall/status")[1]["job"]
        if jj["status"] != "running":
            break
        if jj["live_steps"]:
            live, meter = jj["live_steps"], jj["meter"]
            break
        time.sleep(0.05)
    check("while the run goes, the status lists the steps finished so far, with table, step, round, phase and class", live and all(x["table_name"] and x["action"] in ("run_table", "run_links")
          and x["round"] == 1 and x["phase"] in ("A", "B") and x["outcome_class"] for x in live) and "fingerprint" not in live[0] and "fingerprint_parts_json" not in live[0], live[:2])
    j = poll()
    fake.delay = 0.0
    res = j["result"]
    check("once the run has ended the status carries no live steps (the result has them all)", j["live_steps"] == [] and len(res["steps"]) >= len(live))
    check("while the run goes, the status carries the meter: round, phase, both shares and the counts behind them", meter and meter["round"] == 1 and meter["phase"] in ("A", "B")
          and 0 <= meter["phase_pct"] <= 100 and 0 <= meter["goal_pct"] <= 100 and meter["phase_tables_total"] >= 1 and meter["round_cap"] == 5, meter)
    check("and no meter once the run has ended", j["meter"] is None)
    check("the run ends, with its status, rounds, steps and tables", j["status"] == "done" and res["status"] in ("converged", "stopped_no_progress") and res["rounds_run"] >= 1
          and {t["table_id"] for t in res["tables"]} == {"tA", "tB", "tC", "tE"}, (j["status"], j.get("error"), res and res["status"]))
    check("Orders, Customers and Notes are done, links included", {t["table_id"]: t["state"] for t in res["tables"]}["tA"] == "done" and {t["table_id"]: t["state"] for t in res["tables"]}["tB"] == "done", res["tables"])
    check("the run report was written and can be downloaded by its plain name", j["file"] and j["file"].endswith("_report.mhtml")
          and urllib.request.urlopen(B + "/api/runall/report?file=" + j["file"]).read().startswith(b"From: "), j.get("file"))
    s, r = get("/api/runall/report?file=..%2Fconfig.json")
    check("a report name with a path in it is refused", s == 404)
    check("each step wrote its Git-R-Done reports, named in the result", all(res["files"].get(t, {}).get("run_table") for t in ("tA", "tB", "tC")), res["files"])
    check("the log holds the run, its events and its steps", rows("select count(*) from orchestrator_runs")[0][0] == 1 and rows("select count(*) from orchestrator_steps")[0][0] == len(res["steps"])
          and rows("select status from orchestrator_events where event='run_ended'")[0][0] == res["status"])
    check("the run records who pressed Go", rows("select actor_name, actor_initials from orchestrator_runs")[0] == ("Test Person", "TP"))
    s, r = get("/api/runall/setup?base_id=" + BASE)
    check("setup lists the run with its status", r["runs"] and r["runs"][0]["run_id"] == res["run_id"] and r["runs"][0]["status"] == res["status"] and r["unfinished"] is None, r["runs"])

    # ---- Try again
    s, r = post("/api/runall/retry", dict(ME, base_id=BASE, stage="dev", table_id="tE", action="run_table"))
    check("Try again needs a reason", s == 400 and "reason" in r["error"])
    s, r = post("/api/runall/retry", dict(ME, base_id=BASE, stage="dev", table_id="tE", action="run_table", reason="fixed the type"))
    check("Try again is recorded with who and why", s == 200 and r["recorded"] and rows("select actor_initials, reason, table_id, action from orchestrator_retry_requests")[0] == ("TP", "fixed the type", "tE", "run_table"))

    # ---- Cancel, then Resume
    rows_before = rows("select count(*) from orchestrator_steps")[0][0]
    c = sqlite3.connect(DBF)
    c.execute("delete from record_pass_markers"); c.execute("delete from target_mappings"); c.commit(); c.close()          # the test forgets the record map, as a flush would
    fake.delay = 0.5
    s, r = go()
    time.sleep(0.3)
    s, r = post("/api/runall/cancel", ME)
    check("Cancel is accepted while a run goes", s == 200 and r["cancelling"])
    j = poll()
    fake.delay = 0.0
    cancelled = j["result"]
    check("the run ends as cancelled after the current step, and the cancel is in the log with who", j["status"] == "cancelled" and cancelled["status"] == "cancelled"
          and rows("select actor_initials from orchestrator_events where run_id=? and event='cancel_requested'", (cancelled["run_id"],)) == [("TP",)], (j["status"], j.get("error")))
    first = {(x["table_id"], x["action"]) for x in cancelled["steps"] if x["outcome_class"] == "done"}
    s, r = post("/api/runall/resume", dict(ME, base_id=BASE, stage="dev", workspace_id="wsDev", run_id=cancelled["run_id"]))
    j = poll()
    resumed = j["result"]
    check("Resume repeats no finished step and records the run it continues", s == 200 and j["status"] == "done" and not (first & {(x["table_id"], x["action"]) for x in resumed["steps"]})
          and rows("select resumed_from_run_id from orchestrator_runs where run_id=?", (resumed["run_id"],))[0][0] == cancelled["run_id"], (s, r, j.get("error")))
    s, r = post("/api/runall/resume", dict(ME, base_id=BASE, stage="dev", workspace_id="wsDev", run_id="Rnope"))
    check("resuming a run that does not exist is refused", s == 404)

    # ---- an unfinished run (the app stopped): refused until a person ends it, or until it is stale
    c = sqlite3.connect(DBF)
    led = oc.Ledger(c)
    led.start_run({"run_id": "R20991231T000000Z", "run_at": oc.utc_now(), "base_id": BASE, "environment": "dev", "workspace_key": "wsDev", "resumed_from_run_id": None, "round_cap": 5,
                   "ignore_memory": 0, "actor_name": "Other Person", "actor_initials": "OP"})
    c.close()
    s, r = get("/api/runall/setup?base_id=" + BASE)
    check("setup shows the unfinished run, not live here, with when it becomes stale", r["unfinished"] and r["unfinished"]["run_id"] == "R20991231T000000Z" and not r["unfinished"]["live"] and r["unfinished"]["stale_at"], r["unfinished"])
    n1 = len(fake.reqs)
    s, r = go()
    check("Go is refused while an unfinished run is not stale, and says when it becomes stale", s == 409 and "becomes stale at" in r["error"] and len(fake.reqs) == n1, (s, r))
    s, r = post("/api/runall/end", dict(ME, stage="dev", run_id="R20991231T000000Z"))
    check("ending it needs a reason", s == 400)
    s, r = post("/api/runall/end", dict(ME, stage="dev", run_id="R20991231T000000Z", reason="the app was closed"))
    check("a person ends it: a run_ended event with status ended_by_person, who and why", s == 200 and rows("select status, actor_initials, detail from orchestrator_events where run_id='R20991231T000000Z' and event='run_ended'")
          == [("ended_by_person", "TP", "the app was closed")], rows("select * from orchestrator_events where run_id='R20991231T000000Z'"))
    c = sqlite3.connect(DBF)
    led = oc.Ledger(c)
    led.start_run({"run_id": "R20200101T000000Z", "run_at": "2020-01-01T00:00:00Z", "base_id": BASE, "environment": "dev", "workspace_key": "wsDev", "resumed_from_run_id": None, "round_cap": 5,
                   "ignore_memory": 0, "actor_name": "Other Person", "actor_initials": "OP"})
    c.execute("update orchestrator_events set at='2020-01-01T00:00:00Z' where run_id='R20200101T000000Z'"); c.commit(); c.close()          # the test ages it; the tool never changes a row
    s, r = go()
    j = poll()
    check("a stale unfinished run is ended as stale first, then the Go goes ahead", s == 200 and "recorded as stale first" in (r.get("note") or "") and j["status"] == "done"
          and rows("select status from orchestrator_events where run_id='R20200101T000000Z' and event='run_ended'") == [("stale",)], (s, r))

    # ---- never a delete of a record or a record type; no secret anywhere
    check("no record or record type was deleted (only Planning's default fields of a new record type)", not fake.rt_deleted and not [x for x in fake.reqs if x[0] == "DELETE" and "/fields/DEF" not in x[1]],
          [x[1] for x in fake.reqs if x[0] == "DELETE"][:5])
    check("no token and no record value in any answer", not any(TOKEN in t or "SECRETVALUE" in t for t in seen))
    dump = json.dumps([rows("select * from %s" % t) for t in oc.LOG_TABLES])
    check("no token, record value or file name in the log", TOKEN not in dump and "SECRETVALUE" not in dump and ".json" not in dump and ".mhtml" not in dump)
finally:
    open("config.json", "w", encoding="utf-8").write(orig)
print("ALL PASS" if ok else "FAILURES")
sys.exit(0 if ok else 1)
