#!/usr/bin/env python3
"""The repair order of a Run everything result, drawn as SVG for its report. Standard library only, no scripting.

Two columns. Left: the tables to repair, numbered. Right: the tables whose links wait for records of a table on the left; each arrow carries the number of links waiting. A table
can be in both columns. Records load without waiting for any other table (only links do), so no repair has to wait for another one: the tables other links wait on come first,
the one that frees the most links per missing record at the top; then the tables with a problem of their own that nothing waits on, by class and name. A table that only waits has
no number. The ratio is a guide to effort, not a measure of it, so each box also says what the repair is.

Table names, IDs, counts and fix labels only: never a record value or record ID. Deterministic: every list is sorted.
"""
from html import escape

import namedrefs as nr

# The few words a box has room for, per fix key of orchestrator.FIX (a test checks that every key has them).
SHORT = {"direction": "Decide a link direction", "name_clash": "Clear a name clash in Planning", "access": "Check the token and permissions",
         "extract": "Save its records again", "data": "Fix a refused value or type", "ref_cap": "Too many reference fields",
         "out_of_scope": "A link points out of scope", "too_many_links": "Too many links on a record", "not_found": "Check its record type exists",
         "waiting": "Load its records", "transient": "Run again: Planning was busy", "phase_a": "Run its own load first",
         "no_code": "Refused with no error code", "unknown": "See its Git-R-Done report"}
NO_FURTHER = ("waiting", "unknown")                 # not worth a second line: they name no repair of their own

PAD, HEAD, BOX_W, GAP_X, GAP_Y, LINE, PORT, NAME_MAX = 16, 24, 320, 230, 16, 16, 15, 40


def model(tables, waits, severity):
    """{"repairs": [...], "held": [...], "arrows": [...]} from the tables of orchestrator.table_summary after number_the_blocking, `waits` [{table_id (waiting),
    target_table_id, links}] and the class order `severity` (most severe first)."""
    by = {t["table_id"]: t for t in tables}
    arrows = [w for w in waits if w["links"] and w["table_id"] in by and w["target_table_id"] in by]
    held_up = {}
    for w in arrows:
        held_up.setdefault(w["target_table_id"], []).append(w)
    rank = {c: i for i, c in enumerate(severity)}
    repairs = []
    for tid, t in by.items():
        mine = held_up.get(tid, [])
        own_problem = t["class"] != "done" and t.get("fix_table_id") == tid
        if not (mine or own_problem):
            continue
        links = sum(w["links"] for w in mine)
        records = max(1, t.get("records_needed") or 0) if mine else 0
        first = t.get("unblock_key") if mine else t.get("own_key")
        then = t.get("own_key") if mine else None
        repairs.append({"table_id": tid, "table_name": t["table_name"], "class": t["class"], "links": links, "records": records, "tables": len(mine),
                        "refused": t.get("refused") or 0, "per_record": (float(links) / records) if records else 0.0,
                        "action": SHORT.get(first, SHORT["unknown"]), "then": SHORT[then] if then in SHORT and then != first and then not in NO_FURTHER else None})
    repairs.sort(key=lambda r: (0 if r["links"] else 1, -r["per_record"], -r["links"], rank.get(r["class"], len(rank)), r["table_name"].lower(), r["table_id"]))
    for n, r in enumerate(repairs, 1):
        r["order"] = n
    order = {r["table_id"]: r["order"] for r in repairs}
    held = []
    for tid in {w["table_id"] for w in arrows}:
        mine = [w for w in arrows if w["table_id"] == tid]
        held.append({"table_id": tid, "table_name": by[tid]["table_name"], "links": sum(w["links"] for w in mine),
                     "mean": float(sum(order[w["target_table_id"]] for w in mine)) / len(mine), "also": order.get(tid)})
    held.sort(key=lambda h: (h["mean"], h["table_name"].lower(), h["table_id"]))       # near the repairs they wait for, so fewer arrows cross
    row = {h["table_id"]: i for i, h in enumerate(held)}
    arrows = sorted(({"from": w["target_table_id"], "to": w["table_id"], "links": w["links"]} for w in arrows), key=lambda a: (order[a["from"]], row[a["to"]]))
    return {"repairs": repairs, "held": held, "arrows": arrows}


def _per(x):
    return "%d" % round(x) if x >= 10 or x == int(x) else "%.1f" % x


def repair_lines(r):
    """The text lines under a repair box's name."""
    out = [r["action"]]
    if r["links"]:
        out.append("%d missing record(s) hold %d link(s)" % (r["records"], r["links"]))
        out.append("%s link(s) per record, in %d table(s)" % (_per(r["per_record"]), r["tables"]))
    elif r["refused"]:
        out.append("%d refused record(s), no link waits" % r["refused"])
    else:
        out.append("No link in another table waits")
    if r["then"]:
        out.append("Then: %s" % r["then"])
    return out


def _clip(text):
    return text if len(text) <= NAME_MAX else text[:NAME_MAX - 1] + "\u2026"


def _box(x, y, h, title, lines, tip, first, redact):
    fill, stroke, width = ("#fde8e6", "#a62b1f", "2.5") if first else ("#ffffff", "#7b8498", "1.2")
    o = ['<g><title>%s</title><rect x="%d" y="%d" width="%d" height="%d" rx="6" fill="%s" stroke="%s" stroke-width="%s"/>' % (escape(redact(tip)), x, y, BOX_W, h, fill, stroke, width),
         '<text x="%d" y="%d" fill="#1d2330" font-weight="700">%s</text>' % (x + 10, y + 19, escape(_clip(redact(title))))]
    o += ['<text x="%d" y="%d" fill="#3a4256">%s</text>' % (x + 10, y + 19 + LINE * i, escape(line)) for i, line in enumerate(lines, 1)]
    o.append("</g>")
    return "".join(o)


def svg(m, redact=lambda t: t):
    """The diagram of a model() as inline SVG, or '' when there is nothing to repair."""
    if not m["repairs"]:
        return ""
    names = {r["table_id"]: r["table_name"] for r in m["repairs"]}
    names.update((h["table_id"], h["table_name"]) for h in m["held"])
    outs, ins = {}, {}
    for a in m["arrows"]:
        outs.setdefault(a["from"], []).append(a)
        ins.setdefault(a["to"], []).append(a)

    def stack(items, lines_of, ports_of):
        pos, y = {}, PAD + HEAD
        for it in items:
            lines = lines_of(it)
            h = max(28 + LINE * len(lines), 12 + PORT * ports_of(it))      # tall enough that the arrow labels at its edge never overlap
            pos[it["table_id"]] = (y, h, lines)
            y += h + GAP_Y
        return pos, y

    held_lines = lambda h: ["%d link(s) waiting" % h["links"]] + (["Also repair %d" % h["also"]] if h["also"] else [])
    left, bottom_l = stack(m["repairs"], repair_lines, lambda r: len(outs.get(r["table_id"], [])))
    right, bottom_r = stack(m["held"], held_lines, lambda h: len(ins.get(h["table_id"], [])))
    xl, xr = PAD, PAD + BOX_W + GAP_X
    width = (xr + BOX_W if m["held"] else xl + BOX_W) + PAD
    height = max(bottom_l, bottom_r) - GAP_Y + PAD

    def port(pos, tid, group, a):
        y, h, _lines = pos[tid]
        i = group[tid].index(a)
        return y + h / 2.0 + (i - (len(group[tid]) - 1) / 2.0) * PORT

    o = ['<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d" role="img" aria-label="Repair order diagram" style="font:12px sans-serif">'
         % (width, height, width, height),
         '<defs><marker id="rarr" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path d="M0,0 L10,5 L0,10 z" fill="#8a93a6"/></marker></defs>',
         '<text x="%d" y="%d" fill="#1d2330" font-weight="700">Repair, in this order</text>' % (xl, PAD + 8)]
    if m["held"]:
        o.append('<text x="%d" y="%d" fill="#1d2330" font-weight="700">Links held up</text>' % (xr, PAD + 8))
    labels = []
    for a in m["arrows"]:
        x1, y1, x2, y2 = xl + BOX_W, port(left, a["from"], outs, a), xr, port(right, a["to"], ins, a)
        tip = "%d link(s) in %s wait for records of %s." % (a["links"], nr.ref(names[a["to"]], a["to"]), nr.ref(names[a["from"]], a["from"]))
        start = x1 + 70                                              # the straight first part carries the count
        mid = (start + x2) / 2.0
        o.append('<path d="M%g,%g L%g,%g C%g,%g %g,%g %g,%g" fill="none" stroke="#8a93a6" stroke-width="1.3" marker-end="url(#rarr)"><title>%s</title></path>'
                 % (x1, y1, start, y1, mid, y1, mid, y2, x2, y2, escape(redact(tip))))
        labels.append('<text x="%g" y="%g" fill="#1d2330" stroke="#ffffff" stroke-width="4" paint-order="stroke">%d link(s)</text>' % (x1 + 8, y1 + 4, a["links"]))
    o += labels
    for r in m["repairs"]:
        y, h, lines = left[r["table_id"]]
        tip = "Repair %d: %s. %s." % (r["order"], nr.ref(r["table_name"], r["table_id"]), ". ".join(lines))
        o.append(_box(xl, y, h, "%d. %s" % (r["order"], r["table_name"]), lines, tip, r["order"] == 1, redact))
    for held in m["held"]:
        y, h, lines = right[held["table_id"]]
        tip = "%s: %d link(s) wait for records of other tables." % (nr.ref(held["table_name"], held["table_id"]), held["links"])
        o.append(_box(xr, y, h, held["table_name"], lines, tip, False, redact))
    o.append("</svg>")
    return "".join(o)
