#!/usr/bin/env python3
"""Diagnosing the records a Git-R-Done run could not load, one picked record at a time. Standard library only.

Two steps, each started by a person for ONE record of the failed list:
    alone   send the record by itself, with all its fields, as a bulk create of one (the route Go uses).
    fields  create the record holding only AirtableRecordId, then set every other field one at a time with PATCH /v2/records/{id}, in field name order, carrying on after a
            refusal, so every field Planning will not take is named. The record is KEPT in Planning (the refused fields are empty) and nothing is ever deleted here.

Rules (CLAUDE.md):
  * A record VALUE is read from the saved record file in memory, converted, sent and forgotten. Results and reports hold field and table names, IDs, types, outcomes, HTTP
    statuses and error CODES only: never a value, and never Planning's message text (it can repeat a value).
  * As soon as Planning has created a record it is written to the record map and its records pass is marked, so a later Go never creates it a second time.
  * A record that MAY already exist in Planning is never sent again.
  * Dev and uat only.

Provisional until tried in DEV: setting an ordinary field with PATCH (proven for reference fields only), and that an update is checked the way a create is.
"""
import os
import re
from html import escape

import namedrefs as nr
import planningtransport as pt
import recordload as rl
import recordmap as rm

ALLOWED_STAGES = ("dev", "uat")
MODES = ("alone", "fields")
_CODE = re.compile(r"\"(?:code|errorCode)\"\s*:\s*\"([A-Za-z0-9_.-]{1,60})\"")
_OWN = ("Planning refused", "the reply ", "Planning gave no result", "The create call worked", "the record is not in the saved file")      # reasons this tool words itself
STATUS_TEXT = {"refused": "refused: not in Planning", "may_exist": "may exist in Planning: check there", "not_in_file": "not in the saved record file",
               "loaded": "loaded", "loaded_with_gaps": "in Planning, with refused fields left empty", "partial": "in Planning, only partly filled"}


class DiagnoseError(Exception):
    def __init__(self, message, status=400):
        super(DiagnoseError, self).__init__(message)
        self.message, self.status = message, status


def check_stage(stage):
    if stage not in ALLOWED_STAGES:
        raise DiagnoseError("Diagnosing failed records runs on dev and uat only.")


# ------------------------------------------------------------------ an error as a status and a code, never its text
def error_parts(e):
    """(HTTP status or None, error code or ''). Nothing else of the error is ever used."""
    m = _CODE.search(str(e))
    return getattr(e, "status", None), m.group(1) if m else ""


def error_words(status, code):
    return "%s%s" % ("HTTP %d" % status if status else "no answer from the server", ", %s" % code if code else ", no error code")


def uncertain(status):
    """True when the call may have been carried out although it failed: no answer at all, or a server error."""
    return status is None or status >= 500


def safe_reason(reason):
    """A failure reason of the record load as it may be shown: this tool's own wording as it is; anything else (an HTTP error text from the server) cut to status and code."""
    text = str(reason or "")
    if text.startswith(_OWN):
        return text
    m = re.match(r"^HTTP (\d{3})\b", text)
    code = _CODE.search(text)
    return "the call was refused (%s)" % error_words(int(m.group(1)) if m else None, code.group(1) if code else "")


def failed_list(failures, may_exist_ids):
    """[{record_id, reason, status}] from the record load's [(record ID, reason)], sorted by record ID. Only a record that certainly is not in Planning can be diagnosed."""
    unsure = set(may_exist_ids or ())
    out = []
    for rid, why in failures:
        text = safe_reason(why)
        if why == "the record is not in the saved file":
            status = "not_in_file"
        elif rid in unsure or str(why).startswith(("Could not reach", "HTTP 5")):
            status = "may_exist"
        else:
            status = "refused"
        out.append({"record_id": rid, "reason": text, "status": status})
    return sorted(out, key=lambda r: r["record_id"])


def selectable(entry):
    return entry["status"] == "refused"


# ------------------------------------------------------------------ one record
def _prepare(conn, ctxt, record_id, extract_dir, reader, doc_fallback):
    base, table, stage, ws = ctxt["base_id"], ctxt["table_id"], ctxt["stage"], ctxt["workspace_id"]
    check_stage(stage)
    now = conn.execute("SELECT workfront_id FROM load_id_map WHERE system='planning' AND kind='record_type' AND status='created' AND environment=? AND workspace_key=? AND base_id=? AND table_id=?",
                       (stage, ws, base, table)).fetchone()
    if not now or now[0] != ctxt["record_type"]:
        raise DiagnoseError("The table's record type has changed since that run (it was reset, or never recorded). Run Go again first.", 409)
    pend = {r: u for u, r in rm.pending_records(conn, base, table, "records", stage, "planning", ws)}
    if record_id not in pend:
        raise DiagnoseError("The record %s is already recorded as loaded, or is not registered for this table. Nothing was sent." % record_id, 409)
    try:
        doc = reader(extract_dir, base, table)
    except rl.RecordLoadError as e:
        if doc_fallback is None:
            raise DiagnoseError(str(e), 409)
        doc = doc_fallback(base, table)
    record = next((r for r in doc["records"] if isinstance(r, dict) and r.get("id") == record_id), None)
    if record is None:
        raise DiagnoseError("The record %s is not in the saved record file." % record_id, 409)
    issues = []
    body = rl.record_body(ctxt["record_type"], ctxt["fields"], record, issues)
    return pend[record_id], record, body, dict(issues)


def _create(tr, body):
    """Create one record. Returns (status 'created' | 'refused' | 'may_exist', new ID or None, words)."""
    try:
        got = tr.create_records([body])
    except pt.UnmatchedReply:
        return "may_exist", None, "Planning answered, but the answer cannot be matched to the record"
    except Exception as e:
        status, code = error_parts(e)
        return ("may_exist" if uncertain(status) else "refused"), None, error_words(status, code)
    g = got[0] if got else {}
    if g.get("id") and not g.get("error"):
        return "created", str(g["id"]), ""
    why = str(g.get("error") or "Planning gave no result for this record")
    return ("refused" if why.startswith("Planning refused") else "may_exist"), None, why


def _keep(conn, ctxt, uid, new_id):
    rm.add_target(conn, uid, "planning", ctxt["stage"], ctxt["workspace_id"], "record", new_id)
    rm.mark_pass(conn, [uid], "records", ctxt["stage"], "planning", ctxt["workspace_id"])


def _result(ctxt, record_id, mode):
    return {"base_id": ctxt["base_id"], "table_id": ctxt["table_id"], "table_name": ctxt["table_name"], "stage": ctxt["stage"], "workspace_id": ctxt["workspace_id"], "record_id": record_id,
            "mode": mode, "status": None, "planning_record_id": None, "message": "", "fields": [], "counts": {}, "cancelled": False}


def send_alone(conn, ctxt, record_id, tr, extract_dir, reader=rl.read_extract, doc_fallback=None):
    """Send the one record with all its fields."""
    uid, _record, body, issues = _prepare(conn, ctxt, record_id, extract_dir, reader, doc_fallback)
    res = _result(ctxt, record_id, "alone")
    status, new_id, why = _create(tr, body)
    if status == "created":
        _keep(conn, ctxt, uid, new_id)
        res.update(status="loaded", planning_record_id=new_id, message="The record loaded when sent alone, so the earlier failure did not repeat. It is marked as loaded.")
    elif status == "refused":
        res.update(status="refused", message="Planning refused the record sent alone: %s. It is not in Planning. Add it one field at a time to find which fields are refused." % why)
    else:
        res.update(status="may_exist", message="The record may exist in Planning (%s). Check there before sending it again." % why)
    for f in _named(ctxt, issues):
        res["fields"].append(dict(f, outcome="not sent", detail=issues[f["field_id"]]))
    return res


def _named(ctxt, only=None):
    """The loadable fields except AirtableRecordId, as {field_id, field_name, type, planning_id}, in field name order."""
    out = [{"field_id": f["field_id"], "field_name": ctxt["names"].get(f["field_id"], {}).get("name") or f["field_id"], "type": ctxt["names"].get(f["field_id"], {}).get("type") or f["kind"],
            "planning_id": f["planning_id"]} for f in ctxt["fields"] if not f.get("record_id") and f["pass"] == "records" and (only is None or f["field_id"] in only)]
    return sorted(out, key=lambda f: (f["field_name"].lower(), f["field_id"]))


def field_by_field(conn, ctxt, record_id, tr, extract_dir, reader=rl.read_extract, doc_fallback=None, should_stop=None, progress=None):
    """Create the bare record, then set each field on its own. Every field is tried; a refusal does not stop the walk (a refused sign-in does)."""
    stop = should_stop or (lambda: False)
    progress = progress or (lambda p: None)
    uid, _record, body, issues = _prepare(conn, ctxt, record_id, extract_dir, reader, doc_fallback)
    res = _result(ctxt, record_id, "fields")
    key = next(f["planning_id"] for f in ctxt["fields"] if f.get("record_id"))
    status, new_id, why = _create(tr, {"recordTypeId": body["recordTypeId"], "fields": {key: body["fields"].get(key)}})
    if status != "created":
        res.update(status=status, message=("Even the bare record, holding only AirtableRecordId, was refused (%s), so no field value is the cause. Look at the record type, permissions and limits." % why)
                   if status == "refused" else "The bare record may exist in Planning (%s). Check there before sending it again." % why)
        return res
    _keep(conn, ctxt, uid, new_id)                         # at once: a stop from here on must never make a later Go create this record again
    res["planning_record_id"] = new_id
    fields, halted = _named(ctxt), None
    for n, f in enumerate(fields):
        row = {"field_id": f["field_id"], "field_name": f["field_name"], "type": f["type"], "planning_id": f["planning_id"], "outcome": "", "detail": ""}
        res["fields"].append(row)
        if f["field_id"] in issues:
            row.update(outcome="not sent", detail=issues[f["field_id"]])
        elif f["planning_id"] not in body["fields"]:
            row.update(outcome="empty", detail="empty in the source record")
        elif halted or stop():
            res["cancelled"] = res["cancelled"] or not halted
            row.update(outcome="not tried", detail=halted or "the run was cancelled")
        else:
            progress({"phase": "diagnose", "done": n, "total": len(fields), "item": f["field_name"]})
            for attempt in (1, 2):
                try:
                    tr.update_record(new_id, {f["planning_id"]: body["fields"][f["planning_id"]]})
                    row.update(outcome="set", detail="accepted on the second try (a write conflict first)" if attempt == 2 else "")
                    break
                except Exception as e:
                    st, code = error_parts(e)
                    if st == 409 and attempt == 1:
                        continue
                    row.update(outcome="unknown" if uncertain(st) else "refused", detail=error_words(st, code))
                    if st == 401:
                        halted = "the sign-in was refused, so nothing further was tried"
                    break
    c = {k: sum(1 for r in res["fields"] if r["outcome"] == k) for k in ("set", "refused", "empty", "not sent", "not tried", "unknown")}
    res["counts"] = c
    gaps = c["refused"] + c["not sent"]
    unfinished = c["not tried"] + c["unknown"]
    res["status"] = "partial" if unfinished else "loaded_with_gaps" if gaps else "loaded"
    if c["refused"]:
        msg = "%d field(s) were refused and are empty in Planning." % c["refused"]
    elif unfinished:
        msg = "No field was refused, but not every field was tried or answered."
    else:
        msg = "Every field with a value was accepted on its own. The create Planning refused may fail only with fields in combination, or the cause has passed."
    if unfinished:
        msg += " %d field(s) were not tried or gave no usable answer; flush the table to load the record again." % unfinished
    res["message"] = "The record is in Planning and is marked as loaded, so Go will not send it again. " + msg
    return res


# ------------------------------------------------------------------ the report
def stem(result, started):
    safe = lambda x: re.sub(r"[^A-Za-z0-9_-]", "", x)
    ts = re.sub(r"[^0-9]", "", started)
    return "Git-R-Done-diagnose_%s_%s_%s_%s-%s" % (safe(result["base_id"]), safe(result["table_id"]), safe(result["record_id"]), ts[:8], ts[8:14])


def report_html(result, css, extra_css, calls=()):
    e = lambda x: escape("" if x is None else str(x), quote=True)
    h = ['<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
         "<title>Git-R-Done failed record diagnosis</title><style>%s%s%s</style></head><body><main>" % (css, extra_css, nr.CSS)]
    h.append("<h1>Git-R-Done: failed record diagnosis</h1>")
    h.append('<p class="meta">Table <strong>%s</strong> (%s) of base %s, Planning Workspace %s (stage %s). Record %s. %s. Started %s (UTC) by %s (%s). Field names, IDs, outcomes and error codes only: '
             "no record value is in this report.</p>" % (e(result["table_name"]), e(result["table_id"]), e(result["base_id"]), e(result["workspace_id"]), e(result["stage"]), e(result["record_id"]),
                                                          "Sent alone" if result["mode"] == "alone" else "Added one field at a time", e(result["started_at"]), e(result["actor_name"]), e(result["actor_initials"])))
    h.append('<div class="box">%s</div>' % nr.html(result["message"]))
    if result["planning_record_id"]:
        h.append("<p>Planning record ID: <code>%s</code></p>" % e(result["planning_record_id"]))
    if result["fields"]:
        h.append('<h2>Fields</h2><div class="tablewin" tabindex="0" role="region" aria-label="Fields"><table style="min-width:900px"><thead><tr><th>Field</th><th>Planning type</th><th>Outcome</th><th>Detail</th></tr></thead><tbody>')
        for r in result["fields"]:
            h.append('<tr class="o-%s"><td><strong>%s</strong><br><code>%s</code></td><td>%s</td><td>%s</td><td class="wrap">%s</td></tr>'
                     % ("failed" if r["outcome"] == "refused" else "clean" if r["outcome"] == "set" else "skipped", e(r["field_name"]), e(r["field_id"]), e(r["type"]), e(r["outcome"]), e(r["detail"])))
        h.append("</tbody></table></div>")
    if calls:
        h.append('<h2>Workfront calls</h2><div class="tablewin" tabindex="0" role="region" aria-label="Workfront calls"><table style="min-width:900px"><thead><tr><th>No.</th><th>Time (UTC)</th><th>Endpoint</th><th>HTTP status</th><th>Error code</th><th>Field</th></tr></thead><tbody>')
        names = {r["field_id"]: r["field_name"] for r in result["fields"]}
        for c in calls:
            h.append('<tr><td class="n">%d</td><td>%s</td><td><code>%s %s</code></td><td class="n">%s</td><td>%s</td><td>%s</td></tr>'
                     % (c["number"], e(c["timestamp"]), e(c["method"]), e(c["path"]), "none" if c["status"] is None else c["status"], e(c["error_code"] or ""), e(names.get(c["field_id"], ""))))
        h.append("</tbody></table></div>")
    h.append("</main></body></html>")
    return "".join(h)


def write_report(result, out_dir, to_mhtml, css, extra_css, calls=(), redact=lambda t: t):
    os.makedirs(out_dir, exist_ok=True)
    name = stem(result, result["started_at"]) + ".mhtml"
    with open(os.path.join(out_dir, name), "wb") as f:
        f.write(to_mhtml(redact(report_html(result, css, extra_css, calls)), "Git-R-Done failed record diagnosis"))
    return name
