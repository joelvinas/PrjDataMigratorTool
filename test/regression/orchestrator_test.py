"""Tests for Run everything (src/orchestrator.py) against a FAKE Planning, with fabricated names and values (orchfake.py). No network.
Covers: a base with a cycle, a self-link and a hub converges in any starting order; a transient refusal is retried in the next round; the round cap; a round with no progress ends the
run; every outcome class from its trigger (409 by context, 5xx, 400, an undecided pair, a record type full of reference fields; a link to an out-of-scope table is out of scope by proxy, not a failure); failure memory (skip on the same
inputs, run again when a component changes or a person asks, with what changed named; transient and waiting never skipped; Ignore failure memory); the run without migration 031;
production refused, dev and uat run; Cancel then Resume repeats no finished step; the stale rule; Plan sends nothing and writes nothing; no delete of records or record types and no
direction decided; no record value, token or header anywhere in the log or the result."""
import json, os, re, shutil, sqlite3, sys, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.join(ROOT, "test", "regression"))
import abandonoffer as ao, fieldnames_store as fs, orchfake as of, orchestrator as oc, tableload as tl, linkdirections as ld, loadstate as ls
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ok = True
def check(n, c, x=""):
    global ok; ok &= bool(c); print(("PASS " if c else "FAIL ") + n, "" if c else str(x)[:900])

tmp = tempfile.mkdtemp(prefix="orch_")
cfg = os.path.join(tmp, "config.json")
of.config(cfg)


def setup(name, **kw):
    d = os.path.join(tmp, name)
    os.makedirs(d)
    dbp, ex = os.path.join(d, "b.db"), os.path.join(d, "extract")
    of.build(dbp, ex, **kw)
    return dbp, ex


def run(dbp, ex, fk, stage="dev", **kw):
    conn = sqlite3.connect(dbp); conn.row_factory = sqlite3.Row
    try:
        ctx = tl.planning_context(cfg, stage, True)
        tr = tl.transport(ctx, opener=fk); tr.http.sleep = lambda s: None
        return oc.Run(conn, of.BASE, ctx, tr, ex, "Test Person", "TP", **kw).go()
    finally:
        conn.close()


def q(dbp, sql, args=()):
    c = sqlite3.connect(dbp)
    try:
        return c.execute(sql, args).fetchall()
    finally:
        c.close()


def step(res, table, action):
    return [s for s in res["steps"] if s["table_name"] == table and s["action"] == action]


def tclass(res):
    return {t["table_name"]: t["class"] for t in res["tables"]}


# ---- 1. the cycle, the self-link and the hub converge in any starting order
for label, order in (("no saved order", None), ("hub first", ["tHub", "tGam", "tBet", "tAlp"]), ("hub last", ["tAlp", "tBet", "tGam", "tHub"])):
    dbp, ex = setup("conv_" + label.replace(" ", "_"), order=order)
    fk = of.Fake()
    r = run(dbp, ex, fk)
    check("%s: converged in at most three rounds with every table done" % label, r["status"] == "converged" and r["rounds_run"] <= 3 and all(t["state"] == "done" for t in r["tables"]),
          (r["status"], r["rounds_run"], r["tables"]))
    check("%s: the cycle, the self-link and the hub links were all sent" % label, len(fk.link_patches()) >= 3 and sum(len(p[2]) for p in fk.link_patches()) == 5,
          [len(p[2]) for p in fk.link_patches()])
    if label == "hub first":
        check("the steps go phase A for every table before any phase B", [s["phase"] for s in r["steps"]] == sorted([s["phase"] for s in r["steps"]]))
        check("phase A takes the saved load order", [s["table_name"] for s in r["steps"] if s["phase"] == "A"] == ["Hub", "Gamma", "Beta", "Alpha"], [s["table_name"] for s in r["steps"]])
mdb, mex = setup("conv_merged", merged=True)
mfk = of.Fake()
mr = run(mdb, mex, mfk)
check("a link field merged by a consolidation group does not keep its table from done: the run converges with Gamma done and no waiting cause",
      mr["status"] == "converged" and tclass(mr)["Gamma"] == "done" and all(t["state"] == "done" for t in mr["tables"]) and not any(t["causes"] for t in mr["tables"]), (mr["status"], mr["tables"]))
check("the merged link is never made: the same five links are sent as without it", sum(len(p[2]) for p in mfk.link_patches()) == 5, [len(p[2]) for p in mfk.link_patches()])
check("a second Go on that base does nothing: Gamma is not visited again", run(mdb, mex, mfk)["steps"] == [])
conv_db, conv_ex, conv_fk = dbp, ex, fk
r2 = run(conv_db, conv_ex, conv_fk)
check("a second Go on a finished base does nothing and says converged", r2["status"] == "converged" and r2["steps"] == [] and r2["rounds_run"] == 1, r2["steps"])
kg = r2["known_good"]
check("the known-good sequence is derived from the log: every step done in round 1, phase A before B", len(kg["sequence"]) == 7 and all(x["round"] == 1 for x in kg["sequence"])
      and [x["phase"] for x in kg["sequence"]] == ["A"] * 4 + ["B"] * 3 and not kg["always_skipped"], kg)
check("the held-back lookup is listed as a person's step and does not keep Alpha from done", [h["field_name"] for h in r2["held_back"]] == ["Hub Names"] and tclass(r2)["Alpha"] == "done")
check("timings are recorded per phase and round, and the total", r2["total_seconds"] is not None and {(t["round"], t["phase"]) for t in r2["timings"]} == {(1, "A"), (1, "B"), (1, None)})

# ---- 2. a transient refusal (HTTP 500 on the records) is retried in the next round; a 409 on the links is a write conflict, also transient
dbp, ex = setup("transient")
fk = of.Fake(); fk.fail_records["Hub"] = [500] * 3; fk.fail_links["Alpha"] = [409] * 3
r = run(dbp, ex, fk)
h = step(r, "Hub", "run_table")
check("a 500 on the records is transient, and Hub is loaded in round 2", [s["outcome_class"] for s in h] == ["transient", "done"] and "HTTP 500" in (h[0]["error_codes"] or ""), [(s["outcome_class"], s["error_codes"]) for s in h])
a = step(r, "Alpha", "run_links")
check("a 409 on the bulk links is transient (a write conflict), and the links are set in a later round", a[0]["outcome_class"] in ("transient", "partial") and "HTTP 409" in (a[0]["error_codes"] or "")
      and a[-1]["outcome_class"] == "done", [(s["round"], s["outcome_class"], s["error_codes"]) for s in a])
check("the run converged after the retries", r["status"] == "converged" and r["rounds_run"] >= 2, (r["status"], r["rounds_run"]))
check("each step records its calls and its failed calls", h[0]["calls"] > 0 and h[0]["calls_failed"] >= 1 and h[1]["calls_failed"] == 0, (h[0]["calls"], h[0]["calls_failed"]))

# ---- 3. the classes from their triggers (unit)
ec = oc.error_class
check("409 on a create is a name clash a person resolves; on a write or read it is transient", ec("HTTP 409: exists", "create") == ("needs_decision", "name_clash") and ec("HTTP 409: busy", "write")[0] == "transient" and ec("HTTP 409", "read")[0] == "transient")
check("FIELD_DISPLAY_NAME_NOT_UNIQUE and the runner's no-earlier-attempt note are name clashes", ec('HTTP 400: {"code": "FIELD_DISPLAY_NAME_NOT_UNIQUE"}', "create")[0] == "needs_decision" and ec("x; an item with this name exists in Workfront and this tool has no earlier attempt for it", "create")[0] == "needs_decision")
check("429, 5xx and no answer are transient; 400 is data; 401 and 403 need a person; 404 is structural",
      [ec(t, "write")[0] for t in ("HTTP 429: x", "HTTP 500: x", "HTTP 503: x", "Could not reach the server", "HTTP 400: x", "HTTP 401: x", "HTTP 403: x", "HTTP 404: x")]
      == ["transient", "transient", "transient", "transient", "data", "needs_decision", "needs_decision", "structural"])
check("the codes kept are the status and Planning's code only, never the message", oc.codes_of('HTTP 400: {"code": "BAD_X", "message": "%s"}' % of.SECRET) == ["BAD_X", "HTTP 400"])
check("several problems: the most severe class wins", oc.worst({"waiting", "data", "transient"}) == "data" and oc.worst({"structural", "needs_decision"}) == "needs_decision")

nocode = [ec("Planning refused this %s (no error code)" % w, "write") for w in ("record", "update")]
check("a refusal with no error code is unknown, not transient", nocode == [("unknown", "no_code")] * 2, nocode)
cl, ca = oc.classify_links({"failures": [{"record_id": "recX", "reason": "Planning refused this update (no error code)"}]}, set(), {})
check("its step is stored as needs_decision (the log has no unknown) while the cause and the detail say unknown", cl == "needs_decision" and [c["class"] for c in ca] == ["unknown"]
      and oc.detail_of(ca).startswith("unknown: 1 record(s) were refused"), (cl, ca))

# ---- 3b. one refused reference field skips only its own link; a transient failure on the other fields is still tried again
def accepted(fk):
    names = {f["id"]: f["displayName"] for fs in fk.fields.values() for f in fs}
    return {names.get(k, k) for v in fk.links.values() for k in v}


def refused_run(name, fail_links=None):
    db, ex = setup(name)
    fk = of.Fake(); fk.refuse_names.add("To Beta"); fk.fail_links.update(fail_links or {})
    return db, ex, fk, run(db, ex, fk)


db, ex, fk, r = refused_run("onebroken")
a = step(r, "Alpha", "run_links")
check("one refused reference field skips only its own link: the table's other link fields are set", {"Alpha Hub", "Parent Alpha"} <= accepted(fk) and "To Beta" not in accepted(fk)
      and a[0]["outcome_class"] == "data" and a[0]["links_set"] == 3, (accepted(fk), a))
r2 = run(db, ex, fk)
check("a refusal alone is still skipped on the next Go (failure memory unchanged)", [s["outcome_class"] for s in step(r2, "Alpha", "run_links")] == ["skipped"], step(r2, "Alpha", "run_links"))

db, ex, fk, r = refused_run("brokenbusy", {"Alpha": [500] * 3})
a = step(r, "Alpha", "run_links")
check("beside a refused reference field, a transient failure is tried again in the next round and the other links are set", [s["outcome_class"] for s in a][:2] == ["data", "data"]
      and a[0]["links_set"] == 0 and a[1]["links_set"] == 3 and {"Alpha Hub", "Parent Alpha"} <= accepted(fk), [(s["round"], s["outcome_class"], s["links_set"]) for s in a])
check("once nothing transient is left it is not visited again, and the next Go skips it", len(a) == 2 and [s["outcome_class"] for s in step(run(db, ex, fk), "Alpha", "run_links")] == ["skipped"], a)

db, ex, fk, r = refused_run("brokenstuck", {"Alpha": [500] * 999})
conn = sqlite3.connect(db); conn.row_factory = sqlite3.Row
try:
    pl_ = [s for s in oc.plan(conn, of.BASE, "dev", "wsDev", ex)["steps"] if s["table_name"] == "Alpha" and s["action"] == "run_links"]
finally:
    conn.close()
check("a transient failure that lasts: Plan says the step runs again and why", len(pl_) == 1 and pl_[0]["run"] and "transient failure" in pl_[0]["reason"] and not any("retry_transient" in c for c in pl_[0]["changed"]), pl_)
r2 = run(db, ex, fk)
a = step(r2, "Alpha", "run_links")
check("and the next Go runs it instead of skipping it, without naming the mark as a changed input", a and a[0]["outcome_class"] == "data" and not any("retry_transient" in c for s in a for c in s["changed"]), a)
check("the run still ends within the cap", r2["rounds_run"] <= oc.ROUND_CAP and r2["status"] in ("stopped_no_progress", "round_cap"), (r2["status"], r2["rounds_run"]))
fk.fail_links.clear()
run(db, ex, fk)
check("when Planning answers again, the other fields are linked", {"Alpha Hub", "Parent Alpha"} <= accepted(fk), accepted(fk))
parts = [json.loads(x[0]) for x in q(db, "select fingerprint_parts_json from orchestrator_steps where table_id='tAlp' and action='run_links'")]
check("the mark is a context part of the log, left out of the fingerprint", any(oc.RETRY_MARK in p for p in parts) and oc.RETRY_MARK.startswith(oc.CTX))
check("no record value or Planning message reaches the Run everything log", not any(of.SECRET in json.dumps(q(db, "select * from %s" % t)) for t in oc.LOG_TABLES))

uc = lambda cls, *c: oc.beside_refusal("run_links", cls, [{"class": x, "fix": "x"} for x in c], {})
check("only a transient failure beside a remembered class counts: not unknown, not data alone, not a transient step", uc("data", "data", "transient") and uc("needs_decision", "needs_decision", "transient")
      and not uc("needs_decision", "unknown", "data") and not uc("data", "data", "waiting") and not uc("transient", "transient"))

# ---- 3c. the same for a Go step: a refused field beside a transient failure of the records
def go_run(name, fail):
    db, ex = setup(name, hard=True)
    fk = of.Fake(); fk.refuse_names.add("Bad Field"); fk.fail_records["Beta"] = list(fail)
    r = run(db, ex, fk)
    sends = [x for x in fk.reqs if x[0] == "POST" and x[1].split("?")[0].endswith("/records/bulk") and fk.types.get(x[1].split("/record-types/")[1].split("/")[0]) == "Beta"]
    return db, ex, fk, r, step(r, "Beta", "run_table"), sends


db, ex, fk, r, b, sends = go_run("gobusy", [500] * 3)
check("a Go step with a refused field is tried again for its records' transient failure, and they load", [s["outcome_class"] for s in b] == ["data", "data"]
      and (b[0]["records_done"], b[1]["records_done"]) == (0, 2), [(s["round"], s["outcome_class"], s["records_done"]) for s in b])
db, ex, fk, r, b, sends = go_run("gounmatched", ["unmatched"])
check("records that may exist already are NOT sent again by that rule", [s["outcome_class"] for s in b] == ["data"] and len(sends) == 1
      and any(c["class"] == "transient" for c in b[0]["causes"]), (len(sends), b))
check("nor on the next Go: the step is skipped", [s["outcome_class"] for s in step(run(db, ex, fk), "Beta", "run_table")] == ["skipped"])
gc = lambda res, fix="x", cls="data": oc.beside_refusal("run_table", cls, [{"class": cls, "fix": fix}, {"class": "transient", "fix": "transient"}], res)
check("a Go step is not tried again beside a name clash, a failed record type or a record that may exist", gc({}) and not gc({}, "name_clash", "needs_decision")
      and not gc({"record_type": {"outcome": "failed"}}) and not gc({"records": {"may_exist": 1}}))

# ---- 4. the hard base: every class from its trigger, and the run stops when a round makes no progress
hard_db, hard_ex = setup("hard", hard=True)
hfk = of.Fake(); hfk.refuse_names.add("Bad Field"); hfk.extra_refs["Delta"] = 30
before_events = q(hard_db, "select count(*) from link_direction_events")[0][0]
before_rel = q(hard_db, "select * from field_relationships order by airtable_field_id")
h1 = run(hard_db, hard_ex, hfk)
cls = tclass(h1)
check("the run stops when a round makes no progress, within the cap", h1["status"] == "stopped_no_progress" and h1["rounds_run"] <= oc.ROUND_CAP, (h1["status"], h1["rounds_run"]))
check("a field Planning refuses (400) makes the table step data", step(h1, "Beta", "run_table")[0]["outcome_class"] == "data" and cls["Beta"] == "data" and "INVALID_FIELD_VALUE" in step(h1, "Beta", "run_table")[0]["error_codes"])
check("an undecided pair is needs_decision, on both sides", step(h1, "Delta", "run_links")[0]["outcome_class"] == "needs_decision" and step(h1, "Hub", "run_links")[0]["outcome_class"] == "needs_decision")
check("a link to an out-of-scope table is out of scope by proxy, not a failure: Gamma's links finish without it", step(h1, "Gamma", "run_links")[0]["outcome_class"] == "done" and cls["Gamma"] == "done"
      and [(x["table_name"], x["field_name"], x["origins"][0]["decided_by"], x["origins"][0]["reason"]) for x in h1["out_of_scope"]] == [("Gamma", "Gamma Outside", "T", "test: out of scope")],
      (step(h1, "Gamma", "run_links"), h1["out_of_scope"]))
om_db, _om_ex = setup("out_merged", hard=True)
_c = sqlite3.connect(om_db)
_c.execute("insert into field_groups(group_id, base_id, table_id, survivor_field_id, conflict_rule, reason, decided_by) values (7,?,?,?,?,?,?)", (of.BASE, "tGam", "fGamHub", "review", "test: fold", "T"))
_c.executemany("insert into field_group_members(group_id, field_id, member_order) values (7,?,?)", [("fGamHub", 0), ("fGamOut", 1)])
_c.commit(); _c.row_factory = sqlite3.Row
_scoped, _rows = oc.out_of_scope(_c, of.BASE, ["tGam"], {"tGam": "Gamma"})
_c.close()
check("a link to an out-of-scope table that a consolidation group merged is not listed as out of scope by proxy (it keeps the merged rule), though the cascade still knows it",
      "fGamOut" in _scoped and not any(x["field_id"] == "fGamOut" for x in _rows), [x["field_id"] for x in _rows])
check("the 31st reference field (30 already there) is structural, listed beside the undecided pair", "already has 30 reference fields" in step(h1, "Delta", "run_links")[0]["detail"]
      and any(c["class"] == "structural" for c in step(h1, "Delta", "run_links")[0]["causes"]))
check("a link to a record in no saved file waits, it does not fail: the record with one link set and one waiting is partial", cls["Zeta"] == "partial"
      and step(h1, "Zeta", "run_links")[-1]["outcome_class"] == "partial" and "link(s) wait: 1 in [" in step(h1, "Zeta", "run_links")[-1]["detail"], step(h1, "Zeta", "run_links"))
check("the waiting links are named by link field and the table their records come from, each with its ID",
      re.search(r"1 in \[[^\]]+\] \(fZet\w+\) \(records of \[[^\]]+\] \(t\w+\) are not in Planning yet\)", step(h1, "Zeta", "run_links")[-1]["detail"] or ""), step(h1, "Zeta", "run_links")[-1]["detail"])
check("a partial step is not sent again in later rounds while nothing it waits on changes (it would set no new link and only look like progress)",
      len(step(h1, "Zeta", "run_links")) == 1, [(s["round"], s["outcome_class"]) for s in step(h1, "Zeta", "run_links")])
sent = {}
for p in hfk.link_patches():
    for item in p[2]:
        sent[item["id"]] = sent.get(item["id"], 0) + 1
check("no record's links were sent twice in the run", sent and max(sent.values()) == 1, sent)
check("rounds that only repeat work are not progress: each round's progress names what grew in the database", h1["timings"][-1]["phase"] is None and all(
      (t["progress"] == bool(t["grew"] or t["newly_done"])) for t in h1["timings"] if t["phase"] is None) and h1["rounds_run"] <= 2, [t for t in h1["timings"] if t["phase"] is None])
fixes = {t["table_name"]: t["fix"] for t in h1["tables"]}
check("each table not done carries the one thing that unblocks it", "Link directions" in fixes["Delta"] and fixes["Gamma"] is None and "abandon the field" in fixes["Beta"] and "Fix [Hub] (tHub) first: 1 link(s) of this table wait on records of [Hub] (tHub)" in fixes["Zeta"]
      and "save its records again" in fixes["Zeta"] and fixes["Delta"].startswith("Fix [Delta] (tDel) first."), fixes)
links = {t["table_name"]: (t["table_id"], t["fix_link"]) for t in h1["tables"]}
check("the undecided pair links to Link directions on Stage 1, filtered to that table", links["Delta"][1] == {"href": "/stage1?table=%s#linkdirections" % links["Delta"][0], "label": "Link directions"}, links["Delta"])
check("a data fix links to the Data types page, a record missing from a done table links to saving its records, and a done table has no link",
      links["Beta"][1]["href"] == "/datatypes" and links["Zeta"][1]["href"] == "/stage1#step5" and links["Gamma"][1] is None, links)
check("every fix that has a link is a fix the tool knows, and every link is a page of this app", set(oc.FIX_LINK) <= set(oc.FIX) and all(p.startswith("/") and not p.startswith("//") for p, _ in oc.FIX_LINK.values()))
check("the table ID in a link is URL-encoded", oc.fix_link("direction", "t b&c")["href"] == "/stage1?table=t%20b%26c#linkdirections" and oc.fix_link("transient", "tX") is None and oc.fix_link(None, "tX") is None)
check("no link direction was decided or changed by the run",q(hard_db, "select count(*) from link_direction_events")[0][0] == before_events and q(hard_db, "select * from field_relationships order by airtable_field_id") == before_rel)

# ---- 5. failure memory
h2 = run(hard_db, hard_ex, hfk)
sk = {(s["table_name"], s["action"]): s for s in h2["steps"] if s["outcome_class"] == "skipped"}
check("a second Go skips the needs_decision, data and structural steps with the same inputs, naming the failed run",
      set(sk) == {("Beta", "run_table"), ("Delta", "run_links"), ("Hub", "run_links")} and all(s["skipped_because_run_id"] == h1["run_id"] for s in sk.values())
      and all("same inputs as the failed run " + h1["run_id"] in s["detail"] for s in sk.values()), sorted(sk))
check("a waiting or partial step is never skipped by failure memory: the next Go tries it once", [s["outcome_class"] for s in step(h2, "Zeta", "run_links")][:1] in (["waiting"], ["partial"])
      and len(step(h2, "Zeta", "run_links")) == 1, [s["outcome_class"] for s in step(h2, "Zeta", "run_links")])
check("the skipped steps are counted in the run's end event", q(hard_db, "select steps_skipped from orchestrator_events where run_id=? and event='run_ended'", (h2["run_id"],))[0][0] == 3)
c = sqlite3.connect(hard_db); c.row_factory = sqlite3.Row
ld.decide(c, "T", "fDelHub", "many_to_one", None, "test: decided"); c.commit(); c.close()
h3 = run(hard_db, hard_ex, hfk)
d3 = step(h3, "Delta", "run_links")
check("deciding the pair changes the fingerprint: Delta's links run again, and the result says what changed", d3 and d3[0]["outcome_class"] != "skipped"
      and "the direction of pair [Delta Hub] (fDelHub) was decided" in d3[0]["changed"], d3 and (d3[0]["outcome_class"], d3[0]["changed"]))
check("the partner side (Hub) runs again too and now finishes", step(h3, "Hub", "run_links") and step(h3, "Hub", "run_links")[-1]["outcome_class"] == "done", [s["outcome_class"] for s in step(h3, "Hub", "run_links")])
check("Delta stays structural for its full record type (the 31st reference field)", step(h3, "Delta", "run_links")[-1]["outcome_class"] == "structural", step(h3, "Delta", "run_links")[-1]["detail"])
c = sqlite3.connect(hard_db); c.execute("update table_scope set decision='in' where table_id='tOut'"); c.commit(); c.close()
h4 = run(hard_db, hard_ex, hfk)
g4 = step(h4, "Gamma", "run_links")
check("bringing the target into scope reruns Gamma's links; the result says the target is now in scope", g4 and g4[0]["outcome_class"] != "skipped" and any("[Outside] (tOut) is now in scope" in x for x in g4[0]["changed"]),
      g4 and g4[0]["changed"])
check("and Outside itself is loaded, so Gamma finishes", tclass(h4)["Gamma"] == "done" and tclass(h4)["Outside"] == "done", tclass(h4))
h5 = run(hard_db, hard_ex, hfk)
check("Beta's data step is still skipped with the same inputs", [s["outcome_class"] for s in step(h5, "Beta", "run_table")] == ["skipped"])
conn = sqlite3.connect(hard_db)
oc.Ledger(conn).add_retry(of.BASE, "dev", "wsDev", "tBet", "run_table", "Test Person", "TP", "renamed the field in Planning"); conn.close()
h6 = run(hard_db, hard_ex, hfk)
b6 = step(h6, "Beta", "run_table")
check("a person's Try again reruns only that step, and the result says so", b6 and b6[0]["outcome_class"] == "data" and "a person asked to try this step again" in b6[0]["changed"]
      and [s["outcome_class"] for s in step(h6, "Delta", "run_links")] == ["skipped"], b6 and (b6[0]["outcome_class"], b6[0]["changed"]))
h7 = run(hard_db, hard_ex, hfk, ignore_memory=True)
check("Ignore failure memory runs every step once (none skipped) and is kept on the run", not [s for s in h7["steps"] if s["outcome_class"] == "skipped"] and step(h7, "Beta", "run_table")
      and q(hard_db, "select ignore_memory from orchestrator_runs where run_id=?", (h7["run_id"],))[0][0] == 1, [(s["table_name"], s["outcome_class"]) for s in h7["steps"]])
check("but within that run a failed step is not repeated round after round", len(step(h7, "Delta", "run_links")) == 1)

# ---- 6. the log is append-only and holds no value, token, header or file name
dump = json.dumps([q(hard_db, "select * from %s" % t) for t in oc.LOG_TABLES]) + json.dumps([h1, h2, h3, h4, h5, h6, h7], default=str)
check("no record value, token, header or file name in the log or the results", of.SECRET not in dump and of.TOKEN not in dump and "Bearer" not in dump and "X-Request-Id" not in dump and ".json" not in dump)
ev = [r[0] for r in q(hard_db, "select event from orchestrator_events where run_id=? order by event_id", (h1["run_id"],))]
check("the events of a run: started, rounds and phases in order, then ended", ev[0] == "run_started" and ev[-1] == "run_ended" and ev[1:5] == ["round_started", "phase_started", "phase_finished", "phase_started"], ev)
check("every step row names its stage, Workspace, round, phase and fingerprint parts", all(r[0] == "dev" and r[1] == "wsDev" and r[2] >= 1 and r[3] in ("A", "B") and json.loads(r[4]) for r in
      q(hard_db, "select environment, workspace_key, round, phase, fingerprint_parts_json from orchestrator_steps")))
dels = hfk.deletes() + conv_fk.deletes()
check("no delete of a record or a record type, only Planning's default fields of a record type the step had just created", dels and all("/v2/fields/DEF" in d[1] for d in dels), {d[1] for d in dels if "/v2/fields/DEF" not in d[1]})

# ---- 6b. the report: sections, tables not done by class (needs decision first), keyboard-focusable windows, no value or token
import orchestrator_report as orp
html = orp.report_html(h1, "")
check("the report has the summary, tables not done, timing, skipped steps, the step log and the held-back fields",
      all(x in html for x in ("<h2>Summary</h2>", "<h2>Tables not done</h2>", "<h2>Timing by round and phase</h2>", "<h2>Skipped steps</h2>", "The step log of this run", "Fields a person creates in Planning")))
order1 = [(t["table_name"], t["links_waiting_on"], t["class"]) for t in oc.not_done_order(h1["tables"])]
check("the one link waiting (Zeta's, on a Hub record in no saved file) puts Hub first; the rest go needs decision, data, partial",
      order1[0][:2] == ("Hub", 1) and [x[1] for x in order1[1:]] == [0, 0, 0] and [x[2] for x in order1[1:]] == ["needs_decision", "data", "partial"], order1)
hub1 = [t for t in h1["tables"] if t["table_name"] == "Hub"][0]
check("a table whose records are all loaded but still waited on says to save its records again, after its own fix", "Link directions page" in hub1["fix"] and "save its records again" in hub1["fix"]
      and "Load the target table" not in hub1["fix"], hub1["fix"])
check("the report's tables not done carry refused records, links waiting and what unblocks each", all(x in html for x in ("<th>Refused records</th>", "<th>Links waiting on it</th>", "<th>What unblocks it</th>")))
check("the report lists the field out of scope by proxy with its origin decision", "<h2>Fields out of scope by proxy</h2>" in html and "Gamma Outside" in html and "test: out of scope" in html)
check("every grid sits in a scrolling window that takes keyboard focus, and the step log is collapsed with no script",
      html.count('class="tablewin"') == html.count('class="tablewin" tabindex="0" role="region"') >= 5 and "<details class=\"sec\">" in html and "<script" not in html.lower())
check("the report names what unblocks each table and holds no record value or token", "Link directions page" in html and of.SECRET not in html and of.TOKEN not in html)
check("the report file is named by base and run, plain characters only", orp.file_name(h1) == "%s_%s_report.mhtml" % (of.BASE, h1["run_id"]))
check("the report shows the names in its sentences in bold and carries the styles that fold an ID away", '<b class="ref">[' in html and "details.ref" in html, html[:300])

# ---- 6c. the blocking as numbers: a table whose records Planning refuses, the links of other tables that wait on it, and the table to fix first
bdb, bex = setup("blocking", order=["tAlp", "tBet", "tGam", "tHub"])
bfk = of.Fake(); bfk.fail_records["Hub"] = [400] * 99
br = run(bdb, bex, bfk)
bt = {t["table_name"]: t for t in br["tables"]}
top = oc.not_done_order(br["tables"])
check("the refused records of Hub are counted, and every link in the other tables that waits on them (Alpha 2, Beta 1, Gamma 2)",
      (bt["Hub"]["refused"], bt["Hub"]["links_waiting_on"]) == (2, 5) and all(bt[n]["refused"] == 0 and bt[n]["links_waiting_on"] == 0 for n in ("Alpha", "Beta", "Gamma")),
      [(t["table_name"], t["refused"], t["links_waiting_on"]) for t in br["tables"]])
check("the tables not done are sorted by links waiting, largest first", top[0]["table_name"] == "Hub" and [t["links_waiting_on"] for t in top] == sorted((t["links_waiting_on"] for t in top), reverse=True), top)
check("what unblocks each waiting table names Hub as the table to fix first, with the fix of its records and a link there",
      all(bt[n]["fix_table_id"] == "tHub" and bt[n]["fix"].startswith("Fix [Hub] (tHub) first") and "Fix the value or the type" in bt[n]["fix"] and bt[n]["fix_link"]["href"] == "/datatypes" for n in ("Alpha", "Beta", "Gamma", "Hub")),
      [(t["table_name"], t["fix"]) for t in br["tables"]])
bh = orp.report_html(br, "")
check("the report lists Hub first and names it, with its ID folded away", bh.index("Hub (tHub)") < bh.index("Alpha (tAlp)") and "Fix <b class=\"ref\">[Hub]" in bh.replace('<details class="ref"><summary>[Hub]</summary>', '<b class="ref">[Hub]'), bh[:200])
br2 = run(bdb, bex, bfk)
check("a later Go that skips the refused load by failure memory still shows the numbers", {t["table_name"]: (t["refused"], t["links_waiting_on"]) for t in br2["tables"]}["Hub"] == (2, 5),
      [(t["table_name"], t["refused"], t["links_waiting_on"]) for t in br2["tables"]])
check("the numbers hold no record value or record ID", of.SECRET not in json.dumps(br["tables"]) and "recH" not in json.dumps(br["tables"]))
import blocking as bk
chain = lambda w, s=(): bk.chain("a", w, set(s), str)
check("the table to fix first is found by following the most links waited on, stops at a table with its own fix, and never goes round a circle",
      chain({"a": {"b": 1, "c": 5}, "c": {"d": 1}}) == ["c", "d"] and chain({"a": {"c": 5}, "c": {"d": 1}}, ["c"]) == ["c"] and chain({"a": {"b": 1}, "b": {"a": 9}}) == ["b"] and chain({}) == [])

# ---- 6d. the repair order diagram: what to repair first, with arrows to the tables whose links are held up
import repairdiagram as rd
sev = oc.SEVERITY + ("cancelled",)
check("the records waited for are counted once each and the waiting links kept per pair of tables, as IDs and counts",
      bt["Hub"]["records_needed"] == 2 and sum(w["links"] for w in br["waits"]) == 5 and {w["target_table_id"] for w in br["waits"]} == {"tHub"}, (bt["Hub"], br["waits"]))
m = rd.model(br["tables"], br["waits"], sev)
check("Hub is repair 1 and its box counts the missing records, the links and the tables held up", [r["table_name"] for r in m["repairs"]] == ["Hub"] and (m["repairs"][0]["records"], m["repairs"][0]["links"], m["repairs"][0]["tables"]) == (2, 5, 3)
      and m["repairs"][0]["action"] == rd.SHORT["data"], m["repairs"])
check("the three tables that only wait are on the held-up side, with no repair number", [h["table_name"] for h in m["held"]] == ["Alpha", "Beta", "Gamma"] and not any(h["also"] for h in m["held"]) and sum(a["links"] for a in m["arrows"]) == 5, m["held"])
bh = orp.report_html(br, "")
check("the report draws the repair order before the tables not done, in a keyboard-focusable window, with no script",
      "<h2>Repair order</h2>" in bh and bh.index("<h2>Repair order</h2>") < bh.index("<h2>Tables not done</h2>") and 'aria-label="Repair order diagram (scrollable: use the arrow keys)"><svg' in bh and "<script" not in bh.lower())
check("the diagram holds no record value, record ID or token", all(x not in rd.svg(m) for x in (of.SECRET, of.TOKEN, "recH")))
check("a finished run has no repair order", mr["status"] == "converged" and "<h2>Repair order</h2>" not in orp.report_html(mr, ""))
T = lambda i, cls="data", fix=None, n=0, own="data", un=None: {"table_id": i, "table_name": i, "class": cls, "fix_table_id": fix or i, "records_needed": n, "own_key": own, "unblock_key": un, "refused": 0}
W = lambda s, t, n: {"table_id": s, "target_table_id": t, "links": n}
many = [T("tBig", n=280, un="data"), T("tFew", "needs_decision", n=3, own="direction", un="data"), T("tAlone"), T("tOnly", "waiting", fix="tFew", own="waiting"), T("tSaved", "done", n=1, own=None, un="extract")]
mm = rd.model(many, [W("tOnly", "tFew", 412), W("tFew", "tBig", 350), W("tBig", "tFew", 0), W("tOnly", "tSaved", 1)], sev)
check("the most links per missing record comes first; a table nothing waits on comes last; a table that only waits has no number",
      [r["table_id"] for r in mm["repairs"]] == ["tFew", "tBig", "tSaved", "tAlone"] and [r["order"] for r in mm["repairs"]] == [1, 2, 3, 4], mm["repairs"])
check("a repair with a second problem of its own names it, and a table on both sides says which repair it is",
      mm["repairs"][0]["then"] == rd.SHORT["direction"] and mm["repairs"][1]["then"] is None and {h["table_id"]: h["also"] for h in mm["held"]} == {"tFew": 1, "tOnly": None}, (mm["repairs"], mm["held"]))
loop = rd.model([T("tA", n=1, un="data"), T("tB", n=1, un="data")], [W("tA", "tB", 2), W("tB", "tA", 2)], sev)
check("two tables waiting on each other are both repairs and both held up", [r["table_id"] for r in loop["repairs"]] == ["tA", "tB"] and len(loop["held"]) == 2 and len(loop["arrows"]) == 2)
drawn = rd.svg(mm)
check("the diagram is the same each time and says nothing when there is nothing to repair", drawn == rd.svg(rd.model(list(reversed(many)), [W("tOnly", "tSaved", 1), W("tFew", "tBig", 350), W("tOnly", "tFew", 412)], sev)) and rd.svg(rd.model([], [], sev)) == "")
odd = rd.svg(rd.model([dict(T("tX"), table_name='<b>&"' + "n" * 60)], [], sev))
check("names are escaped and long ones clipped in the box, whole in the hover text", "<b>" not in odd and "&lt;b&gt;&amp;" in odd and "…" in odd and "n" * 60 in odd)
check("every fix key of Run everything has a few words for its box", set(rd.SHORT) == set(oc.FIX))

# ---- 7. Plan sends nothing and writes nothing
counts = [q(hard_db, "select count(*) from %s" % t)[0][0] for t in oc.LOG_TABLES]
nreq = len(hfk.reqs)
c = sqlite3.connect(hard_db); c.row_factory = sqlite3.Row
p = oc.plan(c, of.BASE, "dev", "wsDev", hard_ex); c.close()
check("Plan makes no Workfront call and writes no log row", len(hfk.reqs) == nreq and [q(hard_db, "select count(*) from %s" % t)[0][0] for t in oc.LOG_TABLES] == counts)
check("Plan lists the step it would skip, with the reason, and the tables by state", any(s["table_name"] == "Beta" and not s["run"] and "same inputs as the failed run" in s["reason"] for s in p["steps"])
      and {t["table_name"]: t["state"] for t in p["tables"]}["Alpha"] == "done", p["steps"])
check("Plan shows the known-good sequence from the log", any(x["table_name"] == "Hub" for x in p["known_good"]["sequence"]))

# ---- 8. production refused; uat works
try:
    oc.check_stage("production"); refused = None
except oc.OrchestratorError as e:
    refused = e.message
check("production is refused with a plain message", refused and "production version is not built yet" in refused)
conn = sqlite3.connect(conv_db); conn.row_factory = sqlite3.Row
ctxp = tl.planning_context(cfg, "production", False)
try:
    oc.Run(conn, of.BASE, ctxp, None, conv_ex, "Test Person", "TP"); prun = None
except oc.OrchestratorError as e:
    prun = e.message
try:
    oc.Run(conn, of.BASE, tl.planning_context(cfg, "dev", True), None, conv_ex, "", "TP"); noname = None
except oc.OrchestratorError as e:
    noname = e.message
conn.close()
check("a Run on production is refused before anything happens", prun == refused)
check("a Run needs a name and initials", noname and "name and initials" in noname)
ru = run(conv_db, conv_ex, of.Fake(), stage="uat")
check("the uat stage runs in its own Workspace and converges", ru["status"] == "converged" and ru["workspace_id"] == "wsUat" and all(t["state"] == "done" for t in ru["tables"]), (ru["status"], ru["workspace_id"]))

# ---- 9. Cancel, then Resume repeats no finished step
dbp, ex = setup("cancel")
fk = of.Fake()
conn = sqlite3.connect(dbp); conn.row_factory = sqlite3.Row
ctx = tl.planning_context(cfg, "dev", True); tr = tl.transport(ctx, opener=fk); tr.http.sleep = lambda s: None
rr = oc.Run(conn, of.BASE, ctx, tr, ex, "Test Person", "TP")
rr.stop = lambda: len(rr.steps) >= 2
rc = rr.go(); conn.close()
check("Cancel stops after the current step and records the run as cancelled", rc["status"] == "cancelled" and len(rc["steps"]) == 2
      and q(dbp, "select status from orchestrator_events where run_id=? and event='run_ended'", (rc["run_id"],))[0][0] == "cancelled", (rc["status"], len(rc["steps"])))
first = {(s["table_id"], s["action"]) for s in rc["steps"]}
rs = run(dbp, ex, fk, resume_of=rc["run_id"])
again = {(s["table_id"], s["action"]) for s in rs["steps"]}
check("Resume repeats none of the finished steps and finishes the rest", not (first & again) and rs["status"] == "converged" and {(x["table_id"], x["action"]) for x in rs["unchanged"]} >= first, (first, again))
check("the resumed run names the run it continues", q(dbp, "select resumed_from_run_id from orchestrator_runs where run_id=?", (rs["run_id"],))[0][0] == rc["run_id"])

# ---- 10. the stale rule and the end of an unfinished run
dbp, ex = setup("stale")
conn = sqlite3.connect(dbp); conn.row_factory = sqlite3.Row
led = oc.Ledger(conn)
rr = oc.Run(conn, of.BASE, tl.planning_context(cfg, "dev", True), None, ex, "Test Person", "TP", ledger=led)
rid = rr.start()
u = oc.unfinished_run(led, "dev", "wsDev")
check("a started run without an end event is unfinished, and not stale yet", u and u["run_id"] == rid and not u["stale"] and u["stale_at"], u)
conn.execute("update orchestrator_events set at='2026-01-01T00:00:00Z' where run_id=?", (rid,)); conn.commit()          # the test ages the run; the tool never changes a row
check("once its last event is 12 hours old it is stale", oc.unfinished_run(led, "dev", "wsDev")["stale"])
oc.end_run(led, rid, "stale", detail="ended by the next run")
check("ending it adds a run_ended event (status stale) and leaves no unfinished run", oc.unfinished_run(led, "dev", "wsDev") is None
      and q(dbp, "select status from orchestrator_events where run_id=? and event='run_ended'", (rid,))[0][0] == "stale")
try:
    oc.end_run(led, rid, "converged"); bad = False
except oc.OrchestratorError:
    bad = True
check("ending with any other status is refused", bad)
conn.close()

# ---- 11. without migration 031 the run works, says so and keeps no memory
dbp, ex = setup("nolog", hard=True)
c = sqlite3.connect(dbp)
for t in ("orchestrator_retry_requests", "orchestrator_steps", "orchestrator_events", "orchestrator_runs"):
    c.execute("drop table %s" % t)
c.commit(); c.close()
fk = of.Fake(); fk.refuse_names.add("Bad Field")
n1 = run(dbp, ex, fk)
n2 = run(dbp, ex, fk)
check("without the log tables the run works and says its log is kept for this run only", n1["persistent"] is False and "migration 031" in n1["memory_note"] and n1["status"] == "stopped_no_progress")
check("and the next run has no failure memory: nothing is skipped", not [s for s in n2["steps"] if s["outcome_class"] == "skipped"] and step(n2, "Delta", "run_links"))
check("no table was created in the database", not q(dbp, "select name from sqlite_master where name like 'orchestrator%'"))

# ---- 12. the round cap: a step that keeps making progress and keeps failing (a stub run_table)
dbp, ex = setup("cap")
calls = {"n": 0}
def stub_table(conn, base, table_id, ctx, tr, extract_dir, calls_log, **kw):
    calls["n"] += 1                                         # each call records one new Planning item, so every round really grows the database (progress), and fails transiently
    st = ls.DbState(conn, base, ctx.ws)
    item = {"temp_id": "P-F-stub%d" % calls["n"], "system": "planning", "kind": "field", "table_id": table_id, "field_id": "fStub%d" % calls["n"], "parent": None, "position": None, "name": "Stub"}
    st.begin(item, "dev"); st.set(item["temp_id"], "dev", "FLDSTUB%d" % calls["n"])
    return {"record_type": {"outcome": "reused"}, "fields": [], "records": {"loaded": 1, "failed": 1, "failures": [{"record_id": "recX", "reason": "HTTP 503: busy"}]}, "notes": [], "cancelled": False}
def stub_links(*a, **kw):
    return {"reference_fields": [], "failures": [], "counts": {}, "cancelled": False}
conn = sqlite3.connect(dbp); conn.row_factory = sqlite3.Row
ctx = tl.planning_context(cfg, "dev", True); tr = tl.transport(ctx, opener=of.Fake())
rcap = oc.Run(conn, of.BASE, ctx, tr, ex, "Test Person", "TP", run_table=stub_table, run_links=stub_links).go(); conn.close()
check("the round cap of 5 is honored: the run ends with round_cap after 5 rounds", oc.ROUND_CAP == 5 and rcap["status"] == "round_cap" and rcap["rounds_run"] == 5 and max(s["round"] for s in rcap["steps"]) == 5,
      (rcap["status"], rcap["rounds_run"]))
check("time to converge is the end of the last round that made progress", rcap["time_to_converge"] is not None and rcap["time_to_converge"] <= rcap["total_seconds"] + 0.001)

# ---- 12b. the context part: kept with the step, left out of the hash
_c = sqlite3.connect(hard_db); _c.row_factory = sqlite3.Row
_fp1, _parts1 = oc.fingerprint(_c, of.BASE, "tBet", "run_table", "dev", "wsDev", hard_ex, {"tAlp"}, [], oc.Ledger(_c))
_c.close()
_more = dict(_parts1); _more[oc.CTX + "planning_items_elsewhere"] += 5
_fp2 = oc._sha(json.dumps({k: v for k, v in _more.items() if not k.startswith(oc.CTX)}, sort_keys=True))
check("a run_table step records what the other tables have in Planning as context, outside the fingerprint", oc.CTX + "planning_items_elsewhere" in _parts1 and _fp2 == _fp1)
check("a change of that context is seen (so a waiting step runs again), but it never changes the fingerprint (so failure memory still holds)",
      oc.context_changed(json.dumps(_parts1), _more) and not oc.context_changed(json.dumps(_parts1), _parts1))
check("the result says in plain words what the context change means", oc.what_changed(_parts1, _more, {}, {}) == ["other tables of the base gained record types or fields in Planning"])

# ---- 13. the progress meter: work units, filling within a step, the goal, the time left
now = {"t": 0.0}
m = oc.Meter(lambda: now["t"], 5)
m.start_round(1, 0)
m.start_phase("A", {"tX": 3, "tY": 5}, b_estimate=4)
check("the goal at the start of phase A is phase A plus the estimate of phase B", m.goal_total == 12 and m.snapshot()["goal_pct"] == 0 and m.snapshot()["phase_records_total"] == 6)
m.begin_step(3); m.tick({"phase": "records", "done": 1, "total": 2})
s1 = m.snapshot()
check("a step fills in while it runs, from the records sent", s1["phase_pct"] == 12.5 and s1["phase_records_done"] == 1 and s1["eta_seconds"] is None, s1)
m.tick({"phase": "records", "done": 99, "total": 2})
check("the share inside a step never passes the step's own units", m.snapshot()["phase_pct"] == 25.0)
m.end_step(); now["t"] = 30.0
m.begin_step(5); m.end_step()
s2 = m.snapshot()
check("after phase A the blue bar is full and the yellow shows the share of the goal", s2["phase_pct"] == 100.0 and s2["goal_pct"] == round(100.0 * 8 / 12, 1) and s2["phase_tables_done"] == 2, s2)
check("the time left is estimated from this run's pace once it has gone long enough", s2["eta_seconds"] == 15, s2["eta_seconds"])
m.start_phase("B", {"tX": 2})
check("phase B replaces the estimate with the real count, so the goal can move", m.goal_total == 10 and m.snapshot()["phase_pct"] == 0)
m.begin_step(2); m.tick({"phase": "links", "done": 1, "total": 1}); m.end_step(); m.finish()
check("at the end both bars are full and no time is left to estimate", m.snapshot()["goal_pct"] == 100.0 and m.snapshot()["phase_pct"] == 100.0 and m.snapshot()["eta_seconds"] is None)

dbp, ex = setup("meter")
conn = sqlite3.connect(dbp); conn.row_factory = sqlite3.Row
ctx = tl.planning_context(cfg, "dev", True); tr = tl.transport(ctx, opener=of.Fake()); tr.http.sleep = lambda s: None
mrun = oc.Run(conn, of.BASE, ctx, tr, ex, "Test Person", "TP", batch=1)
snaps = []
mrun.progress = lambda p: snaps.append(mrun.meter.snapshot())
mres = mrun.go(); conn.close()
a_snaps = [x for x in snaps if x["phase"] == "A"]
check("a real run: phase A counts the records of the four tables from the Stage 1 profile before they are registered (8: the profile says Gamma has 2, its file holds 1) and fills as they are sent", a_snaps and a_snaps[0]["phase_records_total"] == 8 and a_snaps[0]["phase_tables_total"] == 4
      and max(x["phase_records_done"] for x in a_snaps) >= 6, [(x["phase_records_done"], x["phase_records_total"]) for x in a_snaps][:12])
check("every reading is a share from 0 to 100, and the whole-run bar never goes back within a round", all(0 <= x["phase_pct"] <= 100 and 0 <= x["goal_pct"] <= 100 for x in snaps)
      and all(b["goal_pct"] >= a["goal_pct"] for a, b in zip(snaps, snaps[1:]) if a["round"] == b["round"]), [x["goal_pct"] for x in snaps])
check("at the end of the run the meter is full", mres["status"] == "converged" and mrun.meter.snapshot()["goal_pct"] == 100.0)

# ---- the owner's UAT message (29 November 2026), rebuilt with fabricated names and IDs: every name is bracketed with its ID, codes are in parentheses
FJ, FO, TJ, TC = "fldJoinAAAAAAAAA1", "fldOwnrAAAAAAAA1", "tblJoinAAAAAAAA1", "tblCustAAAAAAAA1"
uat = {"reference_fields": [{"field_id": FJ, "field_name": "Joinlist", "target_table_id": TJ, "status": "failed", "reason": "HTTP 400 {\"code\": \"INVALID_DATA\"}"},
                            {"field_id": FO, "field_name": "Owner", "target_table_id": TC, "status": "existing", "reason": ""}],
       "failures": [{"record_id": "recA%d" % i, "reason": "Planning refused this update HTTP 400", "fields": [{"field_id": FO, "field_name": "Owner"}]} for i in range(4)],
       "counts": {"links_waiting": 6852, "links_set": 3},
       "waiting_by_field": [{"field_id": FJ, "field_name": "Joinlist", "target_table_id": TJ, "target_table_name": "Join Table", "status": "failed", "links": 6800},
                            {"field_id": FO, "field_name": "Owner", "target_table_id": TC, "target_table_name": "Customers", "status": "existing", "links": 52}]}
ucls, ucauses = oc.classify_links(uat, {TJ, TC}, {TJ: "Join Table", TC: "Customers"})
udetail = oc.detail_of(ucauses)
check("a refused reference field names its link field in brackets with its ID, and the codes in parentheses",
      "the reference field of link [Joinlist] (%s) was refused (HTTP 400, INVALID_DATA)" % FJ in udetail, udetail)
check("refused records name the link fields their update carried", "4 record(s) were refused while setting [Owner] (%s) (HTTP 400)" % FO in udetail, udetail)
check("the waiting links are split by link field and say why each waits",
      oc.waiting_text(6852, uat["waiting_by_field"]) == "6852 link(s) wait: 6800 in [Joinlist] (%s) (its reference field was refused), 52 in [Owner] (%s) (records of [Customers] (%s) are not in Planning yet)" % (FJ, FO, TC),
      oc.waiting_text(6852, uat["waiting_by_field"]))
check("no code is written in square brackets any more", "[HTTP" not in udetail and "[INVALID" not in udetail, udetail)
check("a blocked link names its partner field and the partner's table with their IDs",
      oc.classify_links({"reference_fields": [{"field_id": FO, "field_name": "Owner", "target_table_id": TC, "status": "blocked",
                                               "pair": {"field_id": "fldBackAAAAAAAA1", "field_name": "Back", "table_id": TC, "table_name": "Customers"}}], "counts": {}}, {TC}, {TC: "Customers"})[1][0]["text"]
      == "the direction of link [Owner] (%s) (pair: [Back] (fldBackAAAAAAAA1) in [Customers] (%s)) is not decided" % (FO, TC))
check("an older result without the split by field keeps the plain total", oc.waiting_text(5, []) == "5 link(s) wait for records that are not in Planning yet")
uh = orp.report_html(dict(h1, tables=[dict(h1["tables"][0], state="again", **{"class": ucls, "causes": ucauses})]), "")
check("in the report, a name with an Airtable ID is folded into a <details> and the codes are in code style",
      '<details class="ref"><summary>[Joinlist]</summary> (<span class="refid">%s</span>)</details>' % FJ in uh and '<code class="errcode">INVALID_DATA</code>' in uh)

# ---- abandoning an empty field from the result (abandonoffer.py): offered only when empty, recorded with who, when and why, never automatic, and the table runs again
def empty_base(name):
    db, ex = setup(name)
    c = sqlite3.connect(db); c.row_factory = sqlite3.Row
    for tid, tname, fid, fname, typ, target in (("tBet", "Beta", "fBetEmpty", "Empty Bad", "singleLineText", None), ("tHub", "Hub", "fHubBad", "Hub Empty Link", "multipleRecordLinks", "tAlp")):
        c.execute("insert into airtable_fields(base_id, table_id, table_name, field_id, field_name, data_type, linked_table_id, prefers_single_record_link, row_count, null_count, updated_at) "
                  "values (?,?,?,?,?,?,?,0,2,2,'2026-01-01 10:00:00.000000')", (of.BASE, tid, tname, fid, fname, typ, target))
    for tid in ("tAlp", "tBet", "tGam", "tHub"):
        c.execute("insert into api_call_log(source_system, purpose, http_method, endpoint, base_id, table_id, success) values ('Airtable','profile_page','GET','/x',?,?,1)", (of.BASE, tid))
    c.commit()
    ld.sync(c, [r for r in c.execute("select * from airtable_fields")]); c.commit()
    ld.decide(c, "T", "fHubBad", "many_to_one", None, "test"); c.commit(); c.close()
    return db, ex


def with_conn(db, fn_):
    c = sqlite3.connect(db); c.row_factory = sqlite3.Row
    try:
        return fn_(c)
    finally:
        c.close()


def plan_of(db, ex):
    return with_conn(db, lambda c: oc.plan(c, of.BASE, "dev", "wsDev", ex))


def prints(db, ex, table):
    return with_conn(db, lambda c: [oc.fingerprint(c, of.BASE, table, a, "dev", "wsDev", ex, {"tAlp", "tBet", "tGam", "tHub"}, oc.link_fields_of(c, of.BASE, [table])[table], oc.Ledger(c))[0] for a in oc.ACTIONS])


def refused(fn_):
    try:
        fn_()
    except fs.StoreError as e:
        return e.message
    return None


db, ex = empty_base("abandon")
fk = of.Fake(); fk.refuse_names |= {"Empty Bad", "Hub Empty Link"}
r = run(db, ex, fk)
offered = {t["table_name"]: {o["field_id"]: o for o in t["abandon"]} for t in r["tables"]}
check("the refused empty field is named on its table with its null count and offered", offered["Beta"]["fBetEmpty"]["can_abandon"] and (offered["Beta"]["fBetEmpty"]["rows"], offered["Beta"]["fBetEmpty"]["nulls"]) == (2, 2), offered)
check("so is the empty link whose reference field was refused", offered["Hub"]["fHubBad"]["can_abandon"] and tclass(r)["Hub"] == "data", (offered, tclass(r)))
check("a run abandons nothing by itself", q(db, "select count(*) from field_names where abandoned=1")[0][0] == 0)
rid = r["run_id"]
rh = orp.report_html(r, "")
check("the report lists the empty fields a person can abandon, with the null count", "Empty fields a person can abandon" in rh and "(null count 2 of 2 rows)" in rh)
base_row = {"field_id": "fX", "field_name": "X", "table_id": "tX", "table_name": "T", "data_type": "singleLineText", "profiled": 1, "row_count": 5, "null_count": 5}
off = lambda grouped=(), decision=None, **kw: ao.offer(dict(base_row, **kw), set(grouped), decision, "run1")
check("not offered: one value, a checkbox, not profiled, or in a consolidation group; each says why",
      [(o["can_abandon"], o["why_not"]) for o in (off(null_count=4), off(data_type="checkbox"), off(profiled=0), off(grouped=["fX"]))]
      == [(False, "has values"), (False, "checkbox: an unchecked box is stored as false, never empty"), (False, "not profiled yet"), (False, "in a consolidation group")])
check("a recorded actor keeps the initials and fits the limit", ao.actor("Test Person", "TP") == "Test Person (TP)" and len(ao.actor("N" * 80, "I" * 10)) <= fs.ACTOR_MAX and ao.actor("N" * 80, "IJ").endswith("(IJ)"))
ab = lambda fid, typed=None, extract=ex: with_conn(db, lambda c: ao.abandon(c, of.BASE, extract, rid, fid, "Test Person", "TP", typed))
check("a field with values is refused by the server too", "has values" in (refused(lambda: ab("fBetName")) or ""), refused(lambda: ab("fBetName")))
other = os.path.join(tmp, "abandon_other"); shutil.copytree(ex, other)
path = os.path.join(other, of.BASE, "tBet.json")
doc = json.load(open(path)); doc["records"][0]["fields"]["fBetEmpty"] = of.SECRET; json.dump(doc, open(path, "w"))
msg = refused(lambda: ab("fBetEmpty", extract=other)) or ""
check("refused when the saved record file holds a value the profile does not know of, with a count and never the value", "in 1 record(s)" in msg and of.SECRET not in msg, msg)
check("a blank typed reason, one too long and one with control characters are refused", all(refused(lambda t=t: ab("fBetEmpty", t)) for t in ("   ", "x" * (offered["Beta"]["fBetEmpty"]["reason_room"] + 1), "a\x07b")))
check("and none of those refusals recorded anything", q(db, "select count(*) from field_names where abandoned=1")[0][0] == 0 and q(db, "select count(*) from name_events where event_type='abandon'")[0][0] == 0)
check("before the decision the next Go would skip the failed step", [s["run"] for s in plan_of(db, ex)["steps"] if s["table_id"] == "tBet"] == [False])
before = {t: prints(db, ex, t) for t in ("tAlp", "tBet", "tGam")}
ab("fBetEmpty")
row = q(db, "select abandoned, abandoned_by, abandoned_at, abandoned_reason from field_names where airtable_field_id='fBetEmpty'")[0]
facts = "Empty in the profile (null count 2 of 2 rows). Abandoned from Run everything run %s." % rid
check("one call records who, when and why: the null count and the run", row[0] == 1 and row[1] == "Test Person (TP)" and row[2] and row[3] == facts, row)
check("and the history has the event", q(db, "select count(*) from name_events where event_type='abandon'")[0][0] == 1)
check("a second abandon is refused and keeps the first decision", "already abandoned" in (refused(lambda: ab("fBetEmpty", "again")) or ""))
ab("fHubBad", "nobody uses it" + " " * 3)
check("a typed reason is stored after the facts", q(db, "select abandoned_reason from field_names where airtable_field_id='fHubBad'")[0][0] == facts + " Reason given: nobody uses it")
after = {t: prints(db, ex, t) for t in ("tAlp", "tBet", "tGam")}
check("the abandon changes the fingerprint of its own table only", before["tBet"] != after["tBet"] and before["tAlp"] == after["tAlp"] and before["tGam"] == after["tGam"], (before, after))
pb = [s for s in plan_of(db, ex)["steps"] if s["table_id"] == "tBet" and s["action"] == "run_table"]
check("Plan: the skipped table runs on the next Go, and says the abandon decisions changed", pb and pb[0]["run"] and any("abandon decisions" in c for c in pb[0]["changed"]), pb)
r2 = run(db, ex, fk)
check("the next Go runs it and finishes it", [s["outcome_class"] for s in step(r2, "Beta", "run_table")] == ["done"] and tclass(r2)["Beta"] == "done", (step(r2, "Beta", "run_table"), tclass(r2)))
check("a table whose only link was abandoned is not held back by the old links failure", step(r2, "Hub", "run_links") == [] and tclass(r2)["Hub"] == "done" and r2["status"] == "converged", (r2["status"], r2["tables"]))
check("no record value reached the decisions", of.SECRET not in json.dumps(q(db, "select * from field_names")) + json.dumps(q(db, "select * from name_events")))

shutil.rmtree(tmp, ignore_errors=True)
print("ALL PASS" if ok else "FAILURES")
sys.exit(0 if ok else 1)
