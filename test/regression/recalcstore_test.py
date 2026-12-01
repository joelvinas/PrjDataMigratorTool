"""Tests for the recalculation choices (src/recalcstore.py) over the DRAFT migration 033, in a temporary database. Fabricated names and formulas only; no network.
Covers: no ledger means nothing is saved and the plain message; the first save writes every candidate (defaults included) and never a broken link; a later save writes only
what changed (choice, reason or formula); the latest row wins; append-only (rows are never changed); rebuild later needs a typed reason and is never the default; a Drop
with no reason gets the default naming the out-of-scope table; name and initials are required; production is refused; a changed formula marks the choice as predating a
change and takes it off the open list; the secret filter is applied to typed text; the migration is safe to run twice."""
import os, shutil, sqlite3, sys, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "src"))
import calcparse as cp, recalcflag as rf, recalcstore as rs, scopecascade as sc
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ok = True
def check(n, c, x=""):
    global ok; ok &= bool(c); print(("PASS " if c else "FAIL ") + n, "" if c else str(x)[:900])


def refused(fn, *a, **kw):
    try:
        fn(*a, **kw)
    except rs.RecalcError as e:
        return e.message
    return None


# ------------------------------------------------------------------ a fabricated base
TABLES = {"tIn": "Ledger", "tOut": "Archive"}
def F(fid, table, name, typ, **kw):
    return dict(dict(field_id=fid, table_id=table, table_name=TABLES[table], field_name=name, data_type=typ, formula_text=None, result_type=None, linked_table_id=None,
                     source_link_field_id=None, source_field_id=None), **kw)
def build(c_text="{fldB} + {fldL}"):
    rows = [F("fldLink", "tIn", "To Archive", "multipleRecordLinks", linked_table_id="tOut"),
            F("fldA", "tIn", "Archived Amount", "rollup", source_link_field_id="fldLink", source_field_id="fldOutAmt", result_type="number"),
            F("fldB", "tIn", "Bravo", "formula", formula_text="{fldA} * 2", result_type="number"),
            F("fldL", "tIn", "Local", "number"),
            F("fldC", "tIn", "Charlie", "formula", formula_text=c_text, result_type="number"),
            F("fldOutAmt", "tOut", "Amount", "currency")]
    fields = {r["field_id"]: r for r in rows}
    refs = lambda fid: sorted({n[1] for n in cp.walk(cp.parse(fields[fid]["formula_text"])) if n[0] == "ref"}) if fields[fid]["formula_text"] else []
    out = {"tOut": {"table_id": "tOut", "table_name": "Archive", "decided_by": "Test Person", "decided_at": "2026-11-20 10:00:00", "reason": "fabricated"}}
    scoped = sc.compute(fields, out, refs, TABLES)
    return rf.candidates(scoped, fields, TABLES, planning_name=lambda kind, key: None if key in scoped else fields[key]["field_name"])
rows = build()
ACTOR = ("Test Person", "TP")
def choices(rows, **over):
    return [dict({"field_id": r["field_id"], "decision": "drop", "level": "default", "reason": ""}, **over.get(r["field_id"], {})) for r in rows if rs.decidable(r)]

work = tempfile.mkdtemp(prefix="recalcstore_")
try:
    conn = sqlite3.connect(os.path.join(work, "r.db"))
    # ---- 1. without the ledger
    check("without migration 033 the ledger is not ready and latest is empty", not rs.ready(conn) and rs.latest(conn, "appX") == {})
    msg = refused(rs.save, conn, "appX", "dev", "wsFake", rows, choices(rows), ACTOR)
    check("without migration 033 a save is refused with the plain message, never silently", msg == rs.NOT_READY and "not being saved" in msg, msg)
    st = rs.status(rows, {})
    check("without a saved choice every candidate shows Drop by default with the default reason; the link has no choice",
          all(r["decision"] == "drop" and r["level"] == "default" and not r["saved"] for r in st if r["kind"] != "link")
          and [r["decision"] for r in st if r["kind"] == "link"] == [""], [(r["field_id"], r["decision"]) for r in st])
    check("the default reason names the out-of-scope table", rs.default_reason(rows[0]) == "Default: dropped with its out-of-scope source [Archive] (tOut).", rs.default_reason(rows[0]))

    sql = open(os.path.join(ROOT, "sql", "migration_033_add_recalc_decisions.sql"), encoding="utf-8").read()
    conn.executescript(sql); conn.executescript(sql); conn.commit()
    check("the migration is safe to run twice and makes the ledger ready", rs.ready(conn))

    # ---- 2. checks
    check("production is refused", "dev, uat" in (refused(rs.save, conn, "appX", "production", "wsFake", rows, choices(rows), ACTOR) or ""))
    check("name and initials are required", "Setup" in (refused(rs.save, conn, "appX", "dev", "wsFake", rows, choices(rows), ("Test Person", " ")) or ""))
    m = refused(rs.save, conn, "appX", "dev", "wsFake", rows, choices(rows, fldC={"decision": "rebuild_later", "level": "field", "reason": " "}), ACTOR)
    check("rebuild later needs a typed reason, naming the field", m and "[Charlie] (fldC)" in m, m)
    m = refused(rs.save, conn, "appX", "dev", "wsFake", rows, choices(rows, fldC={"decision": "rebuild_later", "level": "default", "reason": "why"}), ACTOR)
    check("rebuild later is never the default", m and "never the default" in m, m)
    m = refused(rs.save, conn, "appX", "dev", "wsFake", rows, choices(rows)[1:], ACTOR)
    check("every candidate needs a choice", m and "have no choice" in m, m)
    m = refused(rs.save, conn, "appX", "dev", "wsFake", rows, choices(rows) + [{"field_id": "fldLink", "decision": "drop"}], ACTOR)
    check("a broken link takes no choice", m and "not a recalculation candidate" in m, m)
    check("nothing was written by a refused save", conn.execute("SELECT COUNT(*) FROM recalc_decisions").fetchone()[0] == 0)

    # ---- 3. first save: every candidate, defaults included
    res = rs.save(conn, "appX", "dev", "wsFake", rows, choices(rows, fldC={"decision": "rebuild_later", "level": "field", "reason": "needed for the summary patSECRET1"}), ACTOR,
                  prune_run_id="P20261130T120000Z", clean=lambda t: t.replace("patSECRET1", "[redacted]"), now="2026-11-30T12:00:00Z")
    n_dec = sum(1 for r in rows if rs.decidable(r))
    check("the first save writes a row for every candidate, defaults included, and none for the link", res == {"written": n_dec, "unchanged": 0}
          and conn.execute("SELECT COUNT(*) FROM recalc_decisions WHERE field_id='fldLink'").fetchone()[0] == 0, res)
    saved = rs.latest(conn, "appX")
    check("each row holds who, when, why, the class, the level and the prune run ID", saved["fldC"]["decision"] == "rebuild_later" and saved["fldC"]["decided_by_level"] == "field"
          and saved["fldC"]["class"] == "ADDITIVE" and saved["fldC"]["actor_initials"] == "TP" and saved["fldC"]["prune_run_id"] == "P20261130T120000Z"
          and saved["fldB"]["decided_by_level"] == "default" and saved["fldB"]["reason"].startswith("Default: dropped"), saved["fldC"])
    check("typed text passed the secret filter", "patSECRET1" not in str(conn.execute("SELECT * FROM recalc_decisions").fetchall()) and "[redacted]" in saved["fldC"]["reason"])
    check("the rebuild-later row is self-contained: formula, remainder in both forms", saved["fldC"]["source_formula"] == "{fldB} + {fldL}" and saved["fldC"]["remainder_readable"] == "Ledger[Local]"
          and saved["fldC"]["remainder_planning"] == "{Local}", saved["fldC"])
    check("a rollup row keeps its path as the readable source and no formula", saved["fldA"]["source_formula"] is None and saved["fldA"]["source_readable"] == "Ledger[To Archive] -> Archive[Amount]")
    check("the open rebuild-later list holds the unticked field", [r["field_id"] for r in rs.open_rebuild_later(rows, saved)] == ["fldC"])

    # ---- 4. later saves: only what changed
    before = conn.execute("SELECT * FROM recalc_decisions ORDER BY decision_id").fetchall()
    same = choices(rows, fldC={"decision": "rebuild_later", "level": "field", "reason": "needed for the summary [redacted]"})
    check("saving the same choices again writes nothing", rs.save(conn, "appX", "dev", "wsFake", rows, same, ACTOR) == {"written": 0, "unchanged": n_dec})
    res = rs.save(conn, "appX", "dev", "wsFake", rows, choices(rows), ("Other Person", "OP"), now="2026-11-30T13:00:00Z")
    check("changing one choice writes one row", res == {"written": 1, "unchanged": n_dec - 1}, res)
    after = conn.execute("SELECT * FROM recalc_decisions ORDER BY decision_id").fetchall()
    check("append-only: the earlier rows are unchanged", after[:len(before)] == before)
    saved = rs.latest(conn, "appX")
    check("the latest row wins", saved["fldC"]["decision"] == "drop" and saved["fldC"]["actor_name"] == "Other Person" and rs.open_rebuild_later(rows, saved) == [])

    rs.save(conn, "appX", "dev", "wsFake", rows, choices(rows, fldC={"decision": "rebuild_later", "level": "field", "reason": "back again"}), ACTOR)
    changed = build("{fldB} + {fldL} + 1")
    st = {r["field_id"]: r for r in rs.status(changed, rs.latest(conn, "appX"))}
    check("a changed formula marks the saved choice as predating a change and takes it off the open list", st["fldC"]["predates_change"] and not st["fldB"]["predates_change"]
          and rs.open_rebuild_later(changed, rs.latest(conn, "appX")) == [], st["fldC"])
    res = rs.save(conn, "appX", "dev", "wsFake", changed, choices(changed, fldC={"decision": "rebuild_later", "level": "field", "reason": "back again"}), ACTOR)
    check("a changed formula with the same choice is written again", res == {"written": 1, "unchanged": n_dec - 1}, res)
    check("the ledger holds no record value or token: only the columns of the draft", [d[1] for d in conn.execute("PRAGMA table_info(recalc_decisions)")]
          == ["decision_id"] + list(rs.COLS) + ["created_at"])
    conn.close()
finally:
    shutil.rmtree(work, ignore_errors=True)

print("OK" if ok else "FAILED")
sys.exit(0 if ok else 1)
