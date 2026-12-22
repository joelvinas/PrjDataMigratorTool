"""HTTP test of the Planning checklist download (/api/planning/checklist) against the running app. Fabricated tables, formulas and records; a fake bearer token.
Covers: the workbook downloads with its file name, holds the two sheets and the fabricated computed fields, a second download is byte-identical, the csv format gives the Actions sheet alone, an unknown format is refused, and no token, record value or Planning error text is in anything downloaded. The module sends nothing, so no Workfront call is made."""
import io, json, os, sqlite3, sys, urllib.error, urllib.request, zipfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
B = "http://127.0.0.1:8765"
ok = True
def check(n, c, x=""):
    global ok; ok &= bool(c); print(("PASS " if c else "FAIL ") + n, "" if c else str(x)[:700])
def get(p):
    try:
        with urllib.request.urlopen(urllib.request.Request(B + p)) as r: return r.status, r.read(), dict(r.headers)
    except urllib.error.HTTPError as e: return e.code, e.read(), dict(e.headers)
def post(p, b):
    req = urllib.request.Request(B + p, method="POST", data=json.dumps(b).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req) as r: return r.status, json.loads(r.read())

import loadtable_fixture as fx
from loadtable_fixture import BASE, TOKEN, DBF
srv = fx.start()
orig = fx.set_config()                       # the stage blocks (dev, uat, production) the stage picker reads
try:
    fx.build()
    d = sqlite3.connect(DBF)
    d.execute("insert into airtable_fields(base_id, table_id, table_name, field_id, field_name, data_type, formula_text, result_type) values (?, 'tA', 'Orders', 'fA9', 'Double', 'formula', '{Order Name}&\"x\"', 'singleLineText')", (BASE,))
    d.execute("insert into airtable_fields(base_id, table_id, table_name, field_id, field_name, data_type, source_link_field_id, source_field_id, result_type) values (?, 'tA', 'Orders', 'fA8', 'Customer Name Lookup', 'multipleLookupValues', 'fA4', 'fB1', 'singleLineText')", (BASE,))
    d.execute("insert into emergency_field_results (run_id, run_at, base_id, table_id, airtable_field_id, airtable_field_name, airtable_type, outcome, error_code, error_text) "
              "values ('E1', '2026-12-02 10:00:00', ?, 'tA', 'fA9', 'Double', 'formula', 'pre-converted', 'INVALID_DATA', 'Planning rejected SECRETVALUE order 1')", (BASE,))
    d.execute("insert into load_id_map(temp_id, environment, workspace_id, workspace_key, system, kind, base_id, table_id, name, workfront_id, status) "
              "values ('P-T-tA', 'dev', 'wsDev', 'wsDev', 'planning', 'record_type', ?, 'tA', 'Orders', 'rtOrders', 'created')", (BASE,))       # Orders has a record type in the dev Workspace, so its results count there
    d.commit(); d.close()
    post("/api/db/connect", {"path": DBF})

    s, data, h = get("/api/planning/checklist?format=xlsx")
    check("the workbook downloads named for the stage and Workspace (the default stage is dev)", s == 200 and "planning_actions_dev_wsDev.xlsx" in h.get("Content-Disposition", "") and "spreadsheetml" in h.get("Content-Type", ""), (s, h, data[:300]))
    z = zipfile.ZipFile(io.BytesIO(data))
    wb = z.read("xl/workbook.xml").decode()
    check("it holds the two sheets in order", wb.index('name="Actions"') < wb.index('name="Summary"'), wb[:400])
    sheet = z.read("xl/worksheets/sheet1.xml").decode()
    check("the Actions sheet names both computed fields, with their readable definitions", "fA9" in sheet and "fA8" in sheet and 'Orders[Order Name] &amp; "x"' in sheet and "Orders[Customer] -&gt; Customers[Customer Name]" in sheet, sheet[:1500])
    check("Planning's error text is not in the workbook", "SECRETVALUE" not in sheet)
    s2, data2, _h = get("/api/planning/checklist?format=xlsx")
    check("a second download is byte-identical", s2 == 200 and data2 == data)
    s3, csvz, h3 = get("/api/planning/checklist?format=csv")
    check("the csv format is the Actions sheet alone", s3 == 200 and "planning_actions_dev_wsDev.csv" in h3.get("Content-Disposition", "") and csvz.decode("utf-8-sig").startswith("ID,Workspace,Table,Table ID,Field"), csvz[:120])
    s4, mdb, h4 = get("/api/planning/checklist")
    check("the default download is markdown, with item IDs and no error text", s4 == 200 and "planning_checklist_dev_wsDev.md" in h4.get("Content-Disposition", "") and b"- **PC-001**" in mdb and b"INVALID_DATA" in mdb and b"SECRETVALUE" not in mdb, (s4, mdb[:300]))
    s5, lst, _h5 = get("/api/manualnextsteps/list")
    j = json.loads(lst)
    ids = {r["field_id"]: r for r in j["lines"]}
    check("the page list holds both computed fields, with IDs, ratings and sentences", s5 == 200 and "fA9" in ids and "fA8" in ids and all(r["id"].startswith("PC-") and r["level"] in ("Easy", "Medium", "Hard") and r["todo"] for r in j["lines"]), j["lines"][:1])
    check("the page list carries the error code but no Planning error text, token or record value", ids["fA9"]["code"] == "INVALID_DATA" and b"SECRETVALUE" not in lst and TOKEN.encode() not in lst)
    check("the list is for the one Workspace: the stage menu, the chosen stage and its Workspace ID", j["stage"] == "dev" and j["workspace_id"] == "wsDev" and j["workspace"]["label"] == "dev / Workspace wsDev" and
          {"dev", "uat", "production"} <= set(j["stages"]) and all(r["workspaces"] == ["dev / Workspace wsDev"] for r in j["lines"]), (j["stage"], j["workspace_id"], j["stages"]))
    su, lu, _hu = get("/api/manualnextsteps/list?stage=production")
    ju = json.loads(lu)
    check("another stage gives that stage's Workspace only, and its files are named for it", su == 200 and ju["workspace_id"] == "wsProd" and all(r["workspaces"] == ["production / Workspace wsProd"] for r in ju["lines"]) and
          "planning_checklist_production_wsProd.md" in get("/api/planning/checklist?format=md&stage=production")[2].get("Content-Disposition", ""), (su, ju["workspace_id"]))
    check("a stage config.json does not define is refused", get("/api/manualnextsteps/list?stage=sandbox9")[0] == 400 and get("/api/planning/checklist?stage=sandbox9")[0] == 400)
    check("the page has the stage picker and the script re-reads on a change", b'id="stageSel"' in get("/manualnextsteps")[1] and b'stageSel").addEventListener("change"' in get("/manualnextsteps.js")[1])
    check("each line has a phase and the IDs it waits for", all(isinstance(r["step"], int) and r["step"] >= 1 and isinstance(r["after_ids"], list) for r in j["lines"]) and ids["fA8"]["step"] >= 1, j["lines"][:1])
    check("the page list says what is left out", set(j["left"]) == {"proxy", "removed", "merged", "built"} and isinstance(j["left_tables"], list), j["left"])
    sp, page, hp = get("/manualnextsteps")
    sj, js, _hj = get("/manualnextsteps.js")
    check("the page loads its list by itself once the database is connected", b"onReadyChange" in js and b"afterConnect" in js and b"load()" in js)
    check("each line names its Workspace(s)", all(isinstance(r["workspaces"], list) and r["workspaces"] for r in j["lines"]), j["lines"][:1])
    check("the page and its script are served", sp == 200 and b"Manual next steps" in page and b"btnList" in page and sj == 200 and b"/api/manualnextsteps/list" in js, (sp, sj))
    check("the nav lists the page right after Run everything", b'"/manualnextsteps"' in get("/common.js")[1] and get("/common.js")[1].index(b'key: "runall"') < get("/common.js")[1].index(b'key: "manualnextsteps"') < get("/common.js")[1].index(b'key: "reports"'))
    check("an unknown format is refused", get("/api/planning/checklist?format=pdf")[0] == 400)
    everything = data + csvz + mdb + b"".join(z.read(n) for n in z.namelist())
    check("no token and no record value in anything downloaded", TOKEN.encode() not in everything and b"SECRETVALUE" not in everything)
    slog = open("server.log", encoding="utf-8", errors="replace").read() if os.path.exists("server.log") else ""
    check("no token in the server's log", TOKEN not in slog)
finally:
    open("config.json", "w", encoding="utf-8").write(orig)
    srv.shutdown()

print("ALL OK" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
