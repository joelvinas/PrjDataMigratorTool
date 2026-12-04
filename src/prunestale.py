#!/usr/bin/env python3
"""Prune stale fields: find the Planning fields this tool created that the current scope rules would never create, and delete ONLY the ones the owner approves. Standard library only.

Why: the out-of-scope-by-proxy rule (scopecascade.py) arrived after some record types were already built. Git-R-Done reuses a record type and only adds missing fields, so a field
that is now out of scope by proxy stays in Planning, uses a slot (30 reference fields per record type) and clutters the schema. This is the scalpel; Flush records and Reset table
are the sledgehammers. See docs/PRUNE_STALE_FIELDS_SPEC.md.

Three parts, each a separate, deliberate step of the owner:
    audit       read-only. One read of each mapped record type (its primary field) and its field list (paged); everything else from the database. A field is a CANDIDATE only if
                (1) its table's record type is in this tool's map, (2) the field itself is in this tool's map (load_id_map, temp ID P-F-<Airtable field ID>), (3) its Airtable field is
                out of scope by proxy NOW (scopecascade, through emergency.formula_catalog: the only direct cause is a signed 'out' decision in table_scope), and (4) it is not the
                record type's primary field, not a Planning system field and not AirtableRecordId (the Git-R-Done key, temp ID P-K-<table>). Everything else is listed read-only:
                fields this tool did not create (unrecognized), fields in the map that are excluded another way (abandoned, merged, held back because their value comes through a
                link), fields in the map that Planning no longer lists, and the record types of tables that are themselves out of scope ("record type remains, owner decision").
    sign off    the owner's decision per candidate (delete or keep; keep needs a reason), checked here, and a fingerprint over the audit AND the decisions.
    run         re-audits first and refuses (refused_stale) when the fingerprint differs, so nothing is deleted on a stale approval. Then DELETE /v2/fields/{id}, one field at a
                time in sorted order, never retried; each outcome is one ledger row, written with the removal of the field's own rows from load_id_map in ONE transaction (the
                owner's decision of 30 November 2026: load_id_map cannot say 'pruned', and a row pointing at a deleted field would make the links pass or Go use it; the ledger is
                the history). Then one re-read of the record types confirms the deleted fields are gone and reports anything else that disappeared (PROVISIONAL: whether deleting a
                reference field also removes its counterpart on the linked record type is not verified).

The ledger is migration 032 (prune_runs, prune_events, prune_items; an action log, no row is ever changed). Without it the audit and review work and the run is refused: a deletion
without a ledger row is not allowed. Production is refused (ALLOWED_STAGES).

Rules kept (CLAUDE.md): no record value is read (the audit reads field lists only); the ledger, results and report hold table and field names, IDs, types, counts, decisions with who
and why, outcomes and error CODES, never Planning's error message (it can echo a value), a token or a header. Every Workfront call goes through planningtransport over workfronthttp.
Deterministic: tables by name then ID, fields by name then ID, fingerprints over sorted JSON.
"""
import hashlib
import json
from datetime import datetime, timezone

import emergency as em
import namedrefs as nr
import scopecascade as sc

ALLOWED_STAGES = ("dev", "uat")              # production is refused until its version is built; add it here then
PRODUCTION_REFUSED = "Prune stale fields does not run on the production stage: the production version is not built yet. Choose dev or uat."
LEDGER_TABLES = ("prune_runs", "prune_events", "prune_items")
LEDGER_MISSING = ("The prune ledger (migration 032: prune_runs, prune_events, prune_items) is not in this database, so Run prune is disabled: a field is never deleted without a "
                  "ledger row. The audit and the review still work. Apply sql/migration_032_add_prune_ledger.sql to enable it.")
SYSTEM_TYPES = frozenset({"created-at", "updated-at", "created-by", "updated-by"})       # fields Planning fills itself; never candidates
DECISIONS, LEVELS = ("delete", "keep"), ("table", "field")
TEXT_MAX = 1000
RATIONALE_CODES = ("CASCADE_EXCLUSION", "DIRECT_EXCLUSION", "TABLE_EXCLUSION")
REF_TYPE = "table_scope"


class PruneError(Exception):
    """A plain-language reason a step cannot go on. Never holds a secret or a record value."""
    def __init__(self, message, status=400):
        super(PruneError, self).__init__(message)
        self.message, self.status = message, status


def utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def new_run_id(now=None):
    """P<UTC start as yyyymmddThhmmssZ>."""
    return "P" + (now or utc_now()).replace("-", "").replace(":", "")


def free_run_id(conn, taken=(), now=None):
    """A run ID no ledger row and no ID in `taken` uses: P<UTC time>, then -2, -3 ... when two audits start in the same second."""
    rid = new_run_id(now)
    used = set(taken)
    if ledger_ready(conn):
        used |= {r[0] for r in conn.execute("SELECT run_id FROM prune_runs WHERE run_id=? OR run_id LIKE ?", (rid, rid + "-%"))}
    out, n = rid, 1
    while out in used:
        n += 1
        out = "%s-%d" % (rid, n)
    return out


def check_stage(stage):
    if stage == "production":
        raise PruneError(PRODUCTION_REFUSED)
    if stage not in ALLOWED_STAGES:
        raise PruneError("Prune stale fields runs on these stages only: %s." % ", ".join(ALLOWED_STAGES))


def ledger_ready(conn):
    have = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    return all(t in have for t in LEDGER_TABLES)


def _sha(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode("utf-8")).hexdigest()


# ------------------------------------------------------------------ what this tool holds for the Workspace (database only)
def field_map(conn, base_id, env, ws):
    """({table_id: record type ID}, {table_id: [map row]}, {table_id: AirtableRecordId field ID}) from load_id_map, created rows of this stage and Workspace only."""
    rts, fields, keys = {}, {}, {}
    for r in conn.execute("SELECT temp_id, kind, table_id, airtable_field_id, workfront_id, name FROM load_id_map WHERE system='planning' AND status='created' AND workfront_id IS NOT NULL "
                          "AND environment=? AND workspace_key=? AND base_id=? AND table_id IS NOT NULL AND kind IN ('record_type', 'field') ORDER BY temp_id", (env, ws or "", base_id)):
        temp, kind, tid, fid, wid = r[0], r[1], r[2], r[3], str(r[4])
        if kind == "record_type" and temp == "P-T-" + tid:
            rts[tid] = wid
        elif kind == "field" and temp == "P-K-" + tid:
            keys[tid] = wid
        elif kind == "field" and temp.startswith("P-F-") and fid:
            fields.setdefault(tid, []).append({"temp_id": temp, "source_field_id": fid, "planning_field_id": wid, "name": r[5] or ""})
    return rts, fields, keys


# ------------------------------------------------------------------ the rationale
def _origin_text(o):
    return sc.decision_text(o)


def rationale(info):
    """(code, default text) for one out-of-scope-by-proxy field: it names the table_scope decision the cascade traces back to (table by name and ID, who, when, why)."""
    ids = info.get("chain_ids") or [None] * len(info["chain"])
    target = nr.ref(info["link_target_table_name"] or "?", info.get("link_target_table_id"))
    src = nr.ref(info["field_name"], info["field_id"])
    calls = "; ".join(_origin_text(o) for o in info["origins"]) or "%s is out of scope" % target
    if info["depth"] == 0:
        return "DIRECT_EXCLUSION", ("Automated decision: excluded by a table-level exclusion; source field %s links to %s, excluded by the table scope decision: %s." % (src, target, calls))
    path = " -> ".join([nr.ref(n, i) for n, i in zip(info["chain"], ids)] + [target])
    return "CASCADE_EXCLUSION", ("Automated decision: excluded by cascading exclusion; source field %s relies on %s, excluded by the table-level exclusion (table scope decision): %s."
                                 % (src, path, calls))


# ------------------------------------------------------------------ the audit (GETs only)
def audit(conn, base_id, env, ws, tr, run_id=None, progress=None):
    """Read-only. Returns {run_id, audited_at, base_id, environment, workspace_id, tables: [...], candidates: [...], unrecognized, other_excluded, map_missing, record_types_remaining,
    read_errors, counts, fingerprint}. `tr` is the Planning transport; only list_fields and get_record_type are called."""
    progress = progress or (lambda p: None)
    rts, fmap, keys = field_map(conn, base_id, env, ws)
    cat = em.formula_catalog(conn, base_id)
    scoped = cat.out_of_scope
    outs = sc.out_decisions(conn, base_id)
    merged = em.merged_field_ids(conn, base_id)
    tname = lambda t: cat.tables.get(t, t)
    out = {"run_id": run_id or free_run_id(conn), "audited_at": None, "base_id": base_id, "environment": env, "workspace_id": ws, "tables": [], "candidates": [], "unrecognized": [],
           "other_excluded": [], "map_missing": [], "record_types_remaining": [], "read_errors": []}
    order = sorted(rts, key=lambda t: (tname(t).lower(), t))
    for n, tid in enumerate(order, 1):
        rt = rts[tid]
        progress({"phase": "audit", "done": n - 1, "total": len(order), "item": tname(tid)})
        if tid in outs:
            o = outs[tid]
            out["record_types_remaining"].append({"table_id": tid, "table_name": tname(tid), "record_type_id": rt, "decided_by": o["decided_by"], "decided_at": o["decided_at"],
                                                  "reason": o["reason"], "note": "record type remains, owner decision: this table is out of scope, and this action prunes fields only"})
            continue
        if tid not in cat.order:
            out["read_errors"].append({"table_id": tid, "table_name": tname(tid), "record_type_id": rt, "error": "the table is no longer in the schema of this base, so it was not checked"})
            continue
        try:
            primary = str((tr.get_record_type(rt) or {}).get("primaryFieldId") or "")
            listing = tr.list_fields(rt)
        except Exception as e:
            code = _code_of(e)
            out["read_errors"].append({"table_id": tid, "table_name": tname(tid), "record_type_id": rt, "error": "the record type could not be read" + nr.codes(code.split(", "))})
            continue
        listing = sorted(listing, key=lambda f: (f["name"].lower(), f["id"]))
        by_id = {f["id"]: f for f in listing}
        mine = {m["planning_field_id"]: m for m in fmap.get(tid, [])}
        key = keys.get(tid)
        row = {"table_id": tid, "table_name": tname(tid), "record_type_id": rt, "fields_listed": len(listing), "candidates": 0, "unrecognized": 0}
        for m in sorted(fmap.get(tid, []), key=lambda m: ((cat.f.get(m["source_field_id"]) or {}).get("field_name", m["name"]).lower(), m["planning_field_id"])):
            fid, pid = m["source_field_id"], m["planning_field_id"]
            f = by_id.get(pid)
            src = cat.f.get(fid) or {}
            base = {"table_id": tid, "table_name": tname(tid), "record_type_id": rt, "source_field_id": fid, "source_field_name": src.get("field_name") or "",
                    "planning_field_id": pid, "field_display_name": (f or {}).get("name") or m["name"], "field_type": (f or {}).get("type") or ""}
            if f is None:
                if fid in scoped:
                    out["map_missing"].append(dict(base, note="in this tool's map but no longer listed in Planning; it is out of scope by proxy, so nothing needs deleting"))
                else:
                    out["map_missing"].append(dict(base, note="in this tool's map but no longer listed in Planning"))
                continue
            why_not = _not_deletable(f, pid, primary, key)
            other = _other_exclusion(src, fid, merged, scoped)
            if fid in scoped and not why_not and not other:
                info = scoped[fid]
                code, text = rationale(info)
                first = info["origins"][0] if info["origins"] else {"table_id": info.get("link_target_table_id") or "", "decided_by": "", "decided_at": ""}
                out["candidates"].append(dict(base, is_reference=f["type"] == "reference", rationale_code=code, rationale_text_default=text, rationale_ref_type=REF_TYPE,
                                              rationale_ref_id=first["table_id"], rationale_ref_all=sorted(o["table_id"] for o in info["origins"]),
                                              origin_decided_by=first.get("decided_by") or "", origin_decided_at=first.get("decided_at") or "",
                                              origins=info["origins"], chain=info["chain"], scope_reason=info["reason"]))
                row["candidates"] += 1
            elif fid in scoped and why_not:
                out["other_excluded"].append(dict(base, note="out of scope by proxy, but %s, so it is never deleted here" % why_not))
            elif other:
                out["other_excluded"].append(dict(base, note=other + "; listed only, not deletable here"))
        holds = em.link_holds(cat, tid)
        listed = {x["planning_field_id"] for x in out["other_excluded"]}
        for m in sorted(fmap.get(tid, []), key=lambda m: m["planning_field_id"]):
            if m["source_field_id"] in holds and m["planning_field_id"] in by_id and m["source_field_id"] not in scoped and m["planning_field_id"] not in listed:
                f = by_id[m["planning_field_id"]]
                out["other_excluded"].append({"table_id": tid, "table_name": tname(tid), "record_type_id": rt, "source_field_id": m["source_field_id"],
                                              "source_field_name": (cat.f.get(m["source_field_id"]) or {}).get("field_name") or "", "planning_field_id": f["id"],
                                              "field_display_name": f["name"], "field_type": f["type"],
                                              "note": "its value comes through a link, so Git-R-Done now holds it back (an older version made it); listed only, not deletable here"})
        for f in listing:
            if f["id"] in mine or f["id"] == key:
                continue
            out["unrecognized"].append({"table_id": tid, "table_name": tname(tid), "record_type_id": rt, "planning_field_id": f["id"], "field_display_name": f["name"], "field_type": f["type"],
                                        "primary": f["id"] == primary, "note": "not created by this tool, not deletable here"})
            row["unrecognized"] += 1
        out["tables"].append(row)
    progress({"phase": "audit", "done": len(order), "total": len(order), "item": ""})
    key_t = lambda x: (x["table_name"].lower(), x["table_id"], x["field_display_name"].lower(), x["planning_field_id"])
    for k in ("candidates", "unrecognized", "other_excluded", "map_missing"):
        out[k].sort(key=key_t)
    out["counts"] = {"tables_checked": len(out["tables"]), "tables_with_candidates": len({c["table_id"] for c in out["candidates"]}), "fields_proposed": len(out["candidates"]),
                     "fields_unrecognized": len(out["unrecognized"]), "other_excluded": len(out["other_excluded"]), "map_missing": len(out["map_missing"]),
                     "record_types_remaining": len(out["record_types_remaining"]), "read_errors": len(out["read_errors"]), "reference_candidates": sum(1 for c in out["candidates"] if c["is_reference"])}
    out["fingerprint"] = audit_fingerprint(out)
    out["audited_at"] = utc_now()
    return out


def _not_deletable(f, pid, primary, key):
    if pid == primary:
        return "it is the record type's primary field"
    if pid == key:
        return "it is AirtableRecordId, the key Git-R-Done loads records by"
    if f.get("type") in SYSTEM_TYPES:
        return "it is a Planning system field (%s)" % f["type"]
    return ""


def _other_exclusion(src, fid, merged, scoped):
    """A reason the field is excluded another way than scope (abandoned, merged): such a field is listed read-only, never a candidate."""
    if src.get("abandoned"):
        return "removed from the import by a person (abandoned)"
    if fid in merged:
        return "merged into another field by a consolidation group"
    return ""


def audit_fingerprint(a):
    """SHA-256 over everything the audit found that a decision depends on: the candidates (table, record type, field IDs, name, type, rationale reference) and the IDs of every
    read-only field and remaining record type, all sorted. Any change in Planning or in the scope decisions between the audit and the run changes it."""
    return _sha({"base": a["base_id"], "env": a["environment"], "ws": a["workspace_id"],
                 "candidates": sorted([c["table_id"], c["record_type_id"], c["source_field_id"], c["planning_field_id"], c["field_display_name"], c["field_type"], c["rationale_code"],
                                       c["rationale_ref_all"]] for c in a["candidates"]),
                 "unrecognized": sorted([u["record_type_id"], u["planning_field_id"]] for u in a["unrecognized"]),
                 "other": sorted([u["record_type_id"], u["planning_field_id"]] for u in a["other_excluded"]),
                 "missing": sorted([u["record_type_id"], u["planning_field_id"]] for u in a["map_missing"]),
                 "remaining": sorted([r["table_id"], r["record_type_id"]] for r in a["record_types_remaining"]),
                 "errors": sorted([r["table_id"], r["record_type_id"]] for r in a["read_errors"])})


def sign_fingerprint(audit_fp, decisions):
    """SHA-256 over the audit fingerprint and the decisions (field ID and delete or keep), sorted."""
    return _sha({"audit": audit_fp, "decisions": sorted([d["planning_field_id"], d["decision"]] for d in decisions)})


def diff(old, new):
    """What changed between two audits, in plain words (names and IDs only), for a refused stale approval."""
    def ids(a, k):
        return {x["planning_field_id"]: x for x in a[k]}
    parts = []
    for k, what in (("candidates", "proposed field"), ("unrecognized", "field not created by this tool"), ("other_excluded", "read-only field"), ("map_missing", "field missing from Planning")):
        o, n = ids(old, k), ids(new, k)
        gone, came = sorted(set(o) - set(n)), sorted(set(n) - set(o))
        if gone:
            parts.append("%d %s(s) no longer found: %s" % (len(gone), what, nr.refs((o[i]["field_display_name"], None) for i in gone)))
        if came:
            parts.append("%d new %s(s): %s" % (len(came), what, nr.refs((n[i]["field_display_name"], None) for i in came)))
        for i in sorted(set(o) & set(n)):
            if (o[i]["field_display_name"], o[i]["field_type"]) != (n[i]["field_display_name"], n[i]["field_type"]):
                parts.append("the field %s changed (now %s, type %s)" % (nr.ref(o[i]["field_display_name"]), nr.ref(n[i]["field_display_name"]), n[i]["field_type"] or "?"))
    o_rt = {r["table_id"] for r in old["record_types_remaining"] + old["read_errors"]}
    n_rt = {r["table_id"] for r in new["record_types_remaining"] + new["read_errors"]}
    if o_rt != n_rt or old["counts"]["tables_checked"] != new["counts"]["tables_checked"]:
        parts.append("the set of record types checked changed (%d before, %d now)" % (old["counts"]["tables_checked"], new["counts"]["tables_checked"]))
    return "; ".join(parts) or "the audit fingerprint changed (the scope decisions or the rationale behind a field changed)"


# ------------------------------------------------------------------ the owner's decisions
def _plain(text, what):
    t = str(text or "").strip()
    if len(t) > TEXT_MAX or any(ord(c) < 32 and c not in "\n\t" for c in t):
        raise PruneError("%s must be plain text of up to %d characters." % (what, TEXT_MAX))
    return t


def check_decisions(audit_result, decisions, clean=lambda t: t):
    """Check the owner's decisions against the audit's candidates and return them normalised and sorted like the candidates. Every candidate needs exactly one decision; a keep needs
    a reason; a blank rationale falls back to the default. `clean` is the secret filter applied to every text the owner typed."""
    cands = {c["planning_field_id"]: c for c in audit_result["candidates"]}
    if not isinstance(decisions, list):
        raise PruneError("The decisions are missing.")
    got = {}
    for d in decisions:
        if not isinstance(d, dict):
            raise PruneError("A decision is not readable.")
        pid = str(d.get("planning_field_id") or "")
        if pid not in cands:
            raise PruneError("A decision names a field the audit did not propose (%s). Run the audit again." % pid[:60])
        if pid in got:
            raise PruneError("A field has two decisions (%s)." % pid[:60])
        dec, lvl = d.get("decision"), d.get("level") or "field"
        if dec not in DECISIONS or lvl not in LEVELS:
            raise PruneError("A decision must be delete or keep, made at table or field level.")
        c = cands[pid]
        final = clean(_plain(d.get("rationale_text_final"), "A rationale")) or c["rationale_text_default"]
        keep = clean(_plain(d.get("keep_reason"), "A reason to keep a field"))
        if dec == "keep" and not keep:
            raise PruneError("Say why you keep %s: a kept field needs a reason." % nr.ref(c["field_display_name"]))
        got[pid] = {"planning_field_id": pid, "decision": dec, "level": lvl, "rationale_text_final": final, "keep_reason": keep if dec == "keep" else ""}
    missing = [cands[p] for p in cands if p not in got]
    if missing:
        raise PruneError("%d proposed field(s) have no decision (%s). Every proposed field needs delete or keep." % (len(missing), nr.refs((m["field_display_name"], None) for m in missing[:10])))
    return [got[c["planning_field_id"]] for c in audit_result["candidates"]]


# ------------------------------------------------------------------ the ledger (migration 032; an action log: rows are only ever added)
def write_audit(conn, a):
    if not ledger_ready(conn):
        return False
    c = a["counts"]
    with conn:
        conn.execute("INSERT INTO prune_runs(run_id, audited_at, base_id, environment, workspace_key, plan_fingerprint, tables_checked, tables_with_candidates, fields_proposed, fields_unrecognized) "
                     "VALUES (?,?,?,?,?,?,?,?,?,?)", (a["run_id"], a["audited_at"], a["base_id"], a["environment"], a["workspace_id"], a["fingerprint"], c["tables_checked"],
                                                      c["tables_with_candidates"], c["fields_proposed"], c["fields_unrecognized"]))
    return True


def _event(conn, run_id, event, **kw):
    cols = ["run_id", "event", "at"] + sorted(kw)
    with conn:
        conn.execute("INSERT INTO prune_events(%s) VALUES (%s)" % (", ".join(cols), ", ".join("?" * len(cols))), [run_id, event, utc_now()] + [kw[k] for k in sorted(kw)])


def events(conn, run_id):
    if not ledger_ready(conn):
        return []
    cur = conn.execute("SELECT * FROM prune_events WHERE run_id=? ORDER BY event_id", (run_id,))
    names = [d[0] for d in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


def already_run(conn, run_id):
    return any(e["event"] in ("run_started", "refused_stale") for e in events(conn, run_id))


ITEM_COLS = ("run_id", "environment", "workspace_key", "table_id", "record_type_id", "source_field_id", "planning_field_id", "field_display_name", "field_type", "decision",
             "decided_by_level", "rationale_code", "rationale_text_default", "rationale_text_final", "rationale_ref_type", "rationale_ref_id", "rationale_ref_all", "origin_decided_by",
             "origin_decided_at", "keep_reason", "outcome", "error_code", "started_at", "finished_at")


def _item_row(run_id, a, c, d, outcome, error_code=None, started=None, finished=None):
    return {"run_id": run_id, "environment": a["environment"], "workspace_key": a["workspace_id"], "table_id": c["table_id"], "record_type_id": c["record_type_id"],
            "source_field_id": c["source_field_id"], "planning_field_id": c["planning_field_id"], "field_display_name": c["field_display_name"], "field_type": c["field_type"],
            "decision": d["decision"], "decided_by_level": d["level"], "rationale_code": c["rationale_code"], "rationale_text_default": c["rationale_text_default"],
            "rationale_text_final": d["rationale_text_final"], "rationale_ref_type": c["rationale_ref_type"], "rationale_ref_id": c["rationale_ref_id"],
            "rationale_ref_all": json.dumps(c["rationale_ref_all"]) if len(c["rationale_ref_all"]) > 1 else None, "origin_decided_by": c["origin_decided_by"] or None,
            "origin_decided_at": c["origin_decided_at"] or None, "keep_reason": d["keep_reason"] or None, "outcome": outcome, "error_code": error_code, "started_at": started, "finished_at": finished}


def _write_item(conn, row, forget=None):
    """Add one ledger row; with `forget` (base_id, env, ws, Airtable field ID) also remove the field's own rows from load_id_map (the field and its select options), in the SAME
    transaction, so the map never points at a deleted field and the ledger always holds the deletion."""
    with conn:
        conn.execute("INSERT INTO prune_items(%s) VALUES (%s)" % (", ".join(ITEM_COLS), ", ".join("?" * len(ITEM_COLS))), [row[k] for k in ITEM_COLS])
        if forget:
            base_id, env, ws, fid = forget
            temp = "P-F-" + fid
            conn.execute("DELETE FROM load_id_map WHERE environment=? AND workspace_key=? AND base_id=? AND kind='option' AND parent_temp_id=?", (env, ws, base_id, temp))
            conn.execute("DELETE FROM load_id_map WHERE environment=? AND workspace_key=? AND base_id=? AND temp_id=?", (env, ws, base_id, temp))


def items(conn, run_id):
    if not ledger_ready(conn):
        return []
    cur = conn.execute("SELECT * FROM prune_items WHERE run_id=? ORDER BY item_id", (run_id,))
    names = [d[0] for d in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


# ------------------------------------------------------------------ the run
def _code_of(e):
    """'HTTP 500, SERVER_ERROR': the HTTP status and Planning's error code from an exception or a refusal; never the message."""
    st = getattr(e, "status", None)
    code = em._error_code(str(e))
    return ", ".join(x for x in (("HTTP %s" % st) if st else "", code) if x)


def _refusal_code(res):
    code = em._error_code(str(res.get("reason") or ""))
    return ", ".join(x for x in (("HTTP %s" % res["status"]) if res.get("status") else "", code) if x) or "no error code"


def run(conn, audit_result, decisions, actor, tr, should_stop=None, progress=None, clean=lambda t: t):
    """Sign off and run. `audit_result` is the audit the owner reviewed, `decisions` their choices (check_decisions), `actor` (name, initials). Writes signed_off, then re-audits:
    a different fingerprint is refused_stale and nothing is deleted. Returns {run_id, status, signed_fingerprint, items, counts, verify, refused, note, cancelled}."""
    stop = should_stop or (lambda: False)
    progress = progress or (lambda p: None)
    a = audit_result
    run_id = a["run_id"]
    check_stage(a["environment"])
    if not ledger_ready(conn):
        raise PruneError(LEDGER_MISSING, 409)
    if not conn.execute("SELECT 1 FROM prune_runs WHERE run_id=?", (run_id,)).fetchone():
        raise PruneError("The audit %s is not in the ledger. Run the audit again." % run_id, 409)
    if already_run(conn, run_id):
        raise PruneError("The audit %s was already used for a run. Run a new audit." % run_id, 409)
    name, initials = actor
    decs = check_decisions(a, decisions, clean)
    signed = sign_fingerprint(a["fingerprint"], decs)
    approve = [d for d in decs if d["decision"] == "delete"]
    keep = [d for d in decs if d["decision"] == "keep"]
    _event(conn, run_id, "signed_off", actor_name=name, actor_initials=initials, plan_fingerprint=signed, fields_approved=len(approve), fields_kept=len(keep))
    res = {"run_id": run_id, "status": None, "signed_fingerprint": signed, "audit_fingerprint": a["fingerprint"], "actor_name": name, "actor_initials": initials,
           "signed_off_at": utc_now(), "items": [], "verify": None, "refused": False, "note": None, "cancelled": False, "finished_at": None,
           "counts": {"approved": len(approve), "kept": len(keep), "deleted": 0, "already_gone": 0, "failed": 0, "cancelled": 0}}

    # ---- the re-audit: nothing is deleted on a stale approval
    progress({"phase": "reaudit", "message": "Checking that nothing changed since the audit"})
    fresh = audit(conn, a["base_id"], a["environment"], a["workspace_id"], tr, run_id=run_id)
    if sign_fingerprint(fresh["fingerprint"], decs) != signed:
        note = diff(a, fresh)
        _event(conn, run_id, "refused_stale", plan_fingerprint=fresh["fingerprint"], note=clean(note)[:TEXT_MAX])
        res.update(status="refused_stale", refused=True, note="Something changed since the audit, so nothing was deleted: %s. Go back to step 1 and run the audit again." % note,
                   finished_at=utc_now())
        return res

    _event(conn, run_id, "run_started")
    try:
        return _run_started(conn, a, decs, approve, keep, res, tr, stop, progress)
    except Exception as e:
        _event(conn, run_id, "run_ended", status="failed", note=("the run stopped unexpectedly" + nr.codes([_code_of(e)]))[:TEXT_MAX],
               fields_deleted=res["counts"]["deleted"] + res["counts"]["already_gone"], fields_failed=res["counts"]["failed"], fields_cancelled=res["counts"]["cancelled"])
        raise


def _run_started(conn, a, decs, approve, keep, res, tr, stop, progress):
    run_id = a["run_id"]
    by_pid = {c["planning_field_id"]: c for c in a["candidates"]}
    for d in keep:
        c = by_pid[d["planning_field_id"]]
        row = _item_row(run_id, a, c, d, "skipped")
        _write_item(conn, row)
        res["items"].append(dict(row, table_name=c["table_name"]))
    todo = [d for d in approve]
    todo.sort(key=lambda d: (by_pid[d["planning_field_id"]]["table_name"].lower(), by_pid[d["planning_field_id"]]["table_id"],
                             by_pid[d["planning_field_id"]]["field_display_name"].lower(), d["planning_field_id"]))
    cnt = res["counts"]
    for n, d in enumerate(todo):
        c = by_pid[d["planning_field_id"]]
        if stop():
            if not res["cancelled"]:
                _event(conn, run_id, "cancel_requested")
            res["cancelled"] = True
            row = _item_row(run_id, a, c, d, "cancelled")
            _write_item(conn, row)
            res["items"].append(dict(row, table_name=c["table_name"]))
            cnt["cancelled"] += 1
            continue
        progress({"phase": "prune", "done": n, "total": len(todo), "table": c["table_name"], "item": c["field_display_name"]})
        started = utc_now()
        try:
            out = tr.delete_field(c["planning_field_id"])
        except Exception as e:
            out = {"deleted": False, "status": getattr(e, "status", None), "reason": str(e)}
        if out.get("deleted"):
            outcome = "already_gone" if out.get("already_gone") else "deleted"
            row = _item_row(run_id, a, c, d, outcome, None, started, utc_now())
            _write_item(conn, row, forget=(a["base_id"], a["environment"], a["workspace_id"], c["source_field_id"]))
            cnt[outcome] += 1
        else:
            row = _item_row(run_id, a, c, d, "failed", _refusal_code(out), started, utc_now())
            _write_item(conn, row)
            cnt["failed"] += 1
        res["items"].append(dict(row, table_name=c["table_name"]))
    progress({"phase": "prune", "done": len(todo), "total": len(todo), "item": ""})

    # ---- one re-read: are the deleted fields gone, and did anything else disappear (a reference field's counterpart: PROVISIONAL, not verified)
    res["verify"] = verify(a, res["items"], tr)
    res["status"] = "cancelled" if res["cancelled"] else ("completed_with_failures" if cnt["failed"] else "completed")
    res["finished_at"] = utc_now()
    _event(conn, run_id, "run_ended", status=res["status"], fields_deleted=cnt["deleted"] + cnt["already_gone"], fields_failed=cnt["failed"], fields_cancelled=cnt["cancelled"])
    return res


def verify(a, rows, tr):
    """Re-read the record types once. {still_present: [...], also_gone: [...], unreadable: [...]}. Every audited record type is re-read when a reference field was deleted (its
    counterpart on the linked record type may go too); otherwise only the affected ones."""
    gone = [r for r in rows if r["outcome"] in ("deleted", "already_gone")]
    any_ref = any(r["field_type"] == "reference" for r in gone)
    affected = {r["record_type_id"] for r in gone}
    tables = [t for t in a["tables"] if any_ref or t["record_type_id"] in affected]
    deleted = {r["planning_field_id"] for r in gone}
    known = {}
    for k in ("candidates", "unrecognized", "other_excluded"):
        for x in a[k]:
            known[x["planning_field_id"]] = x
    out = {"still_present": [], "also_gone": [], "unreadable": [], "checked": len(tables)}
    for t in sorted(tables, key=lambda t: (t["table_name"].lower(), t["table_id"])):
        try:
            now = {f["id"] for f in tr.list_fields(t["record_type_id"])}
        except Exception as e:
            out["unreadable"].append({"table_id": t["table_id"], "table_name": t["table_name"], "error_code": _code_of(e) or "no error code"})
            continue
        for x in sorted(known.values(), key=lambda x: (x["field_display_name"].lower(), x["planning_field_id"])):
            if x["record_type_id"] != t["record_type_id"]:
                continue
            pid = x["planning_field_id"]
            if pid in deleted and pid in now:
                out["still_present"].append({"table_id": t["table_id"], "table_name": t["table_name"], "planning_field_id": pid, "field_display_name": x["field_display_name"]})
            elif pid not in deleted and pid not in now:
                out["also_gone"].append({"table_id": t["table_id"], "table_name": t["table_name"], "planning_field_id": pid, "field_display_name": x["field_display_name"], "field_type": x["field_type"]})
    return out
