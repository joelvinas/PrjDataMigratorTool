"""Browser test of the Run everything page (/runall): drives the real page in Chromium against a FAKE Planning served from this script (loadtable_fixture). Fabricated tables and
records, a fake token. Checks: the page sits in the navigation right after Git-R-Done; opening it sends nothing; production is refused on the page; the buttons unlock only after the
Workspace check and Go only with a name and initials; Plan shows the steps and sends nothing; the confirmation names the Workspace and Cancel sends nothing; a run end to end shows
its status, the tables not done, the timing and every step; no token or record value reaches the page; every scrolling window takes keyboard focus; no script error."""
import json, os, sqlite3, sys, urllib.request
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

_handle = fake.handle
def handle(m, path, body, auth):
    """The shared fake has no bulk link update; this test adds it (every record accepted)."""
    if m == "PATCH" and path.split("?")[0].endswith("/records/bulk") and auth == "Bearer " + TOKEN:
        with fake.lock:
            fake.reqs.append((m, path, body))
        return 200, {"total": len(body), "results": [{"requestIndex": i, "id": x["id"]} for i, x in enumerate(body)]}
    return _handle(m, path, body, auth)
fake.handle = handle
srv = fx.start()
fx.build()
# two fields that are empty in every record of a profiled table, and that Planning refuses: they can be abandoned from the result
c = sqlite3.connect(DBF)
for fid, name in (("fC2", "Empty Bad"), ("fC3", "Empty Worse")):
    c.execute("insert into airtable_fields(base_id, table_id, table_name, field_id, field_name, data_type, row_count, null_count, updated_at) values (?,?,?,?,?,'singleLineText',2,2,'2026-01-01 10:00:00.000000')",
              (BASE, "tC", "Notes", fid, name))
c.execute("insert into api_call_log(source_system, purpose, http_method, endpoint, base_id, table_id, success) values ('Airtable','profile_page','GET','/x',?,'tC',1)", (BASE,))
c.commit(); c.close()
fake.refuse_fields = {n for x in ("Empty Bad", "Empty Worse") for n in (x, "PRE-" + x)}
post("/api/db/connect", {"path": DBF})
orig = fx.set_config()
try:
    with sync_playwright() as p:
        br = p.chromium.launch()
        pg = br.new_page(viewport={"width": 1200, "height": 1000})
        reqs, errors, dialogs = [], [], []
        pg.on("request", lambda r: reqs.append((r.method, r.url)))
        pg.on("pageerror", lambda e: errors.append(str(e)))
        answer = {"accept": False}
        def on_dialog(d):
            dialogs.append(d.message)
            d.accept() if answer["accept"] else d.dismiss()
        pg.on("dialog", on_dialog)
        starts = lambda: [u for m, u in reqs if m == "POST" and "/api/runall/start" in u]

        pg.goto(B + "/runall")
        pg.wait_for_function("document.getElementById('dbBadge').textContent.includes('connected')")
        pg.wait_for_function("document.getElementById('wsId').textContent.trim() === 'wsDev'")
        nav = pg.eval_on_selector_all("#sidenav .nav-label", "es => es.map(e => e.textContent)")
        check("the page is in the navigation directly after Git-R-Done, then Manual next steps, then Migration reports, marked current",
              nav.index("Run everything") == nav.index("\U0001F6A8 Git-R-Done") + 1 and nav[nav.index("Run everything") + 1] == "Manual next steps" and nav[nav.index("Run everything") + 2] == "Migration reports"
              and pg.inner_text("#sidenav a.current .nav-label") == "Run everything", nav)
        check("opening the page sent nothing to Workfront", fake.reqs == [] and not starts())
        check("the round cap is shown", pg.inner_text("#roundCap") == "5")
        check("every button that sends is closed until the Workspace is checked", pg.is_disabled("#btnPlan") and pg.is_disabled("#btnGo") and pg.is_disabled("#btnResume")
              and "Check the Workspace first" in pg.inner_text("#pageMessage"), pg.inner_text("#pageMessage"))
        pg.select_option("#stageSel", "production")
        pg.wait_for_function("document.getElementById('wsId').textContent.trim() === 'wsProd'")
        check("on the production stage the page says it is not built yet and nothing can be pressed", "not built yet" in pg.inner_text("#pageMessage") and pg.is_disabled("#btnProve")
              and pg.is_disabled("#btnGo") and fake.reqs == [], pg.inner_text("#pageMessage"))
        pg.select_option("#stageSel", "dev")
        pg.wait_for_function("document.getElementById('wsId').textContent.trim() === 'wsDev'")
        pg.fill("#baseId", BASE)
        pg.fill("#actorName", ""); pg.fill("#actorInitials", "")
        pg.click("#btnProve")
        pg.wait_for_function("document.getElementById('wsStatus').textContent.includes('Rehearsal Workspace')")
        check("the Workspace check reads the Workspace once and unlocks Plan", len(fake.reqs) == 1 and fake.reqs[0][0] == "GET" and pg.is_enabled("#btnPlan"), fake.reqs)
        check("Go stays closed without a name and initials, and says so", pg.is_disabled("#btnGo") and "name and initials" in pg.inner_text("#pageMessage"), pg.inner_text("#pageMessage"))
        pg.click("#btnPlan")
        pg.wait_for_selector("#planCard:not([hidden])")
        check("Plan lists the steps and the tables by state and sends nothing", len(pg.query_selector_all("#planGrid tbody tr")) >= 4 and len(pg.query_selector_all("#planTablesGrid tbody tr")) == 4
              and len(fake.reqs) == 1, len(pg.query_selector_all("#planGrid tbody tr")))
        check("Plan marks the table without a saved record file as skipped, with the reason", "no saved record file" in pg.inner_text("#planGrid"))
        pg.fill("#actorName", "Test Person"); pg.fill("#actorInitials", "TP")
        check("Go opens with a name and initials", pg.is_enabled("#btnGo"))
        pg.click("#btnGo")
        check("the confirmation names the stage and the Workspace, and Cancel sends nothing", len(dialogs) == 1 and "wsDev" in dialogs[0] and "dev" in dialogs[0] and not starts() and len(fake.reqs) == 1, dialogs)
        answer["accept"] = True
        fake.delay = 0.3                                       # slow the record creates so the live table can be seen while the run goes
        pg.click("#btnGo")
        pg.wait_for_function("document.querySelectorAll('#liveGrid tbody tr').length >= 1 && !document.getElementById('liveCard').hidden", timeout=30000)
        pg.wait_for_selector("#xpWrap:not([hidden])", timeout=30000)
        blue, yellow = pg.query_selector("#xpBlue").bounding_box(), pg.query_selector("#xpYellow").bounding_box()
        check("the progress meter shows while the run goes: blue (current phase) sits above yellow (whole run)", blue and yellow and blue["y"] + blue["height"] <= yellow["y"] + 0.5
              and pg.get_attribute("#xpBlue", "role") == "progressbar" and pg.get_attribute("#xpYellow", "role") == "progressbar", (blue, yellow))
        check("the bars are blue and yellow", "61, 142, 240" in pg.eval_on_selector("#xpBlueFill", "e => getComputedStyle(e).backgroundImage")
              and "242, 194, 48" in pg.eval_on_selector("#xpYellowFill", "e => getComputedStyle(e).backgroundImage"))
        check("each bar reports its share to assistive technology and says what it counts", 0 <= int(pg.get_attribute("#xpBlue", "aria-valuenow")) <= 100
              and "Round 1 of at most 5" in pg.inner_text("#xpBlueText") and "Whole run" in pg.inner_text("#xpYellowText"), (pg.inner_text("#xpBlueText"), pg.inner_text("#xpYellowText")))
        check("while the run goes, the steps finished so far are listed live with their class and a summary", "Go (record type, fields, records)" in pg.inner_text("#liveGrid")
              and "step(s) finished" in pg.inner_text("#liveSummary") and pg.is_hidden("#resultCard"), pg.inner_text("#liveSummary"))
        pg.wait_for_selector("#resultCard:not([hidden])", timeout=60000)
        fake.delay = 0.0
        check("when the run ends the live table and the meter are hidden and the result takes their place", pg.is_hidden("#liveCard") and pg.is_hidden("#xpWrap"))
        check("the run started once", len(starts()) == 1)
        check("the result shows the status, the rounds and the totals", "Rounds run" in pg.inner_text("#sumGrid") and ("converged" in pg.inner_text("#resultMsg") or "stopped" in pg.inner_text("#resultMsg")),
              pg.inner_text("#resultMsg"))
        check("the table without a saved file is listed as not done, needing a person, with what unblocks it", "Pending" in pg.inner_text("#notDoneGrid") and "needs decision" in pg.inner_text("#notDoneGrid")
              and "Save the table's records" in pg.inner_text("#notDoneGrid"), pg.inner_text("#notDoneGrid"))
        fl = pg.eval_on_selector_all("#notDoneGrid a.fix-link", "as => as.map(a => [a.getAttribute('href'), a.target, a.rel, a.textContent])")
        check("what unblocks it links to the page where the fix is made, in a new tab", ["/stage1#step5", "_blank", "noopener", "Open Stage 1, step 5"] in fl, fl)
        heads = pg.eval_on_selector_all("#notDoneGrid thead th", "ths => ths.map(t => t.textContent)")
        check("tables not done shows refused records and the links waiting on each, and names the table to fix first", heads[2:4] == ["Refused records", "Links waiting on it"]
              and "Fix [Pending]" in pg.inner_text("#notDoneGrid"), (heads, pg.inner_text("#notDoneGrid")))
        sl = pg.eval_on_selector_all("p.hint a[href='/names#tablesCard']", "as => as.map(a => a.target)")
        check("both out-of-scope hints link to the table scope on the Names page, in a new tab", sl == ["_blank", "_blank"], sl)
        check("the timing table has every phase, round and the whole run", "whole run" in pg.inner_text("#timeGrid") and "A" in pg.inner_text("#timeGrid") and "B" in pg.inner_text("#timeGrid"))
        check("every step is in the collapsed step list", len(pg.query_selector_all("#stepGrid tbody tr")) >= 5 and not pg.eval_on_selector("#resultCard details", "d => d.open"))
        check("the latest runs list the run", len(pg.query_selector_all("#runsGrid tbody tr")) >= 1)
        content = pg.content()
        check("no token and no record value reached the page", TOKEN not in content and "SECRETVALUE" not in content)
        wins = pg.eval_on_selector_all(".tablewin", "ws => ws.map(w => [w.tabIndex, w.getAttribute('role')])")
        check("every scrolling window takes keyboard focus", wins and all(t >= 0 and r == "region" for t, r in wins), wins)
        pg.focus("#notDoneWin")
        check("a window can be focused from the keyboard", pg.evaluate("document.activeElement.id") == "notDoneWin")

        # ---- abandoning an empty field from the result
        def stored(fid):
            c = sqlite3.connect(DBF)
            try:
                return c.execute("select abandoned, abandoned_by, abandoned_reason from field_names where airtable_field_id=?", (fid,)).fetchone()
            finally:
                c.close()
        one, two = "#notDoneGrid button.abandon[data-field=fC2]", "#notDoneGrid button.abandon-reason[data-field=fC3]"
        check("each empty field named in a cause offers Abandon and Abandon with reason, and nothing is abandoned yet", pg.is_enabled(one) and pg.is_enabled(two)
              and "null count 2 of 2 rows" in pg.inner_text("#notDoneGrid") and not (stored("fC2") or [0])[0], pg.inner_text("#notDoneGrid"))
        pg.fill("#actorInitials", "")
        check("both are closed without initials", pg.is_disabled(one) and pg.is_disabled(two))
        pg.fill("#actorInitials", "TP")
        n_dialogs = len(dialogs)
        pg.click(one)
        pg.wait_for_selector("#notDoneGrid button.undo[data-field=fC2]")
        got = stored("fC2")
        check("one click records it with who and the null count, with no dialog", got[0] == 1 and got[1] == "Test Person (TP)" and got[2].startswith("Empty in the profile (null count 2 of 2 rows).")
              and "Reason given" not in got[2] and len(dialogs) == n_dialogs and "abandoned by Test Person (TP)" in pg.inner_text("#notDoneGrid"), (got, dialogs[n_dialogs:]))
        pg.click(two)
        pg.wait_for_function("document.activeElement && document.activeElement.id === 'abandonReason'")
        pg.keyboard.press("Escape")
        check("Escape closes the reason box and records nothing", pg.query_selector("#abandonReason") is None and not (stored("fC3") or [0])[0])
        pg.click(two)
        pg.click("#abandonConfirm")
        check("Confirm with an empty box is refused with a hint", "Type a reason" in pg.inner_text("#abandonMsg") and not (stored("fC3") or [0])[0])
        pg.fill("#abandonReason", "nobody fills this in")
        pg.route("**/api/runall/abandon", lambda route: route.fulfill(status=409, content_type="application/json", body=json.dumps({"error": "A job is going."})))
        pg.press("#abandonReason", "Enter")
        pg.wait_for_function("document.getElementById('abandonMsg').textContent.includes('A job is going')")
        check("a refusal keeps the box open with what was typed", pg.input_value("#abandonReason") == "nobody fills this in")
        pg.unroute("**/api/runall/abandon")
        pg.press("#abandonReason", "Enter")
        pg.wait_for_selector("#notDoneGrid button.undo[data-field=fC3]")
        check("the typed reason is recorded after the facts and shown", stored("fC3")[2].endswith(" Reason given: nobody fills this in") and "nobody fills this in" in pg.inner_text("#notDoneGrid"), stored("fC3"))
        pg.reload()
        pg.wait_for_selector("#notDoneGrid button.undo[data-field=fC3]")
        check("a reload of the page still shows the decisions", pg.query_selector("#notDoneGrid button.undo[data-field=fC2]") is not None)
        pg.fill("#actorName", "Test Person"); pg.fill("#actorInitials", "TP")
        pg.click("#notDoneGrid button.undo[data-field=fC3]")
        pg.fill("#abandonReason", "it is needed after all")
        pg.click("#abandonConfirm")
        pg.wait_for_selector("#notDoneGrid button.abandon[data-field=fC3]")
        check("Undo needs a reason, restores the field and offers it again", not stored("fC3")[0])

        # ---- a name in a sentence (namedrefs / richText): bold, its ID folded away, opened by a click, the ID alone selected by one click, the arrow keys still scroll
        pg.evaluate("""() => { const tb = document.querySelector('#notDoneGrid tbody'); tb.replaceChildren();            // only the fabricated sentences below
            for (let i = 0; i < 60; i++) tb.appendChild(el('tr', {}, [td('x'), td('T' + i), richTd('the reference field of link [Joinlist] (fldJoinAAAAAAAAA' + i + ') was refused (HTTP 400, INVALID_DATA)'), td(''), td('')])); }""")
        ref = "#notDoneGrid details.ref >> nth=0"
        check("the name shows bracketed and bold, its ID hidden", pg.inner_text(ref + " >> summary") == "[Joinlist]" and not pg.is_visible("#notDoneGrid .refid >> nth=0")
              and pg.eval_on_selector("#notDoneGrid details.ref summary", "s => getComputedStyle(s).fontWeight") in ("700", "bold"))
        check("the codes are in code style, not in square brackets", pg.inner_text("#notDoneGrid code.errcode >> nth=1") == "INVALID_DATA" and "[HTTP" not in pg.inner_text("#notDoneGrid"))
        pg.click(ref + " >> summary")
        check("a click on the name shows its ID", pg.is_visible("#notDoneGrid .refid >> nth=0") and pg.inner_text("#notDoneGrid .refid >> nth=0") == "fldJoinAAAAAAAAA0")
        pg.click("#notDoneGrid .refid >> nth=0")
        check("one click on the ID selects the ID alone, ready to copy, and leaves it open",
              pg.evaluate("String(window.getSelection())") == "fldJoinAAAAAAAAA0" and pg.eval_on_selector(ref, "d => d.open"), pg.evaluate("String(window.getSelection())"))
        pg.click(ref + " >> summary")
        check("a second click on the name hides the ID again", not pg.eval_on_selector(ref, "d => d.open"))
        pg.focus("#notDoneGrid details.ref summary")
        top = pg.eval_on_selector("#notDoneWin", "w => w.scrollTop")
        for _ in range(8):
            pg.keyboard.press("ArrowDown")
        try:                                                    # the browser scrolls a moment after the key press
            pg.wait_for_function("t => document.querySelector('#notDoneWin').scrollTop > t", arg=top, timeout=5000)
        except Exception:
            pass                                                # the check below reports it
        check("with a name focused, the arrow keys still scroll its window", pg.eval_on_selector("#notDoneWin", "w => w.scrollTop") > top)
        check("no script error on the page", not errors, errors)
        br.close()
finally:
    open("config.json", "w", encoding="utf-8").write(orig)
print("ALL PASS" if ok else "FAILURES")
sys.exit(0 if ok else 1)
