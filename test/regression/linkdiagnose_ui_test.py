"""Browser test of the failed-links diagnosis on the Git-R-Done page (/emergency): the buttons under the failed-links table, in Chromium against a FAKE Workfront served from this script
(loadtable_fixture; its bulk update of records is refused, so every record of the Orders table fails its links). Fabricated tables, a fake token. Checks that the box shows only when
there is a failed record, that the buttons wait for a name and initials, that the dropdown holds the link field the failed records carried, that Cancel on the confirmation sends
nothing, the one-field test (rows, report link), the one-record-at-a-time test (records shown as done in the failed table), that no token or record value reaches the page, and that
every scrolling window takes keyboard focus."""
import json, os, sys, urllib.request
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
    global ok; ok &= bool(c); print(("PASS " if c else "FAIL ") + n, "" if c else str(x)[:500])
def post(p, b):
    req = urllib.request.Request(B + p, method="POST", data=json.dumps(b).encode(), headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req).read())

srv = fx.start()
fx.build()
post("/api/db/connect", {"path": DBF})
orig = fx.set_config()
try:
    with sync_playwright() as p:
        br = p.chromium.launch()
        pg = br.new_page(viewport={"width": 1100, "height": 1100})
        errors, dialogs, answer = [], [], {"accept": True}
        pg.on("pageerror", lambda e: errors.append(str(e)))
        def on_dialog(d):
            dialogs.append(d.message)
            d.accept() if answer["accept"] else d.dismiss()
        pg.on("dialog", on_dialog)
        pg.goto(B + "/emergency")
        pg.wait_for_function("document.getElementById('dbBadge').textContent.includes('connected')")
        pg.wait_for_function("document.getElementById('wsId').textContent.trim() === 'wsDev'")
        pg.fill("#baseId", BASE)
        pg.wait_for_function("document.getElementById('tableSel').options.length > 1")
        for t in ("tB", "tA"):                       # Customers first, then Orders (its link field points at Customers)
            pg.select_option("#tableSel", t)
            pg.click("#btnGo")
            pg.wait_for_function("!document.getElementById('resultCard').hidden && document.getElementById('countGrid').textContent.includes('Records loaded')", timeout=30000)
            pg.wait_for_function("!document.getElementById('btnGo').disabled", timeout=30000)
        check("before any links run the failed-links box is hidden", pg.is_hidden("#linkDiagBox"))
        pg.wait_for_function("!document.getElementById('btnLinks').disabled", timeout=15000)
        pg.click("#btnLinks")
        pg.wait_for_function("!document.getElementById('linksResultCard').hidden && document.getElementById('linksFailGrid').textContent.includes('recA1')", timeout=30000)
        pg.wait_for_function("!document.getElementById('linkDiagBox').hidden", timeout=15000)
        check("the five failed records are listed and the box opens under that table", pg.locator("#linksFailGrid tbody tr").count() == 5 and pg.is_visible("#linkDiagBox"), pg.inner_text("#linksFailGrid"))
        check("the dropdown holds the link field the failed records carried", pg.eval_on_selector_all("#linkDiagField option", "os => os.map(o => o.value)") == ["fA4"] and "Customer (fA4)" in pg.inner_text("#linkDiagField"), pg.inner_text("#linkDiagField"))
        check("both buttons wait for a name and initials", pg.is_disabled("#btnLinkDiagField") and pg.is_disabled("#btnLinkDiagRecords"))
        pg.fill("#linkDiagName", "Pat Example"); pg.fill("#linkDiagInitials", "PE")
        check("with a name and initials both buttons open", pg.is_enabled("#btnLinkDiagField") and pg.is_enabled("#btnLinkDiagRecords"))
        n0 = len(fake.reqs); dialogs.clear(); answer["accept"] = False
        pg.click("#btnLinkDiagField"); pg.wait_for_timeout(400)
        check("the confirmation names the field, the table and the Workspace, and Cancel sends nothing", len(dialogs) == 1 and "Customer" in dialogs[0] and "Orders" in dialogs[0] and "wsDev" in dialogs[0] and len(fake.reqs) == n0, dialogs)
        answer["accept"] = True
        pg.click("#btnLinkDiagField")
        pg.wait_for_function("!document.getElementById('linkDiagWin').hidden", timeout=30000)
        check("the one-field test shows a row per record with the field, its connection and the outcome", pg.locator("#linkDiagGrid tbody tr").count() == 5 and "Customer (fA4)" in pg.inner_text("#linkDiagGrid") and "single" in pg.inner_text("#linkDiagGrid")
              and "set" in pg.inner_text("#linkDiagGrid") and "[Customer]" in pg.inner_text("#linkDiagMsg"), pg.inner_text("#linkDiagBox"))
        check("it links the report", pg.locator("#linkDiagFiles a").count() == 1 and "linkdiagnose" in pg.get_attribute("#linkDiagFiles a", "href"))
        check("the failed table still shows the records as failed (one field alone does not mark them)", "out-ok" not in "".join(pg.eval_on_selector_all("#linksFailGrid tbody tr", "rs => rs.map(r => r.className)")))
        pg.click("#btnLinkDiagRecords")
        pg.wait_for_function("document.getElementById('linkDiagMsg').textContent.includes('field by field')", timeout=30000)
        pg.wait_for_function("document.querySelectorAll('#linksFailGrid tbody tr.out-ok').length === 5", timeout=15000)
        check("the one-record-at-a-time test marks the five records as done and the failed table shows it", pg.locator("#linksFailGrid tbody tr.out-ok").count() == 5 and "marked as done" in pg.inner_text("#linksFailGrid"), pg.inner_text("#linksFailGrid"))
        check("nothing is left to test: both buttons close", pg.is_disabled("#btnLinkDiagField") and pg.is_disabled("#btnLinkDiagRecords"))
        check("no token and no record value on the page", TOKEN not in pg.content() and "SECRETVALUE" not in pg.content())
        wins = pg.eval_on_selector_all(".tablewin", "ws => ws.map(w => w.tabIndex)")
        check("every scrolling window takes keyboard focus", wins and all(t >= 0 for t in wins), wins)
        check("no script error on the page", errors == [], errors)
        br.close()
finally:
    open("config.json", "w", encoding="utf-8").write(orig)
    srv.shutdown()
sys.exit(0 if ok else 1)
