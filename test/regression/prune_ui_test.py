"""Browser test of Prune stale fields on the Git-R-Done page (/emergency), in Chromium against a FAKE Workfront served from this script. Fabricated tables and records, a fake token.
Checks: the button opens a focused view that hides the other cards and Back restores them; the audit waits for the Workspace proof; everything is pre-selected; the table checkbox
drives its fields and shows a mixed state; unticking needs a reason before sign-off; the rationale names the scope decision; the live summary; Run prune stays disabled and says why
without the ledger, without the sign-off tick and without a name; with them it deletes the approved field and shows the result and the report link; every scrolling window takes
keyboard focus; no token on the page and no script error."""
import json, os, sqlite3, sys, time, urllib.request
try:
    from playwright.sync_api import sync_playwright
except ImportError:
    raise SystemExit("SKIP playwright is not installed (pip install playwright; playwright install chromium)")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import loadtable_fixture as fx
from loadtable_fixture import fake, BASE, TOKEN, DBF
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
for _t in ("prune_items", "prune_events", "prune_runs"): _d.execute("drop table if exists " + _t)
_d.commit(); _d.close()
orig = fx.set_config()
try:
    conf = lambda t: {"table_id": t, "workspace_id": "wsDev"}
    for t in ("tB", "tA"):
        post("/api/emergency/start", {"base_id": BASE, "table_id": t, "confirm": conf(t)}); wait_job()
    post("/api/emergency/links", {"base_id": BASE, "table_id": "tA", "send": True, "confirm": conf("tA")}); wait_job()
    db = sqlite3.connect(DBF)
    db.execute("update table_scope set decision='out', decided_by='JV', reason='fabricated: customers retired' where table_id='tB'"); db.commit(); db.close()
    with sync_playwright() as p:
        br = p.chromium.launch()
        pg = br.new_page(viewport={"width": 1200, "height": 1000})
        pg.route("**/api/db/connect", lambda r: r.fulfill(status=200, content_type="application/json", body='{"ready": true, "exists": true, "counts": {}, "foreign_keys": true, "pending_migrations": [], "pending_message": ""}'))   # a page load connects, and connecting applies 032 and 033; this test needs them missing
        errors, dialogs = [], []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.on("dialog", lambda d: (dialogs.append(d.message), d.accept()))
        pg.goto(B + "/emergency")
        pg.wait_for_function("document.getElementById('wsId').textContent.trim() === 'wsDev'")
        pg.fill("#baseId", BASE)
        pg.wait_for_function("!document.getElementById('btnPrune').disabled")
        check("Prune stale fields sits next to Flush records and needs no table", pg.eval_on_selector("#btnFlush", "e => e.nextElementSibling.id") == "btnPrune" and pg.input_value("#tableSel") == "")
        before = pg.eval_on_selector_all("main > section.card", "ss => ss.map(s => [s.id, s.hidden])")
        pg.click("#btnPrune")
        pg.wait_for_function("!document.getElementById('pruneCard').hidden && document.getElementById('pruneWhere').textContent.includes('wsDev')")
        check("the prune view hides every other card", pg.eval_on_selector_all("main > section.card", "ss => ss.filter(s => s.id !== 'pruneCard' && !s.hidden).length") == 0)
        check("the stepper shows step 1 as current", pg.eval_on_selector("#pruneStep1", "e => e.className") == "active" and not pg.is_visible("#prunePanel2"))
        check("without the ledger the page says why, before anything is done", pg.is_visible("#pruneLedger") and "migration 032" in pg.inner_text("#pruneLedger"))
        check("Run audit waits for the Workspace proof", pg.is_disabled("#pruneAudit"))
        pg.click("#pruneBack")
        check("Back restores the cards exactly as they were", pg.eval_on_selector_all("main > section.card", "ss => ss.map(s => [s.id, s.hidden])") == before)

        pg.click("#btnPrune")
        pg.wait_for_function("!document.getElementById('pruneCard').hidden")
        n0 = len(fake.reqs)
        pg.click("#pruneProve")
        pg.wait_for_function("document.getElementById('pruneWsBadge').textContent.includes('Rehearsal Workspace')")
        pg.click("#pruneAudit")
        pg.wait_for_function("!document.getElementById('prunePanel2').hidden")
        check("the audit sent reads only", all(m == "GET" for m, _p, _b in fake.reqs[n0:]))
        check("the summary line gives the counts", "1 field(s) proposed" in pg.inner_text("#pruneSummary") and "table(s) checked" in pg.inner_text("#pruneSummary"), pg.inner_text("#pruneSummary"))
        check("everything is pre-selected to yes", pg.eval_on_selector_all("#pruneGroups input[type=checkbox]", "bs => bs.every(b => b.checked)"))
        check("the live summary counts the selection", pg.inner_text("#pruneLive") == "1 field(s) in 1 table(s) selected for removal, 0 kept.", pg.inner_text("#pruneLive"))
        check("the rationale names the scope decision of the out table", "Customers" in pg.inner_text("#pruneGroups") and "decided by JV" in pg.inner_text("#pruneGroups"))
        check("the Reason box holds the default rationale while the field is ticked", pg.input_value("#pruneGroups textarea").startswith("Automated decision"))
        pg.uncheck("#pruneGroups tr[data-pid] input[type=checkbox]")
        check("unticking the only field unticks its table and asks why it is kept", not pg.is_checked("#pruneGroups input[data-table]") and pg.get_attribute("#pruneGroups textarea", "placeholder") == "Why keep it? (required)"
              and pg.inner_text("#pruneLive").endswith("1 kept."))
        pg.click("#pruneToSign")
        check("a kept field without a reason cannot go to sign-off", "needs a reason" in pg.inner_text("#pruneMsg") and pg.is_visible("#prunePanel2"))
        pg.check("#pruneGroups input[data-table]")
        check("ticking the table ticks its fields again", pg.is_checked("#pruneGroups tr[data-pid] input[type=checkbox]"))
        pg.fill("#pruneSearch", "no such field")
        check("the search hides groups with no matching field", not pg.is_visible("#pruneGroups details.prune-group"))
        pg.fill("#pruneSearch", "")
        pg.click("#pruneToSign")
        pg.wait_for_function("!document.getElementById('prunePanel3').hidden")
        check("step 3 lists the field to delete", "Customer" in pg.inner_text("#pruneDelGrid"))
        check("Run prune is disabled without the ledger and says why", pg.is_disabled("#pruneRun") and "migration 032" in pg.inner_text("#pruneRunWhy"))

        db = sqlite3.connect(DBF); db.executescript(open(os.path.join("sql", "migration_032_add_prune_ledger.sql"), encoding="utf-8").read()); db.commit(); db.close()
        pg.click("#pruneBack"); pg.click("#btnPrune")
        pg.wait_for_function("document.getElementById('pruneLedger').hidden")
        pg.fill("#pruneName", ""); pg.fill("#pruneInitials", "")
        pg.click("#pruneProve")
        pg.wait_for_function("document.getElementById('pruneWsBadge').classList.contains('ok')")
        pg.click("#pruneAudit")
        pg.wait_for_function("!document.getElementById('prunePanel2').hidden")
        pg.click("#pruneToSign")
        pg.wait_for_function("!document.getElementById('prunePanel3').hidden")
        check("Run prune is disabled without a name and initials", pg.is_disabled("#pruneRun") and "name and initials" in pg.inner_text("#pruneRunWhy"))
        pg.click("#pruneBackReview")
        pg.evaluate("setPruneStep(1)")
        pg.fill("#pruneName", "Test Person"); pg.fill("#pruneInitials", "TP")
        pg.evaluate("setPruneStep(3); renderSignOff()")
        check("the recap shows who signs", "Signing as Test Person (TP)" in pg.inner_text("#pruneSigner"))
        check("Run prune waits for the sign-off tick", pg.is_disabled("#pruneRun") and "I reviewed this list" in pg.inner_text("#pruneRunWhy"))
        pg.check("#pruneApprove")
        check("with the tick Run prune opens", pg.is_enabled("#pruneRun"))
        n0 = len(fake.reqs)
        pg.click("#pruneRun")
        pg.wait_for_function("!document.getElementById('pruneResult').hidden", timeout=30000)
        check("the confirmation names the Workspace and warns that values are deleted", dialogs and "wsDev" in dialogs[-1] and "deletes its values" in dialogs[-1], dialogs)
        check("the result shows one field deleted", "1 deleted" in pg.inner_text("#pruneResultMsg") and "deleted" in pg.inner_text("#pruneOutGrid"), pg.inner_text("#pruneResultMsg"))
        check("only one field delete was sent", [m for m, _p, _b in fake.reqs[n0:] if m != "GET"] == ["DELETE"])
        check("the report link is shown", pg.eval_on_selector_all("#pruneFiles a", "as => as.map(a => a.getAttribute('href'))")[0].startswith("/api/prune/report?file="))
        check("every scrolling window of the prune view takes keyboard focus", pg.eval_on_selector_all("#pruneCard .tablewin", "ws => ws.length > 0 && ws.every(w => w.getAttribute('tabindex') === '0')"))
        pg.evaluate("setPruneStep(2)")
        win = pg.locator("#pruneReadOnlyBody .tablewin").first
        if win.count():
            pg.evaluate("document.getElementById('pruneReadOnly').open = true")
            win.focus()
            check("a read-only window has the keyboard focus once clicked into", pg.evaluate("document.activeElement.classList.contains('tablewin')"))
        check("no token on the page", TOKEN not in pg.content())
        check("no script error", not errors, errors)
        br.close()
finally:
    open("config.json", "w", encoding="utf-8").write(orig)
    srv.shutdown()

print("ALL OK" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
