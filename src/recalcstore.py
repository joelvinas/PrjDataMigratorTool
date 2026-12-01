#!/usr/bin/env python3
"""The choices for the recalculation candidates (recalcflag.py): Drop (the default, ticked) or rebuild later (unticked, a reason required), per field that is out of scope by proxy.
Standard library only. The ledger is migration 033 (recalc_decisions), an ACTION LOG: rows are only ever added; the latest row per (base_id, field_id) is the current choice.

Owner, 30 November 2026:
  * every candidate's choice is recorded, the defaults included; a plain broken link has no choice and is never stored
  * the first save writes a row for every candidate; a later save writes only the candidates whose choice, reason or formula changed
  * an untouched Drop gets a default reason naming the out-of-scope table, which the person may overwrite; rebuild later needs a typed reason
  * a saved choice whose formula hash no longer matches is "decision predates a change" and is not counted as open
Until migration 033 is applied the candidates still show, but nothing is saved and the page says so (NOT_READY). Production is refused (ALLOWED_STAGES), as for the prune.
No record value, token or header: names, IDs, formula text, hashes, classes and who, when, why. Every text a person typed passes the secret filter (`clean`)."""
from datetime import datetime, timezone

import namedrefs as nr
import recalcflag as rf

TABLE = "recalc_decisions"
ALLOWED_STAGES = ("dev", "uat")
NOT_READY = ("The ledger for these choices (migration 033: recalc_decisions) is not in this database, so the choices are not being saved and the boxes are disabled. "
             "Apply sql/migration_033_add_recalc_decisions.sql to enable them.")
DECISIONS = ("drop", "rebuild_later")
LEVELS = ("default", "table", "field")
DB_CLASS = {rf.ADDITIVE: "ADDITIVE", rf.CHANGED: "CHANGED_MEANING", rf.NOT_REDUCIBLE: "NOT_REDUCIBLE"}
TEXT_MAX = 1000
COLS = ("decided_at", "actor_name", "actor_initials", "base_id", "table_id", "field_id", "environment", "workspace_key", "prune_run_id", "class", "decision", "decided_by_level",
        "reason", "formula_hash", "source_formula", "source_readable", "remainder_readable", "remainder_planning")


class RecalcError(Exception):
    """A plain-language reason a save cannot go on. Never holds a secret or a record value."""
    def __init__(self, message, status=400):
        super(RecalcError, self).__init__(message)
        self.message, self.status = message, status


def utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ready(conn):
    return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (TABLE,)).fetchone())


def decidable(row):
    """A row a person chooses for: a formula, lookup, rollup or count. A plain broken link has no choice."""
    return row.get("kind") != "link"


def default_reason(row):
    return "Default: dropped with its out-of-scope source %s." % (row.get("out_of_scope_tables") or "table")


def _plain(text, what):
    t = str(text or "").strip()
    if len(t) > TEXT_MAX or any(ord(c) < 32 and c not in "\n\t" for c in t):
        raise RecalcError("%s must be plain text of up to %d characters." % (what, TEXT_MAX))
    return t


def latest(conn, base_id):
    """{field_id: the latest saved row as a dict} for the base; {} when the ledger is not there."""
    if not ready(conn):
        return {}
    out = {}
    cur = conn.execute("SELECT * FROM %s WHERE base_id=? ORDER BY field_id, decision_id" % TABLE, (base_id,))
    names = [d[0] for d in cur.description]
    for r in cur:
        d = dict(zip(names, r))
        out[d["field_id"]] = d
    return out


def status(rows, saved):
    """The rows with the current choice added: decision, decided_by, decided_at, reason, level, predates_change (the saved hash differs from the formula now), saved (bool).
    A row never saved shows the default (Drop, its default reason) with saved False. A broken link gets no choice."""
    out = []
    for row in rows:
        r = dict(row)
        s = saved.get(row["field_id"]) if decidable(row) else None
        if not decidable(row):
            r.update(decision="", decided_by="", decided_at="", reason="", level="", predates_change=False, saved=False)
        elif s is None:
            r.update(decision="drop", decided_by="", decided_at="", reason=default_reason(row), level="default", predates_change=False, saved=False)
        else:
            r.update(decision=s["decision"], decided_by="%s (%s)" % (s["actor_name"], s["actor_initials"]), decided_at=s["decided_at"], reason=s["reason"],
                     level=s["decided_by_level"], predates_change=s["formula_hash"] != row["formula_hash"], saved=True)
        out.append(r)
    return out


CHOICE_COLUMNS = ["decision", "decided_by_level", "decided_by", "decided_at", "reason", "predates_change"]
CSV_COLUMNS = rf.COLUMNS + CHOICE_COLUMNS
CSV_NAME, OPEN_CSV_NAME = "recalc_candidates.csv", "rebuild_later_open.csv"


def csv_dicts(status_rows):
    """The rows of status() as dicts with CSV_COLUMNS, for migrationreports.csv_bytes. A choice never saved is written as the default, marked 'default (not saved)'."""
    out = []
    for r in status_rows:
        d = {c: r.get(c, "") for c in rf.COLUMNS}
        level = r.get("level") or ""
        d.update(decision=r.get("decision") or "", decided_by_level=(level + " (not saved)") if level and not r.get("saved") else level, decided_by=r.get("decided_by") or "",
                 decided_at=r.get("decided_at") or "", reason=r.get("reason") or "", predates_change="yes" if r.get("predates_change") else "")
        out.append(d)
    return out


def counts(status_rows):
    """{"classes": {class: n}, "decisions": {decision: n}, "links": n, "open": n, "predates": n} over the rows of status(), with every key present (zeros included)."""
    cls = {k: 0 for k in (rf.ADDITIVE, rf.CHANGED, rf.NOT_REDUCIBLE)}
    dec = {k: 0 for k in DECISIONS}
    links = opened = predates = 0
    for r in status_rows:
        if not decidable(r):
            links += 1
            continue
        cls[r["class"]] += 1
        dec[r["decision"]] += 1
        predates += 1 if r["predates_change"] else 0
        opened += 1 if r["saved"] and r["decision"] == "rebuild_later" and not r["predates_change"] else 0
    return {"classes": cls, "decisions": dec, "links": links, "open": opened, "predates": predates}


def open_rebuild_later(rows, saved):
    """The decidable rows whose latest choice is rebuild later and whose formula has not changed since: the open list."""
    return [r for r in status(rows, saved) if r["saved"] and r["decision"] == "rebuild_later" and not r["predates_change"]]


def check_choices(rows, choices, clean=lambda t: t):
    """Check the person's choices against the candidates; return {field_id: {decision, level, reason}}. Every decidable row needs exactly one choice; a link takes none;
    rebuild later needs a typed reason; a Drop with no reason gets the default. `clean` is the secret filter for every typed text."""
    cands = {r["field_id"]: r for r in rows if decidable(r)}
    if not isinstance(choices, list):
        raise RecalcError("The choices are missing.")
    got = {}
    for c in choices:
        if not isinstance(c, dict):
            raise RecalcError("A choice is not readable.")
        fid = str(c.get("field_id") or "")
        if fid not in cands:
            raise RecalcError("A choice names a field that is not a recalculation candidate (%s). Refresh the list." % fid[:60])
        if fid in got:
            raise RecalcError("A field has two choices (%s)." % fid[:60])
        dec, lvl = c.get("decision"), c.get("level") or "field"
        if dec not in DECISIONS or lvl not in LEVELS:
            raise RecalcError("A choice must be drop or rebuild_later, left as the default or made at table or field level.")
        reason = clean(_plain(c.get("reason"), "A reason"))
        row = cands[fid]
        if dec == "rebuild_later" and (not reason or reason == default_reason(row)):
            raise RecalcError("Say why %s should be rebuilt later: an unticked box needs a reason." % nr.ref(row["field_name"], fid))
        if dec == "rebuild_later" and lvl == "default":
            raise RecalcError("Rebuild later is a person's choice, never the default (%s)." % nr.ref(row["field_name"], fid))
        got[fid] = {"decision": dec, "level": lvl, "reason": reason or default_reason(row)}
    missing = [cands[f] for f in sorted(cands) if f not in got]
    if missing:
        raise RecalcError("%d candidate(s) have no choice (%s). Every candidate needs Drop or rebuild later." % (len(missing), nr.refs((m["field_name"], m["field_id"]) for m in missing[:10])))
    return got


def save(conn, base_id, stage, workspace_key, rows, choices, actor, prune_run_id=None, clean=lambda t: t, now=None):
    """Write the choices in ONE transaction. Returns {"written": n, "unchanged": n}. Writes a row for every decidable candidate that has no saved choice yet, and for every one
    whose decision, reason or formula hash differs from its latest saved row. Raises RecalcError when the ledger is missing, the stage is refused or a check fails."""
    if not ready(conn):
        raise RecalcError(NOT_READY, 409)
    if stage not in ALLOWED_STAGES:
        raise RecalcError("The recalculation choices are saved on these stages only: %s." % ", ".join(ALLOWED_STAGES))
    name, initials = (clean(_plain(x, w)) for x, w in zip(actor or ("", ""), ("Your name", "Your initials")))
    if not name or not initials:
        raise RecalcError("Set your name and initials on the Setup page first: every choice records who made it.")
    if not workspace_key:
        raise RecalcError("Choose and check a Workspace first.")
    got = check_choices(rows, choices, clean)
    saved = latest(conn, base_id)
    at = now or utc_now()
    out, unchanged = [], 0
    for row in sorted((r for r in rows if decidable(r)), key=lambda r: r["field_id"]):
        c, s = got[row["field_id"]], saved.get(row["field_id"])
        if s and (s["decision"], s["reason"], s["formula_hash"]) == (c["decision"], c["reason"], row["formula_hash"]):
            unchanged += 1
            continue
        out.append((at, name, initials, base_id, row["table_id"], row["field_id"], stage, workspace_key, prune_run_id or None, DB_CLASS[row["class"]], c["decision"], c["level"],
                    c["reason"], row["formula_hash"], row.get("source_formula") or None, row.get("source_readable") or None, row.get("remainder_readable") or None,
                    row.get("remainder_planning") or None))
    with conn:
        conn.executemany("INSERT INTO %s(%s) VALUES (%s)" % (TABLE, ", ".join(COLS), ", ".join("?" * len(COLS))), out)
    return {"written": len(out), "unchanged": unchanged}
