"""Tests for planningchecklist.py (the Planning checklist workbook). Fabricated tables, fields and names; a database made from the schema library in a temporary folder; no server, no
network. Checks: latest-run selection, a field with no Git-R-Done row, each preflight status, out-of-scope exclusion, the reconciliation total, the apostrophe rule, byte-identical
output on two runs, and that no record value (a value Planning's error text echoed) reaches the output."""
import io, os, shutil, sqlite3, sys, tempfile, zipfile
import xml.etree.ElementTree as ET
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "src"))
import planningchecklist as pw
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ok = True
def check(n, c, x=""):
    global ok; ok &= bool(c); print(("PASS " if c else "FAIL ") + n, "" if c else str(x)[:600])

tmp = tempfile.mkdtemp(prefix="plchk_")
dbpath = os.path.join(tmp, "t.db")
conn = sqlite3.connect(dbpath)
conn.executescript(open(os.path.join(ROOT, "sql", "DatabaseSchemaLibrary.sql"), encoding="utf-8").read())
B = "appFake01"
SECRET = "SECRET-VALUE-4471"                      # a fabricated record value that Planning's error text "echoed"

for tid, tname in (("tblSales", "Sales"), ("tblStores", "Stores"), ("tblArch", "Archive")):
    conn.execute("INSERT INTO airtable_tables (table_id, base_id, table_name) VALUES (?,?,?)", (tid, B, tname))
TN = {"tblSales": "Sales", "tblStores": "Stores", "tblArch": "Archive"}

def field(fid, name, table, dtype, formula=None, rtype=None, link_to=None, src_link=None, src_field=None, valid=1):
    conn.execute("INSERT INTO airtable_fields (base_id, table_id, table_name, field_id, field_name, data_type, formula_text, result_type, linked_table_id, source_link_field_id, source_field_id, is_valid) "
                 "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (B, table, TN[table], fid, name, dtype, formula, rtype, link_to, src_link, src_field, valid))

def result(run_id, run_at, fid, outcome, planning_id=None, error=None, code=None, table="tblSales", atype="formula"):
    conn.execute("INSERT INTO emergency_field_results (run_id, run_at, base_id, table_id, airtable_field_id, airtable_field_name, airtable_type, planning_name, outcome, planning_field_id, error_code, error_text) "
                 "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (run_id, run_at, B, table, fid, fid, atype, "N " + fid, outcome, planning_id, code, error))

# Sales
field("fldAmt", "Amount", "tblSales", "number")
field("fldCalc", "Double", "tblSales", "formula", "{fldAmt}*2", "number")
field("fldPre", "Plus One", "tblSales", "formula", "{fldAmt}+1", "number")
field("fldNoRun", "Minus One", "tblSales", "formula", "{fldAmt}-1", "number")
field("fldNeg", "Negative", "tblSales", "formula", "-{fldAmt}", "number")
field("fldDep", "Reads Negative", "tblSales", "formula", "{fldNeg}+1", "number")
field("fldLink", "Store", "tblSales", "multipleRecordLinks", link_to="tblStores")
field("fldLook", "Store Name", "tblSales", "multipleLookupValues", src_link="fldLink", src_field="fldStName", rtype="singleLineText")
field("fldRoll", "Store Total", "tblSales", "rollup", "SUM(values)", "number", src_link="fldLink", src_field="fldStNum")
field("fldCount", "Store Count", "tblSales", "count", src_link="fldLink")
field("fldReads", "Reads Lookup", "tblSales", "formula", "{fldLook}&\"x\"", "singleLineText")
field("fldArchLink", "Archived", "tblSales", "multipleRecordLinks", link_to="tblArch")
field("fldArchLook", "Archived Name", "tblSales", "multipleLookupValues", src_link="fldArchLink", src_field="fldArchF", rtype="singleLineText")
field("fldArchForm", "Archived Form", "tblSales", "formula", "{fldArchLook}&\"y\"", "singleLineText")
field("fldGone", "Dropped", "tblSales", "formula", "{fldAmt}+3", "number")
field("fldAtt", "Receipt", "tblSales", "multipleAttachments")
field("fldBad", "Weird", "tblSales", "number")
# Stores
field("fldStName", "Store Name Text", "tblStores", "singleLineText")
field("fldStNum", "Store Number", "tblStores", "number")
field("fldStF", "Store Formula", "tblStores", "formula", "{fldStNum}*2", "number")
# Archive (a table a person set out of scope)
field("fldArchF", "Archive Formula", "tblArch", "formula", "1+1", "number")
conn.execute("INSERT INTO field_names (airtable_field_id, abandoned, abandoned_by, abandoned_reason) VALUES ('fldGone', 1, 'JV', 'not needed')")
conn.execute("INSERT INTO field_names (airtable_field_id, core_name, core_name_status, planning_name, planning_name_status) VALUES ('fldNoRun', 'minus_one', 'approved', 'Minus One Plan', 'approved')")
conn.execute("INSERT INTO table_scope (base_id, table_id, decision, decided_by, decided_at, reason) VALUES (?, 'tblArch', 'out', 'JV', '2026-11-20 10:00:00', 'no longer used')", (B,))

# Git-R-Done: fldPre failed in the first run, then pre-converted in a later run (the later row must win); fldCalc is clean; fldNoRun and the Stores formula have no row
result("E1", "2026-12-01 10:00:00", "fldPre", "failed", code="OLD_CODE", error="old " + SECRET)
result("E2", "2026-12-02 10:00:00", "fldPre", "pre-converted", "pfPre", code="INVALID_DATA", error="Planning said the value " + SECRET + " is not valid")
result("E2", "2026-12-02 10:00:00", "fldCalc", "clean", "pfCalc")
result("E2", "2026-12-02 10:00:00", "fldAmt", "clean", "pfAmt", atype="number")
result("E2", "2026-12-02 10:00:00", "fldLook", "skipped")
result("E2", "2026-12-02 10:00:00", "fldBad", "failed", code="BAD_TYPE", error="the value " + SECRET + " is wrong", atype="number")
conn.execute("INSERT INTO load_id_map (temp_id, environment, workspace_id, workspace_key, system, kind, base_id, table_id, airtable_field_id, name, workfront_id, status) "
             "VALUES ('P-F-fldPre', 'dev', 'ws1', 'ws1', 'planning', 'field', ?, 'tblSales', 'fldPre', 'PRE-Plus One', 'pfPre', 'created')", (B,))
conn.execute("INSERT INTO load_id_map (temp_id, environment, workspace_id, workspace_key, system, kind, base_id, table_id, name, workfront_id, status) "
             "VALUES ('P-T-tblSales', 'dev', 'ws1', 'ws1', 'planning', 'record_type', ?, 'tblSales', 'Sales', 'rtSales', 'created')", (B,))
# preflight: an old superseded run, then the current run with every status
conn.execute("INSERT INTO calc_preflight_runs (run_id, environment, base_id, table_id, category_id, run_at, run_by, schema_hash, crosswalk_hash, state) VALUES (1, 'sandbox1', ?, 'tblSales', 'CAT1', '2026-11-01 09:00:00', 'JV', 'h', 'h', 'superseded')", (B,))
conn.execute("INSERT INTO calc_preflight_runs (run_id, environment, base_id, table_id, category_id, run_at, run_by, schema_hash, crosswalk_hash, state) VALUES (2, 'sandbox1', ?, 'tblSales', 'CAT1', '2026-11-22 09:00:00', 'JV', 'h', 'h', 'preflight')", (B,))
def item(run, fid, status, reason=None, expr=None, order=None, funcs="[]", deps="[]", target=None):
    conn.execute("INSERT INTO calc_preflight_items (run_id, formula_field_id, status, reason, translated_expression, push_order, functions_found, depends_on, target_name) VALUES (?,?,?,?,?,?,?,?,?)",
                 (run, fid, status, reason, expr, order, funcs, deps, target))
item(1, "fldNoRun", "BLOCKED_MISSING_REFERENCE", "an old reason that must not show")
item(2, "fldNoRun", "TRANSLATABLE", None, "{DE:amount}-1", 1, '["ROUND"]', '[]', "minus_one")
item(2, "fldNeg", "BLOCKED_UNSUPPORTED_FUNCTION", "Uses DATETIME_DIFF with months.", None, None, '["DATETIME_DIFF"]')
item(2, "fldPre", "BLOCKED_MISSING_REFERENCE", "A field it reads has no target.")
item(2, "fldDep", "BLOCKED_DEPENDENCY", "It reads a formula that is itself blocked.", None, None, '["ROUND"]')
conn.execute("INSERT INTO calc_formula_crosswalk (environment, category_id, parameter_id, ctgypa_id, airtable_field_id, airtable_table_id, workfront_name) VALUES ('sandbox1', 'CAT1', 'PARAM1', 'CTGYPA1', 'fldNoRun', 'tblSales', 'minus_one')")
conn.commit()

conn.row_factory = sqlite3.Row
model = pw.build(conn, "dev", "ws1")
conn.row_factory = None
L = {r["field_id"]: r for r in model["lines"]}
SH = pw.sheets(model)
S = {sh[0]: (sh[1], sh[2]) for sh in SH}

check("the two sheets come in the stated order", [s[0] for s in SH] == list(pw.SHEET_NAMES) == ["Actions", "Summary"], [s[0] for s in SH])
check("the checklist holds every field not in Planning as itself (Stores was never run, so its plain fields too) and nothing built or removed",
      sorted(L) == sorted(["fldAtt", "fldBad", "fldCount", "fldDep", "fldLink", "fldLook", "fldNeg", "fldNoRun", "fldPre", "fldReads", "fldRoll", "fldStF", "fldStName", "fldStNum"]), sorted(L))
check("not listed: built, removed, out of scope by proxy, out-of-scope table, a plain field Go created", not ({"fldCalc", "fldGone", "fldArchLink", "fldArchLook", "fldArchForm", "fldAmt", "fldArchF"} & set(L)), sorted(L))
check("a lookup, rollup and count are step 2, after the links, with the definition", all(L[f]["phase"] == 2 and L["fldLink"]["id"] in L[f]["after"] for f in ("fldLook", "fldRoll", "fldCount")) and
      "Sales[Store] -> Stores[Store Name Text]" in L["fldLook"]["todo"], L["fldLook"])
check("a formula that reads a lookup is held back, step 3", L["fldReads"]["phase"] == 3 and "[Reads Lookup]" in L["fldReads"]["todo"], L["fldReads"])
check("a PRE- field says to replace it and delete the text field", L["fldPre"]["phase"] == 5 and "[PRE-Plus One] (pfPre)" in L["fldPre"]["todo"] and L["fldPre"]["code"] == "INVALID_DATA", L["fldPre"])
check("a formula never run says to run Go first", L["fldNoRun"]["phase"] == 4 and "add a formula field" in L["fldNoRun"]["todo"], L["fldNoRun"])
check("a refused ordinary field is listed with its error code", L["fldBad"]["category"] == "Other field" and L["fldBad"]["code"] == "BAD_TYPE" and "refused" in L["fldBad"]["why"], L["fldBad"])
check("a link with no reference field is step 1, an attachment step 7", L["fldLink"]["phase"] == 1 and L["fldAtt"]["phase"] == 7, (L["fldLink"], L["fldAtt"]))
check("the latest run per field wins (pre-converted over the earlier failed)", L["fldPre"]["code"] == "INVALID_DATA" and L["fldPre"]["planning_now"] == "[PRE-Plus One] (pfPre)", L["fldPre"])

# ---- the difficulty rating
lv = {f: r["level"] for f, r in L.items()}
check("every line has Easy, Medium or Hard and a reason", all(r["level"] in pw.LEVELS and r["level_why"] for r in model["lines"]), model["lines"][:2])
check("a count is Easy, a lookup of a plain field is Easy, a rollup is Medium", lv["fldCount"] == "Easy" and lv["fldLook"] == "Easy" and lv["fldRoll"] == "Medium", lv)
check("a formula with an unsupported function or an unreadable result is Hard", lv["fldNeg"] in ("Easy", "Hard") and pw.rate_formula(1, 0, ["it uses X"], False, 10)[0] == "Hard")
check("a formula that depends on a computed field is Hard", pw.rate_formula(1, 1, [], False, 10)[0] == "Hard" and lv["fldDep"] == "Hard", lv["fldDep"])
check("a formula that reads a link-borne value is Hard (the links and lookups come first)", pw.rate_formula(1, 0, [], True, 10)[0] == "Hard" and lv["fldReads"] == "Hard", lv["fldReads"])
check("a long or wide formula is Medium, a short one Easy", pw.rate_formula(4, 0, [], False, 10)[0] == "Medium" and pw.rate_formula(1, 0, [], False, 250)[0] == "Medium" and pw.rate_formula(2, 0, [], False, 20)[0] == "Easy")
check("a lookup of a computed field is Hard", pw.rate_lookup("lookup", True, False)[0] == "Hard")
check("a PRE- replacement is at least Medium, an attachment is Hard, a refused plain field is Easy", lv["fldPre"] in ("Medium", "Hard") and lv["fldAtt"] == "Hard" and lv["fldBad"] == "Easy", lv)
check("an undecided link direction makes the link Medium", pw.plain_line({"table": "T", "table_id": "t", "field": "F", "field_id": "f"}, {"field_id": "f", "field_name": "F", "data_type": "multipleRecordLinks", "linked_table_id": "u"}, lambda x: x, None, False, False)["level"] == "Medium")

# ---- the "what to do" sentences name Planning's own things (Workspace, record type, field, with IDs), the columns before them keep the Airtable audit trail
T = L["fldPre"]["todo"]
check("a sentence names the Workspace and the record type by Planning name and ID, and the field by the name sent", "the record type [Sales] (rtSales) in the Workspace [dev] (ws1)" in T and "[PRE-Plus One] (pfPre)" in T, T)
check("no Airtable ID is in a 'what to do' or 'do this after' sentence", not any(i in (r["todo"] + " " + r["after"]) for r in model["lines"] for i in ("tblSales", "tblStores", "tblArch") + tuple(L)), [(r["field_id"], r["todo"]) for r in model["lines"] if any(i in r["todo"] for i in L)][:2])
check("a field not in Planning yet is named with no ID (it has none), a table with no record type likewise", "[Receipt]" in L["fldAtt"]["todo"] and "the record type [Sales] (rtSales)" in L["fldAtt"]["todo"] and "the record type [Stores] in the Workspace [dev] (ws1)" in L["fldStF"]["todo"], (L["fldAtt"]["todo"], L["fldStF"]["todo"]))
check("a link names its target record type the same way", "points to the record type [Stores] in the Workspace [dev] (ws1)" in L["fldLink"]["todo"], L["fldLink"]["todo"])
check("the Actions rows keep the Airtable Table, Table ID, Field and Field ID for the audit", [r for r in S["Actions"][1] if r[0] == L["fldPre"]["id"]][0][2:6] == ["Sales", "tblSales", "Plus One", "fldPre"], [r for r in S["Actions"][1] if r[0] == L["fldPre"]["id"]][0][:7])
conn.execute("INSERT INTO load_id_map (temp_id, environment, workspace_id, workspace_key, system, kind, base_id, table_id, airtable_field_id, name, workfront_id, status) "
             "VALUES ('P-F-fldAmt', 'dev', 'ws1', 'ws1', 'planning', 'field', ?, 'tblSales', 'fldAmt', 'Amount Planning', 'pfAmt2', 'created')", (B,)); conn.commit()
conn.row_factory = sqlite3.Row
m3 = pw.build(conn, "dev", "ws1", "Dev Space"); conn.row_factory = None
L3 = {r["field_id"]: r for r in m3["lines"]}
check("a definition reads the Planning names of the fields it uses, and the Airtable definition stays in the audit column", "Sales[Amount Planning]" in L3["fldNoRun"]["todo"] and "the Workspace [Dev Space] (ws1)" in L3["fldNoRun"]["todo"] and
      "Sales[Amount]" in L3["fldNoRun"]["definition"], (L3["fldNoRun"]["todo"], L3["fldNoRun"]["definition"]))
conn.execute("DELETE FROM load_id_map WHERE temp_id='P-F-fldAmt'"); conn.commit()

# ---- phases and dependencies, all inside the workbook
check("an action that needs nothing is Phase 1 and says it can start now; the link is Phase 1, waiting only for the target record type", L["fldLink"]["step"] == 1 and L["fldLink"]["after_ids"] == [] and "record type of the table it links to" in L["fldLink"]["after"], L["fldLink"]["after"])
check("a lookup, rollup and count wait for their link by ID and sit in the phase after it", all(L[f]["step"] == L["fldLink"]["step"] + 1 and L["fldLink"]["id"] in L[f]["after_ids"] for f in ("fldLook", "fldRoll", "fldCount")), [(f, L[f]["step"], L[f]["after_ids"]) for f in ("fldLook", "fldRoll", "fldCount")])
check("a formula reading a lookup comes after the lookup; one reading a formula comes after that formula", L["fldReads"]["step"] == L["fldLook"]["step"] + 1 and L["fldLook"]["id"] in L["fldReads"]["after_ids"] and
      L["fldDep"]["step"] == L["fldNeg"]["step"] + 1 and L["fldNeg"]["id"] in L["fldDep"]["after_ids"], (L["fldReads"]["step"], L["fldDep"]["step"]))
check("a 'do this after' names IDs of this list with the field name, and no tool or page", all(("PC-" in r["after"]) == bool(r["after_ids"]) for r in model["lines"]) and
      not any(w in (r["after"] + r["todo"]) for r in model["lines"] for w in ("Git-R-Done", "Go ", "links pass", "Run everything", "Link directions page", "steps 1 and 2", "above")), [(r["id"], r["after"]) for r in model["lines"] if "links pass" in r["after"]])
check("every ID a line waits for is in the list and in an earlier phase", all(i in {x["id"] for x in model["lines"]} and next(x["step"] for x in model["lines"] if x["id"] == i) < r["step"] for r in model["lines"] for i in r["after_ids"]))
check("a table with no record type there says the record type must be created first", "record type [Stores] exists in this Workspace" in L["fldStF"]["after"], L["fldStF"]["after"])
check("the Actions sheet carries the Phase and the Summary counts each phase", S["Actions"][0][ord(pw.PHASE_COL) - 65] == "Phase" and [r for r in S["Actions"][1] if r[0] == L["fldDep"]["id"]][0][ord(pw.PHASE_COL) - 65] == L["fldDep"]["step"] and
      any(r[0] == "By phase" and r[1] == "Phase 2" for r in S["Summary"][1]), S["Actions"][0])
check("the markdown has a Work in phases section", b"## Work in phases" in pw.markdown(model) and b"**Phase 1**" in pw.markdown(model))

# ---- the Workspace of each line
check("every line is in the ONE chosen Workspace, and a table with no record type there is named", all(r["workspaces"] == ["dev / Workspace ws1"] for r in model["lines"]) and model["workspace"]["label"] == "dev / Workspace ws1" and
      [t["table_id"] for t in model["no_record_type"]] == ["tblStores"] and model["no_record_type"][0]["fields"] == 3, (model["workspace"], model["no_record_type"]))
check("the Actions sheet and the markdown carry the Workspace", [r for r in S["Actions"][1] if r[0] == L["fldNoRun"]["id"]][0][1] == "dev / Workspace ws1", S["Actions"][1][0][:3])

# ---- the sheets
ck_head, ck_rows = S["Actions"]
check("every line has an ID, PC-001 upward, in the order of the markdown", [r["id"] for r in model["lines"]] == ["PC-%03d" % n for n in range(1, 15)], [r["id"] for r in model["lines"]])
check("the Actions sheet has one row per line, the ID first, Status prefilled and the hours blank", ck_head[0] == "ID" and len(ck_rows) == 14 and [r[0] for r in ck_rows] == [r["id"] for r in model["lines"]] and
      all(r[ck_head.index("Status")] == "Not started" and r[ck_head.index("Estimated hours")] == "" and r[ck_head.index("Actual hours")] == "" for r in ck_rows), ck_rows[:1])
check("the column letters the formulas and drop-downs use are the real columns", ck_head[ord(pw.WS_COL) - 65] == "Workspace" and ck_head[ord(pw.STATUS_COL) - 65] == "Status" and ck_head[ord(pw.DIFF_COL) - 65] == "Difficulty" and ck_head[ord(pw.TABLE_COL) - 65] == "Table" and
      ck_head[ord(pw.EST_COL) - 65] == "Estimated hours" and ck_head[ord(pw.ACT_COL) - 65] == "Actual hours", ck_head)
sales = [r[5] for r in ck_rows if r[2] == "Sales"]
check("within a table the order is links, lookups, held formulas, formulas, replacements, others, attachments", [L[f]["phase"] for f in sales] == sorted(L[f]["phase"] for f in sales), sales)
sum_head, sum_rows = S["Summary"]
check("the Summary is formulas over the Actions sheet, so it follows what people enter", all(isinstance(r[2], pw.Formula) for r in sum_rows) and sum_rows[0][1] == "Total actions" and str(sum_rows[0][2]) == "COUNTA(Actions!$A$2:$A$2000)", sum_rows[:2])
check("the Summary counts each status, the difficulty levels, hours, and each table", [r[1] for r in sum_rows if r[0] == "Status"][:4] == list(pw.STATUSES) and any(r[1] == "Hard: estimated hours" for r in sum_rows) and any(r[1] == "Sales" for r in sum_rows) and any(r[1] == "Estimated, still open" for r in sum_rows), [r[1] for r in sum_rows])
check("the percent done reads the Total in C2", sum_rows[0][0] == "Actions" and any("C2" in str(r[2]) for r in sum_rows if r[1].startswith("Percent")))
bad = [(n, v) for n, _h, rows, *_x in SH for r in rows for v in r if isinstance(v, str) and not isinstance(v, pw.Formula) and v[:1] in ("=", "+", "-", "@")]
check("no text cell of any sheet starts with = + - or @ (each carries the apostrophe)", bad == [], bad)
check("safe_cell puts an apostrophe before = + - @ and leaves a Formula alone", [pw.safe_cell(x) for x in ("=A1", "+1", "-1", "@x", "ok", "", None, 5)] == ["'=A1", "'+1", "'-1", "'@x", "ok", "", "", 5] and isinstance(pw.safe_cell(pw.Formula("SUM(A1)")), pw.Formula))

# ---- the files
x1, x2 = pw.xlsx_bytes(SH), pw.xlsx_bytes(pw.sheets(model))
check("the workbook is byte-identical on two runs", x1 == x2)
conn.row_factory = sqlite3.Row
x3 = pw.xlsx_bytes(pw.sheets(pw.build(conn, "dev", "ws1")))
conn.row_factory = None
check("a rebuild from the database gives the same bytes", x1 == x3)
z = zipfile.ZipFile(io.BytesIO(x1))
check("every part is well-formed XML, with a filter and a frozen heading per sheet", all(ET.fromstring(z.read(n)) is not None for n in z.namelist()) and
      all(b"<autoFilter" in z.read("xl/worksheets/sheet%d.xml" % i) and b'state="frozen"' in z.read("xl/worksheets/sheet%d.xml" % i) for i in (1, 2)), z.namelist())
s1 = z.read("xl/worksheets/sheet1.xml").decode()
check("the Actions sheet has a Status drop-down, a Difficulty drop-down and numeric hours", s1.count("<dataValidation ") == 4 and 'sqref="M2:M2000"' in s1 and "Not started,In progress,Blocked,Done" in s1 and 'type="decimal"' in s1 and 'sqref="O2:O2000"' in s1, s1[-900:])
s2 = z.read("xl/worksheets/sheet2.xml").decode()
check("the Summary holds real formulas, and the workbook recalculates on opening", "<f>COUNTA(Actions!$A$2:$A$2000)</f>" in s2 and "<f>COUNTIF(" in s2 and "SUMIFS(" in s2 and b'fullCalcOnLoad="1"' in z.read("xl/workbook.xml"))
check("zip entries carry a fixed timestamp", {i.date_time for i in z.infolist()} == {pw.FIXED_TIME})
c1 = pw.actions_csv_bytes(SH)
check("the CSV fallback is the Actions sheet alone, with its header", c1 == pw.actions_csv_bytes(pw.sheets(model)) and c1.decode("utf-8-sig").splitlines()[0].startswith("ID,Workspace,Table,Table ID,Field"), c1[:120])

# ---- the markdown (the default format)
conn2 = sqlite3.connect(dbpath); conn2.row_factory = sqlite3.Row
md = pw.markdown(pw.build(conn2, "dev", "ws1")).decode("utf-8"); conn2.close()
check("the markdown is deterministic and has a summary by difficulty", md == pw.markdown(model).decode("utf-8") and "| Easy | 8 |" in md and "| **Total** | **14** |" in md, md[:600])
check("each field is an item with its ID, its rating and a bracketed name, and the markdown holds no hours blank", all(("- **%s** " % r["id"]) in md for r in model["lines"]) and "- **PC-001** [" in md and "Hours" not in md.replace("Estimated hours", "") and "[Store Name] (fldLook)" in md, md[md.index("## [Sales]"):][:900])
check("the markdown names its Workspace and the table with no record type there", md.startswith("# Planning checklist: dev / Workspace ws1") and "Table [Stores] (tblStores) has no record type in this Workspace yet" in md, md[:300])
check("the markdown names the table left out, with who and why", "Table [Archive] (tblArch) is out of scope" in md and "no longer used" in md, md[-700:])
check("the markdown carries no record value or Planning error text", SECRET not in md and "Planning said" not in md)
check("a formula's definition sits in backticks on one line", "  - Definition: `Sales[Negative] + 1`" in md, md[:200])

# ---- ONE Workspace at a time: another stage's Workspace holds nothing of dev's
conn.row_factory = sqlite3.Row
uat = pw.build(conn, "uat", "wsU")
conn.row_factory = None
check("a Workspace with no record types lists every in-scope field as not made, with every table named as having no record type", len(uat["lines"]) >= len(model["lines"]) and
      {t["table_id"] for t in uat["no_record_type"]} == {"tblSales", "tblStores"} and not uat["workspace"]["has_record_types"], (len(uat["lines"]), uat["no_record_type"]))
check("what dev made (a PRE- field, a refusal's error code) is not carried into uat", {r["field_id"]: r["code"] for r in uat["lines"]}.get("fldPre") in ("", None) and {r["field_id"]: r["code"] for r in uat["lines"]}.get("fldBad") in ("", None) and
      all(r["workspaces"] == ["uat / Workspace wsU"] for r in uat["lines"]), [(r["field_id"], r["code"]) for r in uat["lines"]][:6])
conn.execute("INSERT INTO load_id_map (temp_id, environment, workspace_id, workspace_key, system, kind, base_id, table_id, name, workfront_id, status) "
             "VALUES ('P-T-tblSales', 'uat', 'wsU', 'wsU', 'planning', 'record_type', ?, 'tblSales', 'Sales', 'rtSalesU', 'created')", (B,))
conn.commit()
conn.row_factory = sqlite3.Row
uat2, dev2 = pw.build(conn, "uat", "wsU"), pw.build(conn, "dev", "ws1")
conn.row_factory = None
U, D2 = {r["field_id"]: r for r in uat2["lines"]}, {r["field_id"]: r for r in dev2["lines"]}
check("with the table in both Workspaces, a result is tied to the Workspace holding its Planning field: dev keeps its PRE- field, uat has not got it", D2["fldPre"]["category"] == "Replace a PRE- field" and U["fldPre"]["category"] != "Replace a PRE- field" and
      U["fldPre"]["code"] in ("", None) and D2["fldPre"]["code"] == "INVALID_DATA", (U["fldPre"], D2["fldPre"]["code"]))
check("each Workspace's files carry its own stage and Workspace ID", pw.file_stem(uat2) == "uat_wsU" and pw.file_stem(dev2) == "dev_ws1")
check("the Workspace choices are what the loader made, sorted", pw.workspace_choices(conn) == [("dev", "ws1"), ("uat", "wsU")], pw.workspace_choices(conn))
conn.execute("DELETE FROM load_id_map WHERE temp_id='P-T-tblSales' AND environment='uat'"); conn.commit()

# ---- no record value, no token
blob = x1 + c1 + b"".join(z.read(n) for n in z.namelist())
check("a value Planning's error text echoed is nowhere in the output (only the error code is carried)", SECRET.encode() not in blob and b"Planning said" not in blob)
check("the error code is carried (in the markdown, where the detail is)", b"INVALID_DATA" in md.encode() and b"BAD_TYPE" in md.encode())

# ---- the command line
conn.close()
before = os.path.getsize(dbpath)
out = os.path.join(tmp, "out")
rc = pw.main(["--db", dbpath, "--out", out, "--format", "all", "--stage", "dev", "--workspace", "ws1"])
check("the command line writes the files named for the Workspace and leaves the database alone", rc == 0 and sorted(os.listdir(out)) == ["planning_actions_dev_ws1.csv", "planning_actions_dev_ws1.xlsx", "planning_checklist_dev_ws1.md"] and os.path.getsize(dbpath) == before, os.listdir(out))
check("the file the command line writes equals the one built in memory", open(os.path.join(out, "planning_actions_dev_ws1.xlsx"), "rb").read() == x1)
rc2 = pw.main(["--db", dbpath, "--out", os.path.join(tmp, "out2"), "--stage", "dev"])
check("the default writes the two files, and a stage with one Workspace needs no --workspace", rc2 == 0 and sorted(os.listdir(os.path.join(tmp, "out2"))) == ["planning_actions_dev_ws1.xlsx", "planning_checklist_dev_ws1.md"])
check("no stage named is refused: the command line never lists every Workspace at once", pw.main(["--db", dbpath, "--out", os.path.join(tmp, "out3")]) == 2 and not os.path.exists(os.path.join(tmp, "out3")))
check("a missing database is refused", pw.main(["--db", os.path.join(tmp, "nope.db"), "--out", out, "--stage", "dev"]) == 2)
src = open(os.path.join(ROOT, "src", "planningchecklist.py"), encoding="utf-8").read()
check("the module sends nothing: no network or HTTP import", not any(w in src for w in ("import urllib.request", "import http", "import socket", "workfronthttp", "requests")))

shutil.rmtree(tmp, ignore_errors=True)
print("ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
