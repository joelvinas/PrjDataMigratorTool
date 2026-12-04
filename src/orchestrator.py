#!/usr/bin/env python3
"""Run everything (the orchestrator): every in-scope table of one base into the Workspace of one Planning stage, in rounds, until nothing more can be done. Standard library only.

It replaces the owner's routine of pressing Go per table in load order and then Go and links again in a re-sorted order. It reuses Git-R-Done's two steps and adds no write path:
    Phase A   emergency.run_table   the record type, the non-link fields and the records (no links), for every table that is not done
    Phase B   emergency_links.run_links   the reference fields and the links, for every table with link fields, after every Phase A step of the round
Round 1 runs both phases; rounds 2 to ROUND_CAP run again only the steps whose last outcome was transient, waiting or partial, or whose inputs changed. A round that makes no
progress (nothing newly loaded, linked, created or done) ends the run, as does every table being done, the round cap or a cancel. A failing step never stops the run: it is
CLASSIFIED (classify_table, classify_links: deterministic code from the step's result, never a model) and the run goes on.

Failure memory: each step has an input FINGERPRINT (a SHA-256 over named components, each an ID, a count or a hash, never a value). A step whose last outcome was needs_decision, data or
structural is skipped while its fingerprint is unchanged ("same inputs as the failed run X") and runs again as soon as a component changes; the report names what changed. One
exception (owner, 3 December 2026): a step that ALSO had a transient failure runs again (beside_refusal), so one refused field cannot keep the other fields unlinked or the other
records unloaded. A person's
"Try again" (orchestrator_retry_requests) is one component, for fixes the fingerprint cannot see. "Ignore failure memory" runs every step once.

The log (migration 031) is an ACTION LOG: orchestrator_runs (written at start), orchestrator_events (round, phase, cancel and end events) and orchestrator_steps; no row is ever changed.
A run's state is its last event; a run with no run_ended event is unfinished, and stale once its last event is STALE_HOURS old. On a database without the tables the log is kept in an
in-memory database for that run only (no failure memory across runs, no replay, no Resume after a restart), and the result says so.

Out of scope by proxy (scopecascade.py, owner 28 November 2026): a field of an in-scope table that relies on a table a person set out of scope (a link to it, a lookup, rollup or count
through such a link, a formula that reads any of those, at any depth) is never created and its links are never checked or set. It is not a failure: the steps leave it out, the
tables can reach done without it, and the result and the report list each one with the decision that put its table out (who, when, why). Only a signed 'out' decision counts; an
undecided table is in scope. It is computed each time, so a table brought back into scope reruns the steps it touches (a fingerprint part).

What it never does: flush, reset, forget, delete a record type or a field, or decide a link direction. Production is refused for now (ALLOWED_STAGES). It makes no Airtable call: it
works from the saved record files, and a table without one is not run (it needs a person to save it). Every Workfront call goes through the transport the caller supplies.
Rules kept (CLAUDE.md): the ledger, the result and the report hold table and field names, IDs, counts, hashes and error CODES only; an error text from Planning is never stored (it can
echo a value). Deterministic: tables in load order, everything else sorted; time is used only for durations (a monotonic clock) and UTC timestamps.
"""
import hashlib
import json
import os
import re
import sqlite3
import time
import urllib.parse
from datetime import datetime, timedelta, timezone

import abandonoffer as ao
import blocking as bk
import draftmigrations as dm
import emergency as em
import emergency_links as el
import loadrun as lr
import namedrefs as nr
import planlimits as pl
import recordload as rl
import scopecascade as sc
import tableload as tl
import workfronthttp as wh

ROUND_CAP = 5                                   # the most rounds one run makes (a constant, not a setting; shown on the page)
ALLOWED_STAGES = ("dev", "uat")                  # production is refused until its version is built; add it here then
PRODUCTION_REFUSED = "Run everything does not run on the production stage: the production version is not built yet. Choose dev or uat."
STALE_HOURS = 12                                 # an unfinished run whose last event is this old is stale
ACTIONS = ("run_table", "run_links")
PHASE_OF = {"run_table": "A", "run_links": "B"}
SEVERITY = ("needs_decision", "unknown", "structural", "data", "transient", "partial", "waiting", "done")      # most severe first
MEMORY_CLASSES = ("needs_decision", "data", "structural")           # skipped while the fingerprint is unchanged
RETRY_CLASSES = ("transient", "waiting", "partial", "cancelled")    # run again in the next round
LOG_TABLES = dm.TABLES_031
CTX = "ctx:"                                       # a fingerprint part kept for context only: stored with the step, left out of the hash
RETRY_MARK = CTX + "retry_transient"               # set on a step that failure memory would skip but that also had a transient failure (beside_refusal)
DETAIL_MAX = 500
NO_CODE = "(no error code)"                       # how planningtransport words a refusal that carried no code
STATUSES = ("converged", "stopped_no_progress", "round_cap", "cancelled", "failed", "stale", "ended_by_person")

FIX = {"direction": "Decide the direction of the link pair on the Link directions page.",
       "name_clash": "Rename or remove the item with the same name in Planning, then press Try again for this step.",
       "access": "Check the stage's bearer_token and its permissions in config.json (tokens last 24 hours).",
       "extract": "Save the table's records in Stage 1 (profile it with \"Also save every record to JSON files\" ticked).",
       "data": "Fix the value or the type (Airtable, or the Data types page) and save the records again, or abandon the field.",
       "ref_cap": "Abandon link fields of this table, or remove reference fields from its record type in Planning and press Try again.",
       "out_of_scope": "Bring the target table into scope and load it, or abandon the link field.",
       "too_many_links": "Reduce the links of the listed records, or abandon the link field.",
       "not_found": "Check in Planning that the record type still exists; Reset or Flush the table on Git-R-Done if it was deleted, then run again.",
       "waiting": "Load the target table: its records or record type are not in Planning yet.",
       "transient": "Run again later: Planning was busy or could not be reached.",
       "phase_a": "Run the table's own load first (its record type is not in Planning yet).",
       "no_code": "Planning refused without an error code: look at the listed records in the Git-R-Done report and in Planning, then press Try again for this step.",
       "unknown": "Look at the Git-R-Done report of this step."}
CLASS_FIX = {"data": "data", "waiting": "waiting", "transient": "transient", "partial": "waiting"}      # when the cause itself names no fix (an outcome carried from the log)
# The page of this app where a fix is made, shown as a link beside the fix on Run everything: (path, label). "{table_id}" is filled with the table's ID. A fix that is made
# in config.json, in Planning or by waiting has no page and no link. The report stays plain text (it is a downloaded file, where a link to the app would not work).
FIX_LINK = {"direction": ("/stage1?table={table_id}#linkdirections", "Link directions"),
            "out_of_scope": ("/names#tablesCard", "Table names (scope)"),
            "extract": ("/stage1#step5", "Stage 1, step 5"),
            "data": ("/datatypes", "Data types"),
            "not_found": ("/emergency", "Git-R-Done"),
            "no_code": ("/emergency", "Git-R-Done"),
            "unknown": ("/emergency", "Git-R-Done")}


class OrchestratorError(Exception):
    """A plain-language reason a run cannot start. Never holds a secret or a record value."""
    def __init__(self, message, status=400):
        super(OrchestratorError, self).__init__(message)
        self.message, self.status = message, status


def check_stage(stage):
    if stage == "production":
        raise OrchestratorError(PRODUCTION_REFUSED)
    if stage not in ALLOWED_STAGES:
        raise OrchestratorError("Run everything runs on these stages only: %s." % ", ".join(ALLOWED_STAGES))


def utc_now():
    return em.utc_now()


def _parse(ts):
    try:
        return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _clip(text):
    return lr.scrub(text, DETAIL_MAX)


# ------------------------------------------------------------------ the log (migration 031, or the same tables in memory)
class Ledger(object):
    """The action log. `persistent` is True when the database has the four tables; otherwise an in-memory SQLite database with the same tables holds the log for this run only."""
    def __init__(self, conn):
        have = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.persistent = all(t in have for t in LOG_TABLES)
        if self.persistent:
            self.db = conn
        else:
            self.db = sqlite3.connect(":memory:", check_same_thread=False)
            with open(os.path.join(dm.SQL, dm.FILES[31]), encoding="utf-8") as f:
                self.db.executescript(f.read())

    note_memory = ("This database has no Run everything log yet (migration 031), so this run's log is kept in memory for this run only: no failure memory from earlier runs, no "
                   "replay, and no Resume after the app restarts. Run python sql/apply_migrations.py on the database to keep it.")

    def rows(self, sql, args=()):
        cur = self.db.execute(sql, args)
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]

    def _insert(self, table, row):
        with self.db:
            cur = self.db.execute("INSERT INTO %s(%s) VALUES (%s)" % (table, ", ".join(row), ", ".join("?" * len(row))), list(row.values()))
        return cur.lastrowid

    def new_run_id(self, started):
        base = "R" + started.replace("-", "").replace(":", "")
        rid, n = base, 1
        while self.rows("SELECT 1 FROM orchestrator_runs WHERE run_id=?", (rid,)):
            n += 1
            rid = "%s-%d" % (base, n)
        return rid

    def start_run(self, row):
        self._insert("orchestrator_runs", row)
        self.event(row["run_id"], "run_started", at=row["run_at"])

    def event(self, run_id, event, **cols):
        row = {"run_id": run_id, "event": event, "at": cols.pop("at", None) or utc_now()}
        for k, v in sorted(cols.items()):
            row[k] = _clip(v) if k == "detail" and v else v
        return self._insert("orchestrator_events", row)

    def step(self, row):
        return self._insert("orchestrator_steps", row)

    def last_row(self, env, ws, table_id, action, run_ids=None, before_runs=None):
        """The last step row (not a skip) for the stage, Workspace, table and action; within `run_ids` when given, or outside `before_runs` (the runs to leave out)."""
        sql = "SELECT * FROM orchestrator_steps WHERE environment=? AND workspace_key=? AND table_id=? AND action=? AND outcome_class!='skipped'"
        args = [env, ws, table_id, action]
        if run_ids is not None:
            sql += " AND run_id IN (%s)" % ",".join("?" * len(run_ids))
            args += list(run_ids)
        if before_runs:
            sql += " AND run_id NOT IN (%s)" % ",".join("?" * len(before_runs))
            args += list(before_runs)
        got = self.rows(sql + " ORDER BY step_id DESC LIMIT 1", args)
        return got[0] if got else None

    def latest_retry(self, env, ws, table_id, action):
        got = self.rows("SELECT MAX(request_id) AS n FROM orchestrator_retry_requests WHERE environment=? AND workspace_key=? AND table_id=? AND action=?", (env, ws, table_id, action))
        return got[0]["n"] or 0

    def add_retry(self, base_id, env, ws, table_id, action, name, initials, reason):
        if action not in ACTIONS:
            raise OrchestratorError("Unknown step.")
        return self._insert("orchestrator_retry_requests", {"requested_at": utc_now(), "base_id": base_id, "environment": env, "workspace_key": ws, "table_id": table_id,
                                                            "action": action, "actor_name": name, "actor_initials": initials, "reason": _clip(reason)})

    def run(self, run_id):
        got = self.rows("SELECT * FROM orchestrator_runs WHERE run_id=?", (run_id,))
        return got[0] if got else None

    def events(self, run_id):
        return self.rows("SELECT * FROM orchestrator_events WHERE run_id=? ORDER BY event_id", (run_id,))

    def steps(self, run_id):
        return self.rows("SELECT * FROM orchestrator_steps WHERE run_id=? ORDER BY step_id", (run_id,))

    def runs(self, env, ws, limit=20):
        """The latest runs on the stage and Workspace, newest first, each with its last event and its end event (None while unfinished)."""
        out = []
        for r in self.rows("SELECT * FROM orchestrator_runs WHERE environment=? AND workspace_key=? ORDER BY run_at DESC, run_id DESC LIMIT ?", (env, ws, limit)):
            ev = self.events(r["run_id"])
            r["last_event"] = ev[-1] if ev else None
            r["ended"] = next((e for e in reversed(ev) if e["event"] == "run_ended"), None)
            out.append(r)
        return out

    def chain(self, run_id):
        """The run and every run it resumes, oldest last."""
        out, seen = [], set()
        while run_id and run_id not in seen:
            seen.add(run_id)
            out.append(run_id)
            r = self.run(run_id)
            run_id = r["resumed_from_run_id"] if r else None
        return out


def unfinished_run(ledger, env, ws):
    """The latest run on the stage and Workspace with no run_ended event, with `last_at` (its last event) and `stale` (that event is STALE_HOURS old), or None."""
    for r in ledger.runs(env, ws, 50):
        if r["ended"] is None:
            last = (r["last_event"] or {}).get("at") or r["run_at"]
            t = _parse(last)
            r["last_at"] = last
            r["stale_at"] = (t + timedelta(hours=STALE_HOURS)).strftime("%Y-%m-%dT%H:%M:%SZ") if t else None
            r["stale"] = bool(t) and datetime.now(timezone.utc) - t >= timedelta(hours=STALE_HOURS)
            return r
    return None


def end_run(ledger, run_id, status, name="", initials="", detail=""):
    """Add the run_ended event of an unfinished run (status stale or ended_by_person). Nothing else is touched."""
    if status not in ("stale", "ended_by_person"):
        raise OrchestratorError("An unfinished run can only be ended as stale or by a person.")
    ledger.event(run_id, "run_ended", status=status, actor_name=name or None, actor_initials=initials or None, detail=detail or None)


# ------------------------------------------------------------------ the tables, their order and their state (schema and ID map only)
def tables_in_order(conn, base_id):
    """The in-scope tables of the base in the saved load order (tables without one last, by name): [{table_id, name, airtable_name, scope}]."""
    try:
        tables = tl.table_choices(conn, base_id)
    except tl.LoadError as e:
        raise OrchestratorError(e.message, e.status)
    seq = {r[0]: r[1] for r in conn.execute("SELECT table_id, load_order_sequence FROM dependency_matrix")}
    return sorted(tables, key=lambda t: (seq.get(t["table_id"]) is None, seq.get(t["table_id"]) or 0, t["name"].lower(), t["table_id"]))


def all_table_names(conn, base_id):
    return {r[0]: r[1] for r in conn.execute("SELECT table_id, table_name FROM airtable_tables WHERE base_id=?", (base_id,))}


def link_fields_of(conn, base_id, table_ids):
    """{table ID: [link field dicts]} as the links pass sees them (not abandoned, not merged, not pointing at a table set out of scope), from the schema."""
    gone = set(sc.out_decisions(conn, base_id))
    out = {}
    for t in table_ids:
        try:
            out[t] = [f for f in el.link_fields(em.load_schema(conn, base_id, t)) if f["linked_table_id"] not in gone]
        except em.EmergencyError:
            out[t] = []
    return out


def out_of_scope(conn, base_id, order, names):
    """(scoped, rows): `scoped` {field ID: info} of every field that is out of scope by proxy (scopecascade.py); `rows` the ones of the in-scope tables in `order` that no person
    abandoned and no consolidation group merged into another field (those keep their own rule, as in emergency.run_table), in load order then by field name, each with its origin
    decisions (who set the table out, when and why). Schema and table_scope only."""
    cat = em.formula_catalog(conn, base_id)
    scoped = cat.out_of_scope
    skip = {fid for fid, d in cat.f.items() if d["abandoned"]} | em.merged_field_ids(conn, base_id)
    rows = []
    for t in order:
        for i in sc.of_table(scoped, t, skip=skip):
            rows.append(dict(i, table_name=names.get(t, i["table_name"])))
    return scoped, rows


def proxy_part(scoped, table_id):
    """The fingerprint part for one table's out-of-scope-by-proxy fields (field IDs and origin table IDs only)."""
    return _sha(json.dumps(sc.table_hash_parts(scoped, table_id)))


def states(conn, base_id, env, ws, order):
    return el.table_states(conn, base_id, env, ws, order)


# ------------------------------------------------------------------ the input fingerprint
def _count(conn, sql, args):
    return conn.execute(sql, args).fetchone()[0] or 0


def _rt_exists(conn, base_id, table_id, env, ws):
    return 1 if conn.execute("SELECT 1 FROM load_id_map WHERE system='planning' AND kind='record_type' AND status='created' AND workfront_id IS NOT NULL AND environment=? AND workspace_key=? "
                             "AND base_id=? AND table_id=?", (env, ws, base_id, table_id)).fetchone() else 0


def _mapped(conn, base_id, table_id, env, ws):
    return _count(conn, "SELECT COUNT(*) FROM source_records s JOIN record_pass_markers m ON m.source_record_uid=s.source_record_uid AND m.pass='records' AND m.environment=? AND m.workspace_key=? "
                        "WHERE s.base_id=? AND s.table_id=?", (env, ws, base_id, table_id))


def extract_hash(extract_dir, base_id, table_id):
    """SHA-256 of the saved record file's bytes, or 'none' when there is none. The file name and its content are never stored: only this hash."""
    if not (re.match(r"^[A-Za-z0-9_-]+$", base_id or "") and re.match(r"^[A-Za-z0-9_-]+$", table_id or "")):
        return "none"
    path = os.path.join(extract_dir, base_id, table_id + ".json")
    if not os.path.isfile(path):
        return "none"
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fingerprint(conn, base_id, table_id, action, env, ws, extract_dir, in_scope, links, ledger, proxy=None):
    """(fingerprint, parts): parts is {component name: hash or count}, sorted by name; the fingerprint is the SHA-256 of the parts as sorted JSON. `in_scope` is the set of in-scope
    table IDs, `links` the table's link fields (links pass only), `proxy` the hash of the table's fields that are out of scope by proxy (proxy_part; None leaves the part out)."""
    p = {"records_registered": _count(conn, "SELECT COUNT(*) FROM source_records WHERE base_id=? AND table_id=?", (base_id, table_id)),
         "extract_sha256": extract_hash(extract_dir, base_id, table_id),
         "records_in_planning": _mapped(conn, base_id, table_id, env, ws),
         "record_type": _rt_exists(conn, base_id, table_id, env, ws),
         "retry_request": ledger.latest_retry(env, ws, table_id, action)}
    have = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    rows = conn.execute("SELECT f.field_id, f.data_type, f.updated_at, %s FROM airtable_fields f %s WHERE f.base_id=? AND f.table_id=? ORDER BY f.field_id" % (
        "n.planning_name, n.planning_name_status, n.target_type, n.abandoned" if "field_names" in have else "NULL, NULL, NULL, NULL",
        "LEFT JOIN field_names n ON n.airtable_field_id=f.field_id" if "field_names" in have else ""), (base_id, table_id)).fetchall()
    p["fields"] = _sha(json.dumps([[r[0], r[1], r[3], r[4], r[5], r[6]] for r in rows]))
    p["schema_ingested"] = _sha(str(max([r[2] or "" for r in rows] or [""])))
    scope = conn.execute("SELECT decision FROM table_scope WHERE base_id=? AND table_id=?", (base_id, table_id)).fetchone()
    target = conn.execute("SELECT target FROM table_targets WHERE table_id=?", (table_id,)).fetchone()
    p["scope"] = _sha(json.dumps([scope[0] if scope else None, target[0] if target else None]))
    if proxy is not None:
        p["out_of_scope_by_proxy"] = proxy
    if action == "run_links":
        dirs = el._directions(conn)
        made = {r[0] for r in conn.execute("SELECT airtable_field_id FROM load_id_map WHERE system='planning' AND kind='field' AND status='created' AND workfront_id IS NOT NULL AND environment=? "
                                           "AND workspace_key=? AND base_id=? AND table_id=?", (env, ws, base_id, table_id))}
        p["reference_fields_made"] = len([f for f in links if f["field_id"] in made])
        for f in links:
            k, tgt = "link:" + f["field_id"], f["linked_table_id"]
            p[k + ":direction"] = "unknown" if dirs is None or f["field_id"] not in dirs else ("decided" if dirs[f["field_id"]] else "undecided")
            p[k + ":target_record_type"] = _rt_exists(conn, base_id, tgt, env, ws)
            p[k + ":target_records"] = _mapped(conn, base_id, tgt, env, ws)
            p[k + ":target_in_scope"] = 1 if tgt in in_scope else 0
    if action == "run_table":
        # Context, not an input: what the OTHER tables of the base have in Planning. A formula held back for another table's fields can be built once this grows, so a waiting
        # step is tried again when it does. It is stored with the step but left out of the hash, so it never makes failure memory rerun a needs_decision, data or structural step.
        p[CTX + "planning_items_elsewhere"] = _count(conn, "SELECT COUNT(*) FROM load_id_map WHERE system='planning' AND status='created' AND workfront_id IS NOT NULL AND environment=? "
                                                           "AND workspace_key=? AND base_id=? AND table_id IS NOT NULL AND table_id!=?", (env, ws, base_id, table_id))
    parts = dict(sorted(p.items()))
    return _sha(json.dumps({k: v for k, v in parts.items() if not k.startswith(CTX)}, sort_keys=True)), parts


def context_changed(old_parts_json, new_parts):
    """True when a context part (CTX) differs between a step's recorded parts and now."""
    old = json.loads(old_parts_json or "{}")
    return any(old.get(k) != v for k, v in new_parts.items() if k.startswith(CTX)) or any(k.startswith(CTX) and k not in new_parts for k in old)


def what_changed(old, new, field_names, table_names):
    """Plain sentences for the components that differ between two parts dicts (names and IDs only). field_names: {link field ID: name}; table_names: {link field ID:
    (target table name, target table ID)}, or a bare name when the ID is not known."""
    plain = {"records_registered": "the number of registered records changed", "extract_sha256": "the saved record file changed",
             "records_in_planning": "the records this tool has in Planning changed (for example after a flush)", "record_type": "the record type appeared or was forgotten",
             "retry_request": "a person asked to try this step again", "fields": "the field names, types or abandon decisions changed", "schema_ingested": "the schema was ingested again",
             "scope": "the scope or target decision changed", "reference_fields_made": "the reference fields this tool made changed",
             CTX + "planning_items_elsewhere": "other tables of the base gained record types or fields in Planning",
             "out_of_scope_by_proxy": "the fields that are out of scope by proxy changed (another table's scope decision changed)"}
    out = []
    for k in sorted((set(old) | set(new)) - {RETRY_MARK}):             # the mark is the log's own note, not an input
        a, b = old.get(k), new.get(k)
        if a == b:
            continue
        if k in plain:
            out.append(plain[k])
            continue
        m = re.match(r"^link:([^:]+):(\w+)$", k)
        if not m:
            out.append("%s changed" % k)
            continue
        fid, what = m.groups()
        fname = nr.ref(field_names.get(fid, fid), fid)
        if what == "direction":
            out.append("the direction of pair %s was %s" % (fname, "decided" if b == "decided" else "changed"))
        else:
            t = table_names.get(fid, fid)
            tgt = nr.ref(*t) if isinstance(t, tuple) else nr.ref(t)
            out.append({"target_record_type": "target table %s %s a record type in Planning" % (tgt, "now has" if b else "no longer has"),
                        "target_records": "target table %s now has %s record(s) in Planning (was %s)" % (tgt, b, a),
                        "target_in_scope": "target table %s is %s in scope" % (tgt, "now" if b else "no longer")}.get(what, "%s changed for %s" % (what, fname)))
    return out


# ------------------------------------------------------------------ classification (deterministic, from the step's result)
_HTTP = re.compile(r"HTTP (\d{3})")
_CODE = re.compile(r"\"(?:code|errorCode)\"\s*:\s*\"([A-Za-z0-9_.-]{1,60})\"")


def codes_of(text):
    """The HTTP status and Planning error codes found in an error text, as short code strings (sorted, distinct). The rest of the text is dropped."""
    t = str(text or "")
    return sorted(set(["HTTP %s" % s for s in _HTTP.findall(t)] + _CODE.findall(t) + (["FIELD_DISPLAY_NAME_NOT_UNIQUE"] if "FIELD_DISPLAY_NAME_NOT_UNIQUE" in t else [])))


def error_class(text, context, status=None):
    """(class, fix key) for one error. `context` is what the call was doing: create (a record type or field), write (records or links) or read. A 409 is judged by context
    (owner, 28 November 2026): on a create it is a name clash a person must resolve (an earlier interrupted try is adopted by the runner before it gets here); on a write or read it
    is a write conflict, tried again. A refusal with no error code (and no HTTP status) is unknown, not transient (owner, 3 December 2026): nothing says repeating it can help."""
    t = str(text or "")
    if status is None:
        m = _HTTP.search(t)
        status = int(m.group(1)) if m else None
    if "FIELD_DISPLAY_NAME_NOT_UNIQUE" in t or "an item with this name exists" in t or (status == 409 and context == "create"):
        return "needs_decision", "name_clash"
    if status is None and NO_CODE in t:
        return "unknown", "no_code"
    if status is None:
        return "transient", "transient"                       # nothing came back (a dropped connection, a timeout)
    if status == 409 or status == 429 or status >= 500:
        return "transient", "transient"
    if status in (401, 403):
        return "needs_decision", "access"
    if status == 404:
        return "structural", "not_found"
    if 400 <= status < 500:
        return "data", "data"
    return "transient", "transient"


def step_class(cls):
    """The class a STEP or table carries for a cause's class. The log's outcome_class (migration 031) has no 'unknown', and an unknown refusal needs a person to look, so a step is
    stored as needs_decision; its causes and detail still say unknown."""
    return "needs_decision" if cls == "unknown" else cls


def worst(classes):
    for c in SEVERITY:
        if c in classes:
            return c
    return "done"


def _verdict(causes, progress, cancelled):
    """The step's class from its causes [{class, text, fix, codes}]: cancelled first, then the most severe; waiting with progress made is partial."""
    if cancelled:
        return "cancelled"
    cls = step_class(worst({c["class"] for c in causes}))
    if cls == "waiting" and progress:
        return "partial"
    return cls


def _cause(cls, text, fix, codes=()):
    return {"class": cls, "text": text, "fix": fix, "codes": sorted(set(codes))}


def classify_table(res):
    """(class, causes) for a run_table result. Field and table names, counts and codes only."""
    causes = []
    rt = res.get("record_type") or {}
    if rt.get("outcome") == "failed":
        c, fx = error_class(rt.get("error"), "create")
        causes.append(_cause(c, "the record type could not be created", fx, codes_of(rt.get("error"))))
    prep = res.get("prepare") or {}
    if prep.get("error"):
        c, fx = error_class(prep["error"], "create")
        causes.append(_cause(c, "the preparatory step (AirtableRecordId as the primary field) did not finish", fx, codes_of(prep["error"])))
    for f in res.get("fields") or []:
        if f.get("outcome") == "failed":
            err = f.get("attempt2_error") or f.get("attempt1_error") or ""
            c, fx = error_class(err, "create") if err else ("structural", "unknown")
            causes.append(_cause(c, "field %s was refused" % nr.ref(f["field_name"], f.get("field_id")), fx, codes_of(err)))
        if f.get("waiting_for"):
            waits = [tuple(p) for p in f.get("waiting_for_tables") or []] or [(n, None) for n in f["waiting_for"]]
            causes.append(_cause("waiting", "formula %s waits for %s" % (nr.ref(f["field_name"], f.get("field_id")), nr.refs(waits)), "waiting"))
    r = res.get("records") or {}
    by = {}
    for x in r.get("failures") or []:
        c, fx = error_class(x.get("reason"), "write")
        e = by.setdefault((c, fx), {"n": 0, "codes": set()})
        e["n"] += 1
        e["codes"] |= set(codes_of(x.get("reason")))
    for (c, fx), e in sorted(by.items()):
        causes.append(_cause(c, "%d record(s) were refused" % e["n"], fx, e["codes"]))
    if (r.get("failed") or 0) > sum(e["n"] for e in by.values()):              # more failures than the listed 200
        causes.append(_cause(worst({k[0] for k in by}) if by else "transient", "%d record(s) failed in all" % r["failed"], "unknown"))
    for n in res.get("notes") or []:
        if n.startswith("The records could not be loaded"):
            causes.append(_cause("transient", "the records could not be loaded (the record map refused them)", "transient"))
    progress = bool(r.get("loaded")) or rt.get("outcome") in ("created", "adopted") or any(f.get("attempt1") == "created" or f.get("attempt2") == "created" for f in res.get("fields") or [])
    return _verdict(causes, progress, res.get("cancelled")), causes


def classify_links(res, in_scope, table_names):
    """(class, causes) for a run_links result. `in_scope` is the set of in-scope table IDs."""
    causes = []
    for row in res.get("reference_fields") or []:
        st, tgt = row.get("status"), row.get("target_table_id")
        link = nr.ref(row["field_name"], row.get("field_id"))
        target = nr.ref(table_names.get(tgt, tgt), tgt)
        if st == "blocked":
            p = row.get("pair")
            pair = " (pair: %s in %s)" % (nr.ref(p["field_name"], p["field_id"]), nr.ref(p["table_name"], p["table_id"])) if p else ""
            causes.append(_cause("needs_decision", "the direction of link %s%s is not decided" % (link, pair), "direction"))
        elif st == "waiting":
            if tgt not in in_scope:
                causes.append(_cause("structural", "link %s points at %s, which is out of scope" % (link, target), "out_of_scope"))
            else:
                causes.append(_cause("waiting", "link %s waits for the record type of %s" % (link, target), "waiting"))
        elif st == "failed":
            reason = row.get("reason") or ""
            if "reference fields, the most Planning allows" in reason:
                causes.append(_cause("structural", "link %s: the record type already has %d reference fields, the most Planning allows" % (link, pl.MAX_REFERENCE), "ref_cap"))
            else:
                c, fx = error_class(reason, "create")
                causes.append(_cause(c, "the reference field of link %s was refused" % link, fx, codes_of(reason)))
    by = {}
    for x in res.get("failures") or []:
        reason = x.get("reason") or ""
        if "links, the most Planning allows" in reason:
            c, fx, what = "structural", "too_many_links", "hold more than %d links in one field (provisional limit)" % el.CONNECTION_CAP
        elif "no Planning ID in the map" in reason:
            c, fx, what = "waiting", "phase_a", "are not in Planning yet themselves"
        elif "not in the saved file" in reason:
            c, fx, what = "data", "extract", "are not in the saved record file"
        else:
            (c, fx), what = error_class(reason, "write"), "were refused"
        e = by.setdefault((c, fx, what), {"n": 0, "codes": set(), "fields": {}})
        e["n"] += 1
        e["codes"] |= set(codes_of(reason))
        for f in x.get("fields") or []:
            e["fields"][f["field_id"]] = f["field_name"]
    for (c, fx, what), e in sorted(by.items()):
        fields = sorted(e["fields"].items(), key=lambda kv: (kv[1].lower(), kv[0]))
        setting = " while setting %s" % nr.refs((n, i) for i, n in fields) if fields and what == "were refused" else (" in %s" % nr.refs((n, i) for i, n in fields) if fields else "")
        causes.append(_cause(c, "%d record(s) %s%s" % (e["n"], what, setting), fx, e["codes"]))
    cnt = res.get("counts") or {}
    if cnt.get("links_waiting") and not any(c["class"] == "waiting" for c in causes):
        causes.append(_cause("waiting", waiting_text(cnt["links_waiting"], res.get("waiting_by_field") or []), "waiting"))
    progress = bool(cnt.get("links_set") or cnt.get("reference_created"))
    return _verdict(causes, progress, res.get("cancelled")), causes


# Why the links of one field wait, from the status of its reference field in the links pass (emergency_links: blocked, waiting, failed, or set and waiting for records).
WAIT_WHY = {"blocked": "its pair direction is not decided", "waiting": "the record type of %s is not in Planning yet", "failed": "its reference field was refused"}


def waiting_text(total, by_field):
    """'6852 link(s) wait: 6800 in [Joinlist] (fld…) (its reference field was refused), 52 in [Owner] (fld…) (records of [Customers] (tbl…) are not in Planning yet)'.
    Without a split by field (an older result), the plain total."""
    if not by_field:
        return "%d link(s) wait for records that are not in Planning yet" % total
    parts = []
    for f in by_field:
        target = nr.ref(f["target_table_name"], f["target_table_id"])
        why = WAIT_WHY.get(f["status"], "records of %s are not in Planning yet")
        parts.append("%d in %s (%s)" % (f["links"], nr.ref(f["field_name"], f["field_id"]), why % target if "%s" in why else why))
    return "%d link(s) wait: %s" % (total, ", ".join(parts))


def beside_refusal(action, cls, causes, res):
    """True when a step whose class failure memory would skip ALSO had a transient failure, which only another try can clear. Without this, one refused field (data, needs_decision
    or structural) would keep the table's other links unset or its other records unloaded. A Go step is NOT tried again by this rule when trying again could do harm: a record had
    no usable answer and so may exist already (it would be created twice), the record type itself failed, or something clashed by name (a second try may adopt the item that holds
    the name, loadrun.run_plan)."""
    if cls not in MEMORY_CLASSES or not any(c["class"] == "transient" for c in causes):
        return False
    if action != "run_table":
        return True
    res = res or {}
    return not ((res.get("records") or {}).get("may_exist") or (res.get("record_type") or {}).get("outcome") == "failed" or any(c["fix"] == "name_clash" for c in causes))


def retries_beside(row):
    """True when a step row of the log carries the mark of beside_refusal: it is tried again and never skipped."""
    return bool(row) and row["outcome_class"] in MEMORY_CLASSES and bool(json.loads(row["fingerprint_parts_json"] or "{}").get(RETRY_MARK))


def classify_exception(e, action):
    """(class, causes) for a step that raised. A links step on a table whose record type is not in Planning yet waits for its own Phase A."""
    if isinstance(e, em.EmergencyError):
        if action == "run_links" and e.status == 409:
            return "waiting", [_cause("waiting", "the table's own record type is not in Planning yet", "phase_a")]
        if e.status == 404:
            return "structural", [_cause("structural", "the table is not in the database for this base", "unknown")]
        return "structural", [_cause("structural", "the step refused to start", "unknown")]
    if isinstance(e, wh.HttpError):
        c, fx = error_class(str(e), "read", e.status)
        return c, [_cause(c, "a Workfront call failed", fx, codes_of(str(e)) or (["HTTP %s" % e.status] if e.status else []))]
    return "transient", [_cause("transient", "an unexpected error stopped the step (%s)" % type(e).__name__, "transient")]


def detail_of(causes):
    return _clip("; ".join("%s: %s%s" % (c["class"], c["text"], nr.codes(c["codes"])) for c in causes)) or None


# ------------------------------------------------------------------ the progress meter (two bars on the page: the current phase, and the whole run as known so far)
class Meter(object):
    """How far the run is, in WORK UNITS: one per step, plus the records the step still has to handle (records to load in phase A, records whose links to set in phase B),
    counted from the database when the phase starts. A step's units fill in while it runs, from the progress the loader already reports (records sent, link batches sent).
    The GOAL is the work known so far: at the start of each round it is what is done plus that round's phase A and an estimate of its phase B (the tables with links that are
    not done), and at the start of phase B the estimate is replaced by the real count. Later rounds are not known in advance, so the goal can grow when one starts.
    The time left is an estimate from this run's own pace (elapsed time per unit done). Read from another thread through snapshot(); counts only, never a value."""
    MIN_PACE_SECONDS = 10                         # no time estimate before the run has gone this long
    MIN_PACE_SHARE = 0.02                         # ... or before this share of the goal is done

    def __init__(self, clock, round_cap):
        self.clock, self.t0, self.round_cap = clock, clock(), round_cap
        self.round, self.phase, self.ended = 0, None, False
        self.goal_total = self.goal_done = 0
        self.phase_total = self.phase_done = self.phase_tables = self.phase_tables_done = 0
        self.cur_weight = self.partial = 0

    def start_round(self, rnd, remaining):
        self.round = rnd
        self.goal_total = self.goal_done + remaining

    def start_phase(self, phase, weights, b_estimate=0):
        """weights: {table ID: units} of the tables this phase visits. b_estimate: the units still expected in phase B of this round (phase A only)."""
        self.phase, self.phase_total, self.phase_done = phase, sum(weights.values()), 0
        self.phase_tables, self.phase_tables_done = len(weights), 0
        self.goal_total = self.goal_done + self.phase_total + b_estimate

    def begin_step(self, weight):
        self.cur_weight, self.partial = weight, 0

    def tick(self, p):
        """Progress reported inside a step: records sent (phase A) or link batches sent (phase B)."""
        room = max(0, self.cur_weight - 1)
        if p.get("phase") == "records" and isinstance(p.get("done"), int):
            self.partial = min(room, p["done"])
        elif p.get("phase") == "links" and isinstance(p.get("done"), int) and p.get("total"):
            self.partial = min(room, room * p["done"] // p["total"])

    def end_step(self):
        self.phase_done += self.cur_weight
        self.goal_done += self.cur_weight
        self.phase_tables_done += 1
        self.cur_weight = self.partial = 0

    def finish(self):
        self.ended = True
        self.goal_total = self.goal_done

    def snapshot(self):
        pct = lambda d, t: 100.0 if t <= 0 else round(min(100.0, 100.0 * d / t), 1)
        phase_done, goal_done = self.phase_done + self.partial, self.goal_done + self.partial
        elapsed = self.clock() - self.t0
        eta = None
        if goal_done > 0 and elapsed >= self.MIN_PACE_SECONDS and goal_done >= self.MIN_PACE_SHARE * max(1, self.goal_total) and not self.ended:
            eta = round(elapsed / goal_done * max(0, self.goal_total - goal_done))
        return {"round": self.round, "round_cap": self.round_cap, "phase": self.phase, "phase_pct": pct(phase_done, self.phase_total), "goal_pct": pct(goal_done, self.goal_total),
                "phase_records_done": max(0, phase_done - self.phase_tables_done), "phase_records_total": max(0, self.phase_total - self.phase_tables),
                "phase_tables_done": self.phase_tables_done, "phase_tables_total": self.phase_tables, "goal_units_done": goal_done, "goal_units_total": self.goal_total,
                "eta_seconds": eta, "elapsed_seconds": round(elapsed, 1)}


# ------------------------------------------------------------------ one run
def round_one(ledger, env, ws, table_id, action, state, fp_now, prior=None):
    """Whether round 1 visits a step: ("visit" | "unchanged" | "done", the last row). A step already done with the same inputs is not repeated ("unchanged"); a step of a table that
    is done is visited only when its last outcome asks for another try, or was a failure the memory judges (it skips the step while its inputs are unchanged, or runs it when they
    changed). `fp_now` is a callable (the fingerprint is computed only when needed). Plan and Go use this same rule."""
    last = ledger.last_row(env, ws, table_id, action, run_ids=prior or None)
    if last and last["outcome_class"] == "done" and last["fingerprint"] == fp_now():
        return "unchanged", last
    if state == "done" and not (last and last["outcome_class"] in RETRY_CLASSES + MEMORY_CLASSES):
        return "done", last
    return "visit", last


class Run(object):
    """One Go or Resume. `ctx` is a tableload.Ctx (stage, Workspace, env); `tr` the Planning transport. `run_table` and `run_links` default to Git-R-Done's own functions; `after_step`
    (action, result) may write the Git-R-Done reports and return their file names (kept in this run's result only, never in the log)."""
    def __init__(self, conn, base_id, ctx, tr, extract_dir, actor_name, actor_initials, ledger=None, ignore_memory=False, resume_of=None, progress=None, should_stop=None,
                 run_table=em.run_table, run_links=el.run_links, after_step=None, clock=time.monotonic, round_cap=ROUND_CAP, batch=None):
        check_stage(ctx.stage)
        if not (str(actor_name or "").strip() and str(actor_initials or "").strip()):
            raise OrchestratorError("Enter your name and initials before running: they are recorded with the run.")
        self.conn, self.base, self.ctx, self.tr, self.extract = conn, base_id, ctx, tr, extract_dir
        self.env, self.ws = ctx.stage, ctx.ws or ""
        self.actor = (str(actor_name).strip()[:80], str(actor_initials).strip()[:10])
        self.ledger = ledger or Ledger(conn)
        self.ignore_memory, self.resume_of = bool(ignore_memory), resume_of
        self.progress = progress or (lambda p: None)
        self.stop = should_stop or (lambda: False)
        self.run_table, self.run_links, self.after_step, self.clock = run_table, run_links, after_step, clock
        self.round_cap, self.batch = round_cap, batch
        self.tables = tables_in_order(conn, base_id)
        self.order = [t["table_id"] for t in self.tables]
        self.in_scope = set(self.order)
        self.names = all_table_names(conn, base_id)
        self.links = link_fields_of(conn, base_id, self.order)
        self.scoped, self.out_rows = out_of_scope(conn, base_id, self.order, self.names)
        self.field_names = {f["field_id"]: f["field_name"] for fs in self.links.values() for f in fs}
        self.link_target_names = {f["field_id"]: (self.names.get(f["linked_table_id"], f["linked_table_id"]), f["linked_table_id"]) for fs in self.links.values() for f in fs}
        self.run_id = None
        self.steps, self.timings, self.files = [], [], {}
        self.meter = Meter(clock, round_cap)
        self.prior = []                         # Resume: the runs this one continues (round 1 then looks at their steps only)
        self.done_before = {}                   # (table, action) -> the run that finished it with the same inputs: not repeated in round 1

    # ---- helpers
    def _fp(self, table_id, action):
        return fingerprint(self.conn, self.base, table_id, action, self.env, self.ws, self.extract, self.in_scope, self.links.get(table_id, []), self.ledger,
                           proxy_part(self.scoped, table_id))

    def _base_records(self, table_id):
        """The records the table has: registered from its saved file, else what the Stage 1 profile counted."""
        reg = _count(self.conn, "SELECT COUNT(*) FROM source_records WHERE base_id=? AND table_id=?", (self.base, table_id))
        return reg or _count(self.conn, "SELECT MAX(row_count) FROM airtable_fields WHERE base_id=? AND table_id=?", (self.base, table_id))

    def weight(self, table_id, action):
        """The work units of one step: 1, plus the records still to load (phase A) or whose links are still to set (phase B)."""
        if action == "run_table":
            done = _mapped(self.conn, self.base, table_id, self.env, self.ws)
        else:
            done = _count(self.conn, "SELECT COUNT(*) FROM source_records s JOIN record_pass_markers m ON m.source_record_uid=s.source_record_uid AND m.pass='links' AND m.environment=? "
                                     "AND m.workspace_key=? WHERE s.base_id=? AND s.table_id=?", (self.env, self.ws, self.base, table_id))
        return 1 + max(0, self._base_records(table_id) - done)

    def footprint(self):
        """What this tool has recorded for the base in the stage and Workspace, as counts: Planning items created (record types, fields, reference fields, formulas), records
        loaded, records whose links are all set. A round made progress only when one of these grew, or a table became done; a step that only repeats work changes none of them."""
        items = _count(self.conn, "SELECT COUNT(*) FROM load_id_map WHERE system='planning' AND status='created' AND workfront_id IS NOT NULL AND environment=? AND workspace_key=? "
                                  "AND base_id=?", (self.env, self.ws, self.base))
        marks = {r[0]: r[1] for r in self.conn.execute("SELECT m.pass, COUNT(*) FROM record_pass_markers m JOIN source_records s ON s.source_record_uid=m.source_record_uid "
                                                       "WHERE s.base_id=? AND m.environment=? AND m.workspace_key=? GROUP BY m.pass", (self.base, self.env, self.ws))}
        return {"planning_items": items, "records_loaded": marks.get("records", 0), "records_linked": marks.get("links", 0)}

    def _states(self):
        return states(self.conn, self.base, self.env, self.ws, self.order)

    def _bypass(self, table_id, action, fp):
        """The ledger row that makes this step skip (needs_decision, data or structural with the same fingerprint), or None. With Ignore failure memory only rows of THIS run count,
        so every step runs once."""
        if self.ignore_memory:
            last = self.ledger.last_row(self.env, self.ws, table_id, action, run_ids=[self.run_id])
        else:
            last = self.ledger.last_row(self.env, self.ws, table_id, action)
        if last and last["outcome_class"] in MEMORY_CLASSES and last["fingerprint"] == fp and not retries_beside(last):
            return last
        return None

    def _row(self, rnd, table_id, action, started, secs, cls, fp, parts, calls=None, counts=None, codes=(), detail=None, because=None):
        c = counts or {}
        entries = calls.entries if calls else []
        failed = sum(1 for e in entries if not (e.get("status") and 200 <= e["status"] < 300))
        return {"run_id": self.run_id, "base_id": self.base, "environment": self.env, "workspace_key": self.ws, "round": rnd, "phase": PHASE_OF[action], "table_id": table_id,
                "action": action, "started_at": started, "finished_at": utc_now(), "seconds": round(secs, 3), "outcome_class": cls, "fingerprint": fp,
                "fingerprint_parts_json": json.dumps(parts, sort_keys=True), "calls": len(entries), "calls_failed": failed, "records_done": c.get("records_done", 0),
                "records_waiting": c.get("records_waiting", 0), "records_failed": c.get("records_failed", 0), "links_set": c.get("links_set", 0), "links_waiting": c.get("links_waiting", 0),
                "references_created": c.get("references_created", 0), "error_codes": ", ".join(sorted(set(codes))) or None, "detail": detail, "skipped_because_run_id": because}

    def _record(self, row, causes, changed=None, extra=None):
        row["step_id"] = self.ledger.step(dict(row))
        view = dict(row, table_name=self.names.get(row["table_id"], row["table_id"]), causes=causes, changed=changed or [])
        view.update(extra or {})
        self.steps.append(view)
        return view

    # ---- one step
    def step(self, rnd, table_id, action):
        fp, parts = self._fp(table_id, action)
        started, t0 = utc_now(), self.clock()
        prev = self.ledger.last_row(self.env, self.ws, table_id, action)
        changed = what_changed(json.loads(prev["fingerprint_parts_json"]), parts, self.field_names, self.link_target_names) if prev and prev["fingerprint"] != fp else []
        hit = self._bypass(table_id, action, fp)
        if hit:
            row = self._row(rnd, table_id, action, started, self.clock() - t0, "skipped", fp, parts, detail="same inputs as the failed run %s (%s)" % (hit["run_id"], hit["outcome_class"]),
                            because=hit["run_id"])
            return self._record(row, [_cause(hit["outcome_class"], "skipped: same inputs as the failed run %s" % hit["run_id"], "unknown")],
                                extra={"skipped_class": hit["outcome_class"], "skipped_detail": hit["detail"]})
        self.progress({"round": rnd, "phase": PHASE_OF[action], "table_id": table_id, "table": self.names.get(table_id, table_id), "action": action, "steps_done": len(self.steps)})
        if parts["extract_sha256"] == "none":
            causes = [_cause("needs_decision", "there is no saved record file for this table (Run everything makes no Airtable call)", "extract")]
            return self._record(self._row(rnd, table_id, action, started, self.clock() - t0, "needs_decision", fp, parts, detail=detail_of(causes)), causes, changed)
        calls = em.CallLog()
        self.tr.http.recorder = calls
        counts, codes, res = {}, [], None
        try:
            if action == "run_table":
                res = self.run_table(self.conn, self.base, table_id, self.ctx, self.tr, self.extract, calls, fetch_doc=None, should_stop=self.stop, batch=self.batch,
                                     progress=lambda p: (self.meter.tick(p), self.progress(dict(p, round=rnd, phase="A", table=self.names.get(table_id, table_id), steps_done=len(self.steps)))))
                cls, causes = classify_table(res)
                r = res.get("records") or {}
                counts = {"records_done": r.get("loaded") or 0, "records_failed": r.get("failed") or 0}
            else:
                res = self.run_links(self.conn, self.base, table_id, self.ctx, self.tr, self.extract, calls, send=True, should_stop=self.stop, batch=self.batch,
                                     progress=lambda p: (self.meter.tick(p), self.progress(dict(p, round=rnd, phase="B", table=self.names.get(table_id, table_id), steps_done=len(self.steps)))))
                cls, causes = classify_links(res, self.in_scope, self.names)
                k = res.get("counts") or {}
                counts = {"records_done": (k.get("records_complete") or 0) + (k.get("records_no_links") or 0), "records_waiting": (k.get("records_partial") or 0) + (k.get("records_waiting") or 0),
                          "records_failed": k.get("records_failed") or 0, "links_set": k.get("links_set") or 0, "links_waiting": k.get("links_waiting") or 0,
                          "references_created": k.get("reference_created") or 0}
        except Exception as e:                                     # a failing step never stops the run
            cls, causes = classify_exception(e, action)
        for c in causes:
            codes += c["codes"]
        files = None
        if res is not None and self.after_step:
            try:
                files = self.after_step(action, res)
            except Exception:
                files = None
        if files:
            self.files.setdefault(table_id, {})[action] = files
        fp, parts = self._fp(table_id, action)                      # the inputs as they stand when the step ends: its own output (records loaded) is not a change next time
        if beside_refusal(action, cls, causes, res):
            parts[RETRY_MARK] = 1                                   # a context part: stored, not hashed
        row = self._row(rnd, table_id, action, started, self.clock() - t0, cls, fp, parts, calls, counts, codes, detail_of(causes))
        return self._record(row, causes, changed, extra={"files": files or []})

    # ---- selection
    def _last_in(self, run_ids, table_id, action):
        return self.ledger.last_row(self.env, self.ws, table_id, action, run_ids=run_ids)

    def candidates(self, rnd, action, st):
        """The tables to visit for this action in this round, in the order to take them."""
        again = {t for t, s in st.items() if s["state"] == "again"}
        order = el.visit_order(self.order, again, {t: s["waits_on"] for t, s in st.items()}) if rnd > 1 else list(self.order)
        out = []
        for t in order:
            if action == "run_links" and not self.links.get(t):
                continue
            if rnd == 1:
                verdict, last = round_one(self.ledger, self.env, self.ws, t, action, st[t]["state"], lambda: self._fp(t, action)[0], self.prior)
                if verdict == "unchanged":
                    self.done_before[(t, action)] = last["run_id"]
                if verdict == "visit":
                    out.append(t)
            else:
                last = self._last_in([self.run_id], t, action)
                if last is None:
                    continue
                fp, parts = self._fp(t, action)
                changed = last["fingerprint"] != fp
                if last["outcome_class"] in ("transient", "cancelled") or retries_beside(last):
                    out.append(t)                       # Planning was busy (even beside something refused) or the step was stopped: always tried again
                elif last["outcome_class"] in ("waiting", "partial"):
                    # Tried again only when something it waits on changed (a target table's records, a direction, its own records, another table's fields). Sending a
                    # partial record's links again with nothing new would set no new link, and would look like progress.
                    if changed or context_changed(last["fingerprint_parts_json"], parts):
                        out.append(t)
                elif changed:
                    out.append(t)
        return out

    # ---- the whole run
    def start(self):
        started = utc_now()
        self.run_id = self.ledger.new_run_id(started)
        if self.resume_of:
            self.prior = self.ledger.chain(self.resume_of)
            r = self.ledger.run(self.resume_of)
            if not r or r["environment"] != self.env or r["workspace_key"] != self.ws:
                raise OrchestratorError("There is no run %s to resume on this stage and Workspace." % self.resume_of, 404)
        self.started_at, self.t0 = started, self.clock()
        self.ledger.start_run({"run_id": self.run_id, "run_at": started, "base_id": self.base, "environment": self.env, "workspace_key": self.ws, "resumed_from_run_id": self.resume_of,
                               "round_cap": self.round_cap, "ignore_memory": 1 if self.ignore_memory else 0, "actor_name": self.actor[0], "actor_initials": self.actor[1]})
        return self.run_id

    def go(self):
        """Run the rounds. Returns the result (see result())."""
        if self.run_id is None:
            self.start()
        status, rounds, error = None, 0, None
        try:
            for rnd in range(1, self.round_cap + 1):
                if self.stop():
                    status = "cancelled"
                    break
                rounds = rnd
                r0 = self.clock()
                self.ledger.event(self.run_id, "round_started", round=rnd)
                before = self._states()
                done_before = {t for t, s in before.items() if s["state"] == "done"}
                foot0 = self.footprint()
                first = self.candidates(rnd, "run_table", before)
                b_guess = sum(self.weight(t, "run_links") for t in self.order if self.links.get(t) and (before[t]["state"] != "done" or t in first))
                self.meter.start_round(rnd, 0)
                for action in ACTIONS:
                    phase = PHASE_OF[action]
                    p0 = self.clock()
                    self.ledger.event(self.run_id, "phase_started", round=rnd, phase=phase)
                    st = before if action == "run_table" else self._states()
                    visit = first if action == "run_table" else self.candidates(rnd, action, st)
                    weights = {t: self.weight(t, action) for t in visit}
                    self.meter.start_phase(phase, weights, b_guess if action == "run_table" else 0)
                    for t in visit:
                        if self.stop():
                            break
                        self.meter.begin_step(weights[t])
                        v = self.step(rnd, t, action)
                        self.meter.end_step()
                    secs = self.clock() - p0
                    self.ledger.event(self.run_id, "phase_finished", round=rnd, phase=phase, seconds=round(secs, 3))
                    self.timings.append({"round": rnd, "phase": phase, "seconds": round(secs, 3)})
                after = self._states()
                newly = {t for t, s in after.items() if s["state"] == "done"} - done_before
                foot1 = self.footprint()
                grew = sorted(k for k in foot1 if foot1[k] > foot0[k])
                progress = bool(grew) or bool(newly)
                secs = self.clock() - r0
                self.ledger.event(self.run_id, "round_finished", round=rnd, seconds=round(secs, 3), progress=1 if progress else 0)
                self.timings.append({"round": rnd, "phase": None, "seconds": round(secs, 3), "progress": progress, "grew": grew, "newly_done": len(newly)})
                if self.stop() or any(s["outcome_class"] == "cancelled" for s in self.steps if s["round"] == rnd):
                    status = "cancelled"
                    break
                if all(s["state"] == "done" for s in after.values()):
                    status = "converged"
                    break
                if not progress:
                    status = "stopped_no_progress"
                    break
            if status is None:
                status = "round_cap"
        except Exception as e:                                   # the run itself failed (the database, a bug): the end event says so
            status, error = "failed", "%s: %s" % (type(e).__name__, lr.scrub(e, 200))
        total = self.clock() - self.t0
        self.meter.finish()
        final = self._states_safe()
        done = sum(1 for s in final.values() if s["state"] == "done")
        self.status, self.rounds, self.total = status, rounds, round(total, 3)
        self.ledger.event(self.run_id, "run_ended", status=status, seconds=round(total, 3), rounds_run=rounds, tables_done=done, tables_not_done=len(final) - done,
                          steps_run=sum(1 for s in self.steps if s["outcome_class"] != "skipped"), steps_skipped=sum(1 for s in self.steps if s["outcome_class"] == "skipped"), detail=error)
        return self.result(final, error)

    def _states_safe(self):
        try:
            return self._states()
        except Exception:
            return {t: {"state": "new", "reasons": [], "waits_on": []} for t in self.order}

    def result(self, final, error=None):
        """What the page and the report show. Names, IDs, counts, classes, codes and durations only."""
        tables = table_summary(self, final)
        self.uncounted = number_the_blocking(self, tables)
        attach_offers(self, tables)
        return {"run_id": self.run_id, "base_id": self.base, "stage": self.env, "workspace_id": self.ws, "status": self.status, "error": error, "rounds_run": self.rounds,
                "round_cap": self.round_cap, "started_at": self.started_at, "finished_at": utc_now(), "total_seconds": self.total, "ignore_memory": self.ignore_memory,
                "resumed_from": self.resume_of, "actor_name": self.actor[0], "actor_initials": self.actor[1], "persistent": self.ledger.persistent,
                "memory_note": None if self.ledger.persistent else Ledger.note_memory, "steps": self.steps, "timings": self.timings,
                "time_to_converge": time_to_converge(self.steps, self.timings),
                "tables": tables, "waits": self.waits, "held_back": held_back(self.conn, self.base, self.order, self.names), "out_of_scope": self.out_rows,
                "unchanged": [{"table_id": t, "table_name": self.names.get(t, t), "action": a, "run_id": r} for (t, a), r in sorted(self.done_before.items())],
                "uncounted_links": [{"table_id": t, "table_name": self.names.get(t, t)} for t in self.uncounted],
                "known_good": known_good(self.ledger, self.env, self.ws, self.names), "files": self.files}


def attach_offers(run, tables):
    """Add to each table of table_summary `abandon`: the fields its causes name and whether a person may abandon each (abandonoffer.py). Nothing is abandoned here."""
    try:
        found = ao.offers(run.conn, run.base, tables, run.run_id)
    except Exception:                                        # an extra on the result: a failure here never loses the result of the run
        found = {}
    for t in tables:
        t["abandon"] = found.get(t["table_id"], [])


def time_to_converge(steps, timings):
    """Seconds from the start of the run to the end of the last round that made progress (None when no round did)."""
    total, last = 0.0, None
    for t in timings:
        if t["phase"] is None:
            total += t["seconds"]
            if t.get("progress"):
                last = total
    return round(last, 3) if last is not None else None


def table_summary(run, final):
    """Per table, in load order: {table_id, table_name, state, class, causes, fix, reasons}. A table's class is the most severe of the last outcome of each of its steps in this run."""
    out = []
    for t in run.order:
        mine = [s for s in run.steps if s["table_id"] == t]
        last = {}
        for s in mine:
            last[s["action"]] = s
        causes, classes = [], set()
        for a in ACTIONS:
            s = last.get(a)
            if not s and a == "run_links" and not run.links.get(t):
                continue                    # no link field is left to handle (the last one was abandoned, say), so an earlier links failure no longer stands
            if not s:                       # not visited in this run: its last outcome in the log still counts (a refused field stays listed)
                old = run.ledger.last_row(run.env, run.ws, t, a)
                if old and old["outcome_class"] in MEMORY_CLASSES:
                    classes.add(old["outcome_class"])
                    causes.append(_cause(old["outcome_class"], "%s, last run %s: %s" % (a, old["run_id"], old["detail"] or ""), "unknown"))
                continue
            cls = s.get("skipped_class") if s["outcome_class"] == "skipped" else s["outcome_class"]
            classes.add(cls)
            if s["outcome_class"] == "skipped":
                causes.append(_cause(cls, "%s skipped: same inputs as the failed run %s (%s)" % (a, s["skipped_because_run_id"], s.get("skipped_detail") or ""), "unknown"))
            else:
                causes += s["causes"]
        st = final.get(t, {"state": "new", "reasons": []})
        bad = classes - {"done", "cancelled"}
        if st["state"] == "done" and not (bad & set(MEMORY_CLASSES)):
            cls = "done"
        else:
            cls = worst(bad) if bad else ("cancelled" if "cancelled" in classes else ("done" if st["state"] == "done" else "waiting"))
        top = next((c for c in causes if step_class(c["class"]) == cls), None)
        key = _fix_key(top, cls)
        out.append({"table_id": t, "table_name": run.names.get(t, t), "state": st["state"], "class": cls, "reasons": st["reasons"], "causes": causes if cls != "done" else [],
                    "fix_key": key})
    return out


def refused_records(run, table_id):
    """The records Planning did not take in the table's latest load (this run's, else the log's; a skipped step keeps the earlier one), never more than are still not loaded."""
    last = run.ledger.last_row(run.env, run.ws, table_id, "run_table")
    if not last or not last["records_failed"]:
        return 0
    registered = _count(run.conn, "SELECT COUNT(*) FROM source_records WHERE base_id=? AND table_id=?", (run.base, table_id))
    return min(last["records_failed"], max(0, registered - _mapped(run.conn, run.base, table_id, run.env, run.ws)))


def records_all_loaded(run, table_id):
    """True when the table has registered records and every one is in Planning: a link still waiting on it points to a record that is not among them."""
    registered = _count(run.conn, "SELECT COUNT(*) FROM source_records WHERE base_id=? AND table_id=?", (run.base, table_id))
    return bool(registered) and _mapped(run.conn, run.base, table_id, run.env, run.ws) >= registered


# What fixes links that wait on a table whose registered records are all in Planning.
NOT_AMONG = "not among the records loaded from it: save its records again in Stage 1, then run it on Git-R-Done."


def records_fix_key(run, table_id):
    """The fix that gets the table's RECORDS into Planning, which is what other tables' links wait for (a problem with the table's own links does not hold them up)."""
    if extract_hash(run.extract, run.base, table_id) == "none":
        return "extract"
    mine = [s for s in run.steps if s["table_id"] == table_id and s["action"] == "run_table" and s["outcome_class"] != "skipped"]
    if mine and mine[-1]["causes"]:
        cls = worst({c["class"] for c in mine[-1]["causes"]})
        return _fix_key(next(c for c in mine[-1]["causes"] if c["class"] == cls), step_class(cls))
    last = run.ledger.last_row(run.env, run.ws, table_id, "run_table")
    cls = last["outcome_class"] if last else None
    return "waiting" if cls in (None, "done", "cancelled") else CLASS_FIX.get(cls, "unknown")


def number_the_blocking(run, tables):
    """Add to each table of table_summary: refused (records), links_waiting_on (links in other tables waiting on its records), records_needed (the different records of it they wait
    for), fix (the sentence naming the table to fix first), fix_table_id, fix_link, and for the repair diagram own_key and unblock_key (fix keys: the table's own, and the one that
    gets the waited-for records in). Keeps the links waiting per pair of tables in run.waits. Returns the tables whose links could not be counted (no readable saved file)."""
    needed = {}
    try:
        waits, unread = bk.waiting_links(run.conn, run.base, run.env, run.ws, run.links, run.extract, needed=needed)
        refused = {t["table_id"]: refused_records(run, t["table_id"]) for t in tables}
    except Exception:                                        # the numbers are an extra: a failure here never loses the result of the run
        waits, unread, refused, needed = {}, sorted(t for t in run.links if run.links[t]), {}, {}
    run.waits = [{"table_id": s, "target_table_id": t, "links": n} for s in sorted(waits) for t, n in sorted(waits[s].items())]
    on = bk.by_target(waits)
    by_id = {t["table_id"]: t for t in tables}
    name_of = lambda t: run.names.get(t, t)
    named = lambda t: nr.ref(name_of(t), t)
    done = {t["table_id"] for t in tables if t["class"] == "done"}
    loaded = done | {t for t in on if records_all_loaded(run, t)} | {t["table_id"] for t in tables if records_all_loaded(run, t["table_id"])}
    stops = loaded | {t["table_id"] for t in tables if refused.get(t["table_id"]) or t["fix_key"] != "waiting"}
    for t in tables:
        tid, own = t["table_id"], t.pop("fix_key")
        t.update(refused=refused.get(tid, 0), links_waiting_on=on.get(tid, 0), records_needed=needed.get(tid, 0), fix=None, fix_link=None, fix_table_id=None, own_key=own, unblock_key=None)
        if t["links_waiting_on"]:
            t["unblock_key"] = "extract" if tid in loaded else records_fix_key(run, tid)
        if tid in done:
            continue
        path = bk.chain(tid, waits, stops, name_of) if own == "waiting" and not t["refused"] else []
        if path:
            first, direct = path[-1], path[0]
            why = "%d link(s) of this table wait on records of %s" % (waits[tid][direct], named(direct))
            if first != direct:
                why += ", and following what that table waits on leads here"
            if first in loaded:
                key = "extract"
                text = "%s. The records waited for are %s" % (why, NOT_AMONG)
            else:
                key = records_fix_key(run, first) if first in by_id else "unknown"
                text = "%s. %s" % (why, FIX[key])
            text = "Fix %s first: %s" % (named(first), text)
        else:
            first = tid
            key = records_fix_key(run, tid) if t["refused"] or (t["links_waiting_on"] and tid not in loaded) else own
            if key == "waiting" and tid in loaded:                    # nothing of its own left to load: say what its waiting links need
                key = "extract"
            text = "Fix %s first. %s" % (named(tid), FIX[key])
            if key != own and own not in ("waiting", "unknown"):
                text += " Then, in the same table: %s" % FIX[own]
            if t["links_waiting_on"] and tid in loaded:
                text += " Links of other tables wait on records that are %s" % NOT_AMONG
            t["own_key"] = key if own == "waiting" else own
        t.update(fix=text, fix_table_id=first, fix_link=fix_link(key, first))
    return unread


def not_done_order(tables):
    """The tables not done, the one most links wait on first; then by class (needs decision first), then by name."""
    rank = {c: i for i, c in enumerate(SEVERITY + ("cancelled",))}
    return sorted([t for t in tables if t["class"] != "done"], key=lambda t: (-t["links_waiting_on"], rank.get(t["class"], len(rank)), t["table_name"].lower(), t["table_id"]))


def _fix_key(top, cls):
    if cls == "done":
        return None
    key = top["fix"] if top else "unknown"
    if key == "unknown":
        key = CLASS_FIX.get(cls, "unknown")
    return key


def fix_link(key, table_id):
    """{"href", "label"} of the page where the fix `key` is made, or None when it has no page. The table ID is URL-encoded; it is an ID, never a record value."""
    if key not in FIX_LINK:
        return None
    path, label = FIX_LINK[key]
    return {"href": path.replace("{table_id}", urllib.parse.quote(table_id or "", safe="")), "label": label}


def held_back(conn, base_id, order, names):
    """The fields a person creates in Planning by hand once the links are set (lookup, rollup, count, formula through a link), per table. Schema only."""
    cat = em.formula_catalog(conn, base_id)
    out = []
    for t in order:
        for fid, h in sorted(em.link_holds(cat, t).items(), key=lambda kv: (cat.f[kv[0]]["field_name"].lower(), kv[0])):
            out.append({"table_id": t, "table_name": names.get(t, t), "field_id": fid, "field_name": cat.f[fid]["field_name"], "kind": h.get("kind"),
                        "through": h.get("link_field_name"), "target_table_name": h.get("target_table_name")})
    return out


def known_good(ledger, env, ws, names):
    """The known-good sequence, derived from orchestrator_steps each time: per table, the actions that reached done (with the run, round and phase of the LAST done) and the actions
    that never ran to done because they were always skipped or failed for good. Sorted by the round and phase they finished in, then by name."""
    rows = ledger.rows("SELECT table_id, action, run_id, round, phase, outcome_class, step_id FROM orchestrator_steps WHERE environment=? AND workspace_key=? ORDER BY step_id", (env, ws))
    by = {}
    for r in rows:
        e = by.setdefault((r["table_id"], r["action"]), {"done": None, "classes": set()})
        e["classes"].add(r["outcome_class"])
        if r["outcome_class"] == "done":
            e["done"] = r
    good, never = [], []
    for (t, a), e in by.items():
        if e["done"]:
            good.append({"table_id": t, "table_name": names.get(t, t), "action": a, "run_id": e["done"]["run_id"], "round": e["done"]["round"], "phase": e["done"]["phase"]})
        elif e["classes"] <= set(MEMORY_CLASSES) | {"skipped"}:
            never.append({"table_id": t, "table_name": names.get(t, t), "action": a, "classes": sorted(e["classes"])})
    good.sort(key=lambda x: (x["round"], x["phase"], x["table_name"].lower(), x["table_id"], x["action"]))
    never.sort(key=lambda x: (x["table_name"].lower(), x["table_id"], x["action"]))
    return {"sequence": good, "always_skipped": never}


# ------------------------------------------------------------------ Plan (a dry run: sends nothing, writes nothing)
def plan(conn, base_id, stage, ws, extract_dir, ignore_memory=False, ledger=None):
    """Every step round 1 would run, in order, and every step it would skip with the reason; the tables by state; the known-good sequence. No Workfront call, no ledger row."""
    check_stage(stage)
    ledger = ledger or Ledger(conn)
    tables = tables_in_order(conn, base_id)
    order = [t["table_id"] for t in tables]
    names = all_table_names(conn, base_id)
    links = link_fields_of(conn, base_id, order)
    scoped, out_rows = out_of_scope(conn, base_id, order, names)
    st = states(conn, base_id, stage, ws, order)
    in_scope = set(order)
    steps = []
    for action in ACTIONS:
        for t in order:
            if action == "run_links" and not links.get(t):
                continue
            fp, parts = fingerprint(conn, base_id, t, action, stage, ws, extract_dir, in_scope, links.get(t, []), ledger, proxy_part(scoped, t))
            verdict, _l = round_one(ledger, stage, ws, t, action, st[t]["state"], lambda: fp)
            if verdict != "visit":
                continue
            last = ledger.last_row(stage, ws, t, action)
            item = {"table_id": t, "table_name": names.get(t, t), "action": action, "phase": PHASE_OF[action], "run": True, "reason": None, "changed": []}
            if last and last["fingerprint"] != fp:
                item["changed"] = what_changed(json.loads(last["fingerprint_parts_json"]), parts, {f["field_id"]: f["field_name"] for f in links.get(t, [])},
                                               {f["field_id"]: (names.get(f["linked_table_id"], f["linked_table_id"]), f["linked_table_id"]) for f in links.get(t, [])})
            if retries_beside(last) and parts["extract_sha256"] != "none":
                item["reason"] = "runs again: run %s also had a transient failure beside what was refused" % last["run_id"]
            elif not ignore_memory and last and last["outcome_class"] in MEMORY_CLASSES and last["fingerprint"] == fp:
                item.update(run=False, reason="same inputs as the failed run %s (%s: %s)" % (last["run_id"], last["outcome_class"], last["detail"] or ""))
            elif parts["extract_sha256"] == "none":
                item.update(run=False, reason="no saved record file: " + FIX["extract"])
            steps.append(item)
    return {"stage": stage, "workspace_id": ws, "round_cap": ROUND_CAP, "steps": steps, "persistent": ledger.persistent, "memory_note": None if ledger.persistent else Ledger.note_memory,
            "tables": [{"table_id": t, "table_name": names.get(t, t), "state": st[t]["state"], "reasons": st[t]["reasons"], "link_fields": len(links.get(t, []))} for t in order],
            "known_good": known_good(ledger, stage, ws, names) if ledger.persistent else {"sequence": [], "always_skipped": []},
            "held_back": held_back(conn, base_id, order, names), "out_of_scope": out_rows}
