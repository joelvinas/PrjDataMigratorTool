#!/usr/bin/env python3
"""Recalculation candidates: for each field that is out of scope by proxy (scopecascade.py), what it computed, which inputs are lost, what could be rebuilt from the inputs that
remain, and what that rebuilt number would and would not mean. Standard library only. Pure functions over the parsed formula tree (calcparse.py): deterministic, no network, no
model, no randomness, no clock (a test checks the imports). It decides nothing: a person chooses "drop" or "rebuild later" per field, and that decision is stored elsewhere.

    classify(tree, lost_ids, resolve)   -> (class, remainder tree or None, findings)
    render_readable(tree, label)        -> the formula as Table[Field] text
    render_planning(tree, name, rtype)  -> what planformula.translate would send for it
    candidates(scoped, fields, ...)     -> one row per out-of-scope-by-proxy field, sorted by table name, field name, field ID

Classes (spec section 4, owner decisions of 30 November 2026):
    REDUCIBLE_ADDITIVE         every lost input is a term joined only by + (or an argument of SUM) up to the top: the rest is a PARTIAL TOTAL, and the sentence always says so
    REDUCIBLE_CHANGED_MEANING  a lost input is subtracted, sits inside a subtraction, or is one piece of a text join: it still computes but means something else
    NOT_REDUCIBLE              anything else (a factor, a divisor, inside IF, ROUND, a comparison, any other function, the first term of a subtraction, a shape not recognised)
The worst class over every place a lost input appears wins. Rollups, lookups and counts are always NOT_REDUCIBLE. A plain link has no class: it is a broken link, safe to lose.
Names in sentences are bracketed with their IDs (namedrefs.ref). Record values never pass through here: formula text, names and IDs only."""
import hashlib
import json

import calcparse as cp
import namedrefs as nr
import planformula as pf

ADDITIVE, CHANGED, NOT_REDUCIBLE = "REDUCIBLE_ADDITIVE", "REDUCIBLE_CHANGED_MEANING", "NOT_REDUCIBLE"
RANK = {ADDITIVE: 0, CHANGED: 1, NOT_REDUCIBLE: 2}
LINK_TYPE = "multipleRecordLinks"
DERIVED = frozenset({"multipleLookupValues", "rollup", "count"})
SHAPE = "in a shape the tool does not recognise"
TEXT_JOINS = frozenset({"CONCATENATE"})
NUMERIC_SUMS = frozenset({"SUM"})
OP_ROLE = {"*": ("a factor", "a factor"), "/": ("the numerator of a division", "a divisor"), "&&": ("part of a condition",) * 2, "||": ("part of a condition",) * 2}
CAUSE_ORDER = ("deduction", "within", "text")          # a lost input with several causes is described by the first one in this order
COLUMNS = ["table_id", "table_name", "field_id", "field_name", "kind", "class", "source_readable", "source_planning", "source_return_type", "source_planning_note",
           "lost_inputs", "remainder_readable", "remainder_planning", "remainder_return_type", "remainder_planning_note", "consequence", "downstream_of_id", "downstream_of",
           "planning_status", "formula_hash", "out_of_scope_tables", "notes"]


# ------------------------------------------------------------------ classification
def _key(node, resolve):
    """The field ID a ref node stands for: its own ID, or the single field its {Name} resolves to; None when the name is not one single field."""
    return node[1] if node[2] == "id" else resolve(node[1])


def _occurrences(node, path=()):
    """(ref node, path) for every reference, left to right. A path is ((parent node, child index), ...) from the top down to the ref's own parent."""
    kind = node[0]
    if kind == "ref":
        yield node, path
    elif kind == "neg":
        for x in _occurrences(node[1], path + ((node, 0),)):
            yield x
    elif kind == "bin":
        for i in (0, 1):
            for x in _occurrences(node[2 + i], path + ((node, i),)):
                yield x
    elif kind == "call":
        for i, a in enumerate(node[2]):
            for x in _occurrences(a, path + ((node, i),)):
                yield x


def _judge(path):
    """(class, causes, role) for ONE place a lost input appears. causes: the set of reasons it only changes meaning; role: why it is not reducible ('' when it is)."""
    unit = len(path)                                     # the removed unit is the ref plus any minus signs written directly in front of it
    while unit > 0 and path[unit - 1][0][0] == "neg":
        unit -= 1
    numeric, text, causes = False, False, set()
    for k, (node, idx) in enumerate(path):
        kind = node[0]
        if kind == "neg":
            causes.add("deduction")
            numeric = True
        elif kind == "bin" and node[1] in ("+", "-"):
            if node[1] == "-" and idx == 0:
                if k == unit - 1:                        # owner, 30 November 2026: removing the first term of a subtraction is not reducible
                    return NOT_REDUCIBLE, causes, "the first term of a subtraction"
                causes.add("within")
            elif node[1] == "-":
                causes.add("deduction")
            numeric = True
        elif kind == "call" and node[1] in NUMERIC_SUMS:
            numeric = True
        elif (kind == "bin" and node[1] == "&") or (kind == "call" and node[1] in TEXT_JOINS):
            if numeric:                                  # a text join inside a sum: not a shape the tool recognises
                return NOT_REDUCIBLE, causes, SHAPE
            text = True
            causes.add("text")
        elif kind == "bin" and node[1] in OP_ROLE:
            return NOT_REDUCIBLE, causes, OP_ROLE[node[1]][idx]
        elif kind == "bin":
            return NOT_REDUCIBLE, causes, "part of a comparison"
        elif kind == "call":
            return NOT_REDUCIBLE, causes, "inside %s()" % node[1]
        else:
            return NOT_REDUCIBLE, causes, SHAPE
    return (ADDITIVE if not causes else CHANGED), causes, ""


def _remove(node, lost, resolve):
    """The tree with every lost reference taken out, or None when nothing is left. Only called on a tree whose lost inputs all sit in + - & SUM CONCATENATE (never the left of -)."""
    kind = node[0]
    if kind == "ref":
        return None if _key(node, resolve) in lost else node
    if kind == "neg":
        inner = _remove(node[1], lost, resolve)
        return None if inner is None else ("neg", inner)
    if kind == "bin" and node[1] in ("+", "-", "&"):
        left, right = _remove(node[2], lost, resolve), _remove(node[3], lost, resolve)
        if left is None:
            return right
        if right is None:
            return left
        return ("bin", node[1], left, right)
    if kind == "call" and node[1] in (NUMERIC_SUMS | TEXT_JOINS):
        args = [a for a in (_remove(a, lost, resolve) for a in node[2]) if a is not None]
        return ("call", node[1], args) if args else None
    return node


def _has_ref(node):
    return any(n[0] == "ref" for n in cp.walk(node))


def classify(tree, lost_ids, resolve=lambda name: None):
    """(class, remainder tree or None, findings). `lost_ids` the field IDs that are lost; `resolve(name)` the field ID of a {Name} reference, or None.
    findings = {"lost": [IDs in first-seen order], "causes": {ID: set}, "role": (ID, role) of the first not-reducible place or None, "nothing_left": bool, "unresolved": [names]}.
    Returns (None, None, findings) when the formula reads no lost input: it is not a candidate."""
    lost_ids = set(lost_ids)
    found = {"lost": [], "causes": {}, "role": None, "nothing_left": False, "unresolved": []}
    worst = None
    for node, path in _occurrences(tree):
        key = _key(node, resolve)
        if key is None:
            if node[1] not in found["unresolved"]:
                found["unresolved"].append(node[1])
            continue
        if key not in lost_ids:
            continue
        if key not in found["lost"]:
            found["lost"].append(key)
        cls, causes, role = _judge(path)
        found["causes"].setdefault(key, set()).update(causes)
        if role and found["role"] is None:
            found["role"] = (key, role)
        worst = cls if worst is None or RANK[cls] > RANK[worst] else worst
    if worst is None:
        return None, None, found
    if found["unresolved"]:                              # a reference that is not one single field: never guess what it is
        if found["role"] is None:
            found["role"] = (None, "unresolved")
        return NOT_REDUCIBLE, None, found
    if worst == NOT_REDUCIBLE:
        return worst, None, found
    rest = _remove(tree, set(found["lost"]), resolve)
    if rest is None or not _has_ref(rest):
        found["nothing_left"] = True
        return NOT_REDUCIBLE, None, found
    return worst, rest, found


# ------------------------------------------------------------------ the two renderings
def escape(name):
    """One quoting rule for a name in readable text: a backslash, [ and ] each get a backslash in front."""
    return str(name).replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")


def readable_label(fields, table_names):
    """label(ref node) -> 'Table[Field]', or for a lookup or rollup the path 'Table[link] -> Other[Field]' and for a count 'Table[link] -> Other'. IDs never appear."""
    def tname(tid):
        return escape(table_names.get(tid) or tid or "?")

    def one(fid):
        d = fields.get(fid)
        return "%s[%s]" % (tname(d["table_id"]), escape(d["field_name"])) if d else "?[%s]" % escape(fid)

    def label(fid):
        d = fields.get(fid)
        if d is None or d.get("data_type") not in DERIVED:
            return one(fid)
        link = fields.get(d.get("source_link_field_id") or "")
        if link is None:
            return one(fid)
        target = link.get("linked_table_id")
        if d.get("data_type") == "count" or not d.get("source_field_id"):
            return "%s -> %s" % (one(link["field_id"]), tname(target))
        src = fields.get(d["source_field_id"])
        far = "%s[%s]" % (tname(target), escape(src["field_name"] if src else d["source_field_id"]))
        return "%s -> %s" % (one(link["field_id"]), far)
    return label


def render_readable(tree, label, resolve=lambda name: None):
    """The formula written with label(field ID) for every reference; a {Name} that resolves to no single field is written Name in its own brackets as typed."""
    def ref(node):
        key = _key(node, resolve)
        return label(key) if key else "[" + escape(node[1]) + "]"
    return cp.unparse(tree, ref)


def render_planning(tree, planning_name, result_type):
    """{expression, return_type, note, warnings}: the exact expression planformula.translate writes ({Planning display name} references) and the Planning returnType, or a
    note saying why there is none (the existing BLOCKED reasons, never a guess). planning_name(kind, key) as planformula.translate's resolve."""
    out = {"expression": "", "return_type": "", "note": "", "warnings": []}
    tr = pf.translate(cp.unparse(tree), planning_name)
    rtype = pf.return_type(result_type)
    out["warnings"] = list(tr.warnings)
    if tr.status == pf.BLOCKED:
        out["note"] = tr.reason
    elif not rtype:
        out["note"] = "Its result type %s has no verified Planning return type." % (result_type or "(unknown)")
    else:
        out["expression"], out["return_type"] = tr.expression, rtype
    return out


def provisional_notes():
    """The provisional warnings repeated once at the top of the section, sorted."""
    return sorted({pf.AND_NOTE, pf.CONCAT_NOTE, pf.DATEDIFF_NOTE, pf.BLANK_NOTE,
                   "The function names %s are assumed to exist under those names in Planning; not yet seen working" % ", ".join(sorted(pf.PROVISIONAL_FUNCTIONS)),
                   "The Planning return types and the date options of a date result are provisional until tested in DEV",
                   "Planning references are written {Display Name}; this form is provisional until tested in DEV"})


def formula_hash(source_text, lost_ids):
    """SHA-256 over the source formula text and the sorted lost input IDs: a saved decision whose hash no longer matches predates a change."""
    return hashlib.sha256(json.dumps([source_text or "", sorted(lost_ids)], separators=(",", ":")).encode("utf-8")).hexdigest()


# ------------------------------------------------------------------ sentences
def _names(ids, fields):
    return [(fields[i]["field_name"] if i in fields else i, i) for i in ids]


def _join(pairs):
    refs = [nr.ref(n, i) for n, i in pairs]
    return refs[0] if len(refs) == 1 else ", ".join(refs[:-1]) + " and " + refs[-1]


def consequence(cls, findings, fields, kind="formula", origin=""):
    """One plain sentence (or a few) per class, from fixed templates. Every name bracketed with its ID."""
    if kind == "link":
        return "Broken link, safe to lose: it points at %s, which is out of scope." % origin
    if kind in ("lookup", "rollup", "count"):
        what = "counts records through one link" if kind == "count" else "reads one field through one link"
        return "This %s %s, so nothing is left without it. Rebuild it only if %s comes back into scope." % (kind, what, origin)
    lost = findings["lost"]
    if cls == NOT_REDUCIBLE:
        if findings["nothing_left"]:
            return "Every input of this formula is lost (%s), so there is nothing left to compute." % _join(_names(lost, fields))
        key, role = findings["role"] or (None, SHAPE)
        if role == "unresolved":
            return "It reads %s, which is not one single field of this table, so the tool cannot tell what removing a lost input would leave." % _join([(n, None) for n in findings["unresolved"]])
        who = _join(_names([key], fields)) if key else "A lost input"
        if role == SHAPE:
            return "%s sits %s, so the tool does not propose a remainder." % (who, SHAPE)
        return "%s is %s, so removing it would give a wrong number, not a partial one." % (who, role)
    groups = {c: [] for c in ("additive",) + CAUSE_ORDER}
    for fid in lost:
        causes = findings["causes"].get(fid) or set()
        groups[next((c for c in CAUSE_ORDER if c in causes), "additive")].append(fid)
    out = []
    if groups["additive"]:                               # owner, 30 November 2026: an additive partial total always carries the caveat
        who = _join(_names(groups["additive"], fields))
        out.append("This is a partial total: it leaves out %s, so it will read lower than the original by whatever %s contributed." % (who, who))
    if groups["deduction"]:
        out.append("This result leaves out the %s deduction and will read higher than the original." % _join(_names(groups["deduction"], fields)))
    if groups["within"]:
        out.append("This result leaves out %s from a calculation that also subtracts, so it means something different from the original." % _join(_names(groups["within"], fields)))
    if groups["text"]:
        out.append("This text leaves out %s, so it no longer reads the same as the original." % _join(_names(groups["text"], fields)))
    return " ".join(out)


# ------------------------------------------------------------------ the rows
def _origin_text(info):
    pairs = [(o["table_name"], o.get("table_id")) for o in info.get("origins") or []]
    if not pairs:
        pairs = [(info.get("link_target_table_name") or "?", info.get("link_target_table_id"))]
    return _join(pairs)


def candidates(scoped, fields, table_names=None, resolve=None, planning_name=None, planning_status=None):
    """One row (a dict with COLUMNS) per field in `scoped` (scopecascade.compute), sorted by table name, field name and field ID.
    fields       {field_id: schema row (field_id, field_name, table_id, data_type, formula_text, result_type, linked_table_id, source_link_field_id, source_field_id)}
    resolve      resolve(table_id, name) -> the field ID of a {Name} reference in that table, or None
    planning_name(kind, key) -> the field's Planning display name or None (planformula.translate's resolve); a {Name} reference is resolved first and asked for by its ID
    planning_status(field_id) -> {"record_type_id", "field_id"} when the field exists in Planning, else None"""
    tnames = dict(table_names or {})
    for d in fields.values():
        tnames.setdefault(d["table_id"], d.get("table_name") or d["table_id"])
    resolve = resolve or (lambda table_id, name: None)
    planning_name = planning_name or (lambda kind, key: None)
    planning_status = planning_status or (lambda fid: None)
    label = readable_label(fields, tnames)
    rows = []
    for fid in sorted(scoped):
        info, d = scoped[fid], fields.get(fid) or {}
        row = {c: "" for c in COLUMNS}
        row.update(table_id=info["table_id"], table_name=info["table_name"], field_id=fid, field_name=info["field_name"], kind=info["kind"])
        parent = info.get("parent_id")
        if parent:
            row["downstream_of_id"] = parent
            row["downstream_of"] = nr.ref(scoped[parent]["field_name"] if parent in scoped else parent, parent)
        lost_ids = [fid] if info["kind"] != "formula" else []
        origin = _origin_text(info)
        row["out_of_scope_tables"] = origin
        if info["kind"] == "formula":
            text = d.get("formula_text") or ""
            row["source_formula"] = text                  # the Airtable text, kept for the ledger (not a CSV column: the readable form is)
            try:
                tree = cp.parse(text)
            except cp.ParseError as e:
                tree = None
                row["class"] = NOT_REDUCIBLE
                row["consequence"] = "The formula could not be read (%s), so the tool does not propose a remainder." % e
            if tree is not None:
                res = lambda name, t=info["table_id"]: resolve(t, name)
                pn = lambda kind, key, r=res: (planning_name("id", r(key)) if r(key) else None) if kind == "name" else planning_name(kind, key)   # a {Name} is named by its field
                cls, rest, found = classify(tree, set(scoped), res)
                lost_ids = found["lost"]
                row["class"] = cls or NOT_REDUCIBLE
                row["source_readable"] = render_readable(tree, label, res)
                src = render_planning(tree, pn, d.get("result_type"))
                row["source_planning"], row["source_return_type"], row["source_planning_note"] = src["expression"], src["return_type"], src["note"]
                if cls is None:                          # out of scope by proxy for a reason the tree does not show (an unresolved name): never guess
                    found["role"] = (None, "unresolved") if found["unresolved"] else (None, SHAPE)
                    row["class"] = NOT_REDUCIBLE
                row["consequence"] = consequence(row["class"], found, fields)
                if rest is not None:
                    row["remainder_readable"] = render_readable(rest, label, res)
                    rem = render_planning(rest, pn, d.get("result_type"))
                    row["remainder_planning"], row["remainder_return_type"], row["remainder_planning_note"] = rem["expression"], rem["return_type"], rem["note"]
            row["formula_hash"] = formula_hash(text, lost_ids)
        elif info["kind"] == "link":
            row["consequence"] = consequence("", {}, fields, "link", origin)
        else:
            row["class"] = NOT_REDUCIBLE
            row["source_readable"] = label(fid)
            row["consequence"] = consequence(NOT_REDUCIBLE, {}, fields, info["kind"], origin)
            row["formula_hash"] = formula_hash(row["source_readable"], [fid])      # no formula: the path it reads stands in, so a changed source still shows
        row["lost_inputs"] = "; ".join("%s: %s" % (nr.ref(scoped[i]["field_name"], i), scoped[i]["reason"]) for i in lost_ids if i in scoped)
        made = planning_status(fid)
        if made:
            row["planning_status"] = "created in Planning: record type %s, field %s" % (made.get("record_type_id") or "?", made.get("field_id") or "?")
        else:
            row["planning_status"] = "not created in Planning; intended record type %s" % nr.ref(tnames.get(info["table_id"], info["table_id"]), info["table_id"])
        rows.append(row)
    rows.sort(key=lambda r: (str(r["table_name"]).lower(), str(r["field_name"]).lower(), r["field_id"]))
    return rows


def csv_rows(rows):
    """The rows as lists in COLUMNS order, for csv_bytes."""
    return [[r.get(c, "") for c in COLUMNS] for r in rows]
