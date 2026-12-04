"""HTTP test of the migration reports (/reports, /api/reports/...) against the running app, after Git-R-Done loaded fabricated tables into a FAKE Workfront served from this script.
Covers the Workspace list, the guard on the stage and Workspace, the overview page, the zip (every file, the Stage 1 files under their usual names, the load order report, the four
maps and the type mapping), the counts in the maps, and that no record value and no token is in any file."""
import csv, io, json, os, sqlite3, sys, time, urllib.error, urllib.request, zipfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
B = "http://127.0.0.1:8765"
ok = True
def check(n, c, x=""):
    global ok; ok &= bool(c); print(("PASS " if c else "FAIL ") + n, "" if c else str(x)[:600])
def call(method, p, b=None, raw=False):
    req = urllib.request.Request(B + p, method=method, data=None if b is None else json.dumps(b).encode(), headers={"Content-Type": "application/json"} if method == "POST" else {})
    try:
        with urllib.request.urlopen(req) as r: data, code, heads = r.read(), r.status, dict(r.headers)
    except urllib.error.HTTPError as e: data, code, heads = e.read(), e.code, {}
    return (code, data, heads) if raw else (code, json.loads(data))
post = lambda p, b=None: call("POST", p, b)
def rows(z, name):
    return list(csv.DictReader(io.StringIO(z.read(name).decode("utf-8-sig"))))

import loadtable_fixture as fx
from loadtable_fixture import fake, BASE, TOKEN, DBF
srv = fx.start()
fx.build()
_c = sqlite3.connect(DBF)
for tid, n in (("tA", 5), ("tB", 3), ("tC", 2)):       # the profile's record counts (fabricated)
    _c.execute("UPDATE airtable_fields SET row_count=? WHERE table_id=?", (n, tid))
_c.commit(); _c.close()
post("/api/db/connect", {"path": DBF})

def poll(secs=30):
    end = time.time() + secs
    while time.time() < end:
        j = call("GET", "/api/emergency/status")[1].get("job")
        if j and j["status"] in ("done", "cancelled", "failed"): return j
        time.sleep(0.05)
    return None

orig = fx.set_config()
try:
    s, r = call("GET", "/api/reports/setup")
    check("before any Git-R-Done run no Workspace is listed, and a load order mode is offered", s == 200 and r["workspaces"] == [] and r["mode"] in [m["key"] for m in r["modes"]], r)
    s, r = call("GET", "/api/reports/bundle.zip?stage=dev&workspace_id=wsDev")
    check("a bundle for a Workspace nothing was loaded into is refused", s == 400 and "No Git-R-Done record type" in r["error"], (s, r))

    for tid in ("tC", "tB"):
        s, r = post("/api/emergency/start", {"base_id": BASE, "table_id": tid, "confirm": {"table_id": tid, "workspace_id": "wsDev"}})
        j = poll()
        check("Git-R-Done loads %s first" % tid, s == 200 and j and j["status"] == "done", (s, j))
    s, r = post("/api/emergency/links", {"base_id": BASE, "table_id": "tB", "send": True, "confirm": {"table_id": "tB", "workspace_id": "wsDev"}})
    j = poll()
    check("the links pass of tB runs and creates its reference field", s == 200 and j and j["status"] == "done", (s, j))
    # The fake Workfront has no bulk link route, so the links of tB's records are recorded the way the links pass records it (recordmap.mark_pass), which is all the report reads.
    sys.path.insert(0, os.path.join(fx.ROOT, "src"))
    import recordmap
    _c = sqlite3.connect(DBF)
    recordmap.mark_pass(_c, [u for u, _rid in recordmap.pending_records(_c, BASE, "tB", "links", "dev", "planning", "wsDev")], "links", "dev", "planning", "wsDev")
    _c.commit(); _c.close()

    s, r = call("GET", "/api/reports/setup")
    check("the dev Workspace is listed with its two record types and one base", s == 200 and r["workspaces"] == [{"stage": "dev", "workspace_id": "wsDev", "bases": 1, "record_types": 2}], r)
    for label, qs in (("another Workspace", "stage=dev&workspace_id=wsProd"), ("another stage", "stage=production&workspace_id=wsDev"), ("no Workspace", "stage=dev")):
        s, r = call("GET", "/api/reports/overview.html?" + qs)
        check("the overview for %s is refused" % label, s == 400, (s, r))

    s, data, heads = call("GET", "/api/reports/overview.html?stage=dev&workspace_id=wsDev", raw=True)
    page = data.decode("utf-8")
    check("the overview opens in the browser as HTML (not a download) and names the stage, the Workspace, the base and both tables",
          s == 200 and heads.get("Content-Type", "").startswith("text/html") and "Content-Disposition" not in heads and "wsDev" in page and BASE in page
          and "Customers" in page and "Notes" in page and "Base to Workspace" in page and "Table to record type" in page, (s, heads))
    check("the overview says which tables were not loaded", "Not loaded" in page and "Orders" in page and "Pending" in page)
    check("before any Run everything run the overview says none is recorded", "5. Run everything" in page and "No Run everything run is recorded for this Workspace" in page)
    s, data, heads = call("GET", "/api/reports/overview.html?stage=dev&workspace_id=wsDev&download=1", raw=True)
    check("the overview downloads with a file name", s == 200 and 'filename="Migration-Reports_dev_wsDev_' in heads.get("Content-Disposition", ""), heads)

    s, data, heads = call("GET", "/api/reports/bundle.zip?stage=dev&workspace_id=wsDev", raw=True)
    check("the bundle downloads as a zip", s == 200 and heads.get("Content-Type") == "application/zip" and 'filename="Migration-Reports_dev_wsDev_' in heads.get("Content-Disposition", ""), (s, heads))
    z = zipfile.ZipFile(io.BytesIO(data))
    names = z.namelist()
    want = ["00_Overview.html", "1_Ingestion/field-options_", "1_Ingestion/tables_", "1_Ingestion/views_", "1_Ingestion/Bases_Tables_Profile_", "1_Ingestion/attachment_stats_",
            "2_Load_order/load-order-report_", "3_Maps/base_workspace_map.csv", "3_Maps/table_recordtype_map.csv", "3_Maps/field_field_map.csv", "3_Maps/record_record_map.csv",
            "4_Field_types/field_type_mapping.csv", "4_Field_types/field_type_summary.csv", "4_Field_types/names_and_types.csv"]
    check("the zip holds the overview, the five Stage 1 files, the load order report, the four maps, the type mapping and the names and types, in that order",
          len(names) == len(want) and all(n.startswith(w) for n, w in zip(names, want)), names)
    check("the Stage 1 files keep their usual formats", names[1].endswith(".csv") and names[4].endswith(".csv") and names[6].endswith(".mhtml")
          and z.read(names[6]).startswith(b"From: <Saved by") and b"multipart/related" in z.read(names[6])[:400], names)
    check("the Stage 1 field file is the same as the one the Stage 1 page downloads", z.read(names[1]) == call("GET", "/api/export/field_options.csv", raw=True)[1])
    ov = z.read("00_Overview.html").decode("utf-8")
    check("the overview in the zip lists every file of the bundle", all(n in ov for n in names[1:]), [n for n in names if n not in ov])

    bm = rows(z, "3_Maps/base_workspace_map.csv")
    check("base to Workspace: one row, the base name from config.json, two record types, all five mapped records", len(bm) == 1 and bm[0]["base_id"] == BASE and bm[0]["workspace_id"] == "wsDev"
          and bm[0]["stage"] == "dev" and bm[0]["record_types_created"] == "2" and bm[0]["records_mapped"] == "5" and bm[0]["airtable_records"] == "5", bm)
    tm = {r["table_id"]: r for r in rows(z, "3_Maps/table_recordtype_map.csv")}
    check("table to record type: the two loaded tables with their record type IDs, the others not loaded or out of scope",
          tm["tC"]["record_type_status"] == "created" and tm["tC"]["record_type_id"] and tm["tB"]["record_type_status"] == "created" and tm["tA"]["record_type_status"] == "not loaded"
          and tm["tD"]["record_type_status"] == "out of scope" and tm["tE"]["record_type_status"] == "not loaded", tm)
    check("table to record type: records mapped match the profile, and the links pass of tB is done", tm["tC"]["records_mapped"] == "2" and tm["tB"]["records_mapped"] == "3"
          and tm["tB"]["links_pass_done"] == "3" and tm["tB"]["records_pass_done"] == "3" and tm["tC"]["airtable_records"] == "2", (tm["tB"], tm["tC"]))
    fm = rows(z, "3_Maps/field_field_map.csv")
    by = {r["airtable_field_id"]: r for r in fm if r["airtable_field_id"]}
    check("field to field: the text fields were created with a Planning field ID and their type from the Git-R-Done report",
          by["fC1"]["result"] == "created" and by["fC1"]["planning_field_id"] and by["fC1"]["implemented_planning_type"] == "text"
          and by["fC1"]["implemented_type_source"] == "Git-R-Done field report" and by["fB1"]["result"] == "created", (by.get("fC1"), by.get("fB1")))
    check("field to field: the link field became a reference field in the links pass", by["fB2"]["result"] == "reference field (links pass)" and by["fB2"]["implemented_planning_type"] == "reference"
          and by["fB2"]["planning_field_id"], by.get("fB2"))
    check("field to field: fields of tables not loaded are not listed", "fA1" not in by and "fE1" not in by, sorted(by))
    extra = [r for r in fm if not r["airtable_field_id"]]
    check("field to field: AirtableRecordId, added by the migration, is listed once per record type", sorted((r["table_id"], r["planning_field_name"]) for r in extra) == [("tB", "AirtableRecordId"), ("tC", "AirtableRecordId")], extra)
    rm = rows(z, "3_Maps/record_record_map.csv")
    check("record to record: every Airtable record ID with its Planning record ID, sorted", [r["airtable_record_id"] for r in rm] == ["recB1", "recB2", "recB3", "recC1", "recC2"]
          and all(r["planning_record_id"] and r["records_pass"] == "done" for r in rm) and all(r["links_pass"] == "done" for r in rm if r["table_id"] == "tB"), rm)
    ty = {r["airtable_field_id"]: r for r in rows(z, "4_Field_types/field_type_mapping.csv")}
    check("type mapping: the Airtable type, the default and planned Planning types and the Core types are shown with the type used", ty["fC1"]["airtable_type"] == "singleLineText"
          and ty["fC1"]["default_planning_type"] == "text" and ty["fC1"]["planned_planning_type"] == "text" and ty["fC1"]["implemented_planning_type"] == "text"
          and ty["fC1"]["planned_core_data_type"] != "", ty.get("fC1"))
    sm = rows(z, "4_Field_types/field_type_summary.csv")
    check("type summary: counts per Airtable type and Planning type", {"airtable_type": "singleLineText", "implemented_planning_type": "text", "result": "created", "fields": "2"} in sm, sm)

    nt_bytes = z.read("4_Field_types/names_and_types.csv")
    check("names and types: byte for byte the Field names page's export of the one base", nt_bytes == call("GET", "/api/names/export.csv?base_id=" + BASE, raw=True)[1])
    nt = {r["field_id"] for r in rows(z, "4_Field_types/names_and_types.csv")}
    check("names and types: fields of loaded and not yet loaded tables are there, those of the out-of-scope table are not", {"fC1", "fB1", "fA1", "fE1"} <= nt
          and not any(i.startswith("fD") for i in nt), sorted(nt))
    check("names and types: the overview names the out-of-scope table left out of the file", "which are out of scope" in ov and "tD" in ov[ov.find("which are out of scope"):ov.find("4. Record to record")])

    s2, data2, _h = call("GET", "/api/reports/bundle.zip?stage=dev&workspace_id=wsDev", raw=True)
    z2 = zipfile.ZipFile(io.BytesIO(data2))
    same = [n for n in names if n.startswith(("3_", "4_"))]
    check("deterministic: a second build gives the same maps and type files", all(z.read(n) == z2.read(n) for n in same))

    # ---- Run everything: once a run is recorded, the overview shows it and the bundle adds its runs, its steps and its report
    s, r = post("/api/runall/start", {"base_id": BASE, "stage": "dev", "workspace_id": "wsDev", "actor_name": "Test Person", "actor_initials": "TP"})
    end = time.time() + 60
    while time.time() < end:
        j = call("GET", "/api/runall/status")[1].get("job")
        if j and j["status"] in ("done", "cancelled", "failed"):
            break
        time.sleep(0.05)
    check("a Run everything run finishes on the same Workspace", s == 200 and j and j["status"] == "done" and j["file"], (s, r, j and j.get("error")))
    rid = j["result"]["run_id"]
    s, d3, _h = call("GET", "/api/reports/overview.html?stage=dev&workspace_id=wsDev", raw=True)
    page3 = d3.decode("utf-8")
    check("the overview names the latest run, who ran it and how it ended", rid in page3 and "Test Person" in page3 and j["result"]["status"].replace("_", " ") in page3, page3[page3.find("5. Run everything"):][:600])
    check("the overview lists the steps that are not done, most severe first (the fake has no bulk link route, so the links end structural)", "Steps not done" in page3 and "Links pass" in page3
          and "structural" in page3 and page3.index("needs decision") < page3.index("structural"), page3[page3.find("Steps not done"):][:800])
    s, d4, _h = call("GET", "/api/reports/bundle.zip?stage=dev&workspace_id=wsDev", raw=True)
    z4 = zipfile.ZipFile(io.BytesIO(d4))
    n4 = z4.namelist()
    check("the bundle adds the Run everything runs, steps and the latest report after the type mapping", len(n4) == len(want) + 3 and all(n.startswith(w) for n, w in zip(n4, want)) and n4[len(want):] ==
          ["5_Run_everything/run_everything_runs.csv", "5_Run_everything/run_everything_steps.csv", "5_Run_everything/%s_%s_report.mhtml" % (BASE, rid)], n4)
    check("the report in the bundle is the run's own report file", z4.read(n4[-1]) == call("GET", "/api/runall/report?file=" + j["file"], raw=True)[1])
    runs = rows(z4, "5_Run_everything/run_everything_runs.csv")
    steps = rows(z4, "5_Run_everything/run_everything_steps.csv")
    check("the runs CSV has the run with its status and counts", [x["run_id"] for x in runs] == [rid] and runs[0]["status"] == j["result"]["status"] and runs[0]["actor_initials"] == "TP", runs)
    check("the steps CSV has every step of the run with its class and table name", len(steps) == len(j["result"]["steps"]) and all(x["run_id"] == rid and x["outcome_class"] and x["table_name"] for x in steps), steps[:2])
    ov4 = z4.read("00_Overview.html").decode("utf-8")
    check("the overview in the zip lists the Run everything files", all(n in ov4 for n in n4[len(names):]))
    names = n4
    z = z4
    page = page + page3

    everything = data.decode("latin-1") + d4.decode("latin-1") + "".join(z.read(n).decode("utf-8", "replace") for n in names) + page
    check("no record value is in any file", "SECRETVALUE" not in everything)
    check("the Workfront token is in no file", TOKEN not in everything)
    s, data, _h = call("GET", "/reports", raw=True)
    check("the page is served on its own address and the navigation lists it", s == 200 and b"Migration reports" in data and "/reports" in open(os.path.join("web", "js", "common.js"), encoding="utf-8").read())
    s, data, _h = call("GET", "/reports.js", raw=True)
    check("the page script is served", s == 200 and b"/api/reports/bundle.zip" in data)
finally:
    open("config.json", "w", encoding="utf-8").write(orig)
    srv.shutdown()
sys.exit(0 if ok else 1)
