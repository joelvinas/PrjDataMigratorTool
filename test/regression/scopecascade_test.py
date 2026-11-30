"""Tests for fields that are out of scope by proxy (src/scopecascade.py) and how Git-R-Done and Run everything treat them. Fabricated names and values, a fake token, a FAKE Planning
(orchfake.Fake): no network.
Covers: only a signed 'out' decision counts (an undecided table is in scope); a link to an out table, a lookup, rollup or count through it, a formula that reads one of those and a
lookup through an in-scope link of such a formula are all out of scope by proxy, with the shortest chain and every origin decision (who, when, why); the same answer whatever the row
order; Run everything converges with no structural, needs-decision or waiting step caused by scope, creates none of those fields, never checks the direction of an undecided pair with
an out table and never sets those links; the result, the Plan, the reports, the formula pre-check and the second-visit list name each field with its origin decision; bringing the
table back into scope reruns the steps, makes the reference field and reopens the records that finished without it; no record value, token or header in any output."""
import json, os, sqlite3, sys, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.join(ROOT, "test", "regression"))
import orchfake as of, orchestrator as oc, orchestrator_report as orp, scopecascade as sc, tableload as tl, linkdirections as ld
import emergency as em, emergency_links as el, emergency_report as er
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ok = True
def check(n, c, x=""):
    global ok; ok &= bool(c); print(("PASS " if c else "FAIL ") + n, "" if c else str(x)[:900])


# ------------------------------------------------------------------ 1. the rule itself, on plain dicts
def F(fid, table, name, typ, **kw):
    return dict(field_id=fid, table_id=table, table_name={"tA": "Able", "tB": "Baker", "tC": "Cobalt", "tD": "Dune", "tE": "Echo"}[table], field_name=name, data_type=typ, **kw)
rows = [F("fA0", "tA", "Able Name", "singleLineText"),
        F("fA1", "tA", "To Baker", "multipleRecordLinks", linked_table_id="tB"),
        F("fA2", "tA", "Baker Names", "multipleLookupValues", source_link_field_id="fA1", source_field_id="fB0"),
        F("fA3", "tA", "Baker Count", "count", source_link_field_id="fA1"),
        F("fA4", "tA", "Baker Score", "formula"),
        F("fA5", "tA", "Score Twice", "formula"),
        F("fA6", "tA", "Plain", "formula"),
        F("fA7", "tA", "To Cobalt", "multipleRecordLinks", linked_table_id="tC"),
        F("fA8", "tA", "To Dune", "multipleRecordLinks", linked_table_id="tD"),
        F("fA9", "tA", "To Echo", "multipleRecordLinks", linked_table_id="tE"),
        F("fAx", "tA", "Both Outs", "formula"),
        F("fC1", "tC", "To Able", "multipleRecordLinks", linked_table_id="tA"),
        F("fC2", "tC", "Able Score", "multipleLookupValues", source_link_field_id="fC1", source_field_id="fA5"),
        F("fC3", "tC", "Able Names", "multipleLookupValues", source_link_field_id="fC1", source_field_id="fA0"),
        F("fB0", "tB", "Baker Name", "singleLineText"),
        F("fB1", "tB", "To Able", "multipleRecordLinks", linked_table_id="tA")]
REFS = {"fA4": ["fA2"], "fA5": ["fA4"], "fA6": ["fA0"], "fAx": ["fA9", "fA4"]}
OUT = {"tB": {"table_id": "tB", "table_name": "Baker", "decided_by": "JV Tester", "decided_at": "2026-11-20 10:00:00", "reason": "fabricated: not migrated"},
       "tE": {"table_id": "tE", "table_name": "Echo", "decided_by": "AB", "decided_at": "2026-11-21 09:00:00", "reason": "fabricated: retired"}}
fields = {r["field_id"]: r for r in rows}
got = sc.compute(fields, OUT, lambda fid: REFS.get(fid, []))
check("exactly the fields that rely on an out table are out of scope by proxy (Dune, with no decision, is in scope; the out table's own fields are not listed)",
      sorted(got) == ["fA1", "fA2", "fA3", "fA4", "fA5", "fA9", "fAx", "fC2"], sorted(got))
check("each field has its kind and its depth from the link", [(got[k]["kind"], got[k]["depth"]) for k in ("fA1", "fA2", "fA3", "fA4", "fA5", "fC2")]
      == [("link", 0), ("lookup", 1), ("count", 1), ("formula", 2), ("formula", 3), ("lookup", 4)], {k: (v["kind"], v["depth"]) for k, v in got.items()})
check("the chain runs from the field to the link, across tables", got["fC2"]["chain"] == ["Able Score", "Score Twice", "Baker Score", "Baker Names", "To Baker"] and got["fC2"]["link_target_table_name"] == "Baker",
      got["fC2"]["chain"])
check("a field that relies on two out tables names both decisions, sorted", [o["table_name"] for o in got["fAx"]["origins"]] == ["Baker", "Echo"], got["fAx"]["origins"])
check("the reason names the origin decision: who, when and why", "[Baker] (tB) is out of scope (decided by JV Tester on 2026-11-20 10:00:00: fabricated: not migrated)" in got["fC2"]["reason"]
      and got["fC2"]["reason"].startswith("out of scope by proxy: it relies on [Able Score] (fC2) -> [Score Twice] (fA5)"), got["fC2"]["reason"])
check("a link's own reason says what it links to", got["fA1"]["reason"].startswith("out of scope by proxy: it links to [Baker] (tB)."), got["fA1"]["reason"])
again = sc.compute(dict(reversed(list(fields.items()))), OUT, lambda fid: REFS.get(fid, []))
check("the same answer whatever order the rows come in", json.dumps(again, sort_keys=True) == json.dumps(got, sort_keys=True))
check("no out table, nothing out of scope", sc.compute(fields, {}, lambda fid: REFS.get(fid, [])) == {})
loop = dict(fields, fL1=F("fL1", "tA", "Loop One", "formula"), fL2=F("fL2", "tA", "Loop Two", "formula"))
lg = sc.compute(loop, OUT, lambda fid: {"fL1": ["fL2", "fA1"], "fL2": ["fL1"]}.get(fid, REFS.get(fid, [])))
check("a loop of formulas settles: both are out, with the origin", lg["fL1"]["depth"] == 1 and lg["fL2"]["depth"] == 2 and [o["table_name"] for o in lg["fL2"]["origins"]] == ["Baker"])
check("the report rows are one per field and origin decision", len(sc.report_rows([got["fAx"], got["fA1"]])) == 3 and sc.report_rows([got["fA1"]])[0][5:] == ["JV Tester", "2026-11-20 10:00:00", "fabricated: not migrated"])


# ------------------------------------------------------------------ 2. a fabricated base through Git-R-Done and Run everything
BASE = of.BASE
SECRET = of.SECRET
tmp = tempfile.mkdtemp(prefix="scope_")
dbp, ex, cfg = os.path.join(tmp, "s.db"), os.path.join(tmp, "extract"), os.path.join(tmp, "config.json")
of.config(cfg)
TABLES = (("tAlp", "Alpha"), ("tBra", "Bravo"), ("tCha", "Charlie"))
names = dict(TABLES)
c = sqlite3.connect(dbp); c.row_factory = sqlite3.Row
c.executescript(open(os.path.join(ROOT, "sql", "DatabaseSchemaLibrary.sql"), encoding="utf-8").read())
for tid, nm in TABLES:
    c.execute("insert into airtable_tables(table_id, base_id, table_name, primary_field_id) values (?,?,?,?)", (tid, BASE, nm, "f%sName" % tid[1:]))
def fld(tid, fid, name, typ, **kw):
    cols = dict(base_id=BASE, table_id=tid, table_name=names[tid], field_id=fid, field_name=name, data_type=typ, row_count=2, null_count=0, updated_at="2026-01-01 10:00:00.000000", **kw)
    c.execute("insert into airtable_fields(%s) values (%s)" % (",".join(cols), ",".join("?" * len(cols))), list(cols.values()))
for tid, nm in TABLES:
    fld(tid, "f%sName" % tid[1:], nm + " Name", "singleLineText", is_primary_field=1)
fld("tAlp", "fAlpBra", "To Bravo", "multipleRecordLinks", linked_table_id="tBra", inverse_link_field_id="fBraAlp", prefers_single_record_link=0)
fld("tBra", "fBraAlp", "To Alpha", "multipleRecordLinks", linked_table_id="tAlp", inverse_link_field_id="fAlpBra", prefers_single_record_link=0)
fld("tAlp", "fAlpLook", "Bravo Names", "multipleLookupValues", source_link_field_id="fAlpBra", source_field_id="fBraName", result_type="singleLineText")
fld("tAlp", "fAlpCnt", "Bravo Count", "count", source_link_field_id="fAlpBra")
fld("tAlp", "fAlpScore", "Bravo Score", "formula", formula_text="CONCATENATE({Bravo Names}, \"x\")", result_type="singleLineText")
fld("tAlp", "fAlpTwice", "Score Twice", "formula", formula_text="CONCATENATE({Bravo Score}, {Bravo Score})", result_type="singleLineText")
fld("tAlp", "fAlpLinkTxt", "Bravo Link Text", "formula", formula_text="CONCATENATE({To Bravo}, \"\")", result_type="singleLineText")
fld("tAlp", "fAlpCha", "To Charlie", "multipleRecordLinks", linked_table_id="tCha", prefers_single_record_link=0)
fld("tCha", "fChaAlp", "To Alpha", "multipleRecordLinks", linked_table_id="tAlp", prefers_single_record_link=0)
fld("tCha", "fChaScore", "Alpha Score", "multipleLookupValues", source_link_field_id="fChaAlp", source_field_id="fAlpTwice", result_type="singleLineText")
c.execute("insert into table_scope(base_id, table_id, decision, decided_by, decided_at, reason) values (?,?,?,?,?,?)", (BASE, "tBra", "out", "JV Tester", "2026-11-20 10:00:00", "fabricated: not migrated"))
c.commit()
ld.sync(c, [r for r in c.execute("select * from airtable_fields")]); c.commit()
for fid in ("fAlpCha", "fChaAlp"):                       # the pair To Bravo / To Alpha is deliberately left UNDECIDED: an out-of-scope link must not ask for a direction
    ld.decide(c, "T", fid, "many_to_one", None, "test")
c.commit(); c.close()
os.makedirs(os.path.join(ex, BASE))
def save(tid, recs):
    with open(os.path.join(ex, BASE, tid + ".json"), "w") as f:
        json.dump({"format": "airtable-table-extract/1", "base_id": BASE, "table_id": tid, "table_name": names[tid], "records": recs}, f)
v = lambda s: SECRET + " " + s
save("tAlp", [{"id": "recA1", "fields": {"fAlpName": v("a1"), "fAlpBra": ["recB1"], "fAlpCha": ["recC1"], "fAlpLook": [v("b1")], "fAlpCnt": 1, "fAlpScore": v("s")}},
              {"id": "recA2", "fields": {"fAlpName": v("a2"), "fAlpBra": ["recB1"], "fAlpCnt": 1}}])
save("tCha", [{"id": "recC1", "fields": {"fChaName": v("c1"), "fChaAlp": ["recA1"]}}])
save("tBra", [{"id": "recB1", "fields": {"fBraName": v("b1"), "fBraAlp": ["recA1", "recA2"]}}])
OUT_NAMES = {"To Bravo", "Bravo Names", "Bravo Count", "Bravo Score", "Score Twice", "Bravo Link Text", "Alpha Score"}


def run(fk, **kw):
    conn = sqlite3.connect(dbp); conn.row_factory = sqlite3.Row
    try:
        ctx = tl.planning_context(cfg, "dev", True)
        tr = tl.transport(ctx, opener=fk); tr.http.sleep = lambda s: None
        return oc.Run(conn, BASE, ctx, tr, ex, "Test Person", "TP", **kw).go()
    finally:
        conn.close()


def ask(fn, *a):
    conn = sqlite3.connect(dbp); conn.row_factory = sqlite3.Row
    try:
        return fn(conn, *a)
    finally:
        conn.close()


def q(sql, args=()):
    return ask(lambda conn: conn.execute(sql, args).fetchall())


pl = ask(oc.plan, BASE, "dev", "wsDev", ex)
check("Plan lists every field out of scope by proxy before anything is sent, with its origin decision", {x["field_name"] for x in pl["out_of_scope"]} == OUT_NAMES
      and all(o["decided_by"] == "JV Tester" and o["reason"] == "fabricated: not migrated" for x in pl["out_of_scope"] for o in x["origins"]), pl["out_of_scope"])
check("Plan takes only the in-scope tables, and Alpha's links step only for its in-scope link", [t["table_name"] for t in pl["tables"]] == ["Alpha", "Charlie"]
      and {t["table_name"]: t["link_fields"] for t in pl["tables"]} == {"Alpha": 1, "Charlie": 1}, pl["tables"])
fk = of.Fake()
captured = []
r1 = run(fk, after_step=lambda action, res: captured.append((action, res)) or None)
cls = {(s["table_name"], s["action"]): s["outcome_class"] for s in r1["steps"]}
check("Run everything converges and every in-scope table is done", r1["status"] == "converged" and all(t["class"] == "done" for t in r1["tables"]) and len(r1["tables"]) == 2, (r1["status"], r1["tables"]))
check("no step is structural, needs a decision or waits because of scope", set(cls.values()) == {"done"}, cls)
sent = {b.get("displayName") for m, u, b in fk.reqs if m == "POST" and isinstance(b, dict) and b.get("displayName")}
check("none of the out-of-scope fields was created, not even as PRE- text", not (sent & (OUT_NAMES | {"PRE-" + n for n in OUT_NAMES})), sorted(sent))
check("only the in-scope links were set: Alpha to Charlie and Charlie to Alpha", sum(len(p[2]) for p in fk.link_patches()) == 2
      and all(len(item["data"]) == 1 for p in fk.link_patches() for item in p[2]), [p[2] for p in fk.link_patches()])
check("both Alpha records finished their links (recA2 has only the out-of-scope link)", q("select count(*) from record_pass_markers m join source_records s on s.source_record_uid=m.source_record_uid "
                                                                                            "where m.pass='links' and s.table_id='tAlp'")[0][0] == 2)
check("the undecided pair with the out table was not touched and asked nothing", q("select count(*) from link_direction_events where airtable_field_id in ('fAlpBra','fBraAlp')")[0][0] == 0)
check("the result lists the out-of-scope fields with the decision that put Bravo out", {x["field_name"] for x in r1["out_of_scope"]} == OUT_NAMES
      and {x["table_name"] for x in r1["out_of_scope"]} == {"Alpha", "Charlie"}, r1["out_of_scope"])
check("they are not on the list of fields a person creates by hand", not ({h["field_name"] for h in r1["held_back"]} & OUT_NAMES), r1["held_back"])
html = orp.report_html(r1, "")
check("the Run everything report has the section, the decision (who, when, why) and the chain", "<h2>Fields out of scope by proxy</h2>" in html and "JV Tester" in html and "fabricated: not migrated" in html
      and "2026-11-20 10:00:00" in html and "Alpha Score -&gt; Score Twice -&gt; Bravo Score -&gt; Bravo Names -&gt; To Bravo -&gt; Bravo" in html)
check("its grid sits in a keyboard-focusable window", html.count('class="tablewin"') == html.count('class="tablewin" tabindex="0" role="region"'))
go_alpha = next(res for a, res in captured if a == "run_table" and res["table_id"] == "tAlp")
by = {f["field_name"]: f for f in go_alpha["fields"]}
check("Git-R-Done skips each one with the out-of-scope reason, not the held-back one", all(by[n]["outcome"] == "skipped" and by[n]["reason"].startswith("out of scope by proxy") and by[n]["held"] is None
      for n in OUT_NAMES - {"Alpha Score"}), {n: by[n]["reason"] for n in OUT_NAMES - {"Alpha Score"}})
check("the table result counts them and says so in its notes", go_alpha["counts"]["out_of_scope"] == 6 and any("out of scope by proxy" in n and "Bravo" in n for n in go_alpha["notes"]), go_alpha["notes"])
fh = er.fields_html(go_alpha, "", None)
check("the Git-R-Done field report lists them with the decision", "Fields out of scope by proxy (6)" in fh and "JV Tester" in fh and "fabricated: not migrated" in fh)
check("the field CSV carries the reason with the decision", b"decided by JV Tester on 2026-11-20 10:00:00" in er.csv_bytes(go_alpha))
links_alpha = next(res for a, res in captured if a == "run_links" and res["table_id"] == "tAlp")
check("the links pass leaves the out-of-scope link out before the direction check", [r["field_name"] for r in links_alpha["reference_fields"]] == ["To Charlie"] and not links_alpha["blocked"]
      and [i["field_name"] for i in links_alpha["out_of_scope"]] == ["To Bravo"] and links_alpha["counts"]["links_waiting"] == 0, links_alpha)
lh = er.links_html(links_alpha, "", None)
check("the links report lists the out-of-scope link with the decision", "Fields out of scope by proxy (1)" in lh and "JV Tester" in lh)
pre = ask(em.formula_precheck, BASE, "tAlp", "dev", "wsDev")
check("the formula pre-check counts them as out of scope and never says to load Bravo first", pre["counts"]["out_of_scope"] == 3 and pre["counts"]["held_back"] == 0 and pre["counts"]["waiting"] == 0
      and any("out of scope by proxy" in a for a in pre["advice"]) and not any("Load Bravo" in a for a in pre["advice"]), pre)
rv = ask(el.revisit, BASE, "tAlp", "dev", "wsDev")
check("the second-visit list does not wait on Bravo and says why", not any(w["table_name"] == "Bravo" for w in rv["waits_on"]) and not rv["needs_visit"]
      and any("out of scope by proxy" in a for a in rv["advice"]) and {i["field_name"] for i in rv["out_of_scope"]} == OUT_NAMES - {"Alpha Score"}, rv)
r2 = run(fk)
check("a second Go has nothing to do", r2["status"] == "converged" and r2["steps"] == [], r2["steps"])

# ---- 3. Bravo comes back into scope (and its pair is decided): the knock-on is undone
c = sqlite3.connect(dbp); c.row_factory = sqlite3.Row
c.execute("update table_scope set decision='in', decided_by='JV Tester', reason='fabricated: back in' where table_id='tBra'")
ld.decide(c, "T", "fAlpBra", "many_to_one", None, "test"); c.commit(); c.close()
patches_before = len(fk.link_patches())
r3 = run(fk)
a3 = [s for s in r3["steps"] if s["table_name"] == "Alpha" and s["action"] == "run_links"]
check("Alpha's links run again, and the result says what changed", a3 and any("Bravo is now in scope" in x or "out of scope by proxy changed" in x for x in a3[0]["changed"]), a3 and a3[0]["changed"])
check("the run converges with Bravo loaded and nothing out of scope", r3["status"] == "converged" and all(t["class"] == "done" for t in r3["tables"]) and r3["out_of_scope"] == []
      and "Bravo" in [t["table_name"] for t in r3["tables"]], (r3["status"], r3["tables"]))
check("the To Bravo reference field is created now", any(m == "POST" and isinstance(b, dict) and b.get("displayName") == "To Bravo" and b.get("type") == "reference" for m, u, b in fk.reqs))
rt_alpha = next(k for k, n in fk.types.items() if n == "Alpha")
ref_bravo = next(f["id"] for f in fk.fields[rt_alpha] if f["displayName"] == "To Bravo")
set_bravo = [item["id"] for p in fk.link_patches()[patches_before:] if "/record-types/%s/" % rt_alpha in p[1] for item in p[2] if ref_bravo in item["data"]]
check("both Alpha records were reopened and their Bravo links set", len(set(set_bravo)) == 2, [p[2] for p in fk.link_patches()[patches_before:]])
check("every record of Alpha has its links marker again", q("select count(*) from record_pass_markers m join source_records s on s.source_record_uid=m.source_record_uid "
                                                            "where m.pass='links' and s.table_id='tAlp'")[0][0] == 2)

# ---- 4. nothing private anywhere
dump = json.dumps([r1, r2, r3, pl, pre, rv], default=str) + html + fh + lh + json.dumps([[list(r) for r in q("select * from %s" % t)] for t in oc.LOG_TABLES], default=str)
check("no record value, token or header in any result, report or log", SECRET not in dump and of.TOKEN not in dump and "Bearer" not in dump and "X-Request-Id" not in dump)

print("\nALL PASS" if ok else "\nSOME CHECKS FAILED")
sys.exit(0 if ok else 1)
