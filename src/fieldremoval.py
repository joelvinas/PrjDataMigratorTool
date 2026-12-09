#!/usr/bin/env python3
"""Field selection: a person removes fields from the import, with a reason for each and a page-level sign-off. Standard library only; schema, profile counts and decisions only
(no record value is read).

A removal is the abandon decision (field_names.abandoned, with its history in name_events), so everything that already leaves an abandoned field out leaves a removed one out too.
Unlike Abandon on the Field names page, a field that HAS values may be removed here: the person asked for it, and the count is recorded in the reason.

Removal by proxy: a lookup, rollup or count that reads through a removed link or reads a removed field, and a formula that reads one, cannot be built, at any depth and across
tables. preview() lists every such field and apply() records a removal for each of them as well, but only when the person confirms that exact list (a fingerprint). A two-way link
with one side removed keeps the other side as a ONE-WAY link (linkdirections.converted_ids): it needs no direction decision.

Nothing is deleted anywhere. scan() reads the record types of one Planning stage (GETs only) and says which removed fields are still there, for a person to delete by hand, with who
removed each one, when and why. Deterministic: sorted by table name, field name, field ID."""
import hashlib
import json

import emergency as em
import fieldnames as fn
import fieldnames_store as fs
import namedrefs as nr
import prunestale
import scopecascade as sc

VIA = "field_selection"
LINK = sc.LINK_TYPE


class RemovalError(Exception):
    def __init__(self, message, status=400):
        super(RemovalError, self).__init__(message)
        self.message, self.status = message, status


def _key(cat, fid):
    f = cat.f[fid]
    return (cat.tables.get(f["table_id"], "").lower(), f["field_name"].lower(), fid)


def _ref(cat, fid):
    return nr.ref(cat.f[fid]["field_name"], fid) if fid in cat.f else nr.ref(None, fid)


def _short(cat, fid):
    f = cat.f[fid]
    return {"field_id": fid, "field_name": f["field_name"], "table_id": f["table_id"], "table_name": cat.tables.get(f["table_id"], f["table_id"]), "data_type": f["data_type"]}


class Context(object):
    """The schema, the profile counts and the decisions of one base, read once."""

    def __init__(self, conn, base_id):
        self.base_id = base_id
        self.cat = em.formula_catalog(conn, base_id)
        last = max([str(f.get("updated_at") or "") for f in self.cat.f.values()] or [""])
        self.live = {i for i, f in self.cat.f.items() if str(f.get("updated_at") or "") >= last}          # a field the newest ingest no longer reports is not offered
        self.out_tables = sc.out_decisions(conn, base_id)
        data = fs.load_fields(conn, base_id)
        self.profile = {f["field_id"]: fn.presence(f) for f in data["fields"]}
        self.grouped = {i for g in fs._live_groups(fs.read_groups(conn, base_id)[0], data) for i in g["member_ids"]}
        self.primary = {i for i, f in self.cat.f.items() if f.get("is_primary_field")}
        self.primary |= {r[0] for r in conn.execute("SELECT primary_field_id FROM airtable_tables WHERE base_id=? AND primary_field_id IS NOT NULL", (base_id,))}
        self.removed = {}
        if fs.has_table(conn, "field_names"):
            for r in conn.execute("SELECT airtable_field_id, abandoned_by, abandoned_at, abandoned_reason FROM field_names WHERE abandoned=1"):
                if r[0] in self.cat.f:
                    self.removed[r[0]] = {"by": r[1] or "", "at": str(r[2] or ""), "reason": r[3] or "", "proxy_of": []}
        for r in conn.execute("SELECT subject_id, new_value FROM name_events WHERE subject_type='field' AND event_type='abandon' ORDER BY event_id"):
            if r[0] in self.removed:                            # the newest abandon of the field says whether it went by proxy
                try:
                    self.removed[r[0]]["proxy_of"] = list(json.loads(r[1] or "{}").get("proxy_of") or [])
                except (ValueError, AttributeError):
                    self.removed[r[0]]["proxy_of"] = []

    def selectable(self, fid):
        return fid in self.live and self.cat.f[fid]["table_id"] not in self.out_tables

    def reads(self, fid):
        """The fields this one takes its value from (a link takes nothing)."""
        return [d for d in sc.dependencies(self.cat.f[fid], lambda i: self.cat.plan(i)["refs"]) if d in self.cat.f and d != fid]

    def partner(self, fid):
        """The other side of a two-way link, or None."""
        f = self.cat.f[fid]
        other = self.cat.f.get(f.get("inverse_link_field_id") or "")
        if f["data_type"] != LINK or not other or other.get("inverse_link_field_id") != fid or other["field_id"] == fid:
            return None
        return other["field_id"]


def proxies(ctx, chosen):
    """{field ID: {roots, chain}} for every field that would be removed by proxy when the fields in `chosen` are removed. `roots` are the chosen fields it relies on, `chain` the
    shortest path of field IDs from it down to a chosen field. Fields already removed, and fields of tables set out of scope, are not listed. Breadth first, ties by field ID."""
    candidates = sorted(i for i in ctx.live if ctx.selectable(i) and i not in ctx.removed and i not in chosen)
    reads = {i: ctx.reads(i) for i in candidates}
    parent = {}
    while True:
        found = {}
        for i in candidates:
            if i in parent:
                continue
            hits = sorted(d for d in reads[i] if d in chosen or d in parent)
            if hits:
                found[i] = hits[0]
        if not found:
            break
        parent.update(found)
    roots = {i: {d for d in reads[i] if d in chosen} for i in parent}
    changed = True
    while changed:
        changed = False
        for i in sorted(parent):
            got = set(roots[i])
            for d in reads[i]:
                got |= roots.get(d, set())
            if got != roots[i]:
                roots[i], changed = got, True
    out = {}
    for i in sorted(parent):
        chain, cur = [i], parent[i]
        while cur is not None and cur not in chain:
            chain.append(cur)
            cur = parent.get(cur)
        out[i] = {"roots": sorted(roots[i]), "chain": chain}
    return out


def _created(conn, base_id):
    """{field ID: [stage names]} for the fields this tool's map says it created in Planning."""
    out = {}
    if fs.has_table(conn, "load_id_map"):
        for r in conn.execute("SELECT DISTINCT airtable_field_id, environment FROM load_id_map WHERE system='planning' AND kind='field' AND status='created' AND base_id=? "
                              "AND airtable_field_id IS NOT NULL AND temp_id LIKE 'P-F-%' ORDER BY 1, 2", (base_id,)):
            out.setdefault(r[0], []).append(r[1])
    return out


def _items(body_items):
    """{field ID: typed reason} from [{field_id, reason}], refusing blanks and repeats."""
    if not isinstance(body_items, list) or not body_items:
        raise RemovalError("Tick at least one field to remove.")
    out = {}
    for it in body_items:
        fid = str((it or {}).get("field_id") or "").strip()
        reason = str((it or {}).get("reason") or "").strip()
        if not fid or fid in out:
            raise RemovalError("The list of fields to remove is not valid: refresh the page and tick them again.")
        out[fid] = reason
    return out


def preview(conn, base_id, items):
    """What removing the ticked fields would do. Nothing is written. {selected, by_proxy, converted, blockers, already_created, fingerprint, ok}."""
    chosen = _items(items)
    ctx = Context(conn, base_id)
    cat = ctx.cat
    blockers = []
    unknown = sorted(i for i in chosen if i not in cat.f or i not in ctx.live)
    if unknown:
        raise RemovalError("A ticked field is not in the current schema of this base: refresh the page.", 404)
    ids = sorted(chosen, key=lambda i: _key(cat, i))
    by_proxy = proxies(ctx, set(chosen))
    for i in ids:
        if i in ctx.removed:
            blockers.append("%s is already removed (by %s on %s)." % (_ref(cat, i), ctx.removed[i]["by"], ctx.removed[i]["at"]))
        elif cat.f[i]["table_id"] in ctx.out_tables:
            blockers.append("%s is in a table that is set out of scope, so it is not imported anyway." % _ref(cat, i))
        elif not chosen[i]:
            blockers.append("%s needs a reason." % _ref(cat, i))
    for i in sorted(set(ids) | set(by_proxy), key=lambda i: _key(cat, i)):
        via = "" if i in chosen else " (it would be removed by proxy, because of %s)" % nr.refs([(cat.f[r]["field_name"], r) for r in by_proxy[i]["roots"]])
        if i in ctx.primary:
            blockers.append("%s is the primary field of its table and cannot be removed%s." % (_ref(cat, i), via))
        if i in ctx.grouped:
            blockers.append("%s is in a consolidation group: dissolve the group on the Field names page first%s." % (_ref(cat, i), via))
    gone = set(chosen) | set(by_proxy)
    converted = []
    for i in sorted(gone, key=lambda i: _key(cat, i)):
        p = ctx.partner(i)
        if p and p not in gone and p not in ctx.removed and ctx.selectable(p):
            converted.append(dict(_short(cat, p), removed_field_id=i, removed_field_name=cat.f[i]["field_name"]))
    created = _created(conn, base_id)
    selected = [dict(_short(cat, i), reason=chosen[i], populated=ctx.profile.get(i, {}).get("populated"), profiled=bool(ctx.profile.get(i, {}).get("profiled")),
                     rows=ctx.profile.get(i, {}).get("row_count")) for i in ids]
    proxy_rows = []
    for i in sorted(by_proxy, key=lambda i: _key(cat, i)):
        info = by_proxy[i]
        why = "it relies on %s" % " -> ".join(_ref(cat, x) for x in info["chain"][1:])
        proxy_rows.append(dict(_short(cat, i), roots=info["roots"], why=why, populated=ctx.profile.get(i, {}).get("populated"), profiled=bool(ctx.profile.get(i, {}).get("profiled")),
                               rows=ctx.profile.get(i, {}).get("row_count")))
    already = [dict(_short(cat, i), stages=created[i]) for i in sorted(gone, key=lambda i: _key(cat, i)) if i in created]
    seen = json.dumps([sorted(chosen), [[i, by_proxy[i]["roots"]] for i in sorted(by_proxy)], sorted(c["field_id"] for c in converted)], separators=(",", ":"))
    return {"selected": selected, "by_proxy": proxy_rows, "converted": converted, "blockers": blockers, "already_created": already,
            "fingerprint": hashlib.sha256(seen.encode("utf-8")).hexdigest(), "ok": not blockers}


def _facts(row):
    if not row["profiled"]:
        return "Removed on the Field selection page (not profiled)."
    return "Removed on the Field selection page (values in %d of %d records)." % (row["populated"] or 0, row["rows"] or 0)


def _fit(text):
    return text if len(text) <= fs.REASON_MAX else text[:fs.REASON_MAX - 3].rstrip() + "..."


def reason_room(row):
    """The most characters a typed reason may have beside the facts the tool adds."""
    return fs.REASON_MAX - len(_facts(row)) - 2


def apply(conn, base_id, actor, items, fingerprint):
    """Record the removals, those by proxy included, in one transaction. Refused when anything blocks it, or when the list is no longer the one the person confirmed."""
    actor = fs.clean_actor(actor)
    p = preview(conn, base_id, items)
    if p["blockers"]:
        raise RemovalError("Nothing was removed. " + " ".join(p["blockers"]), 409)
    if str(fingerprint or "") != p["fingerprint"]:
        raise RemovalError("Nothing was removed: the list of affected fields changed since you reviewed it. Review it again.", 409)
    typed = {r["field_id"]: r["reason"] for r in p["selected"]}
    writes = []
    for r in p["selected"]:
        if len(r["reason"]) > reason_room(r):
            raise RemovalError("The reason for %s is too long: type up to %d characters." % (nr.ref(r["field_name"], r["field_id"]), reason_room(r)))
        fs._reason(r["reason"], required=True)
        writes.append((r["field_id"], "%s. %s" % (r["reason"].rstrip(". "), _facts(r)), []))
    for r in p["by_proxy"]:
        given = " / ".join(typed[x] for x in r["roots"] if x in typed)
        writes.append((r["field_id"], _fit("Removed by proxy: %s. %s Reason given: %s" % (r["why"], _facts(r), given)), r["roots"]))
    now = fs._now()
    with conn:
        for fid, reason, roots in writes:
            conn.execute("""INSERT INTO field_names(airtable_field_id, abandoned, abandoned_by, abandoned_at, abandoned_reason, updated_at) VALUES (?,1,?,?,?,?)
                            ON CONFLICT(airtable_field_id) DO UPDATE SET abandoned=1, abandoned_by=excluded.abandoned_by, abandoned_at=excluded.abandoned_at,
                            abandoned_reason=excluded.abandoned_reason, updated_at=excluded.updated_at""", (fid, actor, now, reason, now))
            fs._event(conn, "field", fid, "abandon", actor, None, None, json.dumps({"via": VIA, "proxy_of": roots}, sort_keys=True), reason)
    return {"removed": len(p["selected"]), "removed_by_proxy": len(p["by_proxy"]), "converted": p["converted"], "already_created": p["already_created"],
            "table_ids": sorted({r["table_id"] for r in p["selected"] + p["by_proxy"]})}


def restore(conn, base_id, actor, field_ids, reason):
    """Bring removed fields back, with a reason. The fields that went by proxy with them come back too, unless something else they read is still removed. A field that went by proxy
    cannot be restored while a field it relied on stays removed."""
    actor, reason = fs.clean_actor(actor), fs._reason(reason, required=True)
    ctx = Context(conn, base_id)
    cat = ctx.cat
    back = {str(i) for i in field_ids or []}
    if not back:
        raise RemovalError("Tick at least one removed field to restore.")
    if back - set(ctx.removed):
        raise RemovalError("A ticked field is not removed: refresh the page.", 409)
    asked = set(back)
    while True:
        more = {i for i, d in ctx.removed.items() if i not in back and d["proxy_of"] and set(d["proxy_of"]) & back
                and not any(x in ctx.removed and x not in back for x in ctx.reads(i))}
        if not more:
            break
        back |= more
    for i in sorted(asked, key=lambda i: _key(cat, i)):
        still = sorted((x for x in ctx.reads(i) if x in ctx.removed and x not in back), key=lambda i: _key(cat, i))
        if still:
            raise RemovalError("%s relies on %s, which is still removed. Restore that field first." % (_ref(cat, i), nr.refs([(cat.f[x]["field_name"], x) for x in still])), 409)
    now = fs._now()
    with conn:
        for i in sorted(back):
            conn.execute("UPDATE field_names SET abandoned=0, abandoned_by=NULL, abandoned_at=NULL, abandoned_reason=NULL, updated_at=? WHERE airtable_field_id=?", (now, i))
            fs._event(conn, "field", i, "unabandon", actor, None, None, None, reason)
    return {"restored": len(back), "with_them": len(back - asked)}


def overview(conn, base_id):
    """Everything the page shows: the in-scope tables with their fields, the out-of-scope tables with the decision, the removed fields, the links that became one-way, and the
    fields still included although they read a removed one."""
    ctx = Context(conn, base_id)
    cat = ctx.cat
    created = _created(conn, base_id)
    readers = {}
    for i in ctx.live:
        for d in ctx.reads(i):
            readers.setdefault(d, set()).add(i)
    tables = {}
    for i in sorted((i for i in ctx.live if ctx.selectable(i)), key=lambda i: _key(cat, i)):
        f = cat.f[i]
        pr = ctx.profile.get(i, {})
        p = ctx.partner(i)
        row = dict(_short(cat, i), rows=pr.get("row_count"), max_length=pr.get("max_length"), length_hint=pr.get("length_hint"), populated=pr.get("populated"), profiled=bool(pr.get("profiled")), primary=i in ctx.primary, grouped=i in ctx.grouped,
                   linked_table_name=cat.tables.get(f.get("linked_table_id") or "", "") if f["data_type"] == LINK else "", partner=_short(cat, p) if p else None,
                   partner_removed=bool(p and p in ctx.removed), read_by=[_short(cat, x) for x in sorted(readers.get(i, ()), key=lambda i: _key(cat, i))],
                   created_in=created.get(i, []), out_by_proxy=cat.out_of_scope[i]["reason"] if i in cat.out_of_scope else None, removed=ctx.removed.get(i),
                   reason_room=reason_room({"profiled": bool(pr.get("profiled")), "populated": pr.get("populated"), "rows": pr.get("row_count")}))
        t = tables.setdefault(f["table_id"], {"table_id": f["table_id"], "table_name": row["table_name"], "fields": [], "removed": 0})
        t["fields"].append(row)
        t["removed"] += 1 if row["removed"] else 0
    ordered = sorted(tables.values(), key=lambda t: (t["table_name"].lower(), t["table_id"]))
    removed = [r for t in ordered for r in t["fields"] if r["removed"]]
    converted = []
    for r in removed:
        p = ctx.partner(r["field_id"])
        if p and p not in ctx.removed and ctx.selectable(p):
            converted.append(dict(_short(cat, p), removed_field_id=r["field_id"], removed_field_name=r["field_name"], removed_table_name=r["table_name"], decision=r["removed"]))
    stranded = []
    for r in (r for t in ordered for r in t["fields"] if not r["removed"]):
        gone = [x for x in ctx.reads(r["field_id"]) if x in ctx.removed]
        if gone:
            stranded.append(dict(_short(cat, r["field_id"]), relies_on=[_short(cat, x) for x in sorted(gone, key=lambda i: _key(cat, i))]))
    outs = [dict(o, text=sc.decision_text(o)) for o in sorted(ctx.out_tables.values(), key=lambda o: (o["table_name"].lower(), o["table_id"]))]
    return {"tables": ordered, "out_of_scope_tables": outs, "removed": removed, "converted": converted, "stranded": stranded,
            "counts": {"tables": len(ordered), "fields": sum(len(t["fields"]) for t in ordered), "removed": len(removed)}}


# ------------------------------------------------------------------ what is still in Planning (GETs only)
def scan(conn, base_id, env, ws, tr, progress=None):
    """Read the record types of one stage that have removed fields and say which of those fields are still there, to be deleted BY HAND. Nothing is changed. Only get/list calls."""
    progress = progress or (lambda p: None)
    ctx = Context(conn, base_id)
    cat = ctx.cat
    rts, fmap, _keys = prunestale.field_map(conn, base_id, env, ws)
    mine = {m["source_field_id"]: m["planning_field_id"] for rows in fmap.values() for m in rows}
    by_table = {}
    for i in sorted(ctx.removed, key=lambda i: _key(cat, i)):
        by_table.setdefault(cat.f[i]["table_id"], []).append(i)
    tables, not_in_planning = [], []
    order = sorted(by_table, key=lambda t: (cat.tables.get(t, t).lower(), t))
    for n, tid in enumerate(order):
        name = cat.tables.get(tid, tid)
        if tid not in rts:
            not_in_planning.append({"table_id": tid, "table_name": name, "removed": len(by_table[tid])})
            continue
        progress({"phase": "scan", "done": n, "total": len(order), "item": name})
        t = {"table_id": tid, "table_name": name, "record_type_id": rts[tid], "error": None, "fields": []}
        tables.append(t)
        try:
            listing = tr.list_fields(rts[tid])
        except Exception as e:
            t["error"] = "the record type could not be read" + nr.codes(c for c in prunestale._code_of(e).split(", ") if c)
            continue
        ids = {str(x["id"]): x for x in listing}
        names = {}
        for x in sorted(listing, key=lambda x: str(x["id"])):
            names.setdefault(x["name"].strip().lower(), x)
        for i in by_table[tid]:
            pid, d = mine.get(i), ctx.removed[i]
            wanted = cat.f[i]["field_name"].strip().lower()
            hit = ids.get(str(pid)) if pid else None
            if hit:
                status = "delete_by_hand"
            else:
                hit = names.get(wanted) or names.get("pre-" + wanted)
                status = "check_by_name" if hit else "not_there"
            t["fields"].append({"field_id": i, "field_name": cat.f[i]["field_name"], "status": status, "planning_name": hit["name"] if hit else "",
                                "planning_field_id": str(hit["id"]) if hit else "", "removed_by": d["by"], "removed_at": d["at"], "reason": d["reason"]})
    count = lambda s: sum(1 for t in tables for f in t["fields"] if f["status"] == s)
    return {"environment": env, "workspace_id": ws, "tables": tables, "not_in_planning": not_in_planning,
            "counts": {"delete_by_hand": count("delete_by_hand"), "check_by_name": count("check_by_name"), "not_there": count("not_there"), "read_errors": sum(1 for t in tables if t["error"])}}
