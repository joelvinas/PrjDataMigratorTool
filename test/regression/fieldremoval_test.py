"""Tests for Field selection (src/fieldremoval.py): a person removes fields from the import. Fabricated names and values, a fake token, a FAKE Planning (orchfake.Fake): no network.
Covers: every removed field needs a reason and a sign-off; the review lists what goes by proxy (lookup, count, formula, across tables) and what becomes one-way; nothing is written
by the review, or when the list changed since it; a removal records who, when, why and the value count; a two-way link with one side removed is a one-way link with no direction to
decide, and Run everything sets it without making the removed fields; the primary field cannot go, directly or by proxy; restoring brings the proxy fields back and a proxy field
cannot come back alone; the Planning check reads only and says what to delete by hand; no record value or token in any output."""
import json, os, sqlite3, sys, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.join(ROOT, "test", "regression"))
import orchfake as of, orchestrator as oc, tableload as tl, linkdirections as ld
import fieldremoval as fr, fieldnames_store as fs, emergency_links as el
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ok = True
def check(n, c, x=""):
    global ok; ok &= bool(c); print(("PASS " if c else "FAIL ") + n, "" if c else str(x)[:900])

BASE, SECRET = of.BASE, of.SECRET
tmp = tempfile.mkdtemp(prefix="fieldremoval_")
dbp, ex, cfg = os.path.join(tmp, "f.db"), os.path.join(tmp, "extract"), os.path.join(tmp, "config.json")
of.config(cfg)
names = {"tAlp": "Alpha", "tBra": "Bravo", "tCha": "Charlie"}
c = sqlite3.connect(dbp); c.row_factory = sqlite3.Row
c.executescript(open(os.path.join(ROOT, "sql", "DatabaseSchemaLibrary.sql"), encoding="utf-8").read())
for tid, nm in sorted(names.items()):
    c.execute("insert into airtable_tables(table_id, base_id, table_name, primary_field_id) values (?,?,?,?)", (tid, BASE, nm, "f%sName" % tid[1:]))
def fld(tid, fid, name, typ, **kw):
    cols = dict(base_id=BASE, table_id=tid, table_name=names[tid], field_id=fid, field_name=name, data_type=typ, row_count=2, null_count=0, updated_at="2026-01-01 10:00:00.000000", **kw)
    c.execute("insert into airtable_fields(%s) values (%s)" % (",".join(cols), ",".join("?" * len(cols))), list(cols.values()))
for tid, nm in sorted(names.items()):
    fld(tid, "f%sName" % tid[1:], nm + " Name", "singleLineText", is_primary_field=1)
fld("tAlp", "fAlpBra", "To Bravo", "multipleRecordLinks", linked_table_id="tBra", inverse_link_field_id="fBraAlp", prefers_single_record_link=0)
fld("tBra", "fBraAlp", "To Alpha", "multipleRecordLinks", linked_table_id="tAlp", inverse_link_field_id="fAlpBra", prefers_single_record_link=0)
fld("tAlp", "fAlpLook", "Bravo Names", "multipleLookupValues", source_link_field_id="fAlpBra", source_field_id="fBraName", result_type="singleLineText")
fld("tAlp", "fAlpCnt", "Bravo Count", "count", source_link_field_id="fAlpBra")
fld("tAlp", "fAlpScore", "Bravo Score", "formula", formula_text="CONCATENATE({Bravo Names}, \"x\")", result_type="singleLineText")
fld("tCha", "fChaAlp", "To Alpha", "multipleRecordLinks", linked_table_id="tAlp", prefers_single_record_link=0)
fld("tCha", "fChaScore", "Alpha Score", "multipleLookupValues", source_link_field_id="fChaAlp", source_field_id="fAlpScore", result_type="singleLineText")
fld("tBra", "fBraLook", "Alpha Names", "multipleLookupValues", source_link_field_id="fBraAlp", source_field_id="fAlpName", result_type="singleLineText")
fld("tAlp", "fAlpNote", "Alpha Note", "singleLineText")
c.commit()
for tid in sorted(names):                                                   # each table has been profiled
    c.execute("insert into api_call_log(source_system, purpose, http_method, endpoint, base_id, table_id, success) values ('Airtable','profile_page','GET','/x',?,?,1)", (BASE, tid))
ld.sync(c, [r for r in c.execute("select * from airtable_fields")]); c.commit()
ld.decide(c, "T", "fChaAlp", "many_to_one", None, "test")                 # the pair To Bravo / To Alpha is left UNDECIDED
c.commit(); c.close()
os.makedirs(os.path.join(ex, BASE))
def save(tid, recs):
    with open(os.path.join(ex, BASE, tid + ".json"), "w") as f:
        json.dump({"format": "airtable-table-extract/1", "base_id": BASE, "table_id": tid, "table_name": names[tid], "records": recs}, f)
v = lambda s: SECRET + " " + s
save("tAlp", [{"id": "recA1", "fields": {"fAlpName": v("a1"), "fAlpBra": ["recB1"], "fAlpNote": v("n")}}])
save("tBra", [{"id": "recB1", "fields": {"fBraName": v("b1"), "fBraAlp": ["recA1"]}}])
save("tCha", [{"id": "recC1", "fields": {"fChaName": v("c1"), "fChaAlp": ["recA1"]}}])
outputs = []


def ask(fn, *a):
    conn = sqlite3.connect(dbp); conn.row_factory = sqlite3.Row
    try:
        out = fn(conn, *a)
        outputs.append(json.dumps(out, default=str))
        return out
    finally:
        conn.close()


def refused(fn, *a):
    try:
        ask(fn, *a)
    except (fr.RemovalError, fs.StoreError) as e:
        return e.message
    return None


def q(sql):
    conn = sqlite3.connect(dbp)
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


removed = lambda: sorted(r[0] for r in q("select airtable_field_id from field_names where abandoned=1"))
ONE = [{"field_id": "fAlpBra", "reason": "fabricated: the other side is enough"}]
ME = "Test Person (TP)"

check("before: the undecided pair blocks both sides", [ask(ld.field_states)[i] for i in ("fAlpBra", "fBraAlp")] == [False, False])
p = ask(fr.preview, BASE, ONE)
check("the review lists everything that goes by proxy, across tables", sorted(x["field_id"] for x in p["by_proxy"]) == ["fAlpCnt", "fAlpLook", "fAlpScore", "fChaScore"] and p["ok"], p)
check("each proxy field says why, down to the ticked field", next(x for x in p["by_proxy"] if x["field_id"] == "fChaScore")["why"] ==
      "it relies on [Bravo Score] (fAlpScore) -> [Bravo Names] (fAlpLook) -> [To Bravo] (fAlpBra)", p["by_proxy"])
check("the review names the link that becomes one-way, and its own lookup stays", [x["field_id"] for x in p["converted"]] == ["fBraAlp"] and "fBraLook" not in [x["field_id"] for x in p["by_proxy"]], p["converted"])
check("the review writes nothing", removed() == [])
check("a reason is needed for every field", any("needs a reason" in x for x in ask(fr.preview, BASE, [{"field_id": "fAlpBra", "reason": " "}])["blockers"]))
check("a sign-off is needed", refused(fr.apply, BASE, "", ONE, p["fingerprint"]) and removed() == [])
check("a stale list is refused and nothing is written", "changed since you reviewed" in (refused(fr.apply, BASE, ME, ONE, "0" * 64) or "") and removed() == [])
prim = ask(fr.preview, BASE, [{"field_id": "fBraName", "reason": "x"}])
check("the primary field cannot be removed", not prim["ok"] and "primary field" in prim["blockers"][0] and refused(fr.apply, BASE, ME, [{"field_id": "fBraName", "reason": "x"}], prim["fingerprint"]) and removed() == [], prim)
lk = ask(fr.preview, BASE, [{"field_id": "fBraLook", "reason": "not wanted"}])
check("a lookup can be removed on its own", lk["ok"] and lk["by_proxy"] == [] and lk["converted"] == [], lk)

r = ask(fr.apply, BASE, ME, ONE, p["fingerprint"])
check("the removal records the ticked field and those by proxy", removed() == ["fAlpBra", "fAlpCnt", "fAlpLook", "fAlpScore", "fChaScore"] and r["removed"] == 1 and r["removed_by_proxy"] == 4, (r, removed()))
row = q("select abandoned_by, abandoned_reason from field_names where airtable_field_id='fAlpBra'")[0]
check("who, why and the value count are recorded", row == (ME, "fabricated: the other side is enough. Removed on the Field selection page (values in 2 of 2 records)."), row)
why = q("select abandoned_reason from field_names where airtable_field_id='fChaScore'")[0][0]
check("a proxy removal records its chain and the reason given", why.startswith("Removed by proxy: it relies on [Bravo Score] (fAlpScore)") and "Reason given: fabricated: the other side is enough" in why, why)
check("every removal is in the decision history", len(q("select 1 from name_events where event_type='abandon' and actor='%s'" % ME)) == 5)
states = ask(ld.field_states)
check("the other side is one-way: no direction to decide", states.get("fBraAlp") is True and "fAlpBra" not in states, states)
o = ask(fr.overview, BASE)
check("the page lists the removed fields, the one-way link, and nothing stranded", len(o["removed"]) == 5 and [x["field_id"] for x in o["converted"]] == ["fBraAlp"] and o["stranded"] == [], o["converted"])
check("an already removed field cannot be removed again", not ask(fr.preview, BASE, ONE)["ok"])

fk = of.Fake()
conn = sqlite3.connect(dbp); conn.row_factory = sqlite3.Row
ctx = tl.planning_context(cfg, "dev", True)
tr = tl.transport(ctx, opener=fk); tr.http.sleep = lambda s: None
res = oc.Run(conn, BASE, ctx, tr, ex, "Test Person", "TP").go()
conn.close()
made = sorted(f["displayName"] for fields in fk.fields.values() for f in fields)
check("Run everything makes no removed field, not even as a PRE- text field", not [n for n in made if n.replace("PRE-", "") in ("To Bravo", "Bravo Names", "Bravo Count", "Bravo Score", "Alpha Score")], made)
check("the one-way link and the other link are made and their links set", "To Alpha" in made and len(fk.link_patches()) >= 2, (made, fk.link_patches()))

# a field that was already in Planning, then removed: the check reads only and says to delete it by hand
p2 = ask(fr.preview, BASE, [{"field_id": "fAlpNote", "reason": "fabricated: dropped later"}])
check("the review warns that it was already created", [(x["field_id"], x["stages"]) for x in p2["already_created"]] == [("fAlpNote", ["dev"])], p2["already_created"])
ask(fr.apply, BASE, ME, [{"field_id": "fAlpNote", "reason": "fabricated: dropped later"}], p2["fingerprint"])
before = len(fk.reqs)
s = ask(fr.scan, BASE, "dev", ctx.ws, tr)
found = {f["field_id"]: f for t in s["tables"] for f in t["fields"]}
check("the check says which field to delete by hand, with who and why", found["fAlpNote"]["status"] == "delete_by_hand" and found["fAlpNote"]["removed_by"] == ME and "dropped later" in found["fAlpNote"]["reason"]
      and found["fAlpBra"]["status"] == "not_there", found)
check("the check only reads: no write and no delete", {x[0] for x in fk.reqs[before:]} == {"GET"}, fk.reqs[before:])

check("a proxy field cannot come back alone", "relies on" in (refused(fr.restore, BASE, ME, ["fAlpCnt"], "wanted") or "") and "fAlpCnt" in removed())
check("restoring needs a reason", refused(fr.restore, BASE, ME, ["fAlpBra"], "") and "fAlpBra" in removed())
back = ask(fr.restore, BASE, ME, ["fAlpBra"], "fabricated: needed after all")
check("restoring a field brings back what went by proxy with it", back == {"restored": 5, "with_them": 4} and removed() == ["fAlpNote"], (back, removed()))
check("the pair needs its direction again", ask(ld.field_states).get("fBraAlp") is False)
text = "".join(outputs)
check("no record value or token in any output", SECRET not in text and of.TOKEN not in text)
print("ALL PASS" if ok else "FAILURES")
sys.exit(0 if ok else 1)
