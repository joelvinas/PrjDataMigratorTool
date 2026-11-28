"""Browser test of the migration reports page (/reports): drives the real page in Chromium after Git-R-Done loaded one fabricated table into a FAKE Workfront. Checks that the page
lists the Workspace, that the links stay closed until a Workspace is listed and then point at the overview and the zip for it, that opening the page sends nothing to Workfront, that
the zip downloads through the page, and that every scrolling window takes keyboard focus."""
import json, os, sys, time, urllib.request, zipfile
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
def api(method, p, b=None):
    req = urllib.request.Request(B + p, method=method, data=None if b is None else json.dumps(b).encode(), headers={"Content-Type": "application/json"} if method == "POST" else {})
    return json.loads(urllib.request.urlopen(req).read())

srv = fx.start()
fx.build()
api("POST", "/api/db/connect", {"path": DBF})
orig = fx.set_config()
try:
    with sync_playwright() as p:
        br = p.chromium.launch()
        pg = br.new_page(viewport={"width": 1100, "height": 900}, accept_downloads=True)
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.goto(B + "/reports")
        pg.wait_for_function("document.querySelector('#modeSel').options.length > 0")
        check("with nothing loaded the page says so and the links stay closed", "nothing to report" in pg.inner_text("#pageMessage")
              and pg.get_attribute("#lnkBundle", "href") is None and "disabled" in pg.get_attribute("#lnkBundle", "class"))

        api("POST", "/api/emergency/start", {"base_id": BASE, "table_id": "tC", "confirm": {"table_id": "tC", "workspace_id": "wsDev"}})
        for _ in range(300):
            j = api("GET", "/api/emergency/status")["job"]
            if j and j["status"] != "running": break
            time.sleep(0.1)
        n0 = len(fake.reqs)
        pg.reload()
        pg.wait_for_function("document.querySelector('#wsSel').value !== ''")
        check("the dev Workspace is listed with its record type", "dev: Workspace wsDev (1 record type(s), 1 base(s))" in pg.inner_text("#wsSel"), pg.inner_text("#wsSel"))
        href = pg.get_attribute("#lnkBundle", "href") or ""
        check("the links point at the overview and the zip of that Workspace, with the chosen load order mode",
              href.startswith("/api/reports/bundle.zip?stage=dev&workspace_id=wsDev&mode=") and pg.get_attribute("#lnkOverview", "href") == "/api/reports/overview.html?stage=dev&workspace_id=wsDev"
              and "disabled" not in pg.get_attribute("#lnkBundle", "class"), href)
        pg.select_option("#modeSel", "collapse")
        check("changing the load order mode changes the zip link", (pg.get_attribute("#lnkBundle", "href") or "").endswith("&mode=collapse"))
        with pg.expect_download() as dl:
            pg.click("#lnkBundle")
        path = dl.value.path()
        z = zipfile.ZipFile(path)
        check("the zip downloads through the page with the overview first", dl.value.suggested_filename.startswith("Migration-Reports_dev_wsDev_") and z.namelist()[0] == "00_Overview.html", z.namelist())
        check("opening the page and downloading the reports sent nothing to Workfront", len(fake.reqs) == n0, fake.reqs[n0:])
        check("every scrolling window on the page can take keyboard focus", pg.eval_on_selector_all(".tablewin", "els => els.length > 0 && els.every(e => e.getAttribute('tabindex') === '0' && e.getAttribute('role') === 'region' && !!e.getAttribute('aria-label'))"))
        check("the navigation lists the page as the current one", pg.get_attribute("#sidenav a.current", "href") == "/reports")
        check("the token never reaches the page", TOKEN not in pg.content())
        check("no script error on the page", not errors, errors)
        br.close()
finally:
    open("config.json", "w", encoding="utf-8").write(orig)
    srv.shutdown()
sys.exit(0 if ok else 1)
