#!/usr/bin/env python3
"""Abandoning an empty field from a Run everything result. Standard library only.

For each table not done, the fields its causes name, and whether a person may abandon each one. The rule is the Field names page's own (fieldnames.presence and the consolidation
groups; fieldnames_store.abandon enforces it again), with one more guard here: the saved record file must hold no value for the field either. Nothing is ever abandoned by the tool:
abandon() runs only when a person asks, and records who, when and why. Field and table names, IDs and counts only; the saved file is read in memory to count values and none is kept.
Deterministic: sorted by table name, field name, field ID.
"""
import os

import emergency as em
import fieldnames as fn
import fieldnames_store as fs
import recordload as rl
import scopecascade as sc

REASON_GIVEN = " Reason given: "


def facts(rows, nulls, run_id):
    """The part of the stored reason the tool writes itself."""
    return "Empty in the profile (null count %d of %d rows). Abandoned from Run everything run %s." % (nulls, rows, run_id)


def reason_room(rows, nulls, run_id):
    """The most characters a typed reason may have beside the facts."""
    return fs.REASON_MAX - len(facts(rows, nulls, run_id) + REASON_GIVEN)


def actor(name, initials):
    """'Name (initials)', the name shortened to fit what a decision records."""
    name, initials = str(name or "").strip(), str(initials or "").strip()
    return "%s (%s)" % (name[:max(0, fs.ACTOR_MAX - len(initials) - 3)].rstrip(), initials)


def _schema(conn, base_id):
    data = fs.load_fields(conn, base_id)
    grouped = {fid for g in fs._live_groups(fs.read_groups(conn, base_id)[0], data) for fid in g["member_ids"]}
    return data, grouped


def _decisions(conn):
    """{field ID: {by, at, reason}} of the fields a person has abandoned."""
    if not fs.has_table(conn, "field_names"):
        return {}
    return {r[0]: {"by": r[1], "at": r[2], "reason": r[3]}
            for r in conn.execute("SELECT airtable_field_id, abandoned_by, abandoned_at, abandoned_reason FROM field_names WHERE abandoned=1")}


def named_in(causes, field_ids):
    """The field IDs among `field_ids` that the cause sentences name, as namedrefs writes them: "[name] (ID)"."""
    text = "\n".join(c.get("text") or "" for c in causes)
    return {i for i in field_ids if "(%s)" % i in text}


def offer(f, grouped, decision, run_id):
    """What the page shows for one named field: {field_id, field_name, table_id, table_name, rows, nulls, can_abandon, why_not, abandoned, reason_room}."""
    p = fn.presence(f)
    why = None
    if f["field_id"] in grouped:
        why = "in a consolidation group"
    elif not p["can_abandon"]:
        why = p["abandon_blocked_because"] or "it has values"
    return {"field_id": f["field_id"], "field_name": f["field_name"], "table_id": f["table_id"], "table_name": f["table_name"], "rows": p["row_count"], "nulls": p["null_count"],
            "can_abandon": why is None and not decision, "why_not": None if decision else why, "abandoned": decision,
            "reason_room": reason_room(p["row_count"], p["null_count"], run_id)}


def offers(conn, base_id, tables, run_id):
    """{table ID: [offer]} for the tables of a run result (orchestrator.table_summary): the fields their causes name. A field of a table that is set out of scope is left out."""
    data, grouped = _schema(conn, base_id)
    gone = set(sc.out_decisions(conn, base_id))
    by_id = {f["field_id"]: f for f in data["fields"] if f["table_id"] not in gone}
    decisions = _decisions(conn)
    out = {}
    for t in tables:
        mine = [offer(by_id[i], grouped, decisions.get(i), run_id) for i in named_in(t.get("causes") or [], by_id)]
        out[t["table_id"]] = sorted(mine, key=lambda o: (o["table_name"].lower(), o["field_name"].lower(), o["field_id"]))
    return out


def saved_values(extract_dir, base_id, table_id, field_id):
    """How many records of the saved record file hold a value for the field, or None when there is no saved file."""
    if not os.path.isfile(os.path.join(extract_dir, base_id, table_id + ".json")):
        return None
    try:
        doc = rl.read_extract(extract_dir, base_id, table_id)
    except rl.RecordLoadError as e:
        raise fs.StoreError("This field was not abandoned, because its table's saved record file could not be checked: %s" % e, 409)
    return em.scan_records(doc["records"], [field_id])[field_id]["nonempty"]


def abandon(conn, base_id, extract_dir, run_id, field_id, name, initials, typed=None):
    """A person abandons one empty field from the result of run `run_id`. `typed` is None for the one-click Abandon, or the reason the person typed (which must not be blank and
    is stored after the facts). Refused when the field does not qualify, is already abandoned, or the saved record file holds a value for it."""
    if typed is not None:
        typed = str(typed).strip()
        if not typed:
            raise fs.StoreError("Type a reason, or use Abandon to record the facts alone.")
    data, _grouped = _schema(conn, base_id)
    f = next((x for x in data["fields"] if x["field_id"] == field_id), None)
    if not f:
        raise fs.StoreError("That field is not in this base.", 404)
    decision = _decisions(conn).get(field_id)
    if decision:
        raise fs.StoreError("This field is already abandoned (by %s on %s)." % (decision["by"], decision["at"]), 409)
    p = fn.presence(f)
    reason = facts(p["row_count"], p["null_count"], run_id)
    if typed is not None:
        reason += REASON_GIVEN + typed
        if len(reason) > fs.REASON_MAX:
            raise fs.StoreError("The reason is too long: type up to %d characters." % reason_room(p["row_count"], p["null_count"], run_id))
    if p["can_abandon"]:
        held = saved_values(extract_dir, base_id, f["table_id"], field_id)
        if held:
            raise fs.StoreError("This field was not abandoned: the saved record file holds a value for it in %d record(s), so the profile is out of date. Profile the table again." % held, 409)
    fs.abandon(conn, base_id, actor(name, initials), field_id, reason)             # enforces the rule and writes the decision and its history
    return {"abandoned": True, "reason": reason}
