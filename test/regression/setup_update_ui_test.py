"""Browser test of the Update button on Setup: connecting an out-of-date database only reports it and shows the button; the button asks, backs the file up (backups/, named to the
second) and applies the migrations; nothing else backs up. Fabricated, empty database."""
import glob, json, os, re, sqlite3, sys, urllib.request
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "src"))
try:
    from playwright.sync_api import sync_playwright
except ImportError:
    raise SystemExit("SKIP playwright is not installed (pip install playwright; playwright install chromium)")
import typesfixture as tf
B = "http://127.0.0.1:8765"
DB = "setup_update_ui.db"
ok = True


def check(n, c, x=""):
    global ok
    ok &= bool(c)
    print(("PASS " if c else "FAIL ") + n, "" if c else str(x)[:300])


def post(p, b):
    req = urllib.request.Request(B + p, method="POST", data=json.dumps(b).encode(), headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req).read())


post("/api/db/create", {"path": DB})
c = sqlite3.connect(DB); tf.strip_drafts(c); c.close()   # an out-of-date database
with sync_playwright() as p:
    br = p.chromium.launch(); pg = br.new_page(viewport={"width": 1200, "height": 900})
    errs = []; pg.on("pageerror", lambda e: errs.append(str(e)))
    dialogs, accept = [], [False]
    pg.on("dialog", lambda d: (dialogs.append(d.message), d.accept() if accept[0] else d.dismiss()))
    pg.goto(B + "/"); pg.wait_for_timeout(800)
    pg.fill("#dbPath", DB); pg.click("#btnConnect"); pg.wait_for_timeout(800)
    check("an out-of-date database shows the update button and says why", pg.is_visible("#btnUpdate") and "out of date" in pg.inner_text("#dbMessage"), pg.inner_text("#dbMessage"))
    check("connecting backed nothing up", not glob.glob("backups/*.db"))
    pg.click("#btnUpdate"); pg.wait_for_timeout(500)
    check("the button asks first; declining changes nothing and makes no backup", len(dialogs) == 1 and "backed up" in dialogs[0] and not glob.glob("backups/*.db")
          and sqlite3.connect(DB).execute("select 1 from sqlite_master where name='prune_runs'").fetchone() is None, dialogs)
    accept[0] = True
    pg.click("#btnUpdate"); pg.wait_for_timeout(1500)
    files = glob.glob("backups/*.db")
    check("accepting backs the database up, named to the second", len(files) == 1 and re.search(r"setup_update_ui_before_update_\d{8}_\d{6}\.db$", files[0]), files)
    check("the migrations are applied, the button is gone and the message names the backup", not pg.is_visible("#btnUpdate") and sqlite3.connect(DB).execute("select 1 from sqlite_master where name='prune_runs'").fetchone()
          and "backed up first" in pg.inner_text("#dbMessage"), pg.inner_text("#dbMessage"))
    check("no script error", not errs, errs)
    br.close()
print("ALL PASS" if ok else "FAILURES")
sys.exit(0 if ok else 1)
