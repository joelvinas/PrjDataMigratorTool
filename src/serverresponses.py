#!/usr/bin/env python3
"""The server responses report: what Planning actually said when it refused something, word for word. Standard library only.

THE ONE EXCEPTION to "record values never go into reports" (owner, 4 December 2026): Planning's error text can repeat a value, and diagnosing a refusal needs that text.
The limits of the exception:
  * Only failed replies are kept (any status outside 2xx, a 207, no answer, or a 2xx that reports a failure or cannot be matched to what was sent).
  * They are held in memory by one Capture for one job, written once to an MHTML file under out/emergency when the job ends, and dropped. Nothing here reaches the database,
    a log, the browser's page data or another report, so the report cannot be made again later.
  * The request bodies are held only to name the records and fields each reply is about: the report shows Airtable record IDs and field names from them, never a value.
  * Secrets are removed from the response text (by the HTTP layer, before it gets here).
  * Git-R-Done's Go and the two failed record diagnosis buttons, on dev and uat only.
"""
import json
import os
import re
from html import escape

ALLOWED_STAGES = ("dev", "uat")
MAX_KEPT = 1000            # replies kept by one job; later ones are only counted
_BULK = re.compile(r"/records/bulk$")


def failed(method, path, status, text, sent, error):
    """True when this reply belongs in the report."""
    if error or status is None or not 200 <= status < 300 or status == 207:
        return True
    try:
        reply = json.loads(text) if text.strip() else None
    except ValueError:
        return False
    rows = reply.get("results") if isinstance(reply, dict) else None
    if isinstance(rows, list) and any(_bad(r) for r in rows):
        return True
    if method == "POST" and _BULK.search(path) and isinstance(sent, list):
        return not isinstance(rows, list) or len(rows) != len(sent) or any(not (isinstance(r, dict) and r.get("id")) for r in rows)
    return False


def _bad(r):
    return isinstance(r, dict) and bool(r.get("error") or str(r.get("status") or "").lower() == "error")


class Capture(object):
    """Hooked to the HTTP layer as `capture`: called once per attempt."""
    def __init__(self, clock):
        self.clock, self.entries, self.dropped = clock, [], 0

    def __call__(self, method, path, status, text, sent, request_id=None, content_type=None, error=None):
        if not failed(method, path, status, text, sent, error):
            return
        if len(self.entries) >= MAX_KEPT:
            self.dropped += 1
            return
        self.entries.append({"number": len(self.entries) + 1, "timestamp": self.clock(), "method": method, "path": path, "status": status, "text": text, "sent": sent,
                             "request_id": request_id, "content_type": content_type, "error": error})


# ------------------------------------------------------------------ what a reply is about: record IDs and field names, never a value
def _sent_records(entry, key_field):
    """[(position, Airtable record ID or '', [field IDs sent])] for a bulk create."""
    sent = entry["sent"]
    if not (entry["method"] == "POST" and _BULK.search(entry["path"]) and isinstance(sent, list)):
        return []
    out = []
    for i, one in enumerate(sent):
        data = one.get("data") if isinstance(one, dict) else None
        data = data if isinstance(data, dict) else {}
        out.append((i, str(data.get(key_field) or "") if key_field else "", sorted(data)))
    return out


def _about(entry, key_field, names, record_id):
    """Plain lines saying what was being sent when this reply came back."""
    lines = []
    label = lambda f: "%s (%s)" % (names[f], f) if f in names else f
    sent = entry["sent"]
    records = _sent_records(entry, key_field)
    if records:
        ids = [r for _i, r, _f in records if r]
        lines.append("Sending %d record(s)%s." % (len(records), ": " + ", ".join(ids) if ids else ""))
        if len(records) == 1:
            lines.append("Fields sent: %s." % ", ".join(sorted((label(f) for f in records[0][2]), key=str.lower)))
    elif isinstance(sent, dict) and entry["method"] == "PATCH" and "/v2/records/" in entry["path"]:
        data = sent.get("data") if isinstance(sent.get("data"), dict) else {}
        lines.append("Updating the record %s. Field set: %s." % (record_id or "(unknown)", ", ".join(label(f) for f in sorted(data))))
    elif isinstance(sent, dict) and sent.get("displayName") is not None:
        lines.append("Creating or changing %s%s." % (sent["displayName"], " of type %s" % sent["type"] if sent.get("type") else ""))
    return lines


def _refused_records(entry, key_field):
    """[(position, Airtable record ID, that result's JSON)] for the results of a bulk create that report a failure."""
    try:
        reply = json.loads(entry["text"])
    except ValueError:
        return []
    rows = reply.get("results") if isinstance(reply, dict) else None
    sent = {i: rid for i, rid, _f in _sent_records(entry, key_field)}
    if not sent or not isinstance(rows, list):
        return []
    out = [(r.get("requestIndex"), sent.get(r.get("requestIndex"), ""), json.dumps(r, indent=2, ensure_ascii=False)) for r in rows if _bad(r)]
    return sorted(out, key=lambda x: x[0] if isinstance(x[0], int) else -1)


def _pretty(text):
    try:
        return json.dumps(json.loads(text), indent=2, ensure_ascii=False)
    except ValueError:
        return text


def report_html(capture, head, key_field, names, record_id, css, extra_css):
    """head: {title, table_name, table_id, base_id, stage, workspace_id, started_at}. names: {Planning field ID: field name}."""
    e = lambda x: escape("" if x is None else str(x), quote=True)
    h = ['<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
         "<title>%s: server responses</title><style>%s%s pre{white-space:pre-wrap;word-break:break-word;border:1px solid #d5d9e2;border-radius:4px;padding:8px}</style></head><body><main>"
         % (e(head["title"]), css, extra_css)]
    h.append("<h1>%s: server responses</h1>" % e(head["title"]))
    h.append('<p class="meta">Table <strong>%s</strong> (%s) of base %s, Planning Workspace %s (stage %s). Started %s (UTC).</p>'
             % (e(head["table_name"]), e(head["table_id"]), e(head["base_id"]), e(head["workspace_id"]), e(head["stage"]), e(head["started_at"])))
    h.append('<div class="box"><strong>Sensitive: this report can contain record values.</strong> It shows what Planning answered, word for word, and Planning may repeat what was sent. '
             "The text is not stored in the database, so this report cannot be made again. Do not share it more widely than the data itself, and delete it when you are done.</div>")
    h.append("<p>%d failed or partly failed response(s).%s</p>" % (len(capture.entries), " %d more were not kept." % capture.dropped if capture.dropped else ""))
    for c in capture.entries:
        h.append("<h2>%d. <code>%s %s</code>: %s</h2>" % (c["number"], e(c["method"]), e(c["path"]), "no answer" if c["status"] is None else "HTTP %d" % c["status"]))
        h.append('<p class="meta">%s (UTC)%s%s</p>' % (e(c["timestamp"]), ". Request ID %s" % e(c["request_id"]) if c["request_id"] else "",
                                                        ". Content type %s" % e(c["content_type"]) if c["content_type"] else ""))
        for line in _about(c, key_field, names, record_id):
            h.append("<p>%s</p>" % e(line))
        for pos, rid, text in _refused_records(c, key_field):
            h.append("<h3>Refused: record %s (position %s in the call)</h3><pre>%s</pre>" % (e(rid or "(unknown)"), e(pos), e(text)))
        if c["status"] is None:
            h.append("<h3>What happened</h3><pre>%s</pre>" % e(c["text"] or c["error"]))
        else:
            h.append("<h3>Full response</h3><pre>%s</pre>" % (e(_pretty(c["text"])) if c["text"].strip() else "(empty)"))
    if names:
        h.append('<h2>Planning field IDs</h2><div class="tablewin" tabindex="0" role="region" aria-label="Planning field IDs"><table style="min-width:600px"><thead><tr><th>Field</th><th>Planning field ID</th></tr></thead><tbody>')
        for fid, name in sorted(names.items(), key=lambda p: (str(p[1]).lower(), p[0])):
            h.append("<tr><td>%s</td><td><code>%s</code></td></tr>" % (e(name), e(fid)))
        h.append("</tbody></table></div>")
    h.append("</main></body></html>")
    return "".join(h)


def write(capture, out_dir, head, key_field, names, record_id, to_mhtml, css, extra_css, redact=lambda t: t):
    """Write the report and return its file name, or None when nothing failed. The captured replies are dropped afterwards."""
    if not capture.entries:
        return None
    safe = lambda x: re.sub(r"[^A-Za-z0-9_-]", "", str(x))
    ts = re.sub(r"[^0-9]", "", head["started_at"])
    name = "Git-R-Done-responses_%s_%s_%s-%s.mhtml" % (safe(head["base_id"]), safe(head["table_id"]), ts[:8], ts[8:14])
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, name), "wb") as f:
        f.write(to_mhtml(redact(report_html(capture, head, key_field, names, record_id, css, extra_css)), "%s: server responses" % head["title"]))
    del capture.entries[:]
    return name
