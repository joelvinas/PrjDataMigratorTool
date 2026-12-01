# Prune stale fields spec for Claude Code
 
Goal: a deliberate, two-step, owner-only action on Git-R-Done that finds fields in Planning that should no longer exist (excluded directly or by cascading exclusion, but created before that feature) and deletes only the ones the owner approves, with a logged rationale for every decision. It is the scalpel; Flush records and a record type delete are the sledgehammers.
 
Read first: README.md, CLAUDE.md (standing rules apply, including the commit rules), docs/LOADER_PLAN.md. Before coding, read these and report anything below that does not match the code: `src/emergency.py` (`run_table`), `src/emergency_links.py` (`table_states`, `run_links`), `src/tableflush.py`, `src/loadstate.py`, `src/recordmap.py`, `src/linkdirections.py`, `src/loadconfig.py`, the cascading-exclusion code (find where exclusions are stored and how the cascade is computed; name the file and table in your report), the Git-R-Done endpoints in `src/server.py`, and the Git-R-Done page in `web/`. Reuse them. If a rule here conflicts with CLAUDE.md, say so and ask.
 
## 1. Why this exists (goes in the README, in the owner's framing)
Cascading exclusion arrived after some record types were already built. Those record types still hold fields the current rules would exclude. `run_table` reuses an existing record type and only adds missing fields, so it never removes them. The stale fields are harmless to a green status only if `table_states` ignores them, and they still count toward the 30-reference-field cap and clutter the schema.
 
Options considered:
- **Drop and rebuild** (delete the record type, flush the map, reload): simple and a guaranteed clean slate, but irreversible, it changes the record type ID and every field ID, so anything pointing at those IDs breaks (the crosswalk and record ID map, Fusion mappings, Core forms and documentation, views and reports), it can be blocked (`RECORD_TYPE_IN_HIERARCHY`) and must run in dependency order, and it forces a full reload and relink.
- **Prune stale fields** (this feature): only named stale fields go, everything else keeps its ID and its records, the owner reviews and signs off on exactly what will be deleted before anything happens, and the audit also surfaces drift (fields made by hand or by an older code version).
Write this comparison into the README as "Why we prune instead of drop". Drop remains the right choice when a table is small, nothing references its IDs and a full from-empty proof run is wanted; say so.
 
## 2. Scope and hard rules
- A **Prune stale fields** button on Git-R-Done, next to Flush records. Same stage picker and workspace proof as the other Git-R-Done actions. Allowed stages: **uat** and **dev**. **Production is refused** with a plain message; keep the allowed list in one constant.
- It deletes **fields only**. It never deletes a record type, never deletes or edits a record, never changes a link direction, never creates anything. The orchestrator (Run everything) never calls it; it stays a separate, deliberate owner action.
- This is the **first place the tool deletes anything in Planning**. Add an explicit, narrow exception to the "the loader never deletes" rule in CLAUDE.md (this action only, fields only, two-step, signed off, logged) and put the reasoning in the README. Do not widen it.
- Refuse while another Git-R-Done job or an orchestrator run is active on the same Workspace.
- Refuse to run until the Setup page actor name and initials are set.
- Use the existing Planning transport and logs. The delete call is `DELETE /v2/fields/{id}`, one field at a time, sequential, no bulk.
## 3. What counts as stale (be conservative)
A field is a **prune candidate** only if all of these hold:
1. It is in a record type the tool created or mapped (present in the record type mapping).
2. It is in the tool's own field map (we know which source field created it, or which PRE- text field stands in for it).
3. Its source field is now excluded, directly or by cascade, under the current exclusion rules. In the code, "excluded" means out of scope: a signed `out` decision in the `table_scope` table (who, when, why) is the only direct cause, and a field that relies on such a table is out of scope by proxy, computed by `src/scopecascade.py` (`out_decisions`, `compute`; chain and origin decision per field). Use that module; do not write a second cascade. The explicit exclusion call-out the rationale names is the `table_scope` row (base_id, table_id, decided_by, decided_at, reason).
4. It is not the primary field, not a system field, and not one of the mirror key fields (object type, Core object ID, Core object link).
Everything else in Planning that is not in the field map is **unrecognized**. List it read-only in the audit ("not created by this tool, not deletable here"). Do not offer to delete it in this version.
 
Compute candidates from the saved field map, the exclusion data and one `GET /v2/record-types/{id}/fields` per mapped record type (paged). The audit never reads record values.
 
## 4. The page: two steps, kept readable
Clicking **Prune stale fields** changes the page into a focused prune view: the other Git-R-Done sections collapse (or the page scrolls to the prune panel and collapses the rest), with a clear **Back** control that restores them. The prune view has three stages shown as a stepper: **1 Audit, 2 Review, 3 Sign off and run**.
 
**Step 1, Audit (read-only).** One button, **Run audit**. Sends GETs only. Shows a summary line: tables checked, tables with candidates, fields proposed, unrecognized fields. Writes no ledger rows other than the audit record in section 6.
 
**Step 2, Review.** Grouped by table, each table a collapsible group (collapsed by default if it has more than a handful of fields; the group header always shows table name, candidate count and its checkbox state).
- Table-level checkbox: opts the whole table in or out. Field-level checkbox under it. **Everything is pre-selected to yes.** Unticking a table unticks its fields; mixed state is shown on the table checkbox.
- Per field row: field name, Planning type, the rationale, and a **Reason** text box.
- **Default rationale text** (pre-filled, editable): "Automated decision: excluded by cascading exclusion; source field X excluded by [explicit exclusion call-out Y]." It must name the exclusion call-out the cascade traces back to (the explicit exclusion record and where it was set, by ID and name), so every deletion traces to a person's earlier decision. If the cause is a table-level exclusion call-out, say that.
- When the owner **unticks** a field or table, the Reason box becomes required ("why keep it?"). When the owner leaves it ticked they may edit the reason; the default stays if untouched.
- A filter bar: show only tables with candidates, search by field name, expand all and collapse all. Long lists use the existing `tablewin` scrolling window and stay keyboard-focusable.
- A live summary at the top: "N fields in M tables selected for removal, K kept".
- Warnings shown plainly: deleting a field deletes its values in Planning; deleting a reference field may also remove its counterpart field on the linked record type (unverified, see section 10).
**Step 3, Sign off and run.** A read-only recap: counts by table, and the list of fields to be deleted. The owner ticks "I reviewed this list and approve it" and the **Run prune** button enables. The recap shows who is signing (actor name and initials from Setup) and the time. Before the first delete the run **re-audits** and compares a fingerprint (SHA-256 over sorted table and field IDs and the decisions) to the signed-off one. If anything changed since the audit, refuse, say what changed, and send the owner back to Step 1. Nothing is deleted on a stale approval.
 
Runs as a background job with progress and Cancel, like `EmergencyJob`: table, field, done of total. Cancel stops after the current field and records the run as cancelled.
 
## 5. The run
- For each approved field, in sorted order: `DELETE /v2/fields/{id}`, then continue on any failure.
- Outcomes per field: `deleted`, `already_gone` (404, counts as done), `failed` (code only, scrubbed), `skipped` (owner opted out), `cancelled`.
- After a delete, update the tool's own records so the state stays truthful: mark the field map entry as pruned (do not delete the history), and make sure `table_states` does not report the table as broken because the field is gone. Do not change record maps or link states for fields that were not deleted.
- After the run, re-read each affected record type's fields once and confirm the deleted IDs are gone; report any that remain.
- Never retry automatically. A failed field stays on the list for the next audit.
## 6. Ledger (new tables, additive, needs owner approval first)
**Propose, do not apply.** Draft the next free migration number in the style of migration 030. Migration 031 (orchestrator ledger) is already in `sql/`, and 030 is still a draft, so the prune ledger is **032** unless a later one exists when you start; list `sql/` and use the next free number. The follow-on recalculation branch (claude/recalc-candidates-spec.md) will take the number after this one. Also draft the matching DDL text for `sql/DatabaseSchemaLibrary.sql`, but follow CLAUDE.md: do not fold it into the library, the embedded DDL in `server.py` or `apply_migrations.py` until the owner confirms it is applied. Show the DDL and wait.
 
- `prune_runs`: `run_id` (primary key, `P<UTC start>`), `audited_at`, `signed_off_at`, `finished_at`, `base_id`, `environment` (CHECK dev, uat), `workspace_key`, `status` (audited, signed_off, running, completed, completed_with_failures, cancelled, refused_stale), `plan_fingerprint`, `actor_name`, `actor_initials`, counts: `tables_checked`, `fields_proposed`, `fields_approved`, `fields_kept`, `fields_deleted`, `fields_failed`.
- `prune_items`: `item_id` (primary key, autoincrement), `run_id`, `table_id`, `source_field_id`, `planning_field_id`, `field_display_name`, `field_type`, `decision` (delete or keep), `decided_by_level` (table or field), `rationale_code` (for example `CASCADE_EXCLUSION`, `DIRECT_EXCLUSION`, `TABLE_EXCLUSION`), `rationale_text_default`, `rationale_text_final` (what the owner left or typed), `rationale_ref_type` and `rationale_ref_id` (points to the exclusion record the cascade traces back to, so every row can be traced to its origin), `keep_reason` (required when decision is keep), `outcome`, `error_code`, `started_at`, `finished_at`.
- Append-only. A row is never changed or deleted by the tool. Index on `(run_id)` and `(environment, workspace_key, table_id)`.
- No record value, no token, no header, anywhere. Field and table names, IDs, counts and error codes only. Every text passes the existing secret filter.
Until the owner applies it, the audit and review still work, but **Run prune is disabled** and the page says why. A deletion without a ledger is not allowed. Do not make this silent.
 
## 7. Report
Per run, same approach as the other reports: `out/prune/<base>_<runid>_report.mhtml`, git-ignored. Sections: summary, who signed and when, tables and fields deleted with rationale, fields kept with the owner's reason, failures by code, unrecognized fields (read-only), and the fingerprint. Long grids use `tablewin`. Do not duplicate the Git-R-Done reports.
 
## 8. Hard rules (from CLAUDE.md, restated)
- Standard library only. Deterministic output: sort everything iterated; no model call, no randomness.
- Record values never in SQLite, logs, reports or the browser. Never the token or headers.
- Workfront calls go through the existing transports and are logged by the existing logs.
- Public repo: no client data, no real names; fabricated test data only.
- Feature branch `feature/PruneStaleFields`, not `main`. Commit locally at the end of each stage, one logical change per commit, stage specific files by name, never `config.json`, `*.db`, `data_extract/` or `out/`. Show the message before each commit and `git log -1 --stat` after. The owner pushes. End each message with the Co-Authored-By line the session supplies, and the Claude-Session trailer only if the session supplies one.
- Update README.md (including "Why we prune instead of drop"), CLAUDE.md (the narrow delete exception and a bullet with the decisions in force) and docs/LOADER_PLAN.md.
## 9. Tests (fabricated data, existing fake Workfront fixtures)
Add `test/regression/prune_test.py`, `prune_api_test.py`, `prune_ui_test.py`, and register them in `test/run_regression.py`. Cover at least:
- Audit lists only candidates meeting all four rules in section 3; a hand-made field, the primary field, system fields and mirror key fields are never candidates; unrecognized fields are listed read-only.
- Audit sends GETs only and writes nothing to Workfront.
- Pre-selected yes on every table and field; table toggle drives its fields; a keep decision requires a reason; the default rationale names the exclusion call-out it traces to.
- Every item's `rationale_ref` resolves to a real exclusion record.
- Sign-off is required; Run is disabled until ticked; Run is disabled and says why when the ledger migration is not applied.
- Stale approval: change the fake's fields after the audit and the run refuses with `refused_stale` and deletes nothing.
- Delete outcomes: 204 deleted, 404 already_gone, a 5xx failed and the run continues; Cancel stops after the current field.
- It never calls a record type delete, a record delete, a flush, a create or a link route (assert against the fake's call log); production is refused; a second run on the same Workspace and a run during another job are refused.
- After a run, `table_states` is unchanged for tables whose fields were pruned, and a rerun of `run_table` does not recreate a pruned excluded field.
- No record value, token or header appears in the ledger, the report or any response. `git status --short` and `ls *.db` show nothing new after the tests.
- Run `python test/run_regression.py` and report failures plainly. Do not commit a red tree.
## 10. Provisional and open (say so wherever they appear)
- Whether deleting a Planning connection (reference) field also removes its corresponding field on the linked record type, and whether that frees a slot under the 30 cap, is unverified. The audit should flag reference fields, and the post-run re-read should report what actually disappeared.
- How `table_states` treats extra Planning fields today is to be confirmed from the code; report it before building.
- A table that is wholly excluded but already has a record type: this action prunes fields only and does not delete the record type. Report such tables as "record type remains, owner decision" and do not offer deletion here. Whether to add a record type removal later is the owner's call.
- Unrecognized fields stay read-only in this version.
- Production support is later work.
- **Follow-on branch.** `feature/RecalcCandidates` (claude/recalc-candidates-spec.md) is cut from this branch and adds a "Recalculation candidates" section to this report, a CSV of it in the Migration reports zip (`/reports`), and its own ledger table. To make that possible, keep `prune_items` stable (`item_id`, `source_field_id`, `table_id`, `rationale_ref_type`, `rationale_ref_id`) and keep the report built from small section functions, so a section can be added without rewriting it. Build nothing of the follow-on here.
## 11. Done when
On a fabricated base where some record types hold fields that are now excluded (directly and by cascade), Audit lists exactly those fields with rationales that trace to the exclusion call-outs, the owner can opt out by table or by field with a reason, sign-off gates the run, Run deletes only the approved fields with a ledger row each, a report is written, a stale approval is refused, and the regression suite passes.
 