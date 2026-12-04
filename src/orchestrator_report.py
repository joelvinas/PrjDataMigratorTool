#!/usr/bin/env python3
"""The report of one Run everything run (orchestrator.py): one MHTML file, out/orchestrator/<base>_<run id>_report.mhtml. Standard library only.

Sections: the summary, the repair order drawn as a diagram (repairdiagram.py), the tables not done (the one most links of other tables wait on first) with their refused records, causes and the table to fix first, the timing by round and phase, the skipped steps, the
step log (collapsed, no scripting) and the fields a person creates in Planning. Table and field names, counts, classes, error codes and durations only: never a record value, a
token or a header (every text passes redact() on the way out). It does not repeat the Git-R-Done reports: it names the files each step wrote, so they can be opened beside it.
Long grids sit in a scrolling window that takes keyboard focus. The caller supplies the MHTML wrapper and the stylesheet the other reports use, so the look is the same.
"""
import os
import re
from html import escape

import orchestrator as oc
import namedrefs as nr
import repairdiagram as rd
import scopecascade as sc

CLASS_NAME = {"needs_decision": "Needs a decision", "structural": "Structural (repeating cannot help)", "data": "Data (Planning refused a value or type)", "transient": "Transient (Planning was busy)",
              "partial": "Partial (some done, the rest waits)", "waiting": "Waiting (something it needs is not in Planning yet)", "cancelled": "Cancelled", "done": "Done", "skipped": "Skipped"}
STATUS_NAME = {"converged": "converged: every table is done", "stopped_no_progress": "stopped: a round made no progress", "round_cap": "stopped at the round cap of %d rounds" % oc.ROUND_CAP,
               "cancelled": "cancelled by a person", "failed": "failed"}
REPAIR_INTRO = ("Repair the tables on the left from the top. Those whose missing records hold up links in other tables come first, the most links per missing record first; the rest have "
                "a problem of their own that no other table waits on. The arrows show where the waiting links are. Records load without waiting for other tables, so no repair has to "
                "wait for another. Few records do not always mean little work: read what each repair is. Links that wait for another reason (an undecided direction, a refused "
                "reference field) are not drawn as arrows; the table below gives every cause. Hover over a box or an arrow for the full names.")
ACTION_NAME = {"run_table": "Go (record type, fields, records)", "run_links": "Links pass"}

EXTRA_CSS = """
.tablewin{overflow:auto;max-height:70vh;border:1px solid #d5d9e2;border-radius:4px;margin:8px 0}
.tablewin table{margin:0}
.tablewin th{position:sticky;top:0;background:#eef1f8;z-index:2}
.tablewin:focus-visible{outline:2px solid currentColor;outline-offset:-2px}
details.sec{border:1px solid #d5d9e2;border-radius:6px;margin:10px 0;padding:6px 10px;background:#fff}
details.sec>summary{cursor:pointer;font-weight:700}
.ok{color:#1d6b43}.bad{color:#a62b1f;font-weight:700}
.wrap{white-space:normal;max-width:480px;word-break:break-word}
"""


def _e(x):
    return escape("" if x is None else str(x), quote=True)


GREW = {"planning_items": "Planning items created", "records_loaded": "records loaded", "records_linked": "records with all links set"}


def _progress_text(t):
    """What a round changed in the database: the round counts as progress only when something grew or a table became done."""
    if not t.get("progress"):
        return "no (nothing new recorded)"
    what = [GREW.get(k, k) for k in t.get("grew") or []] + (["%d table(s) newly done" % t["newly_done"]] if t.get("newly_done") else [])
    return "yes: " + ", ".join(what) if what else "yes"


def file_name(result):
    safe = lambda x: re.sub(r"[^A-Za-z0-9_-]", "", str(x))
    return "%s_%s_report.mhtml" % (safe(result["base_id"]), safe(result["run_id"]))


def _grid(label, heads, rows, min_width=900):
    """A long grid in a scrolling window that takes keyboard focus. `rows` are lists of already escaped cells."""
    h = ['<div class="tablewin" tabindex="0" role="region" aria-label="%s (scrollable: use the arrow keys)"><table style="min-width:%dpx"><thead><tr>' % (_e(label), min_width)]
    h += ["<th>%s</th>" % _e(x) for x in heads]
    h.append("</tr></thead><tbody>")
    for r in rows:
        h.append("<tr>%s</tr>" % "".join('<td class="wrap">%s</td>' % c for c in r))
    h.append("</tbody></table></div>")
    return "".join(h)


def _empty_fields(table):
    """The fields named in a table's causes that a person may abandon (on the Run everything page; this file cannot), each with its null count."""
    return "; ".join("%s in %s (null count %d of %d rows)" % (nr.ref(o["field_name"], o["field_id"]), nr.ref(o["table_name"], o["table_id"]), o["nulls"], o["rows"])
                     for o in table.get("abandon") or [] if o["can_abandon"])


def report_html(result, css, redact=lambda t: t):
    r = result
    R = lambda x: _e(redact("" if x is None else str(x)))
    H = lambda x: nr.html(redact("" if x is None else str(x)))         # a sentence: names in bold, each ID folded away until clicked (namedrefs)
    not_done = [t for t in r["tables"] if t["class"] != "done"]
    steps = r["steps"]
    skipped = [s for s in steps if s["outcome_class"] == "skipped"]
    h = ['<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
         "<title>Run everything report</title><style>%s%s%s</style></head><body><main>" % (css, EXTRA_CSS, nr.CSS)]
    h.append("<h1>Run everything: report of run %s</h1>" % R(r["run_id"]))
    h.append('<p class="meta">Base %s%s, Planning stage %s, Workspace %s%s. Started %s, finished %s (UTC), by %s (%s). Table and field names, counts, classes and error codes only: no record '
             "value is in this report.</p>" % (R(r.get("base_name") or ""), " (%s)" % R(r["base_id"]) if r.get("base_name") else R(r["base_id"]), R(r["stage"]), R(r["workspace_id"]),
                                              " (%s)" % R(r["workspace_name"]) if r.get("workspace_name") else "", R(r["started_at"]), R(r["finished_at"]), R(r["actor_name"]), R(r["actor_initials"])))
    if r.get("memory_note"):
        h.append('<p class="bad">%s</p>' % R(r["memory_note"]))
    h.append("<h2>Summary</h2><ul>")
    h.append("<li>Status: <strong>%s</strong>%s.</li>" % (R(STATUS_NAME.get(r["status"], r["status"])), (": " + R(r["error"])) if r.get("error") else ""))
    h.append("<li>Rounds run: %d of at most %d.%s%s</li>" % (r["rounds_run"], r["round_cap"], " Resumed from run %s." % R(r["resumed_from"]) if r.get("resumed_from") else "",
                                                           " Ignore failure memory was ticked: every step ran once." if r.get("ignore_memory") else ""))
    h.append("<li>Total time: %s seconds. Time to converge (to the end of the last round that made progress): %s.</li>" % (R(r["total_seconds"]), "no round made progress" if r["time_to_converge"] is None else "%s seconds" % R(r["time_to_converge"])))
    h.append('<li>Tables: <strong class="ok">%d done</strong>, <strong class="%s">%d not done</strong>.</li>' % (len(r["tables"]) - len(not_done), "bad" if not_done else "ok", len(not_done)))
    h.append("<li>Steps: %d run, %d skipped by the failure memory; %d Workfront calls, %d of them failed.</li>" % (len(steps) - len(skipped), len(skipped), sum(s["calls"] for s in steps),
                                                                                                                   sum(s["calls_failed"] for s in steps)))
    if r.get("unchanged"):
        h.append("<li>%d step(s) were already done with the same inputs and were not repeated.</li>" % len(r["unchanged"]))
    h.append("</ul>")

    diagram = rd.svg(rd.model(r["tables"], r.get("waits") or [], oc.SEVERITY + ("cancelled",)), lambda t: redact("" if t is None else str(t)))
    if diagram:
        h.append("<h2>Repair order</h2>")
        h.append("<p>%s</p>" % R(REPAIR_INTRO))
        h.append('<div class="tablewin" tabindex="0" role="region" aria-label="Repair order diagram (scrollable: use the arrow keys)">%s</div>' % diagram)
    h.append("<h2>Tables not done</h2>")
    if not not_done:
        h.append('<p class="ok">None: every table is done.</p>')
    else:
        h.append("<p>The table most links wait on comes first. Refused records: records Planning did not take in the table's latest load. Links waiting on it: links in other tables that "
                 "point to a record of this table that is not in Planning yet.</p>")
        h.append(_grid("Tables not done", ["Table", "Class", "Refused records", "Links waiting on it", "Causes", "What unblocks it", "Empty fields a person can abandon", "Why another pass"],
                       [[R("%s (%s)" % (t["table_name"], t["table_id"])), R(CLASS_NAME.get(t["class"], t["class"])), R(t["refused"]), R(t["links_waiting_on"]),
                         H("; ".join(c["text"] + nr.codes(c["codes"]) for c in t["causes"])), H(t["fix"]), H(_empty_fields(t)), H("; ".join(t["reasons"]))] for t in oc.not_done_order(r["tables"])], 1500))
    if r.get("uncounted_links"):
        h.append("<p>%s</p>" % H("Links from these tables are not counted, because their saved record file could not be read: %s." % nr.refs(
            (x["table_name"], x["table_id"]) for x in r["uncounted_links"])))

    h.append("<h2>Timing by round and phase</h2>")
    trows = [[R(t["round"]), R("phase %s" % t["phase"] if t["phase"] else "whole round"), R(t["seconds"]), R("" if t["phase"] else _progress_text(t))] for t in r["timings"]]
    trows.append(["", "whole run", R(r["total_seconds"]), ""])
    h.append("<p>A round counts as progress only when it recorded something new: Planning items created, records loaded, records with all their links set, or a table newly done. "
             "Sending again what was already sent is not progress.</p>")
    h.append(_grid("Timing", ["Round", "Part", "Seconds", "Progress"], trows, 500))

    h.append("<h2>Skipped steps</h2>")
    if skipped:
        h.append(_grid("Skipped steps", ["Round", "Table", "Step", "Why"], [[R(s["round"]), R(s["table_name"]), R(ACTION_NAME.get(s["action"], s["action"])), H(s["detail"])] for s in skipped]))
    else:
        h.append("<p>None.</p>")

    h.append('<details class="sec"><summary>The step log of this run (%d steps)</summary>' % len(steps))
    h.append(_grid("Step log", ["Round", "Phase", "Table", "Step", "Class", "Seconds", "Calls", "Failed calls", "Records loaded", "Records waiting", "Records failed", "Links set", "Links waiting",
                                "Reference fields made", "Error codes", "Detail", "What changed", "Git-R-Done reports"],
                   [[R(s["round"]), R(s["phase"]), R(s["table_name"]), R(ACTION_NAME.get(s["action"], s["action"])), R(CLASS_NAME.get(s["outcome_class"], s["outcome_class"])), R(s["seconds"]),
                     R(s["calls"]), R(s["calls_failed"]), R(s["records_done"]), R(s["records_waiting"]), R(s["records_failed"]), R(s["links_set"]), R(s["links_waiting"]), R(s["references_created"]),
                     R(s["error_codes"]), H(s["detail"]), H("; ".join(s.get("changed") or [])), R(", ".join(sorted((s.get("files") or {}).values())) if isinstance(s.get("files"), dict) else "")]
                    for s in steps], 2200))
    h.append("</details>")

    h.append("<h2>Fields a person creates in Planning</h2>")
    h.append("<p>These get their value through a link (a lookup, a rollup, a count or a formula that reads a link). Planning cannot create them through its API, so they were held back; "
             "create them in Planning once the links are set. They do not keep a table from counting as done.</p>")
    if r["held_back"]:
        h.append(_grid("Held back fields", ["Table", "Field", "Kind", "Through link", "Reads table"],
                       [[R(x["table_name"]), R(x["field_name"]), R(x["kind"]), R(x["through"]), R(x["target_table_name"])] for x in r["held_back"]], 800))
    else:
        h.append("<p>None.</p>")
    h.append("<h2>Fields out of scope by proxy</h2>")
    h.append("<p>%s</p>" % _e(sc.REPORT_INTRO))
    if r.get("out_of_scope"):
        h.append(_grid("Fields out of scope by proxy", sc.REPORT_HEADS, [[R(c) for c in row] for row in sc.report_rows(r["out_of_scope"])], 1200))
    else:
        h.append("<p>None.</p>")
    h.append("<p class=\"meta\">Provisional (not yet proven against a real Workfront): the 500 connections per link field, the reply keys of the bulk link update and the paging of the "
             "record list. The round cap of %d is a constant of this version.</p>" % oc.ROUND_CAP)
    h.append("</main></body></html>")
    return "".join(h)


def write_report(result, out_dir, to_mhtml, css, redact=lambda t: t):
    """Write the report into out_dir and return its file name (no folder)."""
    os.makedirs(out_dir, exist_ok=True)
    name = file_name(result)
    with open(os.path.join(out_dir, name), "wb") as f:
        f.write(to_mhtml(report_html(result, css, redact), "Run everything report"))
    return name
