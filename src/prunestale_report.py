#!/usr/bin/env python3
"""The report of one Prune stale fields run (prunestale.py): one MHTML file, out/prune/<base>_<run id>_report.mhtml. Standard library only.

Built from small section functions (SECTIONS), each taking the report data and returning HTML, so a section can be added without rewriting the others (the follow-on branch adds
"Recalculation candidates" this way). Sections: the summary, who signed and when, the fields deleted with their rationale, the fields kept with the owner's reason, the failures
by code, the re-read after the run, the read-only lists (fields this tool did not create, fields excluded another way, record types that remain), the recalculation candidates
(sec_recalc, when the data carries them) and the fingerprints.
Table and field names, IDs, types, counts, decisions and error codes only: never a record value, a token or a header (every text passes redact() on the way out). It does not repeat
the Git-R-Done reports. Long grids sit in a scrolling window that takes keyboard focus; sentences show names through namedrefs (bold, the ID folded away until clicked).
"""
import os
import re
from html import escape

import namedrefs as nr

EXTRA_CSS = """
.tablewin{overflow:auto;max-height:70vh;border:1px solid #d5d9e2;border-radius:4px;margin:8px 0}
.tablewin table{margin:0}
.tablewin th{position:sticky;top:0;background:#eef1f8;z-index:2}
.tablewin:focus-visible{outline:2px solid currentColor;outline-offset:-2px}
.ok{color:#1d6b43}.bad{color:#a62b1f;font-weight:700}
.wrap{white-space:normal;max-width:520px;word-break:break-word}
.fp{font-family:monospace;word-break:break-all}
"""
STATUS_NAME = {"completed": "completed: every approved field was deleted", "completed_with_failures": "completed with failures: Planning refused some deletes (listed below)",
               "cancelled": "cancelled by a person (the fields not reached are listed as cancelled)", "refused_stale": "refused: something changed since the audit, so nothing was deleted",
               "failed": "failed"}
OUTCOME_NAME = {"deleted": "deleted", "already_gone": "already gone (404)", "failed": "failed", "skipped": "kept (owner opted out)", "cancelled": "cancelled (not reached)"}
PROVISIONAL = ("Provisional: whether deleting a reference (connection) field also removes its counterpart field on the linked record type, and whether that frees a slot under the "
               "30 reference fields cap, is not verified. The re-read below reports what actually disappeared.")


def _e(x):
    return escape("" if x is None else str(x), quote=True)


def file_name(data):
    safe = lambda x: re.sub(r"[^A-Za-z0-9_-]", "", str(x))
    return "%s_%s_report.mhtml" % (safe(data["base_id"]), safe(data["run_id"]))


def _grid(label, heads, rows, min_width=900):
    """A long grid in a scrolling window that takes keyboard focus. `rows` are lists of already escaped cells."""
    if not rows:
        return "<p>None.</p>"
    h = ['<div class="tablewin" tabindex="0" role="region" aria-label="%s (scrollable: use the arrow keys)"><table style="min-width:%dpx"><thead><tr>' % (_e(label), min_width)]
    h += ["<th>%s</th>" % _e(x) for x in heads]
    h.append("</tr></thead><tbody>")
    for r in rows:
        h.append("<tr>%s</tr>" % "".join('<td class="wrap">%s</td>' % c for c in r))
    h.append("</tbody></table></div>")
    return "".join(h)


# ------------------------------------------------------------------ the sections (each: (data, R, H) -> HTML; R escapes plain text, H renders a sentence)
def sec_summary(d, R, H):
    c = d["counts"]
    a = d["audit"]["counts"]
    rows = [("Status", STATUS_NAME.get(d["status"], d["status"])), ("Record types checked", a["tables_checked"]), ("Tables with candidates", a["tables_with_candidates"]),
            ("Fields proposed", a["fields_proposed"]), ("Approved for deletion", c["approved"]), ("Kept by the owner", c["kept"]), ("Deleted", c["deleted"]),
            ("Already gone", c["already_gone"]), ("Failed", c["failed"]), ("Cancelled", c["cancelled"]), ("Fields not created by this tool (read-only)", a["fields_unrecognized"])]
    h = ["<h2>Summary</h2><table>"] + ["<tr><th>%s</th><td>%s</td></tr>" % (_e(k), R(v)) for k, v in rows] + ["</table>"]
    if d.get("note"):
        h.append("<p class=\"bad\">%s</p>" % H(d["note"]))
    h.append("<p>%s</p>" % _e(PROVISIONAL))
    return "".join(h)


def sec_signed(d, R, H):
    return ("<h2>Who signed and when</h2><p>Signed off by %s (%s) at %s UTC. The audit was taken at %s UTC; the run re-read Planning before the first delete and found %s.</p>"
            % (R(d["actor_name"]), R(d["actor_initials"]), R(d["signed_off_at"]), R(d["audit"]["audited_at"]),
               "a change, so it deleted nothing" if d["status"] == "refused_stale" else "no change"))


def _item_rows(items, R, H, reason_key):
    return [[R(i["table_name"]), R(i["field_display_name"]), R(i["planning_field_id"]), R(i["field_type"]) + (" (reference)" if i["field_type"] == "reference" else ""),
             R(OUTCOME_NAME.get(i["outcome"], i["outcome"])), H(i[reason_key] or ""), R(i.get("error_code") or "")] for i in items]


def sec_deleted(d, R, H):
    rows = _item_rows([i for i in d["items"] if i["decision"] == "delete"], R, H, "rationale_text_final")
    return "<h2>Fields approved for deletion, with their rationale</h2>" + _grid("Fields approved for deletion", ["Table", "Field", "Planning ID", "Type", "Outcome", "Rationale", "Error code"], rows)


def sec_kept(d, R, H):
    rows = _item_rows([i for i in d["items"] if i["decision"] == "keep"], R, H, "keep_reason")
    return "<h2>Fields kept, with the owner's reason</h2>" + _grid("Fields kept", ["Table", "Field", "Planning ID", "Type", "Outcome", "Why it was kept", "Error code"], rows)


def sec_failures(d, R, H):
    by = {}
    for i in d["items"]:
        if i["outcome"] == "failed":
            by.setdefault(i.get("error_code") or "no error code", []).append(i)
    rows = [[R(code), R(len(xs)), R(", ".join("%s.%s" % (x["table_name"], x["field_display_name"]) for x in xs))] for code, xs in sorted(by.items())]
    return ("<h2>Failures by code</h2><p>A failed field is not retried; it is proposed again by the next audit.</p>"
            + _grid("Failures by code", ["Error code", "Fields", "Which"], rows, 600))


def sec_verify(d, R, H):
    v = d.get("verify")
    if not v:
        return "<h2>Re-read after the run</h2><p>Not done: nothing was deleted.</p>"
    h = ["<h2>Re-read after the run</h2><p>%d record type(s) were read again.</p>" % v["checked"]]
    h.append("<h3>Deleted but still listed by Planning</h3>" + _grid("Still listed", ["Table", "Field", "Planning ID"],
                                                                  [[R(x["table_name"]), R(x["field_display_name"]), R(x["planning_field_id"])] for x in v["still_present"]], 600))
    h.append("<h3>Also gone, without a delete from this run</h3>" + _grid("Also gone", ["Table", "Field", "Planning ID", "Type"],
                                                                         [[R(x["table_name"]), R(x["field_display_name"]), R(x["planning_field_id"]), R(x["field_type"])] for x in v["also_gone"]], 600))
    if v["unreadable"]:
        h.append("<p class=\"bad\">Could not be read again: %s</p>" % R(", ".join("%s (%s)" % (x["table_name"], x["error_code"]) for x in v["unreadable"])))
    return "".join(h)


def sec_read_only(d, R, H):
    a = d["audit"]
    h = ["<h2>Read-only: not deletable here</h2>"]
    h.append("<h3>Fields not created by this tool</h3>" + _grid("Unrecognized fields", ["Table", "Field", "Planning ID", "Type", "Note"],
             [[R(x["table_name"]), R(x["field_display_name"]), R(x["planning_field_id"]), R(x["field_type"]), R(x["note"] + ("; it is the primary field" if x.get("primary") else ""))] for x in a["unrecognized"]]))
    h.append("<h3>Fields this tool made that are excluded another way</h3>" + _grid("Excluded another way", ["Table", "Field", "Planning ID", "Type", "Note"],
             [[R(x["table_name"]), R(x["field_display_name"]), R(x["planning_field_id"]), R(x["field_type"]), H(x["note"])] for x in a["other_excluded"]]))
    h.append("<h3>In this tool's map, no longer in Planning</h3>" + _grid("Missing from Planning", ["Table", "Field", "Planning ID", "Note"],
             [[R(x["table_name"]), R(x["field_display_name"]), R(x["planning_field_id"]), H(x["note"])] for x in a["map_missing"]]))
    h.append("<h3>Record types of tables set out of scope</h3>" + _grid("Record types that remain", ["Table", "Record type", "Set out by", "Decided at", "Reason given", "Note"],
             [[R(x["table_name"]), R(x["record_type_id"]), R(x["decided_by"]), R(x["decided_at"]), R(x["reason"]), R(x["note"])] for x in a["record_types_remaining"]]))
    if a["read_errors"]:
        h.append("<h3>Record types not checked</h3>" + _grid("Not checked", ["Table", "Record type", "Why"],
                 [[R(x["table_name"]), R(x["record_type_id"]), H(x["error"])] for x in a["read_errors"]], 600))
    return "".join(h)


def sec_fingerprint(d, R, H):
    return ("<h2>Fingerprint</h2><p>SHA-256 over the sorted table and field IDs the audit found: <span class=\"fp\">%s</span>. With the decisions (what was signed): "
            "<span class=\"fp\">%s</span>.</p>" % (R(d["audit"]["fingerprint"]), R(d["signed_fingerprint"])))


RECALC_INTRO = ("Each field below is out of scope by proxy, so it is not built. This section shows what each one computed, which inputs are lost (and the decision that put them "
                "out), what could be rebuilt from the inputs that remain, and what that rebuilt result would mean. A partial total always says so. Nothing here was sent to "
                "Workfront or created anywhere: a remainder is text only. The choice is Drop (the default) or rebuild later, with who, when and why.")
RECALC_CLASS = {"REDUCIBLE_ADDITIVE": "reducible: partial total", "REDUCIBLE_CHANGED_MEANING": "reducible: meaning changes", "NOT_REDUCIBLE": "not reducible", "": "broken link"}


def _recalc_choice(r):
    if not r.get("decision"):
        return "none (safe to lose)"
    text = "Drop" if r["decision"] == "drop" else "Rebuild later"
    if not r.get("saved"):
        return text + " (default, not saved)"
    return text + (" (decision predates a change)" if r.get("predates_change") else "")


def sec_recalc(d, R, H):
    """Recalculation candidates (docs/RECALC_CANDIDATES_SPEC.md): one row per field that is out of scope by proxy, as it stood when the run ended. Formula text is plain text:
    Table[Field] is never read as a bracketed name."""
    rows = d.get("recalc")
    if rows is None:
        return ""
    h = ["<h2>Recalculation candidates</h2><p>%s</p>" % _e(RECALC_INTRO)]
    if d.get("recalc_notes"):
        h.append("<p>Provisional until tested in DEV:</p><ul>%s</ul>" % "".join("<li>%s</li>" % R(n) for n in d["recalc_notes"]))
    cells = [[R(r["table_name"]), R(r["field_name"]) + " (" + R(r["field_id"]) + ")", R(r["kind"]), R(RECALC_CLASS.get(r["class"], r["class"])), R(r["source_readable"]),
              H(r["lost_inputs"]), R(r["remainder_readable"]), R(r["remainder_planning"] + (" (" + r["remainder_return_type"] + ")" if r["remainder_return_type"] else "")
                                                               if r["remainder_planning"] else r["remainder_planning_note"]),
              H(r["consequence"]), H(r["downstream_of"]), H(r["planning_status"]), R(_recalc_choice(r)), R(r.get("decided_by") or ""), R(r.get("decided_at") or ""), H(r.get("reason") or "")]
             for r in rows]
    h.append(_grid("Recalculation candidates", ["Table", "Field", "Kind", "Class", "Formula", "Lost inputs", "What could be rebuilt", "As Planning would be sent it",
                                                "What it would mean", "Downstream of", "In Planning", "Choice", "By", "At", "Reason"], cells, 1600))
    return "".join(h)


SECTIONS = [sec_summary, sec_signed, sec_deleted, sec_kept, sec_failures, sec_verify, sec_read_only, sec_recalc, sec_fingerprint]


def report_html(data, css, redact=lambda t: t, sections=None):
    """`data` is prunestale.run's result plus audit (the audit the owner signed), items (with table_name added), base_id, base_name, stage, workspace_id."""
    R = lambda x: _e(redact("" if x is None else str(x)))
    H = lambda x: nr.html(redact("" if x is None else str(x)))
    h = ['<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
         "<title>Prune stale fields report</title><style>%s%s%s</style></head><body><main>" % (css, EXTRA_CSS, nr.CSS)]
    h.append("<h1>Prune stale fields: report of run %s</h1>" % R(data["run_id"]))
    h.append('<p class="meta">Base %s, Planning stage %s, Workspace %s. Finished %s (UTC). Table and field names, IDs, types, decisions and error codes only: no record value is in this '
             "report.</p>" % (R(data.get("base_name") or data["base_id"]), R(data["stage"]), R(data["workspace_id"]), R(data.get("finished_at") or "")))
    for fn in sections or SECTIONS:
        h.append(fn(data, R, H))
    h.append("</main></body></html>")
    return "".join(h)


def write_report(data, out_dir, to_mhtml, css, redact=lambda t: t):
    """Write the report into out_dir and return its file name (no folder)."""
    os.makedirs(out_dir, exist_ok=True)
    name = file_name(data)
    with open(os.path.join(out_dir, name), "wb") as f:
        f.write(to_mhtml(report_html(data, css, redact), "Prune stale fields report"))
    return name
