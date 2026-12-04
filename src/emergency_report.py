#!/usr/bin/env python3
"""The Emergency mode reports of one Go run: a field report (MHTML), an API log report (MHTML) and a CSV of the same field rows. Standard library only.

Same folder, same name stem: <base>_<table>_<yyyymmdd-hhmmss>_fields.mhtml, ..._apilog.mhtml and ..._fields.csv. The files hold field and table names, IDs, counts, option names,
formula text and short error texts: never a record value and never a token or header (the HTTP layer never hands them over, and every text passes redact() on the way out).
Pure functions plus one writer; the caller supplies the MHTML wrapper and the stylesheet the load order report already uses, so the look is the same. Deterministic apart from
the timestamps the run recorded.
"""
import csv
import io
import json
import os
import re
from html import escape

import namedrefs as nr
import scopecascade as sc

SECTIONS = (("record_type", "Record type creation"), ("fields", "Field creation"), ("records", "Records load"), ("reference_fields", "Reference field creation"), ("links", "Links update"))

CSV_HEADER = ["base_name", "base_id", "table_name", "table_id", "airtable_field_name", "airtable_field_id", "airtable_data_type", "records", "nulls", "cardinality", "cardinality_is_capped",
              "airtable_options_json", "formula_or_rollup_definition", "longest_value_length", "workspace_name", "workspace_id", "record_type_name", "record_type_id",
              "suggested_planning_name", "suggested_core_name", "suggested_label", "proposed_field_name", "actual_field_name", "planning_field_id", "proposed_data_type", "type_source",
              "implemented_data_type", "outcome", "reason", "attempt_1", "attempt_1_error_code", "attempt_1_error", "attempt_2_type", "attempt_2", "attempt_2_error_code", "attempt_2_error",
              "api_calls", "api_successes", "api_failures", "log_entries", "values_not_converted", "note", "airtable_primary_field", "held_back_reads_through"]


def stem(result):
    """Git-R-Done_<base>_<table>_<yyyymmdd-hhmmss>: the run's start to the second, so two runs of one table in the same minute (a Run everything round) keep their own files.
    Files written before 28 November 2026 end in <yyyymmdd-hhmm> (minutes only); migrationreports.read_run_types reads both."""
    ts = re.sub(r"[^0-9]", "", result["started_at"])
    ts = ts[:8] + "-" + ts[8:14]
    safe = lambda x: re.sub(r"[^A-Za-z0-9_-]", "", x)
    return "Git-R-Done_%s_%s_%s" % (safe(result["base_id"]), safe(result["table_id"]), ts)


def log_ref(span):
    if not span:
        return ""
    return "log entry %d" % span[0] if span[0] == span[1] else "log entries %d to %d" % span


def _setting(r):
    """'; while setting [A] (fld…), [B] (fld…)': the link fields a refused update carried (Planning refuses the record as a whole, so it cannot say which one was at fault)."""
    fields = r.get("fields") or []
    return "; while setting %s" % nr.refs((f["field_name"], f["field_id"]) for f in fields) if fields else ""


def _through(h):
    """Where a held-back field gets its value: the link field and the table it points to (names only)."""
    if not h:
        return ""
    if h.get("link_field_name") and h.get("target_table_name"):
        return "%s -> %s" % (h["link_field_name"], h["target_table_name"])
    return ", ".join(h.get("reads") or []) or "a link"


def csv_rows(result):
    rt = result["record_type"]
    n = lambda v: "" if v is None else v
    for f in sorted(result["fields"], key=lambda x: (x["field_name"].lower(), x["field_id"])):
        yield [result.get("base_name", ""), result["base_id"], result["table_name"], result["table_id"], f["field_name"], f["field_id"], f["airtable_type"], n(f["total_records"]), n(f["nulls"]),
               n(f["cardinality"]), "yes" if f["cardinality_capped"] else "no", json.dumps(f["options"], ensure_ascii=False) if f["options"] else "", f["definition"], n(f["max_length"]),
               result.get("workspace_name", ""), result["workspace_id"], rt["name"], n(rt["planning_id"]), f["suggested_planning"], f["suggested_core"], f["suggested_label"], f["sent_name"],
               f["final_name"], f["planning_field_id"], f["attempted_type"], f["attempted_from"], f["final_type"], f["outcome"], f["reason"], f["attempt1"], f["attempt1_error_code"],
               f["attempt1_error"], f["attempt2_type"], f["attempt2"], f["attempt2_error_code"], f["attempt2_error"], f["api_calls"], f["api_successes"], f["api_failures"],
               log_ref(f["log_span"]), f["values_not_converted"] or "", f["note"], "yes" if f.get("airtable_primary") else "", _through(f.get("held"))]


def csv_bytes(result, redact=lambda t: t):
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(CSV_HEADER)
    for r in csv_rows(result):
        w.writerow([redact(str(c)) for c in r])
    return buf.getvalue().encode("utf-8")


def _e(x):
    return escape("" if x is None else str(x), quote=True)


def _td(x, cls=""):
    return '<td%s>%s</td>' % (' class="%s"' % cls if cls else "", x)


EXTRA_CSS = """
.tablewin{overflow:auto;max-height:80vh;border:1px solid #d5d9e2;border-radius:4px;margin:8px 0}
.tablewin table{margin:0;min-width:2300px}
.tablewin th{position:sticky;top:0;background:#eef1f8;z-index:2}
.tablewin:focus-visible{outline:2px solid currentColor;outline-offset:-2px}
tr.o-clean td:first-child{border-left:5px solid #2e8b57}
tr.o-pre-converted td:first-child{border-left:5px solid #2e8b57}
tr.o-waiting td:first-child{border-left:5px solid #d99a00}
tr.o-skipped td:first-child{border-left:5px solid #8a93a6}
tr.o-failed td:first-child{border-left:5px solid #c0392b}
details.sec{border:1px solid #d5d9e2;border-radius:6px;margin:10px 0;padding:6px 10px;background:#fff}
details.sec>summary{cursor:pointer;font-weight:700}
.ok{color:#1d6b43}.bad{color:#a62b1f;font-weight:700}
.wrap{white-space:normal;max-width:360px;word-break:break-word}
"""


def out_of_scope_html(infos, redact=lambda t: t):
    """The section on fields that are out of scope by proxy, each with the decision that put its table out (scopecascade.py). '' when there are none."""
    if not infos:
        return ""
    h = ["<h2>Fields out of scope by proxy (%d)</h2><p class=\"meta\">%s</p>" % (len(infos), _e(sc.REPORT_INTRO))]
    h.append('<div class="tablewin" tabindex="0" role="region" aria-label="Fields out of scope by proxy"><table style="min-width:1200px"><thead><tr>%s</tr></thead><tbody>'
             % "".join("<th>%s</th>" % _e(x) for x in sc.REPORT_HEADS))
    for row in sc.report_rows(infos):
        h.append("<tr>%s</tr>" % "".join(_td(_e(redact(c)), "wrap") for c in row))
    h.append("</tbody></table></div>")
    return "".join(h)


def polish_html(fields, redact=lambda t: t):
    """The fields that are in Planning as PRE- text: a success for the load, and a person's job to finish before UAT / production. '' when there are none."""
    rows = sorted((f for f in fields if f["outcome"] == "pre-converted"), key=lambda x: (x["field_name"].lower(), x["field_id"]))
    if not rows:
        return ""
    h = ['<h2>To polish by hand before UAT / production (%d)</h2><p class="meta">These fields and their values are in Planning as PRE- text, so the load worked and running it again '
         "changes nothing for them. A person finishes each one in Planning (the intended type or formula) before UAT / production.</p>" % len(rows)]
    h.append('<div class="tablewin" tabindex="0" role="region" aria-label="Fields to polish by hand"><table style="min-width:900px"><thead><tr><th>Airtable field</th><th>Airtable type</th>'
             "<th>Name in Planning</th><th>Type in Planning</th><th>Why it is text</th></tr></thead><tbody>")
    for f in rows:
        h.append("<tr>%s</tr>" % "".join([_td("<strong>%s</strong><br><code>%s</code>" % (_e(f["field_name"]), _e(f["field_id"]))), _td(_e(f["airtable_type"])), _td(_e(f["final_name"])),
                                           _td(_e(f["final_type"])), _td(nr.html(redact(f["reason"])), "wrap")]))
    h.append("</tbody></table></div>")
    return "".join(h)


def fields_html(result, css, apilog_name=None, redact=lambda t: t):
    c = result["counts"]
    h = ['<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
         "<title>Git-R-Done field report</title><style>%s%s%s</style></head><body><main>" % (css, EXTRA_CSS, nr.CSS)]
    h.append("<h1>Git-R-Done: field report</h1>")
    h.append('<p class="meta">Table <strong>%s</strong> (%s) of base %s, loaded into the Planning Workspace %s (stage %s). Run %s to %s (UTC). Field names, counts and error codes only: '
             "no record value is in this report.</p>" % (_e(result["table_name"]), _e(result["table_id"]), _e(result["base_id"]), _e(result["workspace_id"]), _e(result["stage"]),
                                                          _e(result["started_at"]), _e(result["finished_at"])))
    h.append("<h2>Summary</h2><ul>")
    h.append("<li>Fields: %d in all. <strong class=\"ok\">%d succeeded</strong> (%d clean: the real Planning type worked; %d converted to PRE- text), <strong>%d skipped</strong>, "
             "<strong class=\"%s\">%d failed</strong> (both attempts refused).</li>" % (c["fields_total"], c["clean"] + c["pre-converted"], c["clean"], c["pre-converted"], c["skipped"],
                                                                                 "bad" if c["failed"] else "ok", c["failed"]))
    if c["pre-converted"]:
        h.append("<li><strong>%d field(s) to polish by hand before UAT / production.</strong> Each is in Planning as PRE- text: a success for this stage, and no other run is needed "
                 "for it. See the list below the fields.</li>" % c["pre-converted"])
    h.append("<li>Records: %d loaded in this run, %d already loaded by an earlier run, <strong class=\"%s\">%d failed</strong>; in the source: %s.</li>"
             % (c["records_loaded"], c["records_already_loaded"], "bad" if c["records_failed"] else "ok", c["records_failed"],
                "unknown" if result["records"]["in_source"] is None else result["records"]["in_source"]))
    if c.get("out_of_scope"):
        h.append("<li><strong>%d field(s) out of scope by proxy</strong>: they rely on a table a person set out of scope, so they were not created. See the list below the fields, "
                 "with the decision that put each table out.</li>" % c["out_of_scope"])
    if c.get("held_back"):
        h.append("<li><strong>%d field(s) held back</strong> because their value comes through a link (a lookup, rollup, count, or a formula that reads a link). They are not loaded as text. "
                 "Set the links, then create them in Planning by hand: see the list below the fields.</li>" % c["held_back"])
    pk = [f for f in result["fields"] if f.get("airtable_primary")]
    if pk:
        h.append("<li>The primary field in Airtable is <strong>%s</strong>. Planning's primary field stays AirtableRecordId until the separate re-key step is run after the data is validated.</li>" % _e(pk[0]["field_name"]))
    if c["values_not_converted"]:
        h.append("<li>%d value(s) of clean fields could not be sent as that type and were left empty in Planning (see the column \"values not converted\").</li>" % c["values_not_converted"])
    h.append("<li>Record type: %s (%s).</li>" % (_e(result["record_type"]["outcome"]), _e(result["record_type"]["planning_id"] or "none")))
    pr = result.get("prepare")
    if pr:
        left = sorted(x["name"] for x in pr["defaults"])
        h.append("<li>Preparatory step: AirtableRecordId (%s) %s; %d Planning default field(s) to remove or rename by hand%s.</li>" % (_e(pr["field_id"] or "none"), "is the primary field" if pr["primary"] else "is NOT the primary field",
                 len(left), (": " + _e(", ".join(left))) if left else ""))
    h.append("<li>Lengths came from %s.</li>" % _e(result["scan_source"] or "no record data (unknown)"))
    h.append("<li>Database table emergency_field_results: %s</li>" % _e(result["db_note"]))
    h.append("</ul>")
    for n in result["notes"]:
        h.append('<div class="box warn">%s</div>' % nr.html(redact(n)))
    h.append("<h2>Fields</h2>")
    h.append('<div class="tablewin" tabindex="0" role="region" aria-label="Fields of this run"><table><thead><tr>')
    heads = ["Airtable name", "Airtable type", "Suggested Planning name", "Suggested Core name", "Suggested label", "Name sent", "Attempted Planning type", "Outcome", "Why",
             "Actual Planning name", "Actual Planning type", "Error returned", "Max length", "Cardinality", "Nulls", "Total records", "Values not converted", "Option list",
             "Formula or rollup definition", "Log", "Note"]
    h.append("".join("<th>%s</th>" % x for x in heads))
    h.append("</tr></thead><tbody>")
    for f in sorted(result["fields"], key=lambda x: (x["field_name"].lower(), x["field_id"])):
        err = ""
        if f["attempt1"] == "refused":
            err = "%s: %s" % (f["attempted_type"], f["attempt1_error"] or f["attempt1_error_code"])
        if f["attempt2"] == "refused":
            err += ("; " if err else "") + "%s: %s" % (f["attempt2_type"], f["attempt2_error"] or f["attempt2_error_code"])
        ref = log_ref(f["log_span"])
        if ref and apilog_name:
            first = f["log_span"][0]
            ref = '<a href="%s#e%d">%s</a>' % (_e(apilog_name), first, _e(ref))
        else:
            ref = _e(ref)
        if f["options"]:
            opts = "<details><summary>%d option(s)</summary>%s</details>" % (len(f["options"]), "<br>".join(_e(o) for o in f["options"]))
        else:
            opts = ""
        att = f["attempted_type"] + (" (%s)" % f["attempted_from"] if f["attempted_from"] else "")
        card = "" if f["cardinality"] is None else "%s%s" % ("at least " if f["cardinality_capped"] else "", f["cardinality"])
        h.append('<tr class="o-%s">' % _e(f["outcome"] or "skipped") + "".join([
            _td("<strong>%s</strong>%s<br><code>%s</code>" % (_e(f["field_name"]), " <em>(primary in Airtable)</em>" if f.get("airtable_primary") else "", _e(f["field_id"]))), _td(_e(f["airtable_type"])), _td(_e(f["suggested_planning"])),
            _td(_e(f["suggested_core"])), _td(_e(f["suggested_label"])), _td(_e(f["sent_name"])), _td(_e(att), "wrap"), _td("<strong>%s</strong>" % _e(f["outcome"])),
            _td(nr.html(f["reason"]), "wrap"), _td(_e(f["final_name"])), _td(_e(f["final_type"])), _td(nr.html(redact(err)), "wrap"),
            _td("" if f["max_length"] is None else f["max_length"], "n"), _td(_e(card), "n"), _td("" if f["nulls"] is None else f["nulls"], "n"),
            _td("" if f["total_records"] is None else f["total_records"], "n"), _td(f["values_not_converted"] or "", "n"), _td(opts), _td(_e(f["definition"]), "wrap"), _td(ref),
            _td(nr.html(f["note"]), "wrap")]) + "</tr>")
    h.append("</tbody></table></div>")
    h.append(polish_html(result["fields"], redact))
    h.append(out_of_scope_html(result.get("out_of_scope") or [], redact))
    held = result.get("held_back") or []
    if held:
        h.append("<h2>Fields to create in Planning by hand (held back)</h2><p class=\"meta\">Planning cannot create a lookup through its API, and a value that comes through a link is never stored as text. "
                 "Set the links first (the links pass), then create each of these in Planning.</p>")
        h.append('<div class="tablewin" tabindex="0" role="region" aria-label="Held back fields"><table style="min-width:900px"><thead><tr><th>Airtable field</th><th>Kind</th><th>Reads through</th>'
                 "<th>Source field</th><th>Why</th></tr></thead><tbody>")
        for x in held:
            h.append("<tr>%s</tr>" % "".join([_td("<strong>%s</strong><br><code>%s</code>" % (_e(x["field_name"]), _e(x["field_id"]))), _td(_e(x["kind"])), _td(_e(_through(x))),
                                               _td(_e(x.get("source_field_name") or "")), _td(nr.html(redact(x["reason"])), "wrap")]))
        h.append("</tbody></table></div>")
    if result["records"]["failures"]:
        h.append("<h2>Records that failed</h2><p class=\"meta\">Airtable record IDs and a short reason only (the first %d).</p>" % len(result["records"]["failures"]))
        h.append('<div class="tablewin" tabindex="0" role="region" aria-label="Failed records"><table style="min-width:600px"><thead><tr><th>Airtable record ID</th><th>Reason</th></tr></thead><tbody>')
        for r in result["records"]["failures"]:
            h.append("<tr>%s%s</tr>" % (_td(_e(r["record_id"])), _td(nr.html(redact(r["reason"]) + _setting(r)), "wrap")))
        h.append("</tbody></table></div>")
    h.append("</main></body></html>")
    return "".join(h)


def apilog_html(result, css, airtable_calls=(), redact=lambda t: t):
    calls = result["calls"]
    h = ['<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
         "<title>Git-R-Done API log</title><style>%s%s</style></head><body><main>" % (css, EXTRA_CSS)]
    h.append("<h1>Git-R-Done: API log</h1>")
    h.append('<p class="meta">Every Workfront call of this run for table <strong>%s</strong> (%s), in order, including the calls that worked and the retries. Endpoints are paths '
             "without query; no header, token or request body is recorded, and the text of a failed record call is withheld because it could repeat a value. Run %s to %s (UTC).</p>"
             % (_e(result["table_name"]), _e(result["table_id"]), _e(result["started_at"]), _e(result["finished_at"])))

    def section(title, entries, id_prefix):
        failed = sum(1 for e in entries if not (e["status"] and 200 <= e["status"] < 300))
        out = ['<details class="sec"><summary>%s, %d call%s, %d failed</summary>' % (_e(title), len(entries), "" if len(entries) == 1 else "s", failed)]
        if entries:
            out.append('<div class="tablewin" tabindex="0" role="region" aria-label="%s"><table style="min-width:1000px"><thead><tr><th>No.</th><th>Time (UTC)</th><th>Endpoint</th>'
                       "<th>HTTP status</th><th>Duration (ms)</th><th>Request ID</th><th>Error code</th><th>Error message</th></tr></thead><tbody>" % _e(title))
            for e in entries:
                bad = not (e["status"] and 200 <= e["status"] < 300)
                out.append('<tr id="%s%d"%s>' % (id_prefix, e["number"], ' class="o-failed"' if bad else "") + "".join([
                    _td(e["number"], "n"), _td(_e(e["timestamp"])), _td("<code>%s %s</code>" % (_e(e["method"]), _e(e["path"]))), _td("none" if e["status"] is None else e["status"], "n"),
                    _td(e["duration_ms"], "n"), _td(_e(e["request_id"] or "")), _td(_e(e["error_code"] or "")), _td(_e(redact(e["error_text"] or "")), "wrap")]) + "</tr>")
            out.append("</tbody></table></div>")
        else:
            out.append("<p>No calls.</p>")
        out.append("</details>")
        return "".join(out)

    for key, title in SECTIONS:
        h.append(section(title, [e for e in calls if e["phase"] == key], "e"))
    other = [e for e in calls if e["phase"] not in dict(SECTIONS)]
    if other:
        h.append(section("Other calls", other, "e"))
    if airtable_calls:
        rows = list(airtable_calls)
        failed = sum(1 for r in rows if not r["success"])
        h.append('<details class="sec"><summary>Airtable re-read, %d calls, %d failed</summary><div class="tablewin" tabindex="0" role="region" aria-label="Airtable re-read">'
                 '<table style="min-width:900px"><thead><tr><th>Time (UTC)</th><th>Endpoint</th><th>Attempt</th><th>HTTP status</th><th>Duration (ms)</th><th>Error</th></tr></thead><tbody>'
                 % (len(rows), failed))
        for r in rows:
            h.append("<tr>%s</tr>" % "".join([_td(_e(r["timestamp"])), _td("<code>%s %s</code>" % (_e(r["http_method"]), _e(r["endpoint"]))), _td(r["attempt"], "n"),
                                               _td("" if r["http_status"] is None else r["http_status"], "n"), _td(r["duration_ms"], "n"), _td(_e(redact(r["error_message"] or "")), "wrap")]))
        h.append("</tbody></table></div></details>")
    h.append("</main></body></html>")
    return "".join(h)


def write_reports(result, out_dir, to_mhtml, css, airtable_calls=(), redact=lambda t: t):
    """Write the CSV and both MHTML files into out_dir. Returns {csv, fields, apilog}: the file names (no folder). Plain names only, never a path from outside."""
    os.makedirs(out_dir, exist_ok=True)
    base = stem(result)
    names = {"csv": base + "_fields.csv", "fields": base + "_fields.mhtml", "apilog": base + "_apilog.mhtml"}
    with open(os.path.join(out_dir, names["csv"]), "wb") as f:
        f.write(csv_bytes(result, redact))
    with open(os.path.join(out_dir, names["fields"]), "wb") as f:
        f.write(to_mhtml(fields_html(result, css, names["apilog"], redact), "Git-R-Done field report"))
    with open(os.path.join(out_dir, names["apilog"]), "wb") as f:
        f.write(to_mhtml(apilog_html(result, css, airtable_calls, redact), "Git-R-Done API log"))
    return names


# ------------------------------------------------------------------ the links pass (emergency_links.py): one report and the same API log layout
def links_stem(result):
    return stem(result).replace("Git-R-Done_", "Git-R-Done-links_", 1)


def links_html(result, css, apilog_name=None, redact=lambda t: t):
    c = result["counts"]
    h = ['<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
         "<title>Git-R-Done links report</title><style>%s%s%s</style></head><body><main>" % (css, EXTRA_CSS, nr.CSS)]
    h.append("<h1>Git-R-Done: links report</h1>")
    h.append('<p class="meta">Table <strong>%s</strong> (%s) of base %s, Planning Workspace %s (stage %s). Run %s to %s (UTC)%s. Table, field and record IDs, names, counts and error codes only: '
             "no record value is in this report.</p>" % (_e(result["table_name"]), _e(result["table_id"]), _e(result["base_id"]), _e(result["workspace_id"]), _e(result["stage"]),
                                                          _e(result["started_at"]), _e(result["finished_at"]), " (a dry run: nothing was sent)" if result.get("dry_run") else ""))
    h.append("<h2>Summary</h2><ul>")
    h.append('<li>Reference fields: <strong>%d created</strong>, %d already there, <strong class="%s">%d failed</strong>, %d waiting for another table, <strong class="%s">%d blocked</strong> (direction not decided).</li>'
             % (c["reference_created"], c["reference_existing"], "bad" if c["reference_failed"] else "ok", c["reference_failed"], c["reference_waiting"], "bad" if c["blocked"] else "ok", c["blocked"]))
    h.append('<li>Records with links still to do at the start: %d. <strong>%d complete</strong> (every link set), %d partly set (the rest wait), %d waiting (nothing could be set yet), '
             '<strong class="%s">%d failed</strong>, %d had no links at all.</li>' % (c["records_pending"], c["records_complete"], c["records_partial"], c["records_waiting"], "bad" if c["records_failed"] else "ok", c["records_failed"], c["records_no_links"]))
    h.append("<li>Links %s: %d. Links waiting for a record that is not in Planning yet: %d. A waiting link is not a failure: it is tried again on a later run.</li>" % ("that would be set" if result.get("dry_run") else "set", c["links_set"], c["links_waiting"]))
    h.append("</ul>")
    for n in result["notes"]:
        h.append('<div class="box warn">%s</div>' % nr.html(redact(n)))
    if result["blocked"]:
        h.append('<h2>Blocked links (direction not decided)</h2><p class="meta">Decide each pair on the Link directions page (who, when and why are recorded). Only these links are left out; the others were handled.</p><ul>')
        for b in result["blocked"]:
            h.append("<li>%s</li>" % nr.html(nr.ref(b["field_name"], b["field_id"]) + ": " + redact(b["reason"])))
        h.append("</ul>")
    h.append("<h2>Reference fields</h2>")
    h.append('<div class="tablewin" tabindex="0" role="region" aria-label="Reference fields"><table style="min-width:900px"><thead><tr><th>Link field</th><th>Points to</th><th>Status</th><th>Planning field ID</th><th>Name sent</th><th>Why</th><th>Log</th></tr></thead><tbody>')
    cls = {"created": "clean", "existing": "clean", "would_create": "clean", "waiting": "waiting", "blocked": "failed", "failed": "failed"}
    for r in result["reference_fields"]:
        ref = log_ref(r["log_span"])
        if ref and apilog_name:
            ref = '<a href="%s#e%d">%s</a>' % (_e(apilog_name), r["log_span"][0], _e(ref))
        else:
            ref = _e(ref)
        h.append('<tr class="o-%s">%s</tr>' % (cls.get(r["status"], "skipped"),
                 "".join([_td("<strong>%s</strong><br><code>%s</code>" % (_e(r["field_name"]), _e(r["field_id"]))), _td("%s (%s)" % (_e(r["target_table_name"]), _e(r["target_table_id"]))), _td(_e(r["status"])),
                          _td(_e(r["reference_field_id"])), _td(_e(r["sent_name"])), _td(nr.html(redact(r["reason"])), "wrap"), _td(ref)])))
    h.append("</tbody></table></div>")
    if result["waiting_by_table"]:
        h.append('<h2>Waiting links, by the table they wait on</h2><p class="meta">Run the table in Git-R-Done (or finish loading it), then run the links pass again for this table.</p>')
        h.append('<div class="tablewin" tabindex="0" role="region" aria-label="Waiting links"><table style="min-width:700px"><thead><tr><th>Waits on</th><th>In Planning</th><th class="n">Its records loaded</th><th class="n">Records waiting here</th><th class="n">Links waiting</th></tr></thead><tbody>')
        for w in result["waiting_by_table"]:
            h.append("<tr>%s</tr>" % "".join([_td("%s (%s)" % (_e(w["table_name"]), _e(w["table_id"]))), _td("yes" if w["in_planning"] else "no"), _td("%d of %d" % (w["loaded"], w["registered"]), "n"), _td(w["records"], "n"), _td(w["links"], "n")]))
        h.append("</tbody></table></div>")
    if result["failures"]:
        h.append('<h2>Records whose links failed</h2><p class="meta">Airtable record IDs and an error code only (the first %d of %d). They stay on the list and are retried on the next run.</p>' % (len(result["failures"]), result["failure_count"]))
        h.append('<div class="tablewin" tabindex="0" role="region" aria-label="Failed records"><table style="min-width:600px"><thead><tr><th>Airtable record ID</th><th>Reason</th></tr></thead><tbody>')
        for r in result["failures"]:
            h.append("<tr>%s%s</tr>" % (_td(_e(r["record_id"])), _td(nr.html(redact(r["reason"]) + _setting(r)), "wrap")))
        h.append("</tbody></table></div>")
    h.append(out_of_scope_html(result.get("out_of_scope") or [], redact))
    if result["held_back"]:
        h.append('<h2>Fields to create in Planning by hand (held back)</h2><p class="meta">Planning cannot create a lookup through its API, and a value that comes through a link is never stored as text. Create each one now that the links are set.</p>')
        h.append('<div class="tablewin" tabindex="0" role="region" aria-label="Held back fields"><table style="min-width:900px"><thead><tr><th>Airtable field</th><th>Kind</th><th>Reads through</th><th>Source field</th><th>Why</th></tr></thead><tbody>')
        for x in result["held_back"]:
            h.append("<tr>%s</tr>" % "".join([_td("<strong>%s</strong><br><code>%s</code>" % (_e(x["field_name"]), _e(x["field_id"]))), _td(_e(x["kind"])), _td(_e(_through(x))), _td(_e(x.get("source_field_name") or "")), _td(nr.html(redact(x["reason"])), "wrap")]))
        h.append("</tbody></table></div>")
    h.append("</main></body></html>")
    return "".join(h)


def write_links_reports(result, out_dir, to_mhtml, css, redact=lambda t: t):
    """The links report and its API log (MHTML). Returns {links, apilog}: file names only."""
    os.makedirs(out_dir, exist_ok=True)
    base = links_stem(result)
    names = {"links": base + "_links.mhtml", "apilog": base + "_apilog.mhtml"}
    with open(os.path.join(out_dir, names["links"]), "wb") as f:
        f.write(to_mhtml(links_html(result, css, names["apilog"], redact), "Git-R-Done links report"))
    with open(os.path.join(out_dir, names["apilog"]), "wb") as f:
        f.write(to_mhtml(apilog_html(result, css, (), redact), "Git-R-Done links API log"))
    return names
