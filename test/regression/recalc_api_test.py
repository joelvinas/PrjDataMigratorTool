"""HTTP test of the recalculation candidates beside Prune stale fields (/api/prune/recalc...) against the running app and a FAKE Workfront served from this script
(loadtable_fixture). Fabricated tables, formulas and records; a fake bearer token.
Covers: the candidates come with their class, remainder and default choice and need NO Workfront call; without migration 033 a save is refused with the plain message and
the CSV still downloads; with it the first save writes every candidate (not the link), a second identical save writes nothing, an unticked box needs a reason, name and
initials are required, production is refused; Run prune saves the choices first with the audit's run ID, and its report carries the section with formula text as plain
text; no token or record value in any response, CSV, report or the server's log."""
import csv, io, json, os, quopri, sqlite3, sys, time, urllib.error, urllib.request, zipfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
B = "http://127.0.0.1:8765"
ok = True
seen = []
def check(n, c, x=""):
    global ok; ok &= bool(c); print(("PASS " if c else "FAIL ") + n, "" if c else str(x)[:700])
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
for _t in ("recalc_decisions", "prune_items", "prune_events", "prune_runs"): _d.execute("drop table if exists " + _t)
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
Q = {"base_id": BASE, "stage": "dev"}
def bundle():
    s, data, _h = call("GET", "/api/reports/bundle.zip?stage=dev&workspace_id=wsDev", raw=True)
    z = zipfile.ZipFile(io.BytesIO(data))
    return s, {n: z.read(n) for n in z.namelist()}

orig = fx.set_config()
try:
    # ---- the base: Orders and Customers loaded, the link made; then a rollup and three formulas that read it are added, and Customers is set out of scope
    for t in ("tB", "tA"):
        post("/api/emergency/start", {"base_id": BASE, "table_id": t, "confirm": conf(t)}); poll()
    post("/api/emergency/links", {"base_id": BASE, "table_id": "tA", "send": True, "confirm": conf("tA")}); poll()
    s, files = bundle()
    check("the reports zip has no recalculation part while nothing is out of scope", s == 200 and not any(n.startswith("6_Recalculation_candidates/") for n in files), sorted(files))
    db = sqlite3.connect(DBF)
    extra = [("fA5", "Customer Score", "rollup", None, "number", "fA4", "fB1"),
             ("fA7", "Label", "formula", '{Order Name} & " - " & {Customer Score}', "singleLineText", None, None),
             ("fA8", "Double Score", "formula", "{Customer Score} * 2", "number", None, None),
             ("fA9", "Score Plus Length", "formula", "{Customer Score} + LEN({Order Name})", "number", None, None)]
    for fid, name, typ, text, res, link, src in extra:
        db.execute("insert into airtable_fields(base_id, table_id, table_name, field_id, field_name, data_type, formula_text, result_type, source_link_field_id, source_field_id, updated_at) "
                   "values (?,?,?,?,?,?,?,?,?,?,'2026-01-01 10:00:00.000000')", (BASE, "tA", "Orders", fid, name, typ, text, res, link, src))
    db.execute("update table_scope set decision='out', decided_by='JV', reason='fabricated: customers retired' where table_id='tB'"); db.commit(); db.close()

    # ---- 1. the candidates, without the ledger
    n0 = len(fake.reqs)
    s, r = post("/api/prune/recalc", Q)
    rows = {x["field_id"]: x for x in r.get("rows", [])}
    check("the candidates need no Workfront call", s == 200 and len(fake.reqs) == n0, (s, r))
    check("every field out of scope by proxy is a row: the link, the rollup and the three formulas", sorted(rows) == ["fA4", "fA5", "fA7", "fA8", "fA9"], sorted(rows))
    check("the classes: a text join changes meaning, a factor is not reducible, an added term is a partial total",
          (rows["fA7"]["class"], rows["fA8"]["class"], rows["fA9"]["class"], rows["fA5"]["class"], rows["fA4"]["class"])
          == ("REDUCIBLE_CHANGED_MEANING", "NOT_REDUCIBLE", "REDUCIBLE_ADDITIVE", "NOT_REDUCIBLE", ""), {k: v["class"] for k, v in rows.items()})
    check("the partial total's remainder in both forms, and its sentence says partial total", rows["fA9"]["remainder_readable"] == "LEN(Orders[Order Name])"
          and rows["fA9"]["remainder_planning"] == "LEN({Order Name})" and "partial total" in rows["fA9"]["consequence"], rows["fA9"])
    check("the link is a broken link, safe to lose, naming the out table", rows["fA4"]["consequence"].startswith("Broken link, safe to lose: it points at [Customers] (tB)"), rows["fA4"]["consequence"])
    check("the made link field shows as created in Planning", rows["fA4"]["planning_status"].startswith("created in Planning: record type "), rows["fA4"]["planning_status"])
    check("every decidable row starts as Drop by default, not saved", all(rows[f]["decision"] == "drop" and not rows[f]["saved"] and rows[f]["reason"].startswith("Default: dropped") for f in ("fA5", "fA7", "fA8", "fA9")))
    check("without migration 033 the answer says the choices are not being saved", r["ledger_ready"] is False and "migration 033" in r["ledger_note"] and r["counts"]["links"] == 1, r.get("ledger_note"))
    choices = [{"field_id": f, "decision": "drop", "level": "default", "reason": ""} for f in ("fA5", "fA7", "fA8", "fA9")]
    s, r = post("/api/prune/recalc/save", dict(Q, choices=choices, **ACTOR))
    check("without migration 033 a save is refused with the plain message", s == 409 and "migration 033" in r["error"], (s, r))
    s, data, heads = call("GET", "/api/prune/recalc.csv?base_id=%s&stage=dev" % BASE, raw=True)
    table = list(csv.reader(io.StringIO(data.decode("utf-8-sig"))))
    check("the CSV downloads with one row per candidate and the choice columns", s == 200 and "recalc_candidates.csv" in heads.get("Content-Disposition", "") and len(table) == 6
          and table[0][-6:] == ["decision", "decided_by_level", "decided_by", "decided_at", "reason", "predates_change"], table[:2])

    # ---- 2. with migration 033
    db = sqlite3.connect(DBF); db.executescript(open(os.path.join("sql", "migration_033_add_recalc_decisions.sql"), encoding="utf-8").read()); db.commit(); db.close()
    s, r = post("/api/prune/recalc/save", dict(Q, choices=choices, actor_name="", actor_initials=""))
    check("a save needs a name and initials", s == 400 and "name and initials" in r["error"], (s, r))
    later = [dict(c, decision="rebuild_later", level="field") if c["field_id"] == "fA9" else c for c in choices]
    s, r = post("/api/prune/recalc/save", dict(Q, choices=later, **ACTOR))
    check("an unticked box needs a reason", s == 400 and "[Score Plus Length] (fA9)" in r["error"], (s, r))
    s, r = post("/api/prune/recalc/save", dict(Q, stage="production", choices=choices, **ACTOR))
    check("production is refused", s == 400 and "production" in r["error"], (s, r))
    s, r = post("/api/prune/recalc/save", dict(Q, choices=choices, **ACTOR))
    check("the first save writes every candidate, the link excluded", s == 200 and r["written"] == 4 and r["unchanged"] == 0 and r["ledger_ready"], r)
    s, r = post("/api/prune/recalc/save", dict(Q, choices=choices, **ACTOR))
    check("the same choices again write nothing", s == 200 and r["written"] == 0 and r["unchanged"] == 4, r)

    # ---- 3. Run prune saves the choices first, with the audit's run ID; its report has the section
    db = sqlite3.connect(DBF); db.executescript(open(os.path.join("sql", "migration_032_add_prune_ledger.sql"), encoding="utf-8").read()); db.commit(); db.close()
    post("/api/prune/workspace", {"stage": "dev"})
    s, a = post("/api/prune/audit", Q)
    later = [dict(c, decision="rebuild_later", level="field", reason="the summary needs it") if c["field_id"] == "fA9" else c for c in choices]
    dec = [{"planning_field_id": c["planning_field_id"], "decision": "delete", "level": "table"} for c in a["candidates"]]
    s, r = post("/api/prune/run", dict(Q, run_id=a["run_id"], decisions=dec, choices=later, approved=True, workspace_id="wsDev", **ACTOR))
    j = poll()
    check("the prune run started and finished", s == 200 and j and j["status"] == "done", (s, r, j))
    db = sqlite3.connect(DBF)
    got = db.execute("select field_id, decision, prune_run_id, reason from recalc_decisions order by decision_id desc limit 1").fetchone()
    db.close()
    check("Run prune saved the changed choice first, with the audit's run ID", got == ("fA9", "rebuild_later", a["run_id"], "the summary needs it"), got)
    name = j["result"]["files"][0]
    s, data, heads = call("GET", "/api/prune/report?file=" + name, raw=True)
    text = quopri.decodestring(data).decode("utf-8", "replace")      # the MHTML body is quoted-printable
    check("the report carries the Recalculation candidates section, with formula text as plain text", "Recalculation candidates" in text and "Orders[Order Name]" in text
          and "Rebuild later" in text and "the summary needs it" in text, s)
    s, r = post("/api/prune/recalc", dict(Q, run_id=a["run_id"]))
    rows = {x["field_id"]: x for x in r["rows"]}
    check("after the run the choice shows who and when", rows["fA9"]["decision"] == "rebuild_later" and rows["fA9"]["decided_by"] == "Test Person (TP)", rows["fA9"])

    # ---- 4. the Migration reports zip
    s, files = bundle()
    s2, files2 = bundle()
    cand = list(csv.reader(io.StringIO(files.get("6_Recalculation_candidates/recalc_candidates.csv", b"").decode("utf-8-sig"))))
    opened = list(csv.reader(io.StringIO(files.get("6_Recalculation_candidates/rebuild_later_open.csv", b"").decode("utf-8-sig"))))
    check("the zip carries both CSVs, one row per candidate with the base, and the open rebuild-later list", s == 200 and len(cand) == 6 and cand[0][0] == "base_id"
          and cand[1][0] == BASE and [r[cand[0].index("field_id")] for r in opened[1:]] == ["fA9"], (sorted(files), cand[:2], opened))
    check("the recalculation CSVs are byte-identical across two builds", files["6_Recalculation_candidates/recalc_candidates.csv"] == files2["6_Recalculation_candidates/recalc_candidates.csv"]
          and files["6_Recalculation_candidates/rebuild_later_open.csv"] == files2["6_Recalculation_candidates/rebuild_later_open.csv"])
    ov = files["00_Overview.html"].decode("utf-8")
    check("the overview counts the candidates by class and by choice and lists the files", "6. Recalculation candidates" in ov and "Rebuild later" in ov and "Reducible: partial total" in ov
          and "7. What is in this bundle" in ov and "rebuild_later_open.csv" in ov)
    seen.extend(v.decode("utf-8", "replace") for k, v in files.items() if k.endswith((".csv", ".html")))

    folder = os.path.join("out", "prune")
    alltext = "\n".join(seen) + "".join(open(os.path.join(folder, f), encoding="utf-8", errors="replace").read() for f in os.listdir(folder))
    check("no token and no record value in any response, CSV or report", TOKEN not in alltext and "SECRETVALUE" not in alltext)
    slog = open("server.log", encoding="utf-8", errors="replace").read() if os.path.exists("server.log") else ""
    check("no token in the server's log", TOKEN not in slog)
finally:
    open("config.json", "w", encoding="utf-8").write(orig)
    srv.shutdown()

print("ALL OK" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
