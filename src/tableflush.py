#!/usr/bin/env python3
"""Flush ONE table's records out of Planning and keep this tool's record map honest, for the Git-R-Done page. Standard library only. No schema change.

Three parts:
    flush       delete every RECORD of the table's record type in the chosen stage's Workspace (loadreset.wipe: 100 per call), keep the record type and its fields, then forget the
                table's record map (target_mappings and every pass marker of its records). A wipe that stops part way (a refusal, a cancel) forgets only the records Planning no
                longer has, found by `reconcile`, so the map never claims a record that is gone and never forgets one that is still there.
    reconcile   compare the Planning record IDs this tool mapped for the table with the record IDs Planning lists, and forget the mapping and markers of each record that is gone
                (deleted here, by hand, or by a flush). The next Go then loads only those records again: the records pass already sends only records with no marker. A count
                check comes first (one call); the full listing is read only when the counts differ. A listing that does not add up (a page repeated or missing) changes NOTHING,
                because forgetting a record that still exists would load it twice.
    reopen      a record that is gone takes its incoming links with it. Every record (of any table, this one included) whose link cells point at a gone record loses its `links`
                marker, so the links pass sets its links again, with the new Planning IDs once the records are back (until then the link WAITS). The saved record file of each
                linking table is read in memory for the record IDs in its link cells only; without the file, every record of that table is reopened.

What is NOT touched: the record type, its fields, select options, load_id_map, the registry of Airtable record IDs (source_records keeps the same surrogate IDs), attachment_map, Core rows,
other stages and Workspaces. Holds IDs and counts only: a record value read from a reply or a saved file is dropped at once and never stored, logged or returned.
Known limit of the count check: if a person deleted some records by hand AND added the same number, the counts match and the gap is not seen; a flush or a full check finds it.
"""
import loadreset as rs
import loadrun as lr
import recordload as rl

_CHUNK = 500                      # SQLite limits how many values one statement may take


class FlushError(rs.ResetError):
    pass


def _chunks(seq):
    seq = sorted(seq)
    for i in range(0, len(seq), _CHUNK):
        yield seq[i:i + _CHUNK]


def mapped_records(conn, base_id, table_id, stage, ws):
    """{surrogate ID: (Airtable record ID, set of Planning record IDs)} for the table's records this tool mapped in the stage and Workspace."""
    out = {}
    for uid, rid, pid in conn.execute("SELECT s.source_record_uid, s.record_id, m.target_record_id FROM source_records s JOIN target_mappings m ON m.source_record_uid=s.source_record_uid "
                                      "AND m.system='planning' AND m.environment=? AND m.workspace_key=? AND m.target_kind='record' WHERE s.base_id=? AND s.table_id=? ORDER BY s.record_id, m.target_record_id",
                                      (stage, ws, base_id, table_id)):
        out.setdefault(uid, (rid, set()))[1].add(pid)
    return out


def forget_records(conn, uids, stage, ws):
    """Forget the Planning mapping and every pass marker of these records in the stage and Workspace, in ONE transaction. Returns the counts removed."""
    if not ws:
        raise FlushError("A Workspace ID is needed: a blank one would also match Core rows.")
    m = k = 0
    with conn:
        for part in _chunks(set(uids)):
            ph = ",".join("?" * len(part))
            m += conn.execute("DELETE FROM target_mappings WHERE system='planning' AND environment=? AND workspace_key=? AND source_record_uid IN (%s)" % ph, [stage, ws] + part).rowcount
            k += conn.execute("DELETE FROM record_pass_markers WHERE environment=? AND workspace_key=? AND workspace_key!='' AND source_record_uid IN (%s)" % ph, [stage, ws] + part).rowcount
    return {"mappings": m, "markers": k}


def linking_fields(conn, base_id, table_id):
    """{table ID: [link field IDs]} of every link field in the base that points at this table (this table's own links to itself included), sorted."""
    out = {}
    for t, f in conn.execute("SELECT table_id, field_id FROM airtable_fields WHERE base_id=? AND data_type='multipleRecordLinks' AND linked_table_id=? ORDER BY table_id, field_id", (base_id, table_id)):
        out.setdefault(t, []).append(f)
    return out


def inbound_tables(conn, base_id, table_id):
    """The tables whose link fields point at this one: [{table_id, name, fields}], sorted. For the confirmation before a flush (names and counts only)."""
    names = {r[0]: r[1] for r in conn.execute("SELECT table_id, table_name FROM airtable_tables WHERE base_id=?", (base_id,))}
    return [{"table_id": t, "name": names.get(t) or t, "fields": len(fs)} for t, fs in sorted(linking_fields(conn, base_id, table_id).items())]


def reopen_links(conn, base_id, table_id, gone_record_ids, stage, ws, extract_dir, reader=rl.read_extract):
    """Remove the `links` marker of every record whose link cells point at one of the gone records of `table_id`, so the links pass sets its links again.
    Returns [{table_id, name, reopened, note}] for each linking table where a record was reopened or the saved file was missing. Sorted."""
    gone = set(gone_record_ids)
    if not gone or not ws:
        return []
    names = {r[0]: r[1] for r in conn.execute("SELECT table_id, table_name FROM airtable_tables WHERE base_id=?", (base_id,))}
    out = []
    for t, fields in sorted(linking_fields(conn, base_id, table_id).items()):
        marked = {r[0]: r[1] for r in conn.execute("SELECT s.record_id, s.source_record_uid FROM source_records s JOIN record_pass_markers m ON m.source_record_uid=s.source_record_uid "
                                                   "AND m.pass='links' AND m.environment=? AND m.workspace_key=? WHERE s.base_id=? AND s.table_id=?", (stage, ws, base_id, t))}
        if not marked:
            continue
        note, hit = None, set()
        try:
            doc = reader(extract_dir, base_id, t)
            for rec in doc["records"]:
                if not (isinstance(rec, dict) and rec.get("id") in marked):
                    continue
                cells = rec.get("fields") or {}
                if any(isinstance(cells.get(f), list) and any(isinstance(v, str) and v in gone for v in cells[f]) for f in fields):
                    hit.add(marked[rec["id"]])
        except rl.RecordLoadError:
            hit = set(marked.values())
            note = "there is no readable saved record file for this table, so every record with its links set was reopened"
        if not hit:
            continue
        n = 0
        with conn:
            for part in _chunks(hit):
                n += conn.execute("DELETE FROM record_pass_markers WHERE pass='links' AND environment=? AND workspace_key=? AND source_record_uid IN (%s)" % ",".join("?" * len(part)),
                                  [stage, ws] + part).rowcount
        out.append({"table_id": t, "name": names.get(t) or t, "reopened": n, "note": note})
    return out


def reconcile(conn, base_id, table_id, stage, ws, tr, record_type_id, extract_dir, full=False, reader=rl.read_extract):
    """Forget the records this tool mapped for the table that Planning no longer has, and reopen the links that pointed at them. With full=False one count call comes first and the
    listing is read only when the counts differ. Raises whatever the transport raises (the caller decides what a failed check means).
    Returns {mapped, in_planning, method, missing, missing_record_ids (at most 200), forgotten, reopened, note}."""
    mapped = mapped_records(conn, base_id, table_id, stage, ws)
    pids = set().union(*[p for _r, p in mapped.values()]) if mapped else set()
    out = {"mapped": len(pids), "in_planning": None, "method": None, "missing": 0, "missing_record_ids": [], "forgotten": None, "reopened": [], "note": None}
    if not mapped:
        out["method"] = "nothing mapped"
        return out
    if not full:
        _ids, total = tr.list_record_ids(record_type_id, 1)
        out["in_planning"] = total
        if total == len(pids):
            out["method"] = "count"
            return out
    ids, total, complete = tr.all_record_ids(record_type_id)
    out.update(in_planning=total, method="listing")
    if not complete:
        out["note"] = ("Planning's record list did not add up (%d record ID(s) listed, %s reported), so nothing was forgotten: the records are loaded as this tool's map says."
                       % (len(ids), "none" if total is None else total))
        return out
    have = set(ids)
    gone = {uid: rid for uid, (rid, p) in mapped.items() if not p <= have}
    out["missing"] = len(gone)
    out["missing_record_ids"] = sorted(gone.values())[:200]
    if gone:
        out["forgotten"] = forget_records(conn, gone.keys(), stage, ws)
        out["reopened"] = reopen_links(conn, base_id, table_id, gone.values(), stage, ws, extract_dir, reader)
    return out


def counts(conn, base_id, table_id, stage, ws):
    """What a flush would forget, as counts only, plus the tables whose links would be reopened. Raises FlushError (a ResetError) with a plain reason."""
    name, rt = rs.target(conn, base_id, table_id, stage, ws)
    return {"name": name, "record_type": rt, "before": rs.local_counts(conn, base_id, table_id, stage, ws), "inbound": [x for x in inbound_tables(conn, base_id, table_id) if x["table_id"] != table_id]}


def flush(conn, base_id, table_id, stage, ws, tr, send, extract_dir, should_stop=None, progress=None, reader=rl.read_extract):
    """A dry run (send False) returns the counts and sends nothing. With send True: delete every record of the record type in Planning (the record type and fields stay), then forget the
    record map of the table: all of it when Planning lists the record type empty, otherwise only the records Planning no longer has. The links that pointed at the gone records are
    reopened. Returns {name, record_type, before, inbound, wipe, cleared, reconcile, reopened, note}."""
    out = counts(conn, base_id, table_id, stage, ws)
    out.update(wipe=None, cleared=None, reconcile=None, reopened=[], note=None)
    if not send:
        return out
    registered = [r[0] for r in conn.execute("SELECT record_id FROM source_records WHERE base_id=? AND table_id=? ORDER BY record_id", (base_id, table_id))]
    out["wipe"] = rs.wipe(tr, out["record_type"], ws, should_stop=should_stop, progress=progress)
    if out["wipe"]["left"] == 0:
        out["cleared"] = rs.clear_local(conn, base_id, table_id, stage, ws)
        out["reopened"] = reopen_links(conn, base_id, table_id, registered, stage, ws, extract_dir, reader)
        return out
    try:
        out["reconcile"] = reconcile(conn, base_id, table_id, stage, ws, tr, out["record_type"], extract_dir, full=True, reader=reader)
        out["reopened"] = out["reconcile"]["reopened"]
    except Exception as e:
        out["note"] = "The records left in Planning could not be listed (%s), so this tool's map was kept as it was. Run Flush again, or press Go: it checks again." % lr.scrub(e)
    return out
