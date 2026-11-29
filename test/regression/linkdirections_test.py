"""Tests for linkdirections.py and the 'confirmed' load order (server.compute_graph). Fabricated tables only; in-memory database, no server."""
import os, sqlite3, sys
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "src"))
import linkdirections as ld
import server as srv
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ok = True
def check(n, c, x=""):
    global ok; ok &= bool(c); print(("PASS " if c else "FAIL ") + n, "" if c else x)

# ---- pure rules
check("suggestion: a single-record side is the child", ld.suggest(True, False, True) == "many_to_one" and ld.suggest(False, True, True) == "one_to_many")
check("suggestion: both single is one to one; both multiple or unknown is many to many", ld.suggest(True, True, True) == "one_to_one" and ld.suggest(False, False, True) == "many_to_many" and ld.suggest(None, None, True) == "many_to_many")
check("suggestion: a one-way link follows its own setting", ld.suggest(True, None, False) == "many_to_one" and ld.suggest(False, None, False) == "many_to_many")
check("ordering: one to many puts this table first, many to one the other table", ld.ordering("A", "B", "one_to_many", None) == ("B", "A") and ld.ordering("A", "B", "many_to_one", None) == ("A", "B"))
check("ordering: the tiebreaker decides one to one; automatic is non-binding; a missing tiebreaker is no decision",
      ld.ordering("A", "B", "one_to_one", "this_first") == ("B", "A") and ld.ordering("A", "B", "many_to_many", "other_first") == ("A", "B") and ld.ordering("A", "B", "one_to_one", "automatic") == "automatic" and ld.ordering("A", "B", "one_to_one", None) is None)
check("a mirrored choice is the partner's view", ld.MIRROR["one_to_many"] == "many_to_one" and ld.TIE_MIRROR["this_first"] == "other_first" and ld.TIE_MIRROR["automatic"] == "automatic")
settled, added, loops = ld.settle_automatic({("B", "A")}, [("k1", "A", "B"), ("k2", "C", "D")], lambda t: t)
check("automatic: a pair the decided edges already order is derived; an unordered one is chosen repeatably", settled == {"k1"} and added == {"k2": ("D", "C")} and not loops, (settled, added, loops))
settled, added, loops = ld.settle_automatic(set(), [("x", "A", "B"), ("y", "B", "C"), ("z", "A", "C")], lambda t: t)
check("automatic: pairs ordered only by the tool's own choices are reported as a loop for a person", set(added) == {"x", "y"} and loops == {"z"} and not settled, (settled, added, loops))

# ---- a fabricated schema: Customers <- Orders <- Items, Articles <-> Tags (many to many), Notes -> Customers (one way), Items <-> Customers (extra pair)
STAMP = "2026-01-01 00:00:00"
def make(tables, fields):
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.executescript(open(os.path.join(ROOT, "sql", "DatabaseSchemaLibrary.sql"), encoding="utf-8").read())
    for tid, nm in tables.items():
        c.execute("INSERT INTO airtable_tables(table_id, base_id, table_name, updated_at) VALUES (?,?,?,?)", (tid, "appLink", nm, STAMP))
    for fid, tid, nm, link, inv, single in fields:
        c.execute("INSERT INTO airtable_fields(base_id, table_id, table_name, field_id, field_name, data_type, linked_table_id, inverse_link_field_id, prefers_single_record_link, updated_at) "
                  "VALUES ('appLink', ?, ?, ?, ?, ?, ?, ?, ?, ?)", (tid, tables[tid], fid, nm, "multipleRecordLinks" if link else "singleLineText", link, inv, single, STAMP))
    c.commit()
    return c
T = {"tC": "Customers", "tO": "Orders", "tI": "Items", "tA": "Articles", "tT": "Tags", "tN": "Notes"}
F = [("fCO", "tC", "Orders", "tO", "fOC", 0), ("fOC", "tO", "Customer", "tC", "fCO", 1),
     ("fOI", "tO", "Items", "tI", "fIO", 0), ("fIO", "tI", "Order", "tO", "fOI", 1),
     ("fAT", "tA", "Tags", "tT", "fTA", 0), ("fTA", "tT", "Articles", "tA", "fAT", 0),
     ("fNC", "tN", "Customer", "tC", None, 1),
     ("fIC", "tI", "Buyer", "tC", "fCI", 0), ("fCI", "tC", "Bought items", "tI", "fIC", 0),
     ("fTitle", "tC", "Name", None, None, None)]
c = make(T, F)
g = srv.compute_graph(c, "literal")
check("before any decision the pairs are all undecided and the order is provisional", g["provisional"] and g["directions"]["pairs"] == 5 and g["directions"]["undecided"] == 5, g["directions"])
r = ld.sync(c, srv._link_direction_rows(c))
check("sync writes one proposal row per link field, not per ordinary field", r == {"added": 9, "updated": 0} and c.execute("SELECT COUNT(*) FROM field_relationships").fetchone()[0] == 9, r)
check("sync is repeatable", ld.sync(c, srv._link_direction_rows(c)) == {"added": 0, "updated": 9})
row = {x["airtable_field_id"]: x for x in c.execute("SELECT * FROM field_relationships")}
check("proposals carry the suggestion and decide nothing", row["fOC"]["suggested_type"] == "many_to_one" and row["fCO"]["suggested_type"] == "one_to_many" and row["fAT"]["suggested_type"] == "many_to_many" and row["fNC"]["suggested_type"] == "many_to_one"
      and all(x["confirmed"] == 0 and x["relationship_type"] is None for x in row.values()))

def bad(fn_, *a):
    try:
        fn_(c, *a); return None
    except ld.DirectionError as e:
        return e.message
check("a decision needs who", "initials" in (bad(ld.decide, "", "fOC", "many_to_one", None, "") or ""))
check("an unknown direction is refused", bad(ld.decide, "JV", "fOC", "sideways", None, "") is not None)
check("one to one and many to many need a tiebreaker", "which table loads first" in (bad(ld.decide, "JV", "fAT", "many_to_many", None, "") or ""))
check("an unknown field is refused", bad(ld.decide, "JV", "fNope", "many_to_one", None, "") is not None)

ld.decide(c, "JV", "fOC", "many_to_one", None, "orders belong to one customer")
row = {x["airtable_field_id"]: x for x in c.execute("SELECT * FROM field_relationships")}
check("the choice is stored with who, when and why", row["fOC"]["confirmed"] == 1 and row["fOC"]["approved_by"] == "JV" and row["fOC"]["approved_at"] and row["fOC"]["reason"] == "orders belong to one customer" and row["fOC"]["auto_set"] == 0)
check("the partner is auto-set to the mirror view", row["fCO"]["relationship_type"] == "one_to_many" and row["fCO"]["confirmed"] == 1 and row["fCO"]["auto_set"] == 1 and row["fCO"]["approved_by"] == "JV")
ld.decide(c, "KR", "fCO", "one_to_one", "this_first", "")
row = {x["airtable_field_id"]: x for x in c.execute("SELECT * FROM field_relationships")}
check("either end can be changed: the other end follows, with the tiebreaker mirrored", row["fCO"]["auto_set"] == 0 and row["fOC"]["auto_set"] == 1 and row["fOC"]["relationship_type"] == "one_to_one" and row["fOC"]["tiebreaker"] == "other_first" and row["fOC"]["approved_by"] == "KR")
ld.decide(c, "JV", "fOC", "clear", None, "")
row = {x["airtable_field_id"]: x for x in c.execute("SELECT * FROM field_relationships")}
check("clearing returns both ends to undecided", row["fOC"]["confirmed"] == 0 and row["fCO"]["confirmed"] == 0 and row["fCO"]["relationship_type"] is None and row["fCO"]["approved_by"] is None)

# ---- history (migration 018, proposed): written only when the table exists
check("the schema library already includes the history table (migration 018 applied)", ld.has_events_table(c))
c.execute("DROP TABLE link_direction_events"); c.commit()   # simulate a database that has not had 018 yet
ld.decide(c, "JV", "fOC", "many_to_one", None, "no history table yet")
ld.decide(c, "JV", "fOC", "clear", None, "")
check("before migration 018 nothing is written to a history and nothing breaks", not ld.has_events_table(c))
c.executescript(open(os.path.join(ROOT, "sql", "migration_018_add_link_direction_events.sql"), encoding="utf-8").read())
c.executescript(open(os.path.join(ROOT, "sql", "migration_018_add_link_direction_events.sql"), encoding="utf-8").read())
check("migration 018 can be run twice", ld.has_events_table(c))
ld.decide(c, "JV", "fOC", "many_to_one", None, "first")
ld.decide(c, "KR", "fOC", "one_to_one", "this_first", "second")
ld.decide(c, "KR", "fOC", "clear", None, "third")
ev = [tuple(r) for r in c.execute("SELECT airtable_field_id, event_type, old_relationship_type, new_relationship_type, actor FROM link_direction_events ORDER BY event_id")]
check("every confirm, change, auto-set and clear is appended with who and the old and new choice", ev == [
    ("fOC", "confirm", None, "many_to_one", "JV"), ("fCO", "auto_set", None, "one_to_many", "JV"),
    ("fOC", "change", "many_to_one", "one_to_one", "KR"), ("fCO", "auto_set", "one_to_many", "one_to_one", "KR"),
    ("fOC", "clear", "one_to_one", None, "KR"), ("fCO", "clear", "one_to_one", None, "KR")], ev)

# ---- the confirmed load order
def seq(g): return {m["table_name"]: m["load_order_sequence"] for m in g["matrix"]}
for fid, typ, tie in (("fOC", "many_to_one", None), ("fIO", "many_to_one", None), ("fNC", "many_to_one", None), ("fAT", "many_to_many", "this_first"), ("fIC", "many_to_one", None)):
    ld.decide(c, "JV", fid, typ, tie, "")
g = srv.compute_graph(c, "confirmed")
s = seq(g)
check("every pair decided: not provisional, no cycles", not g["provisional"] and g["directions"]["undecided"] == 0 and g["cycles"] == [], (g["directions"], g["cycles"]))
check("parents load before children", s["Customers"] < s["Orders"] < s["Items"] and s["Customers"] < s["Notes"] and s["Articles"] < s["Tags"], s)
tr = {f["field_name"] + "@" + f["table_name"]: f["treatment"] for f in g["link_fields"]}
check("the decided field orders the load and its partner is labelled the inverse", tr["Customer@Orders"] == "Orders the load" and tr["Orders@Customers"] == "Inverse of a decided pair", tr)
lit = srv.compute_graph(c, "literal")
check("literal mode is unchanged by the decisions: pairs are still cycles", len(lit["cycles"]) >= 1)

# a half-decided database stays provisional and keeps literal edges for the rest
c2 = make(T, F); ld.sync(c2, srv._link_direction_rows(c2)); ld.decide(c2, "JV", "fOC", "many_to_one", None, "")
g2 = srv.compute_graph(c2, "confirmed")
check("some pairs undecided: provisional, with the count", g2["provisional"] and g2["directions"]["undecided"] == 4 and any(cy for cy in g2["cycles"]), g2["directions"])

# ---- automatic pairs
c3 = make(T, F); ld.sync(c3, srv._link_direction_rows(c3))
for fid, typ, tie in (("fOC", "many_to_one", None), ("fIO", "many_to_one", None), ("fNC", "many_to_one", None), ("fAT", "many_to_many", "automatic"), ("fIC", "one_to_one", "automatic")):
    ld.decide(c3, "JV", fid, typ, tie, "")
d = {}
g3 = srv.compute_graph(c3, "confirmed", d)
s3 = seq(g3)
tr = {f["field_name"] + "@" + f["table_name"]: f["treatment"] for f in g3["link_fields"]}
check("an automatic pair the other decisions already settle is derived and adds no edge", tr["Buyer@Items"] == "Automatic: already ordered" and any(k.startswith("fCI") or "fCI" in k for k in d["derived_keys"]), (tr, d["derived_keys"]))
check("an automatic pair nothing else settles is chosen by the tool, repeatably, and flagged for review", len(g3["directions"]["automatic_chosen"]) == 1 and tr["Tags@Articles"] == "Automatic: order chosen, review" and s3["Articles"] < s3["Tags"], (g3["directions"], tr))
check("automatic pairs are not counted as undecided", not g3["provisional"] and g3["cycles"] == [])
ld.mark_derived(c3, d["derived_keys"], d["units"])
check("a recompute flags derived pairs on the stored rows", c3.execute("SELECT COUNT(*) FROM field_relationships WHERE derived=1").fetchone()[0] == 2 and c3.execute("SELECT COUNT(*) FROM field_relationships WHERE derived=1 AND confirmed=1").fetchone()[0] == 2)
check("the same input gives the same order", seq(srv.compute_graph(c3, "confirmed")) == s3)

# a loop of automatic pairs is surfaced, not chosen silently
T4 = {"tX": "Xs", "tY": "Ys", "tZ": "Zs"}
F4 = [("xy", "tX", "Y", "tY", "yx", 0), ("yx", "tY", "X", "tX", "xy", 0), ("yz", "tY", "Z", "tZ", "zy", 0), ("zy", "tZ", "Y", "tY", "yz", 0), ("zx", "tZ", "X", "tX", "xz", 0), ("xz", "tX", "Z", "tZ", "zx", 0)]
c4 = make(T4, F4); ld.sync(c4, srv._link_direction_rows(c4))
for fid in ("xy", "yz", "zx"):
    ld.decide(c4, "JV", fid, "many_to_many", "automatic", "")
g4 = srv.compute_graph(c4, "confirmed")
check("a loop among automatic pairs is surfaced for a person", len(g4["directions"]["automatic_loops"]) == 1 and len(g4["directions"]["automatic_chosen"]) == 2, g4["directions"])

# ---- scope and stored state in the plan input
c.execute("INSERT INTO table_scope(base_id, table_id, decision, decided_by) VALUES ('appLink', 'tN', 'out', 'JV')"); c.commit()
g5 = srv.compute_graph(c, "confirmed")
check("a link pair that touches an out-of-scope table is not a pair to decide", g5["directions"]["pairs"] == 4 and "Notes" not in seq(g5), g5["directions"])
check("field states feed the plan: decided is True, undecided is False", ld.field_states(c)["fOC"] is True and ld.field_states(c2)["fIO"] is False)
check("an older database without the columns reports no states", ld.field_states(sqlite3.connect(":memory:")) is None)

# ---- the page and the load plan consider the same tables: only a signed 'out' leaves a table (and every pair touching it) out
TS = {"tAc": "Accounts", "tBr": "Branches", "tPj": "Projects", "tQu": "Quotes", "tRg": "Regions"}
FS = [("fAB", "tAc", "Branch", "tBr", "fBA", 1), ("fBA", "tBr", "Accounts", "tAc", "fAB", 0),       # Accounts <-> Branches
      ("fPQ", "tPj", "Quotes", "tQu", "fQP", 0), ("fQP", "tQu", "Project", "tPj", "fPQ", 1),        # Projects <-> Quotes, left undecided
      ("fPR", "tPj", "Region", "tRg", "fRP", 1), ("fRP", "tRg", "Projects", "tPj", "fPR", 0),       # Projects <-> Regions, decided
      ("fAN", "tAc", "Name", None, None, None)]
def scoped(out):
    cs = make(TS, FS)
    if out:
        cs.execute("INSERT INTO table_scope(base_id, table_id, decision, decided_by, decided_at, reason) VALUES ('appLink', 'tBr', 'out', 'JV', '2026-11-29 09:00:00', 'not migrated')"); cs.commit()
    ld.sync(cs, srv._link_direction_rows(cs))
    ld.decide(cs, "JV", "fRP", "one_to_many", None, "projects belong to one region")
    return cs
cO, cU = scoped(True), scoped(False)
sO, sU = ld.field_states(cO), ld.field_states(cU)
pairs = lambda cs: sorted(sorted(f["field_id"] for f in u["fields"]) for u in srv._direction_payload(cs)["pairs"])
check("the rule is one function: the signed 'out' tables, nothing for an undecided table, an empty set with no table_scope table",
      ld.out_table_ids(cO) == {"tBr"} and ld.out_table_ids(cU) == set() and ld.out_table_ids(sqlite3.connect(":memory:")) == set())
check("a pair with a table set out of scope has no field state (not False) and is not on the Link directions page", "fAB" not in sO and "fBA" not in sO and ["fAB", "fBA"] not in pairs(cO), (sO, pairs(cO)))
check("with that table undecided (no scope row) the pair is in scope: undecided in the field states and on the page", sU.get("fAB") is False and sU.get("fBA") is False and ["fAB", "fBA"] in pairs(cU), (sU, pairs(cU)))
check("in-scope pairs are unchanged: decided is True, undecided is False", sO["fPR"] is True and sO["fRP"] is True and sO["fPQ"] is False and sO["fQP"] is False, sO)
check("the page and the field states list the same link fields", set(sO) == {f for p in pairs(cO) for f in p} and set(sU) == {f for p in pairs(cU) for f in p}, (sorted(sO), pairs(cO)))

import loadplan as lp
def lrow(fid, tid, name, link=None):
    return {"field_id": fid, "table_id": tid, "table_name": TS[tid], "original": name, "data_type": "multipleRecordLinks" if link else "singleLineText", "abandoned": False,
            "consolidated": None, "target_type": "reference" if link else "text", "core_target_type": None, "core_display_type": None,
            "description": {"text": "Source: Airtable."}, "targets": {"planning_name": {"candidate": name, "status": "approved", "approved_name": name}}}
def ltbl(tid, scope):
    return {"table_id": tid, "old": TS[tid], "scope": scope, "target": "planning_only" if scope == "in" else None, "approved": True, "effective": TS[tid]}
RVS = {"tables": [ltbl("tAc", "in"), ltbl("tBr", "out"), ltbl("tPj", "in"), ltbl("tQu", "in")],
       "fields": [lrow("fAN", "tAc", "Name"), lrow("fAB", "tAc", "Branch", "tBr"), lrow("fPQ", "tPj", "Quotes", "tQu")]}
FACTS = {"fAB": {"linked_table_id": "tBr", "single": True}, "fPQ": {"linked_table_id": "tQu", "single": False}}
PI = {i["temp_id"]: i for i in lp.build_plan(RVS, {}, link_state=sO, field_facts=FACTS)["items"]}
check("in the load plan, a link to a table set out of scope is on hold, called out as out of scope, not blocked for a direction, and not in the second pass",
      PI["P-F-fAB"]["status"] == "hold" and PI["P-F-fAB"]["reasons"][0] == lp.OUT_LINK % "[Branches] (tBr)" and lp.LINK_UNDECIDED not in PI["P-F-fAB"]["reasons"] and not PI["P-F-fAB"].get("requires"), PI["P-F-fAB"])
import tableload as tl
ot, of = tl.scope_inputs(cO, "appLink")
check("the plan's scope inputs come from the database: the out table with its decision, and the cascade's fields with their reason",
      set(ot) == {"tBr"} and ot["tBr"]["reason"] == "not migrated" and set(of) == {"fAB"} and "decided by JV" in of["fAB"]["reason"] and tl.scope_inputs(cU, "appLink") == ({}, {}), (ot, of))
PI2 = {i["temp_id"]: i for i in lp.build_plan(RVS, {}, link_state=sO, field_facts=FACTS, out_tables=ot, out_fields=of)["items"]}
check("with those inputs the link's reason names who set the table out and why", PI2["P-F-fAB"]["reasons"][0] == of["fAB"]["reason"] and "not migrated" in PI2["P-F-fAB"]["reasons"][0], PI2["P-F-fAB"]["reasons"])
import loader
txt = loader.summary_text(lp.build_plan(RVS, {}, link_state=sO, field_facts=FACTS, out_tables=ot, out_fields=of), "appLink")
check("the loader's plan summary lists each out-of-scope table with its decision and counts the fields out of scope by proxy",
      "Tables out of scope (skipped): 1\n  [Branches] (tBr) is out of scope (decided by JV on 2026-11-29 09:00:00: not migrated)\n" in txt and "Fields out of scope by proxy" in txt and ": 1\n" in txt, txt)
po = srv._direction_payload(cO)["out_of_scope_links"]
check("the Link directions page names each link that points at an out-of-scope table, with the decision; an undecided table gives none",
      [(o["field_id"], o["linked_table_name"]) for o in po] == [("fAB", "Branches")] and po[0]["decision"] == "[Branches] (tBr) is out of scope (decided by JV on 2026-11-29 09:00:00: not migrated)"
      and srv._direction_payload(cU)["out_of_scope_links"] == [], po)
check("an undecided pair between in-scope tables is still blocked in the load plan", PI["P-F-fPQ"]["status"] == "blocked" and lp.LINK_UNDECIDED in PI["P-F-fPQ"]["reasons"], PI["P-F-fPQ"])

# ---- connection-field counts and ambiguous pairs
cc = {x["table_name"]: x for x in ld.connection_counts(srv._link_direction_rows(c))}
check("each table's link fields are counted, each side of a pair on its own table, with the cap", cc["Orders"]["links"] == 2 and cc["Customers"]["links"] == 2 and cc["Items"]["links"] == 2 and cc["Orders"]["cap"] == 30 and cc["Orders"]["status"] == "ok", cc)
check("the result is sorted largest first, then by name", [x["links"] for x in ld.connection_counts(srv._link_direction_rows(c))] == sorted([x["links"] for x in ld.connection_counts(srv._link_direction_rows(c))], reverse=True))
HUB = {"tH": "Hub"}; HUB.update({"t%02d" % i: "Spoke%02d" % i for i in range(31)})
def hub(n):
    fs = [("h%02d" % i, "tH", "Link%02d" % i, "t%02d" % i, None, 0) for i in range(n)]
    fs += [("p%02d" % i, "t%02d" % i, "Name", None, None, None) for i in range(31)]     # every table has a plain field, as real tables do
    return make(HUB, fs)
for n, want in ((26, "ok"), (27, "near"), (30, "near"), (31, "over")):
    got = {x["table_name"]: x for x in ld.connection_counts(srv._link_direction_rows(hub(n)))}["Hub"]
    check("a table with %d link fields is %s (the cap is 30, near is within 3)" % (n, want), got["links"] == n and got["status"] == want, got)
cH = hub(5); cH.execute("INSERT INTO table_scope(base_id, table_id, decision, decided_by) VALUES ('appLink', 't00', 'out', 'JV')"); cH.commit()
check("a link to a table out of scope is not a field Planning would create, so it is not counted", {x["table_name"]: x for x in ld.connection_counts(srv._link_direction_rows(cH))}["Hub"]["links"] == 4)
c9 = make(T, F); ld.sync(c9, srv._link_direction_rows(c9))
p = srv._direction_payload(c9)
check("the payload carries the counts and the ambiguous pairs: Articles/Tags and Items/Customers are many to many", p["counts"]["ambiguous"] == 2 and p["counts"]["ambiguous_undecided"] == 2 and p["counts"]["ambiguous_by_type"] == {"many_to_many": 2} and p["connection_cap"] == 30 and p["connection_counts"], p["counts"])
ld.decide(c9, "JV", "fAT", "many_to_many", "this_first", "")
check("an ambiguous pair that has a tiebreaker is no longer undecided, but is still counted as ambiguous", srv._direction_payload(c9)["counts"]["ambiguous"] == 2 and srv._direction_payload(c9)["counts"]["ambiguous_undecided"] == 1)

print("ALL PASS" if ok else "FAILURES")
sys.exit(0 if ok else 1)
