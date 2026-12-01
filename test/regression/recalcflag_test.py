"""Tests for the recalculation candidates (src/recalcflag.py) and calcparse.unparse. Fabricated names and formulas only; no database, no network.
Covers: the three classes and their remainders (spec section 4 and the owner's answers of 30 November 2026: the first term of a subtraction is not reducible), worst class wins,
every input lost, a {Name} that is not one single field, rollup / lookup / count always not reducible, a plain link as a broken link row, the A, B, C, D example with D downstream
of C, the readable and Planning renderings with one escape rule, the "partial total" caveat, sentences with bracketed names and IDs, the hash, the CSV rows, the same output
twice, bringing the table back into scope, and the imports of the module."""
import ast, json, os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "src"))
import calcparse as cp, recalcflag as rf, scopecascade as sc
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ok = True
def check(n, c, x=""):
    global ok; ok &= bool(c); print(("PASS " if c else "FAIL ") + n, "" if c else str(x)[:900])


# ------------------------------------------------------------------ 1. unparse writes back what parse reads
ROUND_TRIP = ['{Name} & " - " & {Status}', "{Price} * 0.4", "{Gone}", "{fldA} - ({fldB} - {fldC})", "-({fldA} + {fldB}) * 2", "--{fldA}", "IF({fldA} > 1, \"a\\\"b\", BLANK())",
              "({fldA} + {fldB}) / ({fldC} - {fldD})", "{fldA} - {fldB} - {fldC}", "{fldA} - ({fldB} + {fldC})", "AND({fldA}, OR({fldB} = 1, {fldC} != 2)) && TRUE",
              "CONCATENATE({fldA}, \"x\\\\y\")", "SUM({fldA}, {fldB} * 2, ROUND({fldC}, 2))", "DATETIME_DIFF({fldA}, {fldB}, 'days')", "{fldA} & ({fldB} + {fldC})"]
bad = [t for t in ROUND_TRIP if cp.parse(cp.unparse(cp.parse(t))) != cp.parse(t)]
check("unparse(parse(x)) parses back to the same tree, for every formula tried", not bad, bad)
check("unparse adds brackets only where precedence needs them", cp.unparse(cp.parse("({fldA} + {fldB}) + {fldC}")) == "{fldA} + {fldB} + {fldC}"
      and cp.unparse(cp.parse("{fldA} - ({fldB} - {fldC})")) == "{fldA} - ({fldB} - {fldC})", cp.unparse(cp.parse("{fldA} - ({fldB} - {fldC})")))


# ------------------------------------------------------------------ 2. classify, on plain trees
def cls(text, lost, resolve=lambda name: name):             # short test keys like {fA} are names; each stands for itself
    c, rest, found = rf.classify(cp.parse(text), set(lost), resolve)
    return c, (cp.unparse(rest) if rest is not None else None), found

c, rest, found = cls("{fA} + {fB} + {fC} + {fD}", ["fC"])
check("A + B + C + D with C lost: additive, remainder A + B + D", (c, rest) == (rf.ADDITIVE, "{fA} + {fB} + {fD}"), (c, rest))
c, rest, _ = cls("SUM({fA}, {fC}) + {fB}", ["fC"])
check("an argument of SUM is additive and the argument is dropped", (c, rest) == (rf.ADDITIVE, "SUM({fA}) + {fB}"), (c, rest))
c, rest, found = cls("{fA} - {fB} - {fC} - {fD} - {fE}", ["fC"])
check("A - B - C - D - E with C lost: changed meaning (a deduction), remainder without C", (c, rest) == (rf.CHANGED, "{fA} - {fB} - {fD} - {fE}") and "deduction" in found["causes"]["fC"], (c, rest, found))
for text in ("{fC} - {fA}", "-{fC} - {fA}", "{fC} - {fA} - {fB}"):
    c, rest, found = cls(text, ["fC"])
    check("%s with C lost: not reducible, the first term of a subtraction (owner, 30 November 2026), no remainder" % text,
          (c, rest) == (rf.NOT_REDUCIBLE, None) and found["role"] == ("fC", "the first term of a subtraction"), (c, rest, found))
c, rest, _ = cls("({fC} + {fX}) - {fA}", ["fC"])
check("(C + X) - A with C lost: changed meaning, remainder X - A", (c, rest) == (rf.CHANGED, "{fX} - {fA}"), (c, rest))
c, rest, _ = cls("{fA} - ({fB} - {fC})", ["fC"])
check("A - (B - C): changed meaning, even though the two minus signs cancel", (c, rest) == (rf.CHANGED, "{fA} - {fB}"), (c, rest))
c, rest, _ = cls("{fA} + -{fC}", ["fC"])
check("a unary minus in front of a lost term counts as subtracted", (c, rest) == (rf.CHANGED, "{fA}"), (c, rest))
c, rest, found = cls('{fA} & " / " & {fC}', ["fC"])
check("a piece of a text join: changed meaning (text)", (c, rest) == (rf.CHANGED, '{fA} & " / "') and found["causes"]["fC"] == {"text"}, (c, rest, found))
c, rest, _ = cls('CONCATENATE({fA}, {fC})', ["fC"])
check("an argument of CONCATENATE: changed meaning", (c, rest) == (rf.CHANGED, "CONCATENATE({fA})"), (c, rest))
c, rest, _ = cls("{fA} & ({fB} + {fC})", ["fC"])
check("A & (B + C): changed meaning", (c, rest) == (rf.CHANGED, "{fA} & {fB}"), (c, rest))
c, rest, found = cls("({fA} & {fB}) + {fC}", ["fA"])
check("(A & B) + C with A lost: not reducible, shape not recognised", (c, rest) == (rf.NOT_REDUCIBLE, None) and found["role"] == ("fA", rf.SHAPE), (c, rest, found))
for text, role in (("{fA} * {fC}", "a factor"), ("{fA} / {fC}", "a divisor"), ("{fC} / {fA}", "the numerator of a division"), ("IF({fC} > 0, {fA}, 0)", "inside IF()"),
                   ("ROUND({fC}, 2) + {fA}", "inside ROUND()"), ("{fA} + ({fC} = 1)", "part of a comparison"), ("DATETIME_DIFF({fC}, {fA}, 'days')", "inside DATETIME_DIFF()")):
    c, rest, found = cls(text, ["fC"])
    check("%s: not reducible, C is %s, no remainder" % (text, role), (c, rest, found["role"]) == (rf.NOT_REDUCIBLE, None, ("fC", role)), (c, rest, found))
c, rest, _ = cls("{fA} + {fB} - {fC}", ["fA", "fC"])
check("two lost inputs, one added and one subtracted: changed meaning, worst wins", (c, rest) == (rf.CHANGED, "{fB}"), (c, rest))
c, rest, _ = cls("{fA} + {fC} * 2", ["fA", "fC"])
check("not reducible beats changed meaning beats additive", (c, rest) == (rf.NOT_REDUCIBLE, None), (c, rest))
c, rest, found = cls("{fA} + {fC} - {fC}", ["fC"])
check("a lost input that appears twice is judged at each place, worst wins", c == rf.CHANGED, (c, found))
c, rest, found = cls("{fA} + {fC}", ["fA", "fC"])
check("every input lost: not reducible, nothing left to compute", (c, rest, found["nothing_left"]) == (rf.NOT_REDUCIBLE, None, True), (c, rest, found))
c, rest, found = cls("SUM({fC}) + 1", ["fC"])
check("SUM(C) + 1 with C lost: nothing left to compute (a number is not an input)", (c, rest, found["nothing_left"]) == (rf.NOT_REDUCIBLE, None, True), (c, rest, found))
c, rest, found = cls("{fA} + {fB}", ["fC"])
check("a formula that reads no lost input is not a candidate", c is None and rest is None, (c, rest))
c, rest, found = cls("{Alpha} + {Mystery} + {Charlie}", ["fC"], {"Alpha": "fA", "Charlie": "fC"}.get)
check("a {Name} that is not one single field: not reducible, never guessed", (c, rest, found["unresolved"]) == (rf.NOT_REDUCIBLE, None, ["Mystery"]), (c, rest, found))
c, rest, _ = cls("{Alpha} + {Charlie}", ["fC"], {"Alpha": "fA", "Charlie": "fC"}.get)
check("a {Name} reference is resolved to its field before it is judged", (c, rest) == (rf.ADDITIVE, "{Alpha}"), (c, rest))


# ------------------------------------------------------------------ 3. rows, on a fabricated base
TABLES = {"tIn": "Ledger", "tOut": "Archive", "tKeep": "Partners"}
def F(fid, table, name, typ, **kw):
    return dict(dict(field_id=fid, table_id=table, table_name=TABLES[table], field_name=name, data_type=typ, formula_text=None, result_type=None, linked_table_id=None,
                     source_link_field_id=None, source_field_id=None), **kw)
rows = [F("fldLink", "tIn", "To Archive", "multipleRecordLinks", linked_table_id="tOut"),
        F("fldA", "tIn", "Archived Amount", "rollup", source_link_field_id="fldLink", source_field_id="fldOutAmt", result_type="number"),
        F("fldLook", "tIn", "Archived Names", "multipleLookupValues", source_link_field_id="fldLink", source_field_id="fldOutName"),
        F("fldCnt", "tIn", "Archived Count", "count", source_link_field_id="fldLink", result_type="number"),
        F("fldB", "tIn", "Bravo", "formula", formula_text="{fldA} * 2", result_type="number"),
        F("fldL", "tIn", "Local", "number"),
        F("fldC", "tIn", "Charlie", "formula", formula_text="{fldB} + {fldL}", result_type="number"),
        F("fldD", "tIn", "Delta", "formula", formula_text="{fldC} / {fldL}", result_type="number"),
        F("fldSum", "tIn", "Total", "formula", formula_text="{fldL} + {fldA} + {Odd [x] \"q\" a.b}", result_type="number"),
        F("fldOdd", "tIn", "Odd [x] \"q\" a.b", "number"),
        F("fldNet", "tIn", "Net", "formula", formula_text="{fldL} - {fldA}", result_type="number"),
        F("fldDup1", "tIn", "Same", "number"),
        F("fldOutAmt", "tOut", "Amount", "currency"), F("fldOutName", "tOut", "Name", "singleLineText"),
        F("fldK", "tKeep", "Partner", "singleLineText")]
fields = {r["field_id"]: r for r in rows}
OUT = {"tOut": {"table_id": "tOut", "table_name": "Archive", "decided_by": "Test Person", "decided_at": "2026-11-20 10:00:00", "reason": "fabricated: not migrated"}}
refs_of = lambda fid: [x for x in cp.walk(cp.parse(fields[fid]["formula_text"])) if x[0] == "ref"] if fields[fid]["formula_text"] else []
by_name = {(d["table_id"], d["field_name"]): fid for fid, d in fields.items()}
resolve = lambda t, name: by_name.get((t, name))
ref_ids = lambda fid: sorted({n[1] if n[2] == "id" else resolve(fields[fid]["table_id"], n[1]) for n in refs_of(fid)} - {None})
scoped = sc.compute(fields, OUT, ref_ids, TABLES)
def pname(kind, key):                                    # the Planning display name: what the tool would name it; None for a field that is out of scope by proxy
    fid = key if kind == "id" else by_name.get(("tIn", key))
    return None if fid is None or fid in scoped else fields[fid]["field_name"]
made = {"fldC": {"record_type_id": "rtFake1", "field_id": "pfFake9"}}
out = rf.candidates(scoped, fields, TABLES, resolve, pname, made.get)
row = {r["field_id"]: r for r in out}
check("every out-of-scope-by-proxy field is a row, sorted by table, field name, ID",
      [r["field_id"] for r in out] == ["fldA", "fldCnt", "fldLook", "fldB", "fldC", "fldD", "fldNet", "fldLink", "fldSum"], [r["field_id"] for r in out])
check("the A, B, C, D example: C and D both flagged, D shown downstream of C", row["fldD"]["downstream_of_id"] == "fldC" and row["fldC"]["downstream_of_id"] == "fldB"
      and row["fldD"]["downstream_of"] == "[Charlie] (fldC)", (row["fldD"]["downstream_of"], row["fldC"]["downstream_of"]))
check("D divides C by a local value: not reducible, C is the numerator, no remainder", row["fldD"]["class"] == rf.NOT_REDUCIBLE and row["fldD"]["remainder_readable"] == ""
      and row["fldD"]["consequence"] == "[Charlie] (fldC) is the numerator of a division, so removing it would give a wrong number, not a partial one.", row["fldD"])
check("C reads B and a field of its own table: additive, remainder Ledger[Local], and the sentence says partial total",
      (row["fldC"]["class"], row["fldC"]["remainder_readable"]) == (rf.ADDITIVE, "Ledger[Local]") and "partial total" in row["fldC"]["consequence"]
      and row["fldC"]["consequence"] == "This is a partial total: it leaves out [Bravo] (fldB), so it will read lower than the original by whatever [Bravo] (fldB) contributed.", row["fldC"])
check("the remainder's Planning form is what planformula writes, with its return type", (row["fldC"]["remainder_planning"], row["fldC"]["remainder_return_type"]) == ("{Local}", "NUMBER"), row["fldC"])
check("the original's Planning form is not guessed: it says which input Planning will not have", row["fldC"]["source_planning"] == "" and "not available in Planning" in row["fldC"]["source_planning_note"]
      and "[fldB] (fldB)" in row["fldC"]["source_planning_note"], row["fldC"]["source_planning_note"])
check("a value through a link is written as the whole path", row["fldB"]["source_readable"] == "Ledger[To Archive] -> Archive[Amount] * 2" and row["fldA"]["source_readable"] == "Ledger[To Archive] -> Archive[Amount]"
      and row["fldCnt"]["source_readable"] == "Ledger[To Archive] -> Archive", (row["fldB"]["source_readable"], row["fldCnt"]["source_readable"]))
check("names with brackets, quotes and dots render with the one escape rule", row["fldSum"]["source_readable"] == 'Ledger[Local] + Ledger[To Archive] -> Archive[Amount] + Ledger[Odd \\[x\\] "q" a.b]'
      and row["fldSum"]["remainder_readable"] == 'Ledger[Local] + Ledger[Odd \\[x\\] "q" a.b]', row["fldSum"]["source_readable"])
check("a subtracted input: changed meaning with the deduction sentence", row["fldNet"]["class"] == rf.CHANGED
      and row["fldNet"]["consequence"] == "This result leaves out the [Archived Amount] (fldA) deduction and will read higher than the original.", row["fldNet"])
check("rollup, lookup and count are always not reducible, naming the out table", all(row[f]["class"] == rf.NOT_REDUCIBLE and "Rebuild it only if [Archive] (tOut) comes back into scope" in row[f]["consequence"]
      for f in ("fldA", "fldLook", "fldCnt")), [row[f]["consequence"] for f in ("fldA", "fldLook", "fldCnt")])
check("a plain link is a row too: no class, a broken link, safe to lose (owner, 30 November 2026)", row["fldLink"]["class"] == ""
      and row["fldLink"]["consequence"] == "Broken link, safe to lose: it points at [Archive] (tOut), which is out of scope.", row["fldLink"])
check("the lost inputs carry each chain and the origin decision (who, when, why)", "[Archived Amount] (fldA): out of scope by proxy" in row["fldB"]["lost_inputs"]
      and "decided by Test Person on 2026-11-20 10:00:00: fabricated: not migrated" in row["fldB"]["lost_inputs"], row["fldB"]["lost_inputs"])
check("Planning status: created, with the record type and field; or not created, with the intended record type",
      row["fldC"]["planning_status"] == "created in Planning: record type rtFake1, field pfFake9" and row["fldD"]["planning_status"] == "not created in Planning; intended record type [Ledger] (tIn)",
      (row["fldC"]["planning_status"], row["fldD"]["planning_status"]))
check("the hash covers the formula and the lost inputs, and changes when the formula changes", row["fldC"]["formula_hash"] == rf.formula_hash("{fldB} + {fldL}", ["fldB"])
      and rf.formula_hash("{fldB} + {fldL} ", ["fldB"]) != row["fldC"]["formula_hash"] and len(row["fldC"]["formula_hash"]) == 64)
check("a rollup, lookup or count is hashed over the path it reads; a plain link has no hash", row["fldA"]["formula_hash"] == rf.formula_hash("Ledger[To Archive] -> Archive[Amount]", ["fldA"])
      and row["fldLink"]["formula_hash"] == "", (row["fldA"]["formula_hash"], row["fldLink"]["formula_hash"]))
dup = dict(fields, fldDup2=F("fldDup2", "tIn", "Same", "formula", formula_text="{fldA} + {fldDup1}", result_type="number"))
dup_scoped = sc.compute(dup, OUT, lambda fid: ref_ids(fid) if fid in fields else ["fldA", "fldDup1"], TABLES)
drow = {r["field_id"]: r for r in rf.candidates(dup_scoped, dup, TABLES, resolve, pname)}["fldDup2"]
check("a duplicate name is told apart by the ID column", drow["field_name"] == "Same" and drow["field_id"] == "fldDup2" and drow["remainder_readable"] == "Ledger[Same]", drow)
again = rf.candidates(dict(reversed(list(scoped.items()))), dict(reversed(list(fields.items()))), TABLES, resolve, pname, made.get)
check("the same input twice gives byte-identical output, whatever the order", json.dumps(again, sort_keys=True) == json.dumps(out, sort_keys=True))
check("bringing the table back into scope removes every row", rf.candidates(sc.compute(fields, {}, ref_ids, TABLES), fields, TABLES, resolve, pname) == [])
csv = rf.csv_rows(out)
check("CSV rows: one per candidate, in COLUMNS order", len(csv) == len(out) and all(len(r) == len(rf.COLUMNS) for r in csv) and csv[0][rf.COLUMNS.index("field_id")] == "fldA")
broken = dict(fields, fldBad=F("fldBad", "tIn", "Broken", "formula", formula_text="{fldA} + (", result_type="number"))
brow = {r["field_id"]: r for r in rf.candidates(sc.compute(broken, OUT, lambda fid: ["fldA"] if fid == "fldBad" else ref_ids(fid), TABLES), broken, TABLES, resolve, pname)}["fldBad"]
check("a formula that cannot be read is not reducible and says so", brow["class"] == rf.NOT_REDUCIBLE and brow["consequence"].startswith("The formula could not be read"), brow)
check("the provisional notes are listed, sorted", rf.provisional_notes() == sorted(rf.provisional_notes()) and any("&&" in n for n in rf.provisional_notes()))


# ------------------------------------------------------------------ 4. no model, no network, no clock, no randomness
tree = ast.parse(open(os.path.join(ROOT, "src", "recalcflag.py"), encoding="utf-8").read())
imported = set()
for node in ast.walk(tree):
    if isinstance(node, ast.Import):
        imported |= {a.name.split(".")[0] for a in node.names}
    elif isinstance(node, ast.ImportFrom):
        imported.add((node.module or "").split(".")[0])
check("recalcflag imports only hashlib, json and the tool's own formula modules", imported <= {"hashlib", "json", "calcparse", "namedrefs", "planformula"}, imported)

print("OK" if ok else "FAILED")
sys.exit(0 if ok else 1)
