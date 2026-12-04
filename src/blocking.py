#!/usr/bin/env python3
"""How much each table blocks the others, as numbers, for Run everything's "Tables not done". Standard library only.

For each target table: how many links in OTHER tables wait because the record they point to has no Planning record in this stage and Workspace (refused, or never loaded). The saved
record files are read in memory for the record IDs in link cells only; what comes out is table IDs and counts, never a value or a record ID. Nothing is written or sent.
A record whose links are all set (it has the links marker) waits for nothing. A table's links to itself are not counted. Which link fields count is the caller's list
(orchestrator.link_fields_of: the links pass's own rule, less the links to a table set out of scope). Deterministic: sorted tables.
"""
import recordload as rl
import recordmap as rm


def waiting_links(conn, base_id, env_name, ws, links, extract_dir, reader=rl.read_extract, needed=None):
    """(waits, unread): `waits` is {source table ID: {target table ID: links waiting}} (only counts above zero); `unread` the source tables with link fields to another table whose
    saved record file could not be read, so their links are not counted. `links` is {table ID: [link field dicts with field_id and linked_table_id]}. A dict passed as `needed`
    is filled with {target table ID: how many different records of it those links wait for}."""
    ws = ws or ""
    mapped = rl._mapped(conn, env_name, ws)
    finished = {r[0] for r in conn.execute("SELECT source_record_uid FROM record_pass_markers WHERE pass='links' AND environment=? AND workspace_key=?", (env_name, ws))}
    lookups, waits, unread, wanted = {}, {}, [], {}
    for source in sorted(links):
        fields = [f for f in links[source] if f["linked_table_id"] != source]
        if not fields:
            continue
        try:
            doc = reader(extract_dir, base_id, source)
        except rl.RecordLoadError:
            unread.append(source)
            continue
        own = rm.uid_map(conn, base_id, source)
        for f in fields:
            if f["linked_table_id"] not in lookups:
                lookups[f["linked_table_id"]] = rm.uid_map(conn, base_id, f["linked_table_id"])
        for rec in doc["records"]:
            if not isinstance(rec, dict) or own.get(rec.get("id")) in finished:
                continue
            for f in fields:
                target = f["linked_table_id"]
                _ids, missing = rl.link_values(f, rec, lookups[target], mapped, [])
                if missing:
                    by = waits.setdefault(source, {})
                    by[target] = by.get(target, 0) + missing
                    cell = (rec.get("fields") or {}).get(f["field_id"])
                    wanted.setdefault(target, set()).update(r for r in cell if isinstance(r, str) and not mapped.get(lookups[target].get(r)))
    if needed is not None:
        needed.update((t, len(ids)) for t, ids in sorted(wanted.items()))            # counts only: the record IDs stay here
    return waits, unread


def by_target(waits):
    """{target table ID: links of other tables waiting on its records}."""
    out = {}
    for targets in waits.values():
        for t, n in targets.items():
            out[t] = out.get(t, 0) + n
    return out


def chain(start, waits, stops, name_of):
    """The tables `start` waits on, followed to the one to fix first: [the table most of start's links wait on, the one most of ITS links wait on, ...]; the last is the one to fix.
    The walk ends at a table in `stops` (it has something of its own to fix, or is done), at a table that waits on nothing, or where it would go round in a circle. Ties go to the
    name, then the ID. [] when `start` waits on no other table."""
    path, here = [], start
    while True:
        nxt = [(t, n) for t, n in waits.get(here, {}).items() if t != start and t not in path]
        if not nxt:
            return path
        here = sorted(nxt, key=lambda x: (-x[1], name_of(x[0]).lower(), x[0]))[0][0]
        path.append(here)
        if here in stops:
            return path
