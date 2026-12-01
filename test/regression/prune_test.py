"""Tests for Prune stale fields (src/prunestale.py). Fabricated names and values, a fake token, a FAKE Planning (orchfake.Fake): no network.
Covers: the audit lists only fields that meet all four rules (in a mapped record type, in this tool's field map, out of scope by proxy now, not primary, system or AirtableRecordId);
a hand-made field and a system field are unrecognized and read-only; a merged field is read-only; the record type of an out table remains and is named with its decision; the audit
sends GETs only and writes nothing but its own ledger row; the default rationale names the table scope decision (table, who, when, why) and every rationale reference resolves to
it; a keep needs a reason and every candidate needs a decision; without the ledger the run is refused; production is refused; the run deletes one field at a time (204 deleted,
404 already gone, 500 failed and the run goes on), writes one ledger row each and forgets only the deleted fields' map rows; it never creates, never deletes a record type or a
record and never touches a link; table_states is unchanged and a rerun of Go and the links pass recreates nothing; a stale approval is refused and deletes nothing; Cancel stops after
the current field; an audit is used for one run only; no record value, token or header in any result or ledger row."""
import json, os, sqlite3, sys, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.join(ROOT, "test", "regression"))
import orchfake as of, orchestrator as oc, tableload as tl, prunestale as ps, emergency as em, emergency_links as el
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ok = True
def check(n, c, x=""):
    global ok; ok &= bool(c); print(("PASS " if c else "FAIL ") + n, "" if c else str(x)[:900])


class Fake(of.Fake):
    """orchfake.Fake plus delete_status {Planning field ID: HTTP status to answer a field delete with}."""
    def __init__(self):
        super(Fake, self).__init__()
        self.delete_status = {}

    def open(self, req, timeout=None):
        u = req.full_url.split("?")[0]
        if req.get_method() == "DELETE" and "/v2/fields/" in u:
            fid = u.split("/v2/fields/")[1]
            st = self.delete_status.get(fid)
            if st:
                self.reqs.append(("DELETE", req.full_url, None)); self.n += 1
                if st == 404:                                       # gone already (deleted by hand): Planning no longer lists it
                    for rid in self.fields:
                        self.fields[rid] = [f for f in self.fields[rid] if f["id"] != fid]
                self._err(req.full_url, st, "NOT_FOUND" if st == 404 else "SERVER_ERROR")
        return super(Fake, self).open(req, timeout)


BASE = of.BASE
tmp = tempfile.mkdtemp(prefix="prune_")
dbp, ex, cfg = os.path.join(tmp, "p.db"), os.path.join(tmp, "extract"), os.path.join(tmp, "config.json")
of.config(cfg)
of.build(dbp, ex, order=["tHub", "tAlp", "tBet", "tGam"], merged=True)
fk = Fake()


def conn_():
    c = sqlite3.connect(dbp); c.row_factory = sqlite3.Row
    return c


def transport(stage="dev"):
    ctx = tl.planning_context(cfg, stage, True)
    tr = tl.transport(ctx, opener=fk); tr.http.sleep = lambda s: None
    return ctx, tr


def q(sql, args=()):
    c = conn_()
    try:
        return [tuple(r) for r in c.execute(sql, args).fetchall()]
    finally:
        c.close()


# ------------------------------------------------------------------ the base, loaded while Hub was in scope
c = conn_()
ctx, tr = transport()
res = oc.Run(c, BASE, ctx, tr, ex, "Test Person", "TP").go()
c.close()
rt = {name: rid for rid, name in fk.types.items()}
mapped = {r[0]: r[1] for r in q("select airtable_field_id, workfront_id from load_id_map where kind='field' and temp_id like 'P-F-%'")}
check("setup: the three Hub reference fields were made while Hub was in scope", all(f in mapped for f in ("fAlpHub", "fBetHub", "fGamHub")), sorted(mapped))

# an older version made a PRE- text field for the lookup (now held back), and the merged link was made by hand into the map; a person added a text field and Planning has a system field
ws = "wsDev"
fk.fields[rt["Alpha"]].append({"id": "OLDLOOK", "displayName": "PRE-Hub Names", "type": "long-text", "options": []})
fk.fields[rt["Gamma"]].append({"id": "OLDMERGE", "displayName": "Gamma Hub Again", "type": "reference", "options": []})
fk.fields[rt["Alpha"]] += [{"id": "HAND1", "displayName": "Made by hand", "type": "text"}, {"id": "SYS1", "displayName": "Created at", "type": "created-at"}]
c = conn_()
for temp, tid, fid, wid, name in (("P-F-fAlpLook", "tAlp", "fAlpLook", "OLDLOOK", "PRE-Hub Names"), ("P-F-fGamHub2", "tGam", "fGamHub2", "OLDMERGE", "Gamma Hub Again")):
    c.execute("insert into load_id_map(temp_id, environment, workspace_id, workspace_key, system, kind, base_id, table_id, airtable_field_id, parent_temp_id, name, status, workfront_id, attempts) "
              "values (?,?,?,?,?,?,?,?,?,?,?,?,?,1)", (temp, "dev", ws, ws, "planning", "field", BASE, tid, fid, "P-T-" + tid, name, "created", wid))
c.execute("insert into table_scope(base_id, table_id, decision, decided_by, decided_at, reason) values (?,?,?,?,?,?)", (BASE, "tHub", "out", "JV Tester", "2026-11-29 09:00:00", "fabricated: hub retired"))
c.commit(); c.close()
order = ["tHub", "tAlp", "tBet", "tGam"]
c = conn_(); states_before = el.table_states(c, BASE, "dev", ws, order); c.close()

# ------------------------------------------------------------------ 1. the audit
n0 = len(fk.reqs)
c = conn_()
_ctx, tr = transport()
a = ps.audit(c, BASE, "dev", ws, tr)
c.close()
sent = fk.reqs[n0:]
check("the audit sends GETs only", sent and all(m == "GET" for m, _u, _b in sent), [(m, u) for m, u, _b in sent if m != "GET"])
cands = {x["source_field_id"]: x for x in a["candidates"]}
check("exactly the fields out of scope by proxy that this tool made are candidates", sorted(cands) == ["fAlpHub", "fAlpLook", "fBetHub", "fGamHub"], sorted(cands))
check("a link to the out table is a direct exclusion, the lookup through it a cascading one", cands["fAlpHub"]["rationale_code"] == "DIRECT_EXCLUSION" and cands["fAlpLook"]["rationale_code"] == "CASCADE_EXCLUSION")
check("reference fields are flagged", cands["fAlpHub"]["is_reference"] and not cands["fAlpLook"]["is_reference"])
txt = cands["fAlpLook"]["rationale_text_default"]
check("the default rationale names the table-level exclusion: table, who, when and why", txt.startswith("Automated decision: excluded by cascading exclusion; source field [Hub Names] (fAlpLook)")
      and "[Hub] (tHub) is out of scope (decided by JV Tester on 2026-11-29 09:00:00: fabricated: hub retired)" in txt and "table-level exclusion" in txt, txt)
unrec = {x["planning_field_id"] for x in a["unrecognized"]}
check("a hand-made field and a system field are unrecognized and read-only", {"HAND1", "SYS1"} <= unrec and all(x["note"] == "not created by this tool, not deletable here" for x in a["unrecognized"]), a["unrecognized"])
check("AirtableRecordId (the primary field and key) is never a candidate nor unrecognized", not any(x["field_display_name"] == "AirtableRecordId" for x in a["candidates"] + a["unrecognized"]))
check("a merged field is listed read-only, not proposed", [x["planning_field_id"] for x in a["other_excluded"]] == ["OLDMERGE"] and "merged" in a["other_excluded"][0]["note"], a["other_excluded"])
check("the out table's own record type remains and is named with its decision", [(r["table_id"], r["decided_by"]) for r in a["record_types_remaining"]] == [("tHub", "JV Tester")]
      and "record type remains, owner decision" in a["record_types_remaining"][0]["note"])
check("the counts add up", a["counts"]["tables_checked"] == 3 and a["counts"]["tables_with_candidates"] == 3 and a["counts"]["fields_proposed"] == 4 and a["counts"]["fields_unrecognized"] == len(unrec), a["counts"])
outs = {r[0] for r in q("select table_id from table_scope where decision='out'")}
check("every rationale reference resolves to a table_scope 'out' decision", all(x["rationale_ref_type"] == "table_scope" and x["rationale_ref_id"] in outs for x in a["candidates"]))
check("the rule for primary, key and system fields", ps._not_deletable({"type": "text"}, "P1", "P1", "K")
      and ps._not_deletable({"type": "text"}, "K", "P1", "K") and ps._not_deletable({"type": "created-by"}, "X", "P1", "K") and not ps._not_deletable({"type": "reference"}, "X", "P1", "K"))
c = conn_(); a2 = ps.audit(c, BASE, "dev", ws, transport()[1], run_id=a["run_id"]); c.close()
check("the audit is deterministic (same fingerprint and lists twice)", a2["fingerprint"] == a["fingerprint"] and a2["candidates"] == a["candidates"])

# ------------------------------------------------------------------ 2. decisions, stages and the ledger gate
dec = lambda x, d="delete", **kw: dict({"planning_field_id": x["planning_field_id"], "decision": d, "level": "field", "rationale_text_final": "", "keep_reason": ""}, **kw)
def refused(fn, *a_, **kw):
    try:
        fn(*a_, **kw); return None
    except ps.PruneError as e:
        return e.message
check("a keep needs a reason", "needs a reason" in (refused(ps.check_decisions, a, [dec(x, "keep") for x in a["candidates"]]) or ""))
check("every candidate needs a decision", "no decision" in (refused(ps.check_decisions, a, [dec(a["candidates"][0])]) or ""))
check("a decision for a field the audit did not propose is refused", "did not propose" in (refused(ps.check_decisions, a, [dec(x) for x in a["candidates"]] + [{"planning_field_id": "HAND1", "decision": "delete"}]) or ""))
norm = ps.check_decisions(a, [dec(x) for x in a["candidates"]])
check("a blank rationale keeps the default", all(d["rationale_text_final"] == x["rationale_text_default"] for d, x in zip(norm, a["candidates"])))
check("production is refused, with a plain message", refused(ps.check_stage, "production") == ps.PRODUCTION_REFUSED and refused(ps.check_stage, "uat") is None)
d0 = len(fk.deletes())
c = conn_()
msg = refused(ps.run, c, a, [dec(x) for x in a["candidates"]], ("Test Person", "TP"), transport()[1])
c.close()
check("without the ledger (migration 032) the run is refused and says why; nothing is deleted", msg == ps.LEDGER_MISSING and len(fk.deletes()) == d0, msg)

c = conn_(); c.executescript(open(os.path.join(ROOT, "sql", "migration_032_add_prune_ledger.sql"), encoding="utf-8").read()); c.commit()
a = ps.audit(c, BASE, "dev", ws, transport()[1]); ps.write_audit(c, a); c.close()
check("the audit writes its own ledger row only", q("select run_id, fields_proposed from prune_runs") == [(a["run_id"], 4)] and not q("select * from prune_events") and not q("select * from prune_items"))

# ------------------------------------------------------------------ 3. a stale approval is refused and deletes nothing
fk.fields[rt["Beta"]].append({"id": "HAND2", "displayName": "Added after the audit", "type": "text"})
d0 = len(fk.deletes())
c = conn_(); r = ps.run(c, a, [dec(x) for x in a["candidates"]], ("Test Person", "TP"), transport()[1]); c.close()
check("a field added in Planning after the audit: the run is refused_stale and deletes nothing", r["status"] == "refused_stale" and len(fk.deletes()) == d0 and "Added after the audit" in r["note"], r)
check("the ledger holds the sign-off and the refusal, and no item", [e[0] for e in q("select event from prune_events where run_id=? order by event_id", (a["run_id"],))] == ["signed_off", "refused_stale"]
      and not q("select * from prune_items"))
c = conn_(); msg = refused(ps.run, c, a, [dec(x) for x in a["candidates"]], ("Test Person", "TP"), transport()[1]); c.close()
check("an audit is used for one run only", "already used" in (msg or ""), msg)

# ------------------------------------------------------------------ 4. the run
c = conn_(); a = ps.audit(c, BASE, "dev", ws, transport()[1]); ps.write_audit(c, a); c.close()
cands = {x["source_field_id"]: x for x in a["candidates"]}
fk.delete_status = {"OLDLOOK": 404, cands["fBetHub"]["planning_field_id"]: 500}
decs = [dec(x, "keep", keep_reason="fabricated: still checked by hand") if x["source_field_id"] == "fGamHub" else dec(x) for x in a["candidates"]]
n0 = len(fk.reqs)
c = conn_(); r = ps.run(c, a, decs, ("Test Person", "TP"), transport()[1]); c.close()
sent = fk.reqs[n0:]
out = {x["source_field_id"]: x["outcome"] for x in r["items"]}
check("204 deleted, 404 already gone, 500 failed and the run goes on, a kept field is skipped", out == {"fAlpHub": "deleted", "fAlpLook": "already_gone", "fBetHub": "failed", "fGamHub": "skipped"}, out)
check("the status says some failed", r["status"] == "completed_with_failures" and r["counts"]["failed"] == 1 and r["counts"]["deleted"] == 1 and r["counts"]["already_gone"] == 1, r["counts"])
writes = [(m, u.split("?")[0]) for m, u, _b in sent if m != "GET"]
check("only field deletes were sent, one at a time, in sorted order (no create, no record type or record delete, no link)",
      [u.rsplit("/", 1)[1] for _m, u in writes] == [cands["fAlpHub"]["planning_field_id"], "OLDLOOK", cands["fBetHub"]["planning_field_id"]] and all(m == "DELETE" and "/v2/fields/" in u for m, u in writes), writes)
rows = q("select source_field_id, outcome, error_code, decision, keep_reason from prune_items where run_id=? order by item_id", (a["run_id"],))
check("one ledger row per field; the failure keeps its code only", sorted((x[0], x[1]) for x in rows) == sorted(out.items())
      and [x[2] for x in rows if x[1] == "failed"] == ["HTTP 500, SERVER_ERROR"] and [x[4] for x in rows if x[3] == "keep"] == ["fabricated: still checked by hand"], rows)
left = {r_[0] for r_ in q("select airtable_field_id from load_id_map where kind='field'")}
check("the deleted fields' map rows are forgotten; the failed and kept ones stay", "fAlpHub" not in left and "fAlpLook" not in left and {"fBetHub", "fGamHub"} <= left)
check("the re-read finds the deleted fields gone and nothing else gone", r["verify"]["still_present"] == [] and r["verify"]["also_gone"] == [], r["verify"])
fake_row = {"outcome": "deleted", "field_type": "text", "record_type_id": rt["Alpha"], "planning_field_id": "HAND1"}
aud = {"tables": [t for t in a["tables"] if t["table_id"] == "tAlp"], "candidates": [], "other_excluded": [], "unrecognized": [x for x in a["unrecognized"] if x["planning_field_id"] == "HAND1"]}
vv = ps.verify(aud, [fake_row], transport()[1])
check("the re-read reports a 'deleted' field that Planning still lists", [x["planning_field_id"] for x in vv["still_present"]] == ["HAND1"], vv)
check("the events end with run_ended", [e[0] for e in q("select event from prune_events where run_id=? order by event_id", (a["run_id"],))] == ["signed_off", "run_started", "run_ended"])
c = conn_(); states_after = el.table_states(c, BASE, "dev", ws, order); c.close()
check("table_states is unchanged for the pruned tables", states_after == states_before, (states_before, states_after))

# ------------------------------------------------------------------ 5. Go and the links pass afterwards recreate nothing
n0 = len(fk.reqs)
c = conn_(); ctx, tr = transport()
for t in ("tAlp", "tBet"):
    em.run_table(c, BASE, t, ctx, tr, ex, em.CallLog())
    el.run_links(c, BASE, t, ctx, tr, ex, em.CallLog(), send=True)
c.commit(); c.close()
made = [(m, u) for m, u, _b in fk.reqs[n0:] if m == "POST" and u.split("?")[0].endswith("/fields")]
check("a rerun of Go and the links pass does not recreate a pruned field", not made, made)

# ------------------------------------------------------------------ 6. Cancel stops after the current field
fk.delete_status = {}
c = conn_(); a = ps.audit(c, BASE, "dev", ws, transport()[1]); ps.write_audit(c, a); c.close()
check("the next audit proposes the failed and the kept fields again", sorted(x["source_field_id"] for x in a["candidates"]) == ["fBetHub", "fGamHub"], a["candidates"])
d0 = len(fk.deletes())
c = conn_(); r = ps.run(c, a, [dec(x) for x in a["candidates"]], ("Test Person", "TP"), transport()[1], should_stop=lambda: len(fk.deletes()) > d0); c.close()
check("Cancel stops after the current field and records the rest as cancelled", r["status"] == "cancelled" and [x["outcome"] for x in r["items"]] == ["deleted", "cancelled"]
      and len(fk.deletes()) == d0 + 1, r["items"])
check("the cancelled run's events", [e[0] for e in q("select event, status from prune_events where run_id=? order by event_id", (a["run_id"],))] == ["signed_off", "run_started", "cancel_requested", "run_ended"]
      and q("select status from prune_events where run_id=? and event='run_ended'", (a["run_id"],)) == [("cancelled",)])

# ------------------------------------------------------------------ 7. the report
import prunestale_report as prr
data = dict(r, audit=a, base_id=BASE, base_name="", stage="dev", workspace_id=ws)
outd = os.path.join(tmp, "out")
name = prr.write_report(data, outd, lambda html, title: html.encode("utf-8"), "body{}")
html = open(os.path.join(outd, name), encoding="utf-8").read()
check("the report is written under its run ID and has every section", name == "%s_%s_report.mhtml" % (BASE, a["run_id"]) and all(t in html for t in (
      "Summary", "Who signed and when", "Fields approved for deletion", "Fields kept", "Failures by code", "Re-read after the run", "Fields not created by this tool", "Fingerprint", a["fingerprint"])))
check("the report's grids sit in keyboard-focusable windows", 'class="tablewin" tabindex="0"' in html)
check("a section can be added without rewriting the report", "Extra section" in prr.report_html(data, "", sections=prr.SECTIONS + [lambda d, R, H: "<h2>Extra section</h2>"]))

# ------------------------------------------------------------------ 8. nothing secret anywhere
blob = html + json.dumps([a, r]) + json.dumps(q("select * from prune_runs") + q("select * from prune_events") + q("select * from prune_items"))
check("no record value, token or header in a result or the ledger", of.SECRET not in blob and of.TOKEN not in blob and "Authorization" not in blob and "Bearer" not in blob)

print("ALL OK" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
