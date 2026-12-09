#!/usr/bin/env python3
"""Diagnosing the records the Git-R-Done links pass could not update, one link field at a time. Standard library only.

The links pass sends every link field of a record in one update, so a refusal names the record and the link fields it carried but cannot say which field Planning disliked (for
example a field created as single that holds several links). Two tests, each started by a person and each capped at CAP records:
    field    pick ONE link field; send only that field to up to CAP failed records that hold links in it.
    records  take up to CAP failed records; for each one send every link field on its own, in field name order.

Rules (CLAUDE.md):
  * The record already exists in Planning, so an update can be repeated safely: there is no "may exist" status. An answer that is a server error or no answer is `unknown`.
  * A linked record's Planning ID is read from the record map and the saved record file in memory, sent and forgotten. Results and reports hold field and table names, IDs, counts,
    outcomes, HTTP statuses and error CODES only: never a value, a linked record ID or Planning's message text (it can repeat a value).
  * A record's links pass is marked only when every link field it holds was accepted and none is waiting or left out; otherwise it stays pending and the normal links pass sends it again.
  * Nothing is created or deleted and no field setting is changed. Dev and uat only.

Verified by the owner in Postman (8 December 2026): PATCH /v2/records/{id} with {"data": {field ID: [Planning record IDs]}} sets a reference field (the route `update_record` uses). Still
unverified: whether a plain list replaces or adds to what the field holds.
"""
import os
import re
from html import escape

import namedrefs as nr
import recorddiagnose as dg
import recordload as rl
import recordmap as rm

ALLOWED_STAGES = dg.ALLOWED_STAGES
MODES = ("field", "records")
CAP = 10                                   # records tested by one press of a button
STATUS_TEXT = {"refused": "refused: links not set", "not_in_file": "not in the saved record file", "no_planning_id": "no Planning ID in the map",
               "too_many": "too many links in one field (not sent)", "fixed": "every link field accepted"}
DiagnoseError = dg.DiagnoseError


def check_stage(stage):
    if stage not in ALLOWED_STAGES:
        raise DiagnoseError("Diagnosing failed links runs on dev and uat only.")


# ------------------------------------------------------------------ the list the page shows
def _status(reason):
    r = str(reason or "")
    if r.startswith("the record is not in the saved file"):
        return "not_in_file"
    if r.startswith("the record has no Planning ID"):
        return "no_planning_id"
    if r.startswith("a link field holds more than"):
        return "too_many"
    return "refused"


def failed_list(failures):
    """[{record_id, reason, status, fields: [{field_id, field_name}]}] sorted by Airtable record ID, from the links pass's failures."""
    out = [{"record_id": x["record_id"], "reason": x["reason"], "status": _status(x["reason"]),
            "fields": sorted(({"field_id": f["field_id"], "field_name": f["field_name"]} for f in x.get("fields") or []), key=lambda f: (f["field_name"].lower(), f["field_id"]))}
           for x in failures]
    return sorted(out, key=lambda r: r["record_id"])


def selectable(entry):
    return entry["status"] == "refused"


def field_choices(failures):
    """The link fields the refused records carried: [{field_id, field_name, records}] sorted by name. Planning refuses a record as a whole, so these are the fields that were IN a refused
    update, not fields proven to be at fault."""
    seen = {}
    for x in failures:
        if selectable(x):
            for f in x["fields"]:
                e = seen.setdefault(f["field_id"], {"field_id": f["field_id"], "field_name": f["field_name"], "records": 0})
                e["records"] += 1
    return sorted(seen.values(), key=lambda f: (f["field_name"].lower(), f["field_id"]))


def public(ctxt):
    """What the page may hold: the failed list with its status text, and the choices for the field dropdown."""
    fl = ctxt["failures"]
    return {"records": [dict(r, status_text=STATUS_TEXT[r["status"]], selectable=selectable(r)) for r in fl], "fields": field_choices(fl), "cap": CAP}


# ------------------------------------------------------------------ one update
def _send(tr, planning_record_id, field_planning_id, ids):
    """One field of one record. Returns (outcome 'set' | 'refused' | 'unknown', words, signed_out)."""
    for attempt in (1, 2):
        try:
            tr.update_record(planning_record_id, {field_planning_id: ids})
            return "set", "accepted on the second try (a write conflict first)" if attempt == 2 else "", False
        except Exception as e:
            st, code = dg.error_parts(e)
            if st == 409 and attempt == 1:
                continue
            return ("unknown" if dg.uncertain(st) else "refused"), dg.error_words(st, code), st == 401
    return "unknown", "", False


def _row(ctxt, f, record_id, links=0, waiting=0, outcome="", detail=""):
    return {"record_id": record_id, "field_id": f["field_id"], "field_name": f["field_name"], "target_table_id": f["target_table_id"], "target_table_name": f["target_table_name"],
            "connection": "single" if f["single"] else "multiple", "links": links, "waiting": waiting, "outcome": outcome, "detail": detail}


def _single_note(words, f, links):
    return "refused (%s): %s was created as a single link and this record holds %d links" % (words, nr.ref(f["field_name"], f["field_id"]), links)


def _prepare(conn, ctxt, extract_dir, reader, doc_fallback):
    base, table, stage, ws = ctxt["base_id"], ctxt["table_id"], ctxt["stage"], ctxt["workspace_id"]
    check_stage(stage)
    now = conn.execute("SELECT workfront_id FROM load_id_map WHERE system='planning' AND kind='record_type' AND status='created' AND environment=? AND workspace_key=? AND base_id=? AND table_id=?",
                       (stage, ws, base, table)).fetchone()
    if not now or now[0] != ctxt["record_type"]:
        raise DiagnoseError("The table's record type has changed since the links run (it was reset, or never recorded). Run Set links again first.", 409)
    pend = {r: u for u, r in rm.pending_records(conn, base, table, "links", stage, "planning", ws)}
    try:
        doc = reader(extract_dir, base, table)
    except rl.RecordLoadError as e:
        if doc_fallback is None:
            raise DiagnoseError(str(e), 409)
        doc = doc_fallback(base, table)
    by_id = {r.get("id"): r for r in doc["records"] if isinstance(r, dict)}
    mapped = rl._mapped(conn, stage, ws)
    lookups = {t: rm.uid_map(conn, base, t) for t in sorted({f["target_table_id"] for f in ctxt["fields"]})}
    return pend, by_id, mapped, lookups


def _values(f, rec, lookups, mapped):
    ids, missing = rl.link_values({"field_id": f["field_id"]}, rec, lookups[f["target_table_id"]], mapped, [])
    return ids, missing


def _result(ctxt, mode):
    return {"kind": "link_diagnose", "mode": mode, "base_id": ctxt["base_id"], "table_id": ctxt["table_id"], "table_name": ctxt["table_name"], "stage": ctxt["stage"],
            "workspace_id": ctxt["workspace_id"], "field": None, "rows": [], "records": [], "counts": {}, "summary": "", "message": "", "cancelled": False, "marked": []}


def _counts(rows):
    return {k: sum(1 for r in rows if r["outcome"] == k) for k in ("set", "refused", "unknown", "waiting", "empty", "not tried")}


def _stopped(halted, stop):
    return bool(halted) or stop()


# ------------------------------------------------------------------ test 1: one field on up to CAP records
def test_field(conn, ctxt, field_id, tr, extract_dir, reader=rl.read_extract, doc_fallback=None, should_stop=None, progress=None):
    stop = should_stop or (lambda: False)
    progress = progress or (lambda p: None)
    f = next((x for x in ctxt["fields"] if x["field_id"] == field_id), None)
    if f is None:
        raise DiagnoseError("That link field has no Planning reference field from the last links run.", 409)
    pend, by_id, mapped, lookups = _prepare(conn, ctxt, extract_dir, reader, doc_fallback)
    res = _result(ctxt, "field")
    res["field"] = {"field_id": f["field_id"], "field_name": f["field_name"], "connection": "single" if f["single"] else "multiple", "target_table_id": f["target_table_id"],
                    "target_table_name": f["target_table_name"]}
    cand = [x["record_id"] for x in ctxt["failures"] if selectable(x) and any(c["field_id"] == field_id for c in x["fields"])]
    halted, tested = None, 0
    for rid in sorted(cand):
        if tested >= CAP:
            res["not_tested"] = res.get("not_tested", 0) + 1
            continue
        uid, rec = pend.get(rid), by_id.get(rid)
        pid = mapped.get(uid) if uid else None
        if not (uid and rec and pid):
            continue                                     # already set by another run, or gone: not a test of this field
        ids, missing = _values(f, rec, lookups, mapped)
        if not ids and not missing:
            continue
        tested += 1
        row = _row(ctxt, f, rid, len(ids), missing)
        res["rows"].append(row)
        if not ids:
            row.update(outcome="waiting", detail="the linked record(s) are not in Planning yet, so nothing was sent")
        elif _stopped(halted, stop):
            res["cancelled"] = res["cancelled"] or not halted
            row.update(outcome="not tried", detail=halted or "the run was cancelled")
        else:
            progress({"phase": "diagnose", "done": tested - 1, "total": min(CAP, len(cand)), "item": f["field_name"]})
            out, words, signed_out = _send(tr, pid, f["reference_field_id"], ids)
            row.update(outcome=out, detail=words)
            if out == "refused" and f["single"] and len(ids) > 1:
                row["detail"] = _single_note(words, f, len(ids))
            if signed_out:
                halted = "the sign-in was refused, so nothing further was tried"
    res["counts"] = c = _counts(res["rows"])
    res["records"] = [{"record_id": r["record_id"], "outcome": "refused" if r["outcome"] == "refused" else "open", "marked": False,
                       "note": "this field was refused" if r["outcome"] == "refused" else "this field alone does not mark the record as done"} for r in res["rows"]]
    sent = [r for r in res["rows"] if r["outcome"] in ("set", "refused")]
    many = [r for r in res["rows"] if r["outcome"] == "refused" and r["links"] > 1]
    ref = nr.ref(f["field_name"], f["field_id"])
    res["summary"] = "%s is a %s link field. %d record(s) tested: %d accepted, %d refused%s. Most links sent in one record: %d." % (
        ref, res["field"]["connection"], len(res["rows"]), c["set"], c["refused"], ", %d without an answer" % c["unknown"] if c["unknown"] else "", max([r["links"] for r in sent] or [0]))
    if f["single"] and many:
        res["message"] = "%s refused %d record(s) that hold more than one link, and it was created as a single link: that is the likely cause. It needs to be a multiple link field." % (ref, len(many))
    elif c["refused"] and not c["set"]:
        res["message"] = "%s was refused for every record tested, so this field is the likely cause. Planning's error code is in the table." % ref
    elif c["refused"]:
        res["message"] = "%s was refused for some records and accepted for others: look at the records it was refused for." % ref
    elif c["set"] and not c["unknown"]:
        res["message"] = "%s was accepted for every record tested, so another field of those records is the likely cause. Accepted links stay set; the records are not marked, so the links pass sends them again." % ref
    else:
        res["message"] = "No record could be tested with this field (nothing to send, or no answer from Planning)."
    if res.get("not_tested"):
        res["message"] += " %d more record(s) were not tested (the limit is %d)." % (res["not_tested"], CAP)
    return res


# ------------------------------------------------------------------ test 2: up to CAP records, each one field at a time
def test_records(conn, ctxt, tr, extract_dir, reader=rl.read_extract, doc_fallback=None, should_stop=None, progress=None):
    stop = should_stop or (lambda: False)
    progress = progress or (lambda p: None)
    pend, by_id, mapped, lookups = _prepare(conn, ctxt, extract_dir, reader, doc_fallback)
    res = _result(ctxt, "records")
    ids_all = sorted(x["record_id"] for x in ctxt["failures"] if selectable(x))
    take = ids_all[:CAP]
    res["not_tested"] = max(0, len(ids_all) - len(take))
    fields = sorted(ctxt["fields"], key=lambda f: (f["field_name"].lower(), f["field_id"]))
    halted, done, total = None, 0, len(take) * len(fields)
    for rid in take:
        uid, rec = pend.get(rid), by_id.get(rid)
        pid = mapped.get(uid) if uid else None
        if not (uid and rec and pid):
            res["records"].append({"record_id": rid, "outcome": "skipped", "marked": False, "note": "no longer pending in the links pass, or not in the saved file"})
            done += len(fields)
            continue
        rows, clean = [], True
        for f in fields:
            ids, missing = _values(f, rec, lookups, mapped)
            row = _row(ctxt, f, rid, len(ids), missing)
            rows.append(row)
            res["rows"].append(row)
            done += 1
            if not ids and not missing:
                row.update(outcome="empty", detail="no links in this record")
            elif not ids:
                row.update(outcome="waiting", detail="the linked record(s) are not in Planning yet, so nothing was sent")
                clean = False
            elif _stopped(halted, stop):
                res["cancelled"] = res["cancelled"] or not halted
                row.update(outcome="not tried", detail=halted or "the run was cancelled")
                clean = False
            else:
                progress({"phase": "diagnose", "done": done - 1, "total": total, "item": f["field_name"]})
                out, words, signed_out = _send(tr, pid, f["reference_field_id"], ids)
                row.update(outcome=out, detail=words)
                if out == "refused" and f["single"] and len(ids) > 1:
                    row["detail"] = _single_note(words, f, len(ids))
                if out != "set" or missing:
                    clean = False
                if missing and out == "set":
                    row["detail"] = ("%d linked record(s) are not in Planning yet" % missing) + ("; " + words if words else "")
                if signed_out:
                    halted = "the sign-in was refused, so nothing further was tried"
        # a link field that was left out of the run (blocked, or waiting for its table) and holds values keeps the record open
        if any(isinstance((rec.get("fields") or {}).get(x), list) and (rec.get("fields") or {}).get(x) for x in ctxt.get("inactive_field_ids") or []):
            clean = False
        marked = False
        if clean:
            rm.mark_pass(conn, [uid], "links", ctxt["stage"], "planning", ctxt["workspace_id"])
            marked = True
            res["marked"].append(rid)
        bad = [r for r in rows if r["outcome"] == "refused"]
        res["records"].append({"record_id": rid, "outcome": "fixed" if marked else "refused" if bad else "open", "marked": marked,
                               "note": "every link field was accepted, so the record is marked as done" if marked else "%d link field(s) refused" % len(bad) if bad else "not every link field could be set"})
    res["counts"] = c = _counts(res["rows"])
    refused_fields = sorted({(r["field_name"], r["field_id"]) for r in res["rows"] if r["outcome"] == "refused"}, key=lambda p: (p[0].lower(), p[1]))
    res["summary"] = "%d record(s) tested field by field: %d field update(s) accepted, %d refused%s." % (len(take), c["set"], c["refused"], ", %d without an answer" % c["unknown"] if c["unknown"] else "")
    if refused_fields:
        res["message"] = "Planning refused %s. Accepted links stay set." % nr.refs(refused_fields)
    elif c["set"]:
        res["message"] = "Every link field was accepted on its own. The refusal may come only from fields sent together, or its cause has passed. Records whose fields were all accepted are marked as done."
    else:
        res["message"] = "No link could be sent (nothing to send, waiting for other records, or no answer from Planning)."
    if res["not_tested"]:
        res["message"] += " %d more failed record(s) were not tested (the limit is %d)." % (res["not_tested"], CAP)
    return res


def apply_to_list(ctxt, res):
    """Update the in-memory failed list after a run: a marked record is fixed; a refused one keeps its place with the new reason."""
    by = {x["record_id"]: x for x in ctxt["failures"]}
    for r in res["records"]:
        x = by.get(r["record_id"])
        if x and r["outcome"] == "fixed":
            x.update(status="fixed", reason="every link field was accepted when sent one at a time, and the record is marked as done")


# ------------------------------------------------------------------ the report
def stem(result, started):
    safe = lambda x: re.sub(r"[^A-Za-z0-9_-]", "", x)
    ts = re.sub(r"[^0-9]", "", started)
    return "Git-R-Done-linkdiagnose_%s_%s_%s_%s-%s" % (safe(result["base_id"]), safe(result["table_id"]), result["mode"], ts[:8], ts[8:14])


def report_html(result, css, extra_css, calls=()):
    e = lambda x: escape("" if x is None else str(x), quote=True)
    what = ("one link field, %s, on up to %d failed records" % (result["field"]["field_name"], CAP)) if result["mode"] == "field" else "up to %d failed records, each link field on its own" % CAP
    h = ['<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
         "<title>Git-R-Done failed links diagnosis</title><style>%s%s%s</style></head><body><main>" % (css, extra_css, nr.CSS)]
    h.append("<h1>Git-R-Done: failed links diagnosis</h1>")
    h.append('<p class="meta">Table <strong>%s</strong> (%s) of base %s, Planning Workspace %s (stage %s). Tested: %s. Started %s (UTC) by %s (%s). Field names, IDs, counts, outcomes and error codes only: '
             "no record value and no linked record ID is in this report.</p>" % (e(result["table_name"]), e(result["table_id"]), e(result["base_id"]), e(result["workspace_id"]), e(result["stage"]), e(what),
                                                                               e(result["started_at"]), e(result["actor_name"]), e(result["actor_initials"])))
    h.append('<div class="box">%s<br>%s</div>' % (nr.html(result["summary"]), nr.html(result["message"])))
    if result["rows"]:
        h.append('<h2>Results</h2><div class="tablewin" tabindex="0" role="region" aria-label="Results"><table style="min-width:1000px"><thead><tr><th>Airtable record ID</th><th>Field</th><th>Points to</th>'
                 '<th>Single or multiple</th><th>Links sent</th><th>Outcome</th><th>Detail</th></tr></thead><tbody>')
        for r in result["rows"]:
            h.append('<tr class="o-%s"><td>%s</td><td><strong>%s</strong><br><code>%s</code></td><td>%s</td><td>%s</td><td class="n">%d</td><td>%s</td><td class="wrap">%s</td></tr>'
                     % ("failed" if r["outcome"] == "refused" else "clean" if r["outcome"] == "set" else "skipped", e(r["record_id"]), e(r["field_name"]), e(r["field_id"]), e(r["target_table_name"]),
                        e(r["connection"]), r["links"], e(r["outcome"]), nr.html(r["detail"])))
        h.append("</tbody></table></div>")
    if calls:
        h.append('<h2>Workfront calls</h2><div class="tablewin" tabindex="0" role="region" aria-label="Workfront calls"><table style="min-width:900px"><thead><tr><th>No.</th><th>Time (UTC)</th><th>Endpoint</th>'
                 "<th>HTTP status</th><th>Error code</th></tr></thead><tbody>")
        for c in calls:
            h.append('<tr><td class="n">%d</td><td>%s</td><td><code>%s %s</code></td><td class="n">%s</td><td>%s</td></tr>'
                     % (c["number"], e(c["timestamp"]), e(c["method"]), e(c["path"]), "none" if c["status"] is None else c["status"], e(c["error_code"] or "")))
        h.append("</tbody></table></div>")
    h.append("</main></body></html>")
    return "".join(h)


def write_report(result, out_dir, to_mhtml, css, extra_css, calls=(), redact=lambda t: t):
    os.makedirs(out_dir, exist_ok=True)
    name = stem(result, result["started_at"]) + ".mhtml"
    with open(os.path.join(out_dir, name), "wb") as f:
        f.write(to_mhtml(redact(report_html(result, css, extra_css, calls)), "Git-R-Done failed links diagnosis"))
    return name
