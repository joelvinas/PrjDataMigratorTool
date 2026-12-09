"""Tests for the longest value of a text field (migration 035): measuring, the two suggestions (long text over 255, consider removing over 10,000), what is stored, and
that the app still works on a database without the column. Fabricated names only; a throwaway database."""
import os, sqlite3, sys, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import datatypes_store as dts, draftmigrations as dm, fieldlength as fl, fieldnames as fn, fieldnames_store as st, typesfixture as tf
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ok = True
def check(n, c, x=""):
    global ok; ok &= bool(c); print(("PASS " if c else "FAIL ") + n, "" if c else str(x)[:300])

# ---- the rules
kinds = lambda t, n, r=None: (fl.advise(t, r, n) or {}).get("kind")
check("the limits are 255 and 10,000", (fl.LONG_TEXT_ABOVE, fl.REMOVE_ABOVE) == (255, 10000))
check("single-line text: 255 is fine, 256 suggests long text", kinds("singleLineText", 255) is None and kinds("singleLineText", 256) == "long-text")
check("email, url and phone numbers follow the single-line rule", all(kinds(t, 300) == "long-text" for t in ("email", "url", "phoneNumber")))
check("long text over 255 needs no change", kinds("multilineText", 5000) is None and kinds("richText", 255) is None)
check("over 10,000 suggests removing, for text and long text alike", all(kinds(t, 10001) == "remove" for t in ("singleLineText", "multilineText", "richText")))
check("exactly 10,000 is still a long-text suggestion for text, nothing for long text", kinds("singleLineText", 10000) == "long-text" and kinds("multilineText", 10000) is None)
check("not measured, empty and non-text fields give no suggestion", kinds("singleLineText", None) is None and kinds("singleLineText", 0) is None and kinds("number", 99999) is None and kinds("checkbox", 99999) is None)
check("a bool is not a length", kinds("singleLineText", True) is None)
check("a formula counts by what it returns", kinds("formula", 300, "singleLineText") == "long-text" and kinds("formula", 300, "number") is None and kinds("formula", 20000, "multilineText") == "remove")
check("measured types", fl.is_measured("email") and fl.is_measured("rollup", "singleLineText") and not fl.is_measured("singleSelect") and not fl.is_measured("formula", "number"))
check("value_length counts characters, not bytes, and ignores non-text", fl.value_length("é" * 3) == 3 and fl.value_length("") == 0 and fl.value_length(5) is None and fl.value_length(["a"]) is None and fl.value_length(None) is None)
h = fl.hint("Notes", "fldNote1", "singleLineText", None, 4000)
check("the sentence names the field in brackets with its ID, and says provisional", h["text"].startswith("[Notes] (fldNote1): ") and "provisional" in h["text"] and "4,000" in h["text"], h)
check("the remove sentence says consider leaving it out, never that it was removed", "consider leaving it out" in fl.hint("N", "f", "multilineText", None, 10001)["text"])

# ---- a fabricated database, before and after migration 035
tmp = tempfile.mkdtemp(prefix="fieldlength_")
c = sqlite3.connect(os.path.join(tmp, "l.db")); c.row_factory = sqlite3.Row
c.executescript(open(os.path.join(ROOT, "sql", "DatabaseSchemaLibrary.sql"), encoding="utf-8").read())
tf.strip_drafts(c)   # an older database: without the column
B = "appLen00001"
c.execute("insert into airtable_tables(table_id, base_id, table_name) values ('tA', ?, 'Orders')", (B,))
F = [("f1", "Title", "singleLineText", 40), ("f2", "Summary", "singleLineText", 300), ("f3", "Body", "multilineText", 20000), ("f4", "Count", "number", None), ("f5", "Ref", "formula", 400)]
for fid, nm, ty, ln in F:
    c.execute("insert into airtable_fields(base_id, table_id, table_name, field_id, field_name, data_type, row_count, null_count, result_type) values (?,?,?,?,?,?,?,?,?)",
              (B, "tA", "Orders", fid, nm, ty, 10, 0, "singleLineText" if ty == "formula" else None))
c.commit()
check("before the migration the column is reported missing", any(i["migration"] == 35 for i in dm.pending(c)))
data = st.load_fields(c, B)
check("before the migration a field loads with no length and no suggestion", all(f["max_length"] is None for f in data["fields"]) and all(fn.presence(f)["length_hint"] is None for f in data["fields"]))
check("the data types page still reviews", dts.review(c, B)["fields"][0]["max_length"] is None)
ran = dm.apply(c) if "field_names" in {r[0] for r in c.execute("select name from sqlite_master")} else []
check("apply runs 035", 35 in ran, ran)
check("applying again is a no-op", 35 not in [i["migration"] for i in dm.pending(c)] and dm.apply(c) is not None)
cols = [r[1] for r in c.execute("PRAGMA table_info(airtable_fields)")]
check("one new nullable column", cols.count("max_length") == 1 and c.execute("select count(*) from airtable_fields where max_length is not null").fetchone()[0] == 0)
for fid, nm, ty, ln in F:
    c.execute("update airtable_fields set max_length=? where field_id=?", (ln, fid))
c.commit()
data = st.load_fields(c, B)
P = {f["field_id"]: fn.presence(f) for f in data["fields"]}
check("presence carries the length", P["f2"]["max_length"] == 300 and P["f4"]["max_length"] is None)
check("short text over 255 suggests long text", P["f2"]["length_hint"]["kind"] == "long-text" and P["f1"]["length_hint"] is None)
check("long text over 10,000 suggests removing", P["f3"]["length_hint"]["kind"] == "remove")
check("a text formula is judged by its result", P["f5"]["length_hint"]["kind"] == "long-text" and P["f4"]["length_hint"] is None)
rows = {r["field_id"]: r for r in dts.review(c, B)["fields"]}
check("the data types page shows the length and the suggestion, and changes no type", rows["f2"]["max_length"] == 300 and rows["f2"]["length_hint"]["kind"] == "long-text"
      and rows["f2"]["planning"]["type"] is None and rows["f2"]["core"]["type"] is None)
check("nothing is removed or abandoned by a suggestion", c.execute("select count(*) from field_names where abandoned=1").fetchone()[0] == 0)
c.close()
print("ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
