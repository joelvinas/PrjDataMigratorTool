#!/usr/bin/env python3
"""Fields that are OUT OF SCOPE BY PROXY: a field of an in-scope table that relies on a table a person set out of scope. Standard library only.

The owner's rule (28 November 2026): only a table with a signed 'out' decision in table_scope (who, when, why) is out of scope; an undecided table is in scope. A field of an in-scope
table that relies on an out table is out of scope by proxy, and so is every field that relies on such a field, at any depth:
    a link field that points at an out table
    a lookup, rollup or count that reads through such a link, or reads a field that is itself out of scope by proxy
    a formula that reads any field that is out of scope by proxy (a formula that reads such a formula included)
Such a field is never created in Planning and its links are never checked or set: they would fail. Each one is reported with the chain that makes it out of scope and the ORIGIN
decision (the out table, who decided, when and why), so a person can see why it was left out and bring the table back in to undo it.

Nothing here is stored: the result is computed each time from the schema and the scope decisions (the scope decision is the human decision; this is only its consequence), so a
table brought back into scope undoes the whole knock-on effect on the next run. No abandon decision is written. Pure functions plus one read of table_scope. Deterministic: fields are
taken in sorted order, the chain follows the shortest path (ties broken by field ID), and the origins are sorted."""

import namedrefs as nr

DERIVED_TYPES = frozenset({"multipleLookupValues", "rollup", "count"})
LINK_TYPE = "multipleRecordLinks"
KIND = {LINK_TYPE: "link", "multipleLookupValues": "lookup", "rollup": "rollup", "count": "count", "formula": "formula"}


def out_decisions(conn, base_id):
    """{table_id: {table_id, table_name, decided_by, decided_at, reason}} for every table of the base with a signed 'out' decision. {} when the database has no table_scope table."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='table_scope'").fetchone():
        return {}
    names = {r[0]: r[1] for r in conn.execute("SELECT table_id, table_name FROM airtable_tables WHERE base_id=?", (base_id,))}
    out = {}
    for r in conn.execute("SELECT table_id, decided_by, decided_at, reason FROM table_scope WHERE base_id=? AND decision='out' ORDER BY table_id", (base_id,)):
        out[r[0]] = {"table_id": r[0], "table_name": names.get(r[0], r[0]), "decided_by": r[1] or "", "decided_at": str(r[2] or ""), "reason": r[3] or ""}
    return out


def dependencies(field, refs_of):
    """The field IDs this field takes its value from, as the knock-on rule sees them. A link takes nothing (it is judged by its target table)."""
    t = field.get("data_type")
    if t in DERIVED_TYPES:
        return sorted({x for x in (field.get("source_link_field_id"), field.get("source_field_id")) if x})
    if t == "formula":
        return sorted(set(refs_of(field["field_id"]) or ()))
    return []


def compute(fields, out, refs_of, table_names=None):
    """{field_id: info} for every field of an in-scope table that is out of scope by proxy.
    `fields` {field_id: schema row (field_id, field_name, table_id, data_type, linked_table_id, source_link_field_id, source_field_id)}; `out` the result of out_decisions;
    `refs_of(field_id)` the field IDs a formula reads. info = {field_id, field_name, table_id, table_name, kind, depth, parent_id, chain: [field names from this field down to the
    link], origins: [decision dicts, sorted by table name], reason}."""
    tnames = dict(table_names or {})
    for d in fields.values():
        tnames.setdefault(d["table_id"], d.get("table_name") or d["table_id"])
    live = sorted(fid for fid, d in fields.items() if d["table_id"] not in out)
    depth, parent, origins = {}, {}, {}
    for fid in live:
        d = fields[fid]
        if d.get("data_type") == LINK_TYPE and d.get("linked_table_id") in out:
            depth[fid], parent[fid], origins[fid] = 0, None, {d["linked_table_id"]}
    deps = {fid: dependencies(fields[fid], refs_of) for fid in live}
    level = 0
    while True:                                          # breadth first: each pass adds the fields that read a field found in an earlier pass, so a chain is a shortest one
        level += 1
        found = {}
        for fid in live:
            if fid in depth:
                continue
            hits = [g for g in deps[fid] if g in depth]
            if hits:
                found[fid] = min(hits, key=lambda g: (depth[g], g))
        if not found:
            break
        for fid, p in found.items():
            depth[fid], parent[fid], origins[fid] = level, p, set()
    changed = True
    while changed:                                       # every origin a field relies on, through any of its dependencies (loops of formulas settle here)
        changed = False
        for fid in sorted(depth):
            if depth[fid] == 0:
                continue
            got = set(origins[fid])
            for g in deps[fid]:
                if g in depth:
                    got |= origins[g]
            if got != origins[fid]:
                origins[fid], changed = got, True
    out_info = {}
    for fid in sorted(depth):
        d = fields[fid]
        chain, chain_ids, cur = [], [], fid
        while cur is not None:
            chain.append(fields[cur]["field_name"])
            chain_ids.append(cur)
            last, cur = cur, parent[cur]
        target = fields[last].get("linked_table_id")
        orig = sorted((dict(out[t]) for t in origins[fid] if t in out), key=lambda o: (o["table_name"].lower(), o["table_id"]))
        out_info[fid] = {"field_id": fid, "field_name": d["field_name"], "table_id": d["table_id"], "table_name": tnames.get(d["table_id"], d["table_id"]),
                         "kind": KIND.get(d.get("data_type"), d.get("data_type") or ""), "depth": depth[fid], "parent_id": parent[fid], "chain": chain, "chain_ids": chain_ids,
                         "link_target_table_id": target, "link_target_table_name": tnames.get(target, target), "origins": orig}
        out_info[fid]["reason"] = reason_text(out_info[fid])
    return out_info


def decision_text(o):
    """'Bravo is out of scope (decided by JV on 2026-11-20 10:00:00: no longer used)'. The reason is the person's own words from the scope decision."""
    who = o.get("decided_by") or "someone"
    when = (" on " + o["decided_at"]) if o.get("decided_at") else ""
    why = (": " + o["reason"]) if o.get("reason") else ""
    return "%s is out of scope (decided by %s%s%s)" % (nr.ref(o["table_name"], o.get("table_id")), who, when, why)


def reason_text(info):
    """The plain sentence a report shows for one field."""
    ids = info.get("chain_ids") or [None] * len(info["chain"])
    target = nr.ref(info["link_target_table_name"] or "?", info.get("link_target_table_id"))
    path = " -> ".join([nr.ref(n, i) for n, i in zip(info["chain"], ids)] + [target])
    head = "out of scope by proxy: it links to %s" % target if info["depth"] == 0 else "out of scope by proxy: it relies on %s" % path
    tail = "; ".join(decision_text(o) for o in info["origins"])
    return "%s. %s. It is not created in Planning and its links are not set." % (head, tail or "The table it relies on is out of scope")


def for_catalog(conn, base_id, cat):
    """compute() over a planformula.Catalog (cat.f, cat.tables, cat.plan): the base's fields as Git-R-Done sees them."""
    out = out_decisions(conn, base_id)
    if not out:
        return {}
    return compute(cat.f, out, lambda fid: cat.plan(fid)["refs"], cat.tables)


def of_table(scoped, table_id, skip=()):
    """The out-of-scope-by-proxy infos of one table, sorted by field name then ID, leaving out the field IDs in `skip` (abandoned or merged fields keep their own rule)."""
    rows = [i for i in scoped.values() if i["table_id"] == table_id and i["field_id"] not in skip]
    return sorted(rows, key=lambda i: (i["field_name"].lower(), i["field_id"]))


def table_hash_parts(scoped, table_id):
    """A sorted, value-free description of one table's out-of-scope-by-proxy fields (field IDs and origin table IDs), for an input fingerprint."""
    return [[i["field_id"], [o["table_id"] for o in i["origins"]]] for i in sorted((i for i in scoped.values() if i["table_id"] == table_id), key=lambda i: i["field_id"])]


REPORT_HEADS = ["Table", "Field", "Kind", "Relies on", "Out-of-scope table", "Set out by", "Decided at", "Reason given"]
REPORT_INTRO = ("These fields rely on a table a person set out of scope: a link to it, a lookup, rollup or count through such a link, or a formula that reads one of those. They are "
                "out of scope by proxy, so they were not created in Planning and their links were not checked or set. Each row points to the decision that put the table out; "
                "bring the table back into scope to undo it.")


def report_rows(infos):
    """Plain text rows (REPORT_HEADS) for a report: one row per field and origin decision, in the order given. Names, the decision's who, when and why only."""
    out = []
    for i in infos:
        rel = " -> ".join(i["chain"] + [i["link_target_table_name"] or "?"])
        for o in i["origins"] or [{"table_name": i["link_target_table_name"] or "?", "decided_by": "", "decided_at": "", "reason": ""}]:
            out.append([i["table_name"], i["field_name"], i["kind"], rel, o["table_name"], o["decided_by"], o["decided_at"], o["reason"]])
    return out
