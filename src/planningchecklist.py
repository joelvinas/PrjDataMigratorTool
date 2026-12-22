#!/usr/bin/env python3
"""The Planning checklist: every Airtable field the build did NOT create in Workfront Planning as itself, why, and what a person does by hand in Planning, as a checklist with an
Easy / Medium / Hard rating on every line so the hand work can be scoped. Read-only: it reads the SQLite database and sends nothing to Airtable, Planning or Core. Standard library only.

    markdown(model)        -> bytes        the detail: one markdown document, one item per field with its ID (planning_checklist.md)
    build(conn)            -> model        the lines, computed from what the database already holds
    sheets(model)          -> [(name, header, rows[, extra])]   Actions (one row per field, drop-downs) and Summary (formulas over Actions): the tracking workbook planning_actions.xlsx
    xlsx_bytes(sheets)     -> bytes        one .xlsx workbook (hand-written with zipfile: no library)
    actions_csv_bytes(sheets) -> bytes     the fallback: the Actions sheet alone as a CSV (planning_actions.csv)
    python src/planningchecklist.py --db <path> --out <dir> [--format both|md|xlsx|csv|all]   (no server, Git-R-Done or Run everything needed: it reads the saved database)

What is listed (one line per field): a lookup, rollup or count (Planning's API cannot create one); a formula held back because it reads a link, or a formula never built, refused, or
loaded as PRE- text; a link field with no reference field in Planning yet; an attachment field (Git-R-Done does not create it); any other field Go was refused or has not tried.
What is NOT listed, and is named in the Summary instead: a table a person set out of scope (with who, when and why), a field out of scope by proxy, a field a person removed, a field
merged into another by a consolidation group, and any field already in Planning as itself.

Two files: the markdown holds the detail (why, what to do, definitions) and is read; the workbook holds one row per action, by the same ID, for Status (drop-down), Assigned to, Estimated and
Actual hours, and its Summary tabulates them with formulas. The rating is a deterministic, PROVISIONAL rule (rate_*) with its reason in the markdown; it counts steps, not hours.
Metadata only: names, IDs, types, formula and definition text, reasons and error CODES. Never a record value or a token, and never Planning's own error text (it can repeat a value).
Deterministic: sorted iteration, fixed zip timestamps, no clock, no network, no model."""
import argparse
import csv
import io
import os
import re
import sqlite3
import sys
import urllib.parse
import zipfile
from xml.sax.saxutils import escape as _xml_escape

import calcparse as cp
import emergency as em
import namedrefs as nr
import recalcflag as rf
import scopecascade as sc

COMPUTED = ("formula", "rollup", "multipleLookupValues", "count")
LINK_TYPE, ATTACH_TYPE = "multipleRecordLinks", "multipleAttachments"
NO_RUN = "no run"
NO_WORKSPACE = "Not in a Workspace yet (no record type was created for the table)"
LEVELS = ("Easy", "Medium", "Hard")
SHEET_NAMES = ("Actions", "Summary")
STATUSES = ("Not started", "In progress", "Blocked", "Done")
ACTION_HEAD = ["ID", "Workspace", "Table", "Table ID", "Field", "Field ID", "Airtable type", "Category", "Difficulty", "What to do in Workfront Planning", "Do this after", "Status", "Assigned to",
               "Estimated hours", "Actual hours", "Notes"]
STATUS_COL, DIFF_COL, TABLE_COL, WS_COL, EST_COL, ACT_COL, LAST_ROW = "L", "I", "C", "B", "N", "O", 2000      # the Actions columns the Summary formulas and the drop-downs use
# the order of a hand build in one table: the reference fields first (the links must exist), then what reads through them, then the rest
PHASES = {1: "Link field", 2: "Lookup, rollup or count", 3: "Formula held back (reads a link)", 4: "Formula", 5: "Replace a PRE- field", 6: "Other field", 7: "Attachment"}


def _has(conn, name):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type IN ('table','view') AND name=?", (name,)).fetchone() is not None


def _lower(s):
    return str(s or "").lower()


class Formula(str):
    """A spreadsheet formula (written without the leading =): safe_cell and the writers pass it through as a formula, never as text."""


def safe_cell(v):
    """A text cell for a spreadsheet: a text that starts with = + - or @ gets a leading apostrophe so Excel reads it as text, never as a formula. Numbers and blanks pass through."""
    if isinstance(v, Formula):
        return v
    if v is None:
        return ""
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, int):
        return v
    v = str(v)
    return "'" + v if v[:1] in ("=", "+", "-", "@") else v


def _latest_results(conn):
    """{airtable_field_id: row} from emergency_field_results: per field its row of the latest run (run_at, then run_id, then result_id). The error TEXT is never read."""
    if not _has(conn, "emergency_field_results"):
        return {}
    best = {}
    cols = ("airtable_field_id", "table_id", "run_id", "run_at", "outcome", "planning_field_id", "planning_name", "error_code")
    for r in conn.execute("SELECT %s FROM emergency_field_results ORDER BY run_at, run_id, result_id" % ", ".join(cols)):
        d = dict(zip(cols, tuple(r)))
        best[d["airtable_field_id"]] = d                       # the last row wins: ascending order
    return best


def _planning_names(conn):
    """{Planning field ID: the name sent}, from the loader's ID map, so a PRE- name shows as sent."""
    out = {}
    if _has(conn, "load_id_map"):
        for r in conn.execute("SELECT workfront_id, name FROM load_id_map WHERE system='planning' AND kind='field' AND status='created' AND workfront_id IS NOT NULL ORDER BY environment, workspace_key, temp_id"):
            out[r[0]] = r[1]
    return out


def readable_definition(d, cat, label):
    """The formula (or the lookup, rollup or count path) of field `d`, written Table[Field]; raw IDs never appear except for a reference the schema does not hold."""
    fid, dtype = d["field_id"], d["data_type"]
    if dtype != "formula":
        path = label(fid)
        formula = (d.get("formula_text") or "").strip()
        return "%s: %s" % (path, formula) if (dtype == "rollup" and formula) else path
    text = d.get("formula_text") or ""
    resolve = lambda name, t=d["table_id"]: cat.id_by_name(t, name)
    try:
        return rf.render_readable(cp.parse(text), label, resolve)
    except cp.ParseError:
        return re.sub(r"\{(fld[A-Za-z0-9]+)\}", lambda m: label(m.group(1)), text)


# ------------------------------------------------------------------ the difficulty rules (provisional: they count steps, not hours)
def rate_formula(nrefs, reads_computed, blocked, held, length):
    """(level, why) for a formula. Hard (owner's calibration, 22 December 2026: a complex formula that reads fields which must be built first is hard): no translation exists, or it
    depends on other computed fields or on a value that comes through a link, so something must exist before it can be built. Medium: it has no dependency but reads four or more
    fields, or its text is over 200 characters. Easy: a short formula over plain fields."""
    if blocked:
        return "Hard", "no automatic translation: " + "; ".join(blocked)
    if reads_computed:
        return "Hard", "it depends on %d other computed field(s) that must be built first" % reads_computed
    if held:
        return "Hard", "it depends on a value that comes through a link, so the links and lookups must exist first"
    if nrefs >= 4 or length > 200:
        return "Medium", "no dependency, but it reads %d field(s) and is %d characters long" % (nrefs, length)
    return "Easy", "a short formula that reads %d plain field(s)" % nrefs


def rate_lookup(kind, source_computed, chained):
    """(level, why) for a lookup, rollup or count. A count is Easy. A lookup of a plain field is Easy (owner's calibration: create a linked field from the reference field and keep the default name). A rollup is Medium (its function must be set). A lookup or rollup whose source is
    itself a lookup, rollup, count or formula, or that goes through a second link, is Hard."""
    if source_computed or chained:
        return "Hard", "its source is itself computed or goes through another link, so the chain must be built in order"
    if kind == "rollup":
        return "Medium", "a rollup: the function and the filter must be set by hand"
    return "Easy", "a %s through one link to a plain field" % kind


def raise_to(level, floor):
    return LEVELS[max(LEVELS.index(level), LEVELS.index(floor))]


# ------------------------------------------------------------------ the files
FIXED_TIME = (2026, 1, 1, 0, 0, 0)
_BAD_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")
CELL_LIMIT = 32000


def _col(i):
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def _cell_xml(ref, v, style):
    if isinstance(v, Formula):
        return '<c r="%s" s="%d"><f>%s</f></c>' % (ref, style, _xml_escape(str(v)))
    if isinstance(v, int) and not isinstance(v, bool):
        return '<c r="%s" s="%d"><v>%d</v></c>' % (ref, style, v)
    text = _BAD_XML.sub("", "" if v is None else str(v))
    if len(text) > CELL_LIMIT:
        text = text[:CELL_LIMIT] + " ...[cut]"
    return '<c r="%s" s="%d" t="inlineStr"><is><t xml:space="preserve">%s</t></is></c>' % (ref, style, _xml_escape(text))


def _sheet_xml(header, rows, extra=None):
    widths = [min(60, max(10, len(str(h)) + 2, *(min(60, len(str(r[i])) + 2) for r in rows[:300] if i < len(r)))) if rows else max(10, len(str(h)) + 2) for i, h in enumerate(header)]
    cols = "".join('<col min="%d" max="%d" width="%d" customWidth="1"/>' % (i + 1, i + 1, w) for i, w in enumerate(widths))
    body = ['<row r="1">' + "".join(_cell_xml("%s1" % _col(i), h, 1) for i, h in enumerate(header)) + "</row>"]
    for n, row in enumerate(rows, start=2):
        body.append('<row r="%d">' % n + "".join(_cell_xml("%s%d" % (_col(i), n), v, 0) for i, v in enumerate(row)) + "</row>")
    last = "%s%d" % (_col(len(header) - 1), max(1, len(rows) + 1))
    dv = ""
    if extra and extra.get("validations"):
        dv = '<dataValidations count="%d">%s</dataValidations>' % (len(extra["validations"]), "".join(
            ('<dataValidation type="list" allowBlank="1" showErrorMessage="1" sqref="%s"><formula1>%s</formula1></dataValidation>' % (rng, _xml_escape('"%s"' % ",".join(opts))))
            if kind == "list" else ('<dataValidation type="decimal" operator="greaterThanOrEqual" allowBlank="1" showErrorMessage="1" sqref="%s"><formula1>0</formula1></dataValidation>' % rng)
            for rng, kind, opts in extra["validations"]))
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>'
            '<sheetFormatPr defaultRowHeight="15"/><cols>%s</cols><sheetData>%s</sheetData><autoFilter ref="A1:%s"/>%s</worksheet>' % (cols, "".join(body), last, dv))


def _zip(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files:
            info = zipfile.ZipInfo(name, FIXED_TIME)
            info.compress_type, info.external_attr = zipfile.ZIP_DEFLATED, 0o600 << 16
            z.writestr(info, data if isinstance(data, bytes) else data.encode("utf-8"))
    return buf.getvalue()


def xlsx_bytes(sheet_list):
    """One .xlsx workbook: a bold, frozen header row and a filter on every sheet; text is stored as inline strings. Byte-identical for the same input."""
    n = len(sheet_list)
    ct = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
          '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>'
          '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
          '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
          + "".join('<Override PartName="/xl/worksheets/sheet%d.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>' % (i + 1) for i in range(n)) + "</Types>")
    rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
    wb = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
          'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
          + "".join('<sheet name="%s" sheetId="%d" r:id="rId%d"/>' % (_xml_escape(name, {'"': "&quot;"}), i + 1, i + 1) for i, (name, *_rest) in enumerate(sheet_list)) + '</sheets><calcPr fullCalcOnLoad="1"/></workbook>')
    wrels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
             + "".join('<Relationship Id="rId%d" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet%d.xml"/>' % (i + 1, i + 1) for i in range(n))
             + '<Relationship Id="rId%d" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>' % (n + 1))
    styles = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
              '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font><font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
              '<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>'
              '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
              '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
              '<cellXfs count="2"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/><xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/></cellXfs>'
              '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>')
    files = [("[Content_Types].xml", ct), ("_rels/.rels", rels), ("xl/workbook.xml", wb), ("xl/_rels/workbook.xml.rels", wrels), ("xl/styles.xml", styles)]
    files += [("xl/worksheets/sheet%d.xml" % (i + 1), _sheet_xml(sh[1], sh[2], sh[3] if len(sh) > 3 else None)) for i, sh in enumerate(sheet_list)]
    return _zip(files)


def actions_csv_bytes(sheet_list):
    """The fallback: the Actions sheet alone as one CSV (UTF-8 with a byte order mark so Excel reads it). No formulas: the Summary needs the workbook."""
    _name, head, rows = sheet_list[0][:3]
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(head)
    w.writerows(rows)
    return b"\xef\xbb\xbf" + buf.getvalue().encode("utf-8")


# ------------------------------------------------------------------ one checklist line
def workspace_label(environment, workspace_id):
    """'dev / Workspace ws123': the stage a record type was created in and its Planning Workspace."""
    return "%s / Workspace %s" % (environment, workspace_id or "(unknown)")


def _line(base, phase, why, todo, after, level, level_why, definition="", planning_now="", code=""):
    r = {"base_id": "", "table": "", "table_id": "", "field": "", "field_id": "", "type": ""}
    r.update(base)
    r.update(phase=phase, category=PHASES[phase], why=why, todo=todo, after=after, level=level, level_why=level_why, definition=definition, planning_now=planning_now, code=code)
    return r


def _now(name, pid):
    return nr.ref(name, pid) if name and pid else (name or "")


def computed_line(base, d, res, definition, held, held_why, level_inputs):
    """The checklist line of a formula, rollup, lookup or count not built as a real Planning field. `res` is its latest Git-R-Done row or None."""
    me, tbl = nr.ref(d["field_name"], d["field_id"]), nr.ref(base["table"], base["table_id"])
    outcome = res["outcome"] if res else NO_RUN
    code = (res or {}).get("error_code") or ""
    now = _now((res or {}).get("planning_name"), (res or {}).get("planning_field_id"))
    snapshot = bool(res and (outcome == "pre-converted" or (outcome == "clean" and d["data_type"] != "formula")))
    replace = (" Then delete the text field %s that stands in for it, once the new field shows the right values." % now) if snapshot and now else ""
    broken = "; Airtable reports this field as broken" if d.get("is_valid") == 0 else ""
    if d["data_type"] != "formula":
        kind = {"multipleLookupValues": "lookup", "rollup": "rollup", "count": "count"}.get(d["data_type"], d["data_type"])
        level, lw = rate_lookup(kind, level_inputs["source_computed"], False)
        return _line(base, 2, "Planning's API cannot create a %s, so it is made by hand once the links are set%s." % (kind, broken),
                     "In %s add a %s field named %s that reads: %s.%s" % (tbl, kind, me, definition or "(no definition found: read it in Airtable)", replace),
                     "The link it goes through is set (the links pass has run for %s)." % tbl, level, lw, definition, now, code)
    level, lw = rate_formula(level_inputs["nrefs"], level_inputs["reads_computed"], level_inputs["blocked"], bool(held), level_inputs["length"])
    todo = "In %s add a formula field named %s that does the same as: %s. Write each reference as {Planning field name}.%s" % (tbl, me, definition, replace)
    if held:
        return _line(base, 3, (held_why or "It reads a value that comes through a link.") + broken, todo, "Every lookup, rollup and link it reads exists in Planning (steps 1 and 2 above).", level, lw, definition, now, code)
    if outcome == "pre-converted":
        return _line(base, 5, "Planning refused the formula type, so it was loaded as PRE- text%s%s." % (" (error %s)" % code if code else "", broken),
                     "In %s rebuild %s as a formula field that does: %s. Check the values against Airtable, then delete the PRE- text field %s." % (tbl, me, definition, now or "that stands in for it"),
                     "The fields it reads are in Planning.", raise_to(level, "Medium"), lw + "; plus the check and the delete of the PRE- field", definition, now, code)
    if outcome == "failed":
        return _line(base, 4, "Both attempts to create it were refused%s; it is not in Planning%s." % (" (error %s)" % code if code else "", broken), todo, "The fields it reads are in Planning.", level, lw, definition, now, code)
    if outcome == NO_RUN:
        return _line(base, 4, "Git-R-Done has not run for this field, so nothing was tried%s." % broken,
                     "Run Go for %s first. If the formula is still not in Planning afterwards: add a formula field named %s that does: %s." % (tbl, me, definition), "Go has run for the table.", level, lw, definition, now, code)
    return _line(base, 4, "Git-R-Done did not create it%s." % broken, todo, "The fields it reads are in Planning.", level, lw, definition, now, code)


def plain_line(base, d, tname, res, made, direction):
    """The checklist line of an ordinary field (not a formula, rollup, lookup or count) that is not in Planning as itself, or None when it is. `made`: the loader's ID map holds a created
    Planning field for it. `direction` for a link: True decided, False undecided, None no direction data."""
    fid, dtype = d["field_id"], d["data_type"]
    me, tbl = nr.ref(d["field_name"], fid), nr.ref(base["table"], base["table_id"])
    if dtype == LINK_TYPE:
        if made:
            return None
        if not d.get("linked_table_id"):
            return _line(base, 1, "Airtable does not name the table this link points to, so the links pass cannot make it.", "In %s add a reference field named %s by hand, pointing to the right record type." % (tbl, me),
                         "Both record types are in Planning.", "Medium", "the target table must be worked out first")
        target = nr.ref(tname(d["linked_table_id"]), d["linked_table_id"])
        undecided = direction is False
        return _line(base, 1, "The reference field is not in Planning yet." + (" Nobody has decided the direction of this link pair, so the links pass leaves it out." if undecided else ""),
                     ("First decide the direction on the Link directions page, then run the links pass. " if undecided else "Run the links pass. ") +
                     "If Planning still refuses it, add a reference field named %s in %s that points to %s (no back reference), then set its links." % (me, tbl, target),
                     "Both record types are in Planning and their records are loaded.", "Medium" if undecided else "Easy",
                     "a decision on the pair is needed first" if undecided else "the links pass makes it; by hand only if refused", "links to %s" % target)
    if dtype == ATTACH_TYPE:
        return _line(base, 7, "Git-R-Done does not create or load attachment fields.", "In %s add a file or attachment field named %s, then bring the files across." % (tbl, me),
                     "The record type is in Planning.", "Hard", "the files themselves must be moved, not only the field made")
    if res is None:
        return _line(base, 6, "Git-R-Done has not run for this field.", "Run Go for %s. If %s is still not in Planning afterwards, add it by hand as a %s field." % (tbl, me, dtype),
                     "The record type is in Planning.", "Easy", "Go makes it; nothing by hand unless it is refused")
    code = res.get("error_code") or ""
    now = _now(res.get("planning_name"), res.get("planning_field_id"))
    if res["outcome"] == "failed":
        return _line(base, 6, "Both attempts to create it were refused%s; it is not in Planning." % (" (error %s)" % code if code else ""),
                     "In %s add a %s field named %s by hand, then load its values." % (tbl, dtype, me), "The record type is in Planning.", "Easy", "one field and its values", planning_now=now, code=code)
    if res["outcome"] == "pre-converted":
        return _line(base, 5, "Planning refused the real type, so it was loaded as PRE- text%s." % (" (error %s)" % code if code else ""),
                     "In %s change %s to a %s field (or add one and move the values), then delete or rename the PRE- text field." % (tbl, now or me, dtype), "", "Medium",
                     "the values must be moved and checked", planning_now=now, code=code)
    return None


# ------------------------------------------------------------------ building the model
def build(conn):
    """{lines, left_out: {tables, proxy, removed, merged}, counts}. Reads only."""
    saved = conn.row_factory
    conn.row_factory = sqlite3.Row
    try:
        return _build(conn)
    finally:
        conn.row_factory = saved


def _build(conn):
    results, planning_names = _latest_results(conn), _planning_names(conn)
    made_fields = {r[0] for r in conn.execute("SELECT airtable_field_id FROM load_id_map WHERE system='planning' AND kind='field' AND status='created' AND workfront_id IS NOT NULL AND airtable_field_id IS NOT NULL")} \
        if _has(conn, "load_id_map") else set()
    try:
        import linkdirections as ld
        link_states = ld.field_states(conn) or {}
    except Exception:
        link_states = {}
    workspaces = {}                                       # {table_id: sorted labels of the Workspaces its record type was created in}
    if _has(conn, "load_id_map"):
        for r in conn.execute("SELECT table_id, environment, workspace_id FROM load_id_map WHERE system='planning' AND kind='record_type' AND status='created' AND workfront_id IS NOT NULL "
                              "AND table_id IS NOT NULL ORDER BY environment, workspace_key, table_id"):
            workspaces.setdefault(r[0], set()).add(workspace_label(r[1], r[2]))
    model = {"lines": [], "left_tables": [], "left": {"proxy": 0, "removed": 0, "merged": 0, "built": 0}}
    for base in [r[0] for r in conn.execute("SELECT DISTINCT base_id FROM airtable_tables ORDER BY base_id")]:
        cat = em.formula_catalog(conn, base)
        out, scoped, merged = sc.out_decisions(conn, base), cat.out_of_scope, em.merged_field_ids(conn, base)
        label = rf.readable_label(cat.f, cat.tables)
        holds_by_table = {}

        def holds(t, cat=cat, holds_by_table=holds_by_table):
            if t not in holds_by_table:
                try:
                    holds_by_table[t] = em.link_holds(cat, t)
                except Exception:
                    holds_by_table[t] = {}
            return holds_by_table[t]

        def tname(t, cat=cat):
            return cat.tables.get(t, t)

        for t, o in sorted(out.items()):
            n = conn.execute("SELECT COUNT(*) FROM airtable_fields WHERE table_id=?", (t,)).fetchone()[0]
            model["left_tables"].append({"table": o["table_name"], "table_id": t, "decision": sc.decision_text(o), "fields": n})
        for fid in sorted(cat.f, key=lambda i: (_lower(cat.tables.get(cat.f[i]["table_id"])), cat.f[i]["table_id"], _lower(cat.f[i]["field_name"]), i)):
            d = cat.f[fid]
            t = d["table_id"]
            if t in out:
                continue
            if fid in scoped and not d["abandoned"] and fid not in merged:
                model["left"]["proxy"] += 1
                continue
            if d["abandoned"]:
                model["left"]["removed"] += 1
                continue
            if fid in merged:
                model["left"]["merged"] += 1
                continue
            res = results.get(fid)
            base_row = {"base_id": base, "table": tname(t), "table_id": t, "field": d["field_name"], "field_id": fid, "type": d["data_type"]}
            if d["data_type"] in COMPUTED:
                if res and res["outcome"] == "clean" and d["data_type"] == "formula":
                    model["left"]["built"] += 1
                    continue
                held = holds(t).get(fid)
                held_why = held["reason"] if isinstance(held, dict) and held.get("reason") else ""
                if d["data_type"] == "formula":
                    plan = cat.plan(fid)
                    refs = [r for r in plan["refs"] if r in cat.f]
                    inputs = {"nrefs": len(plan["refs"]), "reads_computed": sum(1 for r in refs if cat.f[r]["data_type"] in COMPUTED), "blocked": list(plan["blocked"]), "length": len(d.get("formula_text") or "")}
                else:
                    src = cat.f.get(d.get("source_field_id") or "")
                    inputs = {"source_computed": bool(src and src["data_type"] in COMPUTED + (LINK_TYPE,))}
                line = computed_line(base_row, d, dict(res, planning_name=planning_names.get(res["planning_field_id"]) or res["planning_name"]) if res else None, readable_definition(d, cat, label), held, held_why, inputs)
            else:
                line = plain_line(base_row, d, tname, dict(res, planning_name=planning_names.get(res["planning_field_id"]) or res["planning_name"]) if res else None, fid in made_fields, link_states.get(fid))
            if line:
                line["workspaces"] = sorted(workspaces.get(t, ())) or [NO_WORKSPACE]
                model["lines"].append(line)
    model["lines"].sort(key=lambda r: (_lower(r["table"]), r["table_id"], r["phase"], _lower(r["field"]), r["field_id"]))
    for n, r in enumerate(model["lines"], start=1):        # the same ID in the markdown and the spreadsheet: it ties an item to its row
        r["id"] = "PC-%03d" % n
    return model


# ------------------------------------------------------------------ the sheets
def _count_by(rows, key):
    out = {}
    for r in rows:
        out[r[key]] = out.get(r[key], 0) + 1
    return sorted(out.items(), key=lambda kv: (_lower(kv[0]), kv[0]))


def sheets(model):
    """[(name, header, rows[, extra])]: Actions (one row per field, with drop-downs for Status and a numeric check on the hours) and Summary (formulas over the Actions sheet, so the counts
    and hours follow what people enter). The detail of each action is in the markdown, found by the ID."""
    lines = model["lines"]
    last = LAST_ROW
    rng = lambda col: "Actions!$%s$2:$%s$%d" % (col, col, last)
    rows = [[r["id"], "; ".join(r["workspaces"]), r["table"], r["table_id"], r["field"], r["field_id"], r["type"], r["category"], r["level"], r["todo"], r["after"], STATUSES[0], "", "", "", ""] for r in lines]
    valid = [("%s2:%s%d" % (STATUS_COL, STATUS_COL, last), "list", STATUSES), ("%s2:%s%d" % (DIFF_COL, DIFF_COL, last), "list", LEVELS),
             ("%s2:%s%d" % (EST_COL, EST_COL, last), "decimal", None), ("%s2:%s%d" % (ACT_COL, ACT_COL, last), "decimal", None)]
    s = [["Actions", "Total actions", Formula('COUNTA(%s)' % rng("A")), ""]]
    for st in STATUSES:
        s.append(["Status", st, Formula('COUNTIF(%s,"%s")' % (rng(STATUS_COL), st)), ""])
    s.append(["Status", "Percent done (%)", Formula("IF(C2=0,0,ROUND(100*COUNTIF(%s,\"Done\")/C2,0))" % rng(STATUS_COL)), "Done as a share of all actions"])
    s.append(["Hours", "Estimated, all actions", Formula("SUM(%s)" % rng(EST_COL)), "from the Estimated hours column"])
    s.append(["Hours", "Actual, all actions", Formula("SUM(%s)" % rng(ACT_COL)), "from the Actual hours column"])
    s.append(["Hours", "Estimated, still open", Formula('SUMIFS(%s,%s,"<>Done")' % (rng(EST_COL), rng(STATUS_COL))), "actions not Done"])
    for lv in LEVELS:
        s.append(["Difficulty", lv + ": actions", Formula('COUNTIF(%s,"%s")' % (rng(DIFF_COL), lv)), "a provisional rating that counts steps, not hours"])
        s.append(["Difficulty", lv + ": done", Formula('COUNTIFS(%s,"%s",%s,"Done")' % (rng(DIFF_COL), lv, rng(STATUS_COL))), ""])
        s.append(["Difficulty", lv + ": estimated hours", Formula('SUMIFS(%s,%s,"%s")' % (rng(EST_COL), rng(DIFF_COL), lv)), ""])
        s.append(["Difficulty", lv + ": actual hours", Formula('SUMIFS(%s,%s,"%s")' % (rng(ACT_COL), rng(DIFF_COL), lv)), ""])
    for tn, ti in sorted({(r["table"], r["table_id"]) for r in lines}, key=lambda p: (_lower(p[0]), p[1])):
        cond = '%s,"%s"' % (rng(TABLE_COL), tn.replace('"', '""'))
        s.append(["By table", tn, Formula("COUNTIF(%s)" % cond), ""])
        s.append(["By table", tn + ": done", Formula('COUNTIFS(%s,%s,"Done")' % (cond, rng(STATUS_COL))), ""])
        s.append(["By table", tn + ": estimated hours", Formula("SUMIFS(%s,%s)" % (rng(EST_COL), cond)), ""])
    for w in sorted({w for r in lines for w in r["workspaces"]}):
        cond = '%s,"*%s*"' % (rng(WS_COL), w.replace('"', '""'))
        s.append(["By Workspace", w, Formula("COUNTIF(%s)" % cond), ""])
        s.append(["By Workspace", w + ": done", Formula('COUNTIFS(%s,%s,"Done")' % (cond, rng(STATUS_COL))), ""])
        s.append(["By Workspace", w + ": estimated hours", Formula("SUMIFS(%s,%s)" % (rng(EST_COL), cond)), ""])
    summary_head = ["Section", "Item", "Value", "Note"]
    # a header + the rows each get safe_cell; the Summary's first column is Section, so the row numbers in C2 above are the first data row
    cleaned = lambda rs: [[safe_cell(x) for x in row] for row in rs]
    return [("Actions", ACTION_HEAD, cleaned(rows), {"validations": valid}), ("Summary", summary_head, cleaned(s))]


def _md(text):
    """Text for one markdown line: a line break or a backtick would break the layout."""
    return re.sub(r"\s+", " ", str(text or "")).replace("`", "'").strip()


def markdown(model):
    """The checklist as one markdown document: a summary, then one section per table with a checkbox item per field, in the order to do them. Each item carries its ID (the same ID is the row in the tracking spreadsheet), its rating, why, what to do,
    what must come first and the definition. Names are bracketed (namedrefs). Deterministic."""
    lines = model["lines"]
    out = ["# Planning checklist", "",
           "Every field the build did not create in Workfront Planning as itself, why, and what to do by hand. Read from the saved database only: nothing was sent to Airtable, Planning or Core.",
           "The Easy / Medium / Hard rating is a provisional rule that counts steps, not hours: Easy is a single click or a short formula over plain fields, Medium is a rollup, a long formula or a decision first, "
           "Hard is anything that depends on fields that must be built first, or on moving files.", "",
           "## Summary", "", "| Difficulty | Fields |", "|---|---|"]
    out += ["| %s | %d |" % (lv, sum(1 for r in lines if r["level"] == lv)) for lv in LEVELS]
    out += ["| **Total** | **%d** |" % len(lines), "", "| Category | Easy | Medium | Hard |", "|---|---|---|---|"]
    for name, _n in _count_by(lines, "category"):
        out.append("| %s | %s |" % (name, " | ".join(str(sum(1 for r in lines if r["category"] == name and r["level"] == lv)) for lv in LEVELS)))
    out += ["", "| Table | Easy | Medium | Hard | Total |", "|---|---|---|---|---|"]
    tables = sorted({(r["table"], r["table_id"]) for r in lines}, key=lambda p: (_lower(p[0]), p[1]))
    for tn, ti in tables:
        mine = [r for r in lines if r["table_id"] == ti]
        out.append("| %s | %s | %d |" % (nr.ref(tn, ti), " | ".join(str(sum(1 for r in mine if r["level"] == lv)) for lv in LEVELS), len(mine)))
    out += ["", "| Workspace | Easy | Medium | Hard | Total |", "|---|---|---|---|---|"]
    for w in sorted({w for r in lines for w in r["workspaces"]}):
        mine = [r for r in lines if w in r["workspaces"]]
        out.append("| %s | %s | %d |" % (w, " | ".join(str(sum(1 for r in mine if r["level"] == lv)) for lv in LEVELS), len(mine)))
    out += ["", "### Left out of this list", ""]
    for ex in model["left_tables"]:
        out.append("- Table %s is out of scope (%d field(s)): %s" % (nr.ref(ex["table"], ex["table_id"]), ex["fields"], ex["decision"]))
    left = model["left"]
    out += ["- %d field(s) are out of scope by proxy: they rely on a table set out of scope, and are never created." % left["proxy"],
            "- %d field(s) were removed by a person (each has who, when and why)." % left["removed"],
            "- %d field(s) were merged into another field by a consolidation group." % left["merged"],
            "- %d formula(s) are already in Planning as real formulas." % left["built"], ""]
    for tn, ti in tables:
        out += ["## %s" % nr.ref(tn, ti), "", "Workspace: %s" % "; ".join(next(x["workspaces"] for x in lines if x["table_id"] == ti)), ""]
        phase = None
        for r in [x for x in lines if x["table_id"] == ti]:
            if r["phase"] != phase:
                phase = r["phase"]
                out += ["### %s" % r["category"], ""]
            out.append("- **%s** %s (%s) - **%s**" % (r["id"], nr.ref(r["field"], r["field_id"]), r["type"], r["level"]))
            out.append("  - Why not created: %s" % _md(r["why"]))
            out.append("  - To do: %s" % _md(r["todo"]))
            if r["after"]:
                out.append("  - Do this after: %s" % _md(r["after"]))
            if r["definition"]:
                out.append("  - Definition: `%s`" % _md(r["definition"]))
            if r["planning_now"]:
                out.append("  - In Planning now: %s" % _md(r["planning_now"]))
            if r["code"]:
                out.append("  - Error code: %s" % _md(r["code"]))
            out.append("  - Why %s: %s" % (r["level"], _md(r["level_why"])))
        out.append("")
    return ("\n".join(out) + "\n").encode("utf-8")


def page_data(model):
    """The model as the Manual steps page shows it: every line (IDs, names, types, category, rating, sentences, definition, error code) and what is left out. No value, no token."""
    keys = ("id", "workspaces", "table", "table_id", "field", "field_id", "type", "category", "level", "level_why", "why", "todo", "after", "definition", "planning_now", "code")
    return {"lines": [{k: r[k] for k in keys} for r in model["lines"]], "left_tables": model["left_tables"], "left": model["left"]}


def files(conn, fmt="md"):
    """(bytes, content type, file name) for a connection. 'md' is the detailed markdown, 'xlsx' the tracking workbook (Actions and Summary), 'csv' the Actions sheet alone."""
    model = build(conn)
    if fmt == "md":
        return markdown(model), "text/markdown; charset=utf-8", "planning_checklist.md"
    sh = sheets(model)
    if fmt == "csv":
        return actions_csv_bytes(sh), "text/csv; charset=utf-8", "planning_actions.csv"
    return xlsx_bytes(sh), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "planning_actions.xlsx"


def main(argv=None):
    ap = argparse.ArgumentParser(description="Write the Planning checklist (read-only: nothing is sent to Airtable, Planning or Core).")
    ap.add_argument("--db", required=True, help="path of the SQLite database")
    ap.add_argument("--out", required=True, help="folder to write the file(s) in (created if missing)")
    ap.add_argument("--format", choices=("both", "md", "xlsx", "csv", "all"), default="both", help="both (default: the markdown and the xlsx), md, xlsx, csv (the Actions sheet alone) or all")
    a = ap.parse_args(argv)
    path = os.path.abspath(a.db)
    if not os.path.isfile(path):
        print("No such database: %s" % a.db, file=sys.stderr)
        return 2
    conn = sqlite3.connect("file:%s?mode=ro" % urllib.parse.quote(path.replace("\\", "/")), uri=True)
    try:
        model = build(conn)
        sh = sheets(model)
    finally:
        conn.close()
    os.makedirs(a.out, exist_ok=True)
    written = []
    if a.format in ("both", "md", "all"):
        written.append(("planning_checklist.md", markdown(model)))
    if a.format in ("both", "xlsx", "all"):
        written.append(("planning_actions.xlsx", xlsx_bytes(sh)))
    if a.format in ("csv", "all"):
        written.append(("planning_actions.csv", actions_csv_bytes(sh)))
    for name, data in written:
        with open(os.path.join(a.out, name), "wb") as f:
            f.write(data)
        print("Wrote %s" % os.path.join(a.out, name))
    print("Checklist lines: %d (Easy %d, Medium %d, Hard %d)" % ((len(model["lines"]),) + tuple(sum(1 for r in model["lines"] if r["level"] == lv) for lv in LEVELS)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
