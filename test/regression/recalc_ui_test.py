"""Browser test of the Recalculation candidates panel in step 2 of Prune stale fields (/emergency), in Chromium against a FAKE Workfront served from this script. Fabricated
tables, formulas and records, a fake token.
Checks: the panel appears after the audit, grouped by table; formula text is plain text (Table[Field] is never turned into a bold name) while sentences show names; without
migration 033 the boxes and Save are disabled and the panel says the choices are not being saved; with it every box starts ticked (Drop), the link has no box, unticking asks
for a reason and Save refuses until one is typed, then saves and shows who; the table box drives its rows; the CSV link carries the base and stage; every scrolling window
takes keyboard focus; no token on the page and no script error."""
import json, os, sqlite3, sys, time, urllib.request
try:
    from playwright.sync_api import sync_playwright
except ImportError:
    raise SystemExit("SKIP playwright is not installed (pip install playwright; playwright install chromium)")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import loadtable_fixture as fx
from loadtable_fixture import BASE, TOKEN, DBF
B = "http://127.0.0.1:8765"
ok = True
def check(n, c, x=""):
    global ok; ok &= bool(c); print(("PASS " if c else "FAIL ") + n, "" if c else str(x)[:400])
def post(p, b):
    req = urllib.request.Request(B + p, method="POST", data=json.dumps(b).encode(), headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req).read())
def wait_job():
    for _ in range(600):
        j = json.loads(urllib.request.urlopen(B + "/api/emergency/status").read()).get("job")
        if j and j["status"] != "running": return j
        time.sleep(0.05)

srv = fx.start()
fx.build()
post("/api/db/connect", {"path": DBF})   # connecting applies 032 and 033; these tests start without them
_d = sqlite3.connect(DBF)
for _t in ("recalc_decisions", "prune_items", "prune_events", "prune_runs"): _d.execute("drop table if exists " + _t)
_d.commit(); _d.close()
orig = fx.set_config()
try:
    conf = lambda t: {"table_id": t, "workspace_id": "wsDev"}
    for t in ("tB", "tA"):
        post("/api/emergency/start", {"base_id": BASE, "table_id": t, "confirm": conf(t)}); wait_job()
    post("/api/emergency/links", {"base_id": BASE, "table_id": "tA", "send": True, "confirm": conf("tA")}); wait_job()
    db = sqlite3.connect(DBF)
    for fid, name, typ, text, res, link, src in (("fA5", "Customer Score", "rollup", None, "number", "fA4", "fB1"),
                                                 ("fA9", "Score Plus Length", "formula", "{Customer Score} + LEN({Order Name})", "number", None, None)):
        db.execute("insert into airtable_fields(base_id, table_id, table_name, field_id, field_name, data_type, formula_text, result_type, source_link_field_id, source_field_id, updated_at) "
                   "values (?,?,?,?,?,?,?,?,?,?,'2026-01-01 10:00:00.000000')", (BASE, "tA", "Orders", fid, name, typ, text, res, link, src))
    db.execute("update table_scope set decision='out', decided_by='JV', reason='fabricated: customers retired' where table_id='tB'"); db.commit(); db.close()
    with sync_playwright() as p:
        br = p.chromium.launch()
        pg = br.new_page(viewport={"width": 1300, "height": 1000})
        pg.route("**/api/db/connect", lambda r: r.fulfill(status=200, content_type="application/json", body='{"ready": true, "exists": true, "counts": {}, "foreign_keys": true, "pending_migrations": [], "pending_message": ""}'))   # a page load connects, and connecting applies 032 and 033; this test needs them missing
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.on("dialog", lambda d: d.accept())
        pg.goto(B + "/emergency")
        pg.wait_for_function("document.getElementById('wsId').textContent.trim() === 'wsDev'")
        pg.fill("#baseId", BASE)
        pg.wait_for_function("!document.getElementById('btnPrune').disabled")
        pg.click("#btnPrune")
        pg.wait_for_function("!document.getElementById('pruneCard').hidden")
        pg.fill("#pruneName", "Test Person"); pg.fill("#pruneInitials", "TP")

        def audit():
            pg.click("#pruneProve")
            pg.wait_for_function("document.getElementById('pruneWsBadge').textContent.includes('Rehearsal Workspace')")
            pg.click("#pruneAudit")
            pg.wait_for_function("!document.getElementById('recalcPanel').hidden && document.querySelectorAll('#recalcGroups tr[data-fid]').length > 0")
        audit()
        check("the panel lists the link, the rollup and the formula of Orders", pg.eval_on_selector_all("#recalcGroups tr[data-fid]", "rs => rs.map(r => r.dataset.fid).sort()") == ["fA4", "fA5", "fA9"])
        formula = pg.eval_on_selector('#recalcGroups tr[data-fid="fA9"] td.formula', "td => [td.textContent, td.querySelectorAll('strong, details, b').length]")
        check("formula text is plain text: Table[Field] is not turned into a bold name", formula[0] == "Orders[Customer] -> Customers[Customer Name] + LEN(Orders[Order Name])" and formula[1] == 0, formula)
        check("the sentence shows names as names", pg.eval_on_selector('#recalcGroups tr[data-fid="fA9"]', "r => r.querySelectorAll('.ref').length > 0")
              and "partial total" in pg.inner_text('#recalcGroups tr[data-fid="fA9"]'))
        check("without migration 033 the boxes and Save are disabled and the panel says so", pg.is_disabled("#recalcSave") and pg.is_visible("#recalcLedger") and "migration 033" in pg.inner_text("#recalcLedger")
              and pg.eval_on_selector_all("#recalcGroups input[type=checkbox]", "bs => bs.every(b => b.disabled)") and "not being saved" in pg.inner_text("#recalcLive"))

        db = sqlite3.connect(DBF); db.executescript(open(os.path.join("sql", "migration_033_add_recalc_decisions.sql"), encoding="utf-8").read()); db.commit(); db.close()
        pg.click("#pruneBack"); pg.click("#btnPrune")                  # open the view again: step 1, then a new audit loads the panel afresh
        pg.wait_for_function("!document.getElementById('pruneCard').hidden && !document.getElementById('prunePanel1').hidden")
        pg.evaluate("document.getElementById('recalcGroups').textContent = ''")
        audit()
        check("with migration 033 every box starts ticked (Drop) and the link has none", pg.eval_on_selector_all("#recalcGroups tr[data-fid] input[type=checkbox]", "bs => bs.length === 2 && bs.every(b => b.checked && !b.disabled)")
              and pg.inner_text('#recalcGroups tr[data-fid="fA4"] td:first-child') == "(none)" and not pg.is_disabled("#recalcSave"))
        check("a ticked row carries the default reason", pg.input_value('#recalcGroups tr[data-fid="fA9"] textarea').startswith("Default: dropped with its out-of-scope source [Customers] (tB)"))
        pg.uncheck('#recalcGroups tr[data-fid="fA9"] input[type=checkbox]')
        check("unticking asks for a reason and the table box shows a mixed state", pg.input_value('#recalcGroups tr[data-fid="fA9"] textarea') == ""
              and pg.get_attribute('#recalcGroups tr[data-fid="fA9"] textarea', "placeholder") == "Why rebuild it later? (required)"
              and pg.eval_on_selector("#recalcGroups input[data-rc-table]", "b => b.indeterminate") and pg.inner_text("#recalcLive") == "1 to drop, 1 to rebuild later.", pg.inner_text("#recalcLive"))
        pg.click("#recalcSave")
        pg.wait_for_function("document.getElementById('recalcMsg').textContent.includes('needs a reason')")
        check("Save refuses an unticked box without a reason", "[Score Plus Length] (fA9)" in pg.inner_text("#recalcMsg") or "Score Plus Length" in pg.inner_text("#recalcMsg"))
        pg.fill('#recalcGroups tr[data-fid="fA9"] textarea', "the summary needs it")
        pg.click("#recalcSave")
        pg.wait_for_function("document.getElementById('recalcMsg').textContent.startsWith('Saved')")
        check("Save records every candidate and shows who", "2 choice(s) recorded" in pg.inner_text("#recalcMsg") and "Test Person (TP)" in pg.inner_text('#recalcGroups tr[data-fid="fA9"]'), pg.inner_text("#recalcMsg"))
        pg.check("#recalcGroups input[data-rc-table]")
        check("the table box drives its rows and keeps a typed reason", pg.eval_on_selector_all("#recalcGroups tr[data-fid] input[type=checkbox]", "bs => bs.every(b => b.checked)")
              and pg.input_value('#recalcGroups tr[data-fid="fA9"] textarea') == "the summary needs it")
        href = pg.get_attribute("#recalcCsv", "href")
        check("the CSV link carries the base, the stage and the audit", href.startswith("/api/prune/recalc.csv?base_id=" + BASE + "&stage=dev&run_id=P"), href)
        wins = pg.eval_on_selector_all("#recalcGroups .tablewin", "ws => ws.map(w => w.tabIndex)")
        check("every scrolling window takes keyboard focus", wins and all(t == 0 for t in wins), wins)
        check("no token on the page and no script error", TOKEN not in pg.content() and not errors, errors)
        br.close()
finally:
    open("config.json", "w", encoding="utf-8").write(orig)
    srv.shutdown()

print("ALL OK" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
