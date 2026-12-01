# Recalculation candidates: follow-on to the prune spec (DRAFT, owner decisions of 30 Nov 2026 included)
 
Branch: `feature/RecalcCandidates`, cut from `feature/PruneStaleFields` after it lands. Depends on the prune spec (docs/PRUNE_STALE_FIELDS_SPEC.md). Nothing here is built.
 
Owner decisions, 30 November 2026:
1. "Rebuild later" decisions are stored in a ledger, so this branch needs a migration (proposed, not applied, until the owner confirms; section 8).
2. A result that is an additive partial total always carries the "partial total" caveat.
3. The section is exported as a CSV, and the CSV goes into the Migration reports zip (`/reports`) with the other final results.
## 1. Purpose
The prune removes fields that cannot be built or loaded because a table they rely on is out of scope. That repairs the build but loses sight of what each field computed, and reporting may later want some of them back. This branch adds to the prune report a **Recalculation candidates** section: for each pruned calculation, what it was, which inputs are gone, what could be rebuilt from the inputs that remain, and what that rebuilt number would and would not mean. It decides nothing itself. A person decides, per field, between "drop for good" and "rebuild later", and the decision is saved.
 
It sends nothing to Planning or Core and creates nothing there. The candidates are computed each time from the saved schema and the scope decisions, like `scopecascade.py`. Only the person's decision is stored (section 8).
 
## 2. What already exists and is reused (found in the repo, 30 Nov 2026)
- `scopecascade.compute()` returns, per out-of-scope-by-proxy field: kind (link, lookup, rollup, count, formula), depth, the chain from the field down to the link, and the origin decision (out table, who, when, why). That is the "which input broke it and how far down" data. Do not recompute it.
- `scopecascade.dependencies()` gives each field's inputs. A formula's inputs come from `refs_of`.
- `calcparse.parse()` returns a tree: `ref`, `bin`, `neg`, `call`, `num`, `str`. Classification works on this tree.
- `planformula.translate()` already writes the Planning form: a field is `{Display Name}`, with `formulaOptions {formula, returnType}`. Planning references are by display name, not by field ID. Provisional until proven in DEV, as the repo already says.
- `namedrefs.ref(name, id)` renders a name with its ID.
- `migrationreports.py` builds the `/reports` zip (`zip_bytes`, a list of (path, bytes), fixed timestamps for deterministic output). The Run everything part is added only when the Workspace has a run (`5_Run_everything/`). This branch adds its part the same way.
## 3. Which fields are candidates
Every field `scopecascade` marks out of scope by proxy, plus every field the prune proposes to delete that carries a calculation (formula, rollup, lookup, count). A pure link field with no calculation is **not** a candidate: record it as "broken link, safe to lose" in one line and move on.
 
Split by kind:
- **Formula**: may be reducible (section 4).
- **Rollup, lookup, count**: single-source by nature. They read one field through one link, so there is no remainder. Always NOT_REDUCIBLE; the report says to rebuild only if the source returns.
## 4. Classification (formulas only)
Work on the parsed tree. Let L be the set of lost references (refs whose field is out of scope by proxy, or whose table is out). If L is empty the formula is not a candidate.
 
For each lost ref, find how it sits in the tree and classify:
- **REDUCIBLE_ADDITIVE**: the ref is a term joined only by `+` all the way to the root, or an argument of `SUM`. Dropping it leaves a partial total with a known gap. Remainder: the same tree with the term removed. **The consequence sentence always says "partial total"** (owner, 30 Nov 2026).
- **REDUCIBLE_CHANGED_MEANING**: the ref is subtracted (right side of `-`, or a deduction), or is one piece of a text join (`&`, `CONCAT`). It still computes, but the number or text now means something different. Remainder: term removed.
- **NOT_REDUCIBLE**: anything else. A factor or divisor (`*`, `/`), inside `IF`, `ROUND`, `AND`/`OR`, a comparison, `DATEDIFF`, or any function not listed above. Dropping it makes the answer wrong rather than partial. No remainder is proposed.
The formula's class is the worst class among its lost refs (NOT_REDUCIBLE beats CHANGED_MEANING beats ADDITIVE). If every ref is lost, the formula is NOT_REDUCIBLE with "nothing left to compute".
 
Be conservative. If the tree is anything the classifier does not recognise, it is NOT_REDUCIBLE with the reason "shape not recognised". Never guess. Unary minus in front of a lost term counts as subtracted. A lost ref that appears twice is classified at each place, worst wins.
 
A formula that reads a **lost formula** (depth greater than 0 in the chain) inherits the lost status: classify it by how it uses that formula, and show it as downstream of the other candidate, so the owner can decide the chain together. This covers the A to B to C to D example: C and D are both flagged, D shown as downstream of C.
 
## 5. What each report row carries
- Table and field, and the field's Airtable ID alongside (IDs are kept because names can repeat or change).
- Original formula, written readably (section 6).
- Lost inputs, each with its chain to the out table and the origin decision (who, when, why), reusing `scopecascade.reason_text`.
- Classification (the three values above).
- Proposed remainder, readable form and Planning form. Blank for NOT_REDUCIBLE.
- One plain sentence of consequence, from a fixed template per class. Additive: "This is a partial total: it leaves out C, so it will read lower than the original by whatever C contributed." Changed meaning: "This result leaves out the C deduction and will read higher than the original." Not reducible: "C is a divisor, so removing it would give a wrong number, not a partial one."
- Downstream-of: the upstream candidate, if any.
- Planning status: whether the field was ever created in Planning. If created, its record type and field ID from the crosswalk. If never created (the usual case here), "not created in Planning" and the intended record type name.
- Owner decision: "drop" or "rebuild later", with a reason (required). Saved to the ledger (section 8). Shows the latest saved decision, who made it and when.
## 6. Two renderings of every formula
- **Readable**: `Table[Field]` for a same-table reference, and for a value that comes through a link the whole path, `Table D -> link field -> Table C[Field X]`. One quoting rule everywhere; field names with odd characters are escaped one way. Raw IDs never appear in this text. A secondary column holds the IDs.
- **Planning**: the exact string `planformula.translate` would send, `{Display Name}` references plus returnType, so the owner sees what would be pushed. If a function or type has no verified Planning form, say so (the existing BLOCKED reasons), not a guess. The remainder gets the same two renderings, built by removing the term from the tree and printing it again, never by editing text.
- The existing provisional warnings (function names, `&&`, return types) are repeated in the section.
## 7. Where it lives and what it exports
- New module `src/recalcflag.py`. Standard library only, deterministic, no network, no model, no randomness, sorted iteration. Pure functions: `classify(tree, lost_ids) -> (class, remainder_tree, notes)`, `render_readable(tree, names)`, `candidates(scoped, fields, trees)`. A test checks its imports, as for `calclex.py`.
- The prune report gains a section after "unrecognized fields", using the existing `tablewin` grid. In Step 2 (Review) the same data sits beside each table's candidates, with the drop or rebuild-later control and a required reason; decisions are saved at sign-off with the prune run.
- **CSV export**: `recalc_candidates.csv`, one row per candidate field, with every column of section 5 (readable and Planning forms, class, consequence, downstream-of, Planning status, decision, who, when, reason) plus the Airtable table and field IDs. Names, IDs, formula text, classes and decisions only. A download button on the prune report page.
- **Final-results zip**: `migrationreports.py` adds the CSV to the `/reports` zip as `6_Recalculation_candidates/recalc_candidates.csv` (use the next free folder number at build time), only when the Workspace has at least one candidate or decision, as the Run everything part does. Also add the open "rebuild later" list as `rebuild_later_open.csv` (decisions whose latest row is rebuild_later and whose formula has not changed). The overview page in the zip gains a short section: counts by class and by decision. Fixed timestamps, so two builds of the same data are byte-identical.
- Nothing is sent to Workfront by this branch. A remainder is text only and is never pushed or stored as a field.
## 8. Ledger (new table, additive, needs owner approval first)
**Propose, do not apply.** Draft the next free migration number after the prune ledger (the prune ledger is 032, so expect 033; list `sql/` and use the next free number) in the style of migration 031, plus the matching DDL text for `sql/DatabaseSchemaLibrary.sql`, but follow CLAUDE.md: do not fold it into the library, the embedded DDL in `server.py` or `apply_migrations.py` until the owner confirms it is applied. Show the DDL and wait. Until it is applied, the section and the CSV still work, the decision controls are disabled with a plain message, and the report says decisions are not being saved. Do not make this silent.
 
Table `recalc_decisions`, append-only (a row is never changed or deleted by the tool; the latest row per `(base_id, field_id)` is the current decision):
- `decision_id` (primary key, autoincrement), `decided_at` (UTC), `actor_name`, `actor_initials` (both required, from Setup).
- `base_id`, `table_id`, `field_id` (the Airtable field), `environment` (CHECK dev, uat), `workspace_key`.
- `prune_run_id`, `prune_item_id` (nullable: link to the prune ledger row when there is one).
- `class` (CHECK ADDITIVE, CHANGED_MEANING, NOT_REDUCIBLE), `decision` (CHECK drop, rebuild_later), `reason` (required).
- `formula_hash` (SHA-256 over the source formula text and the sorted lost ref IDs). A saved decision whose hash no longer matches the current formula is shown as "decision predates a change" and not counted as open.
- `source_formula`, `remainder_readable`, `remainder_planning` (text, so a rebuild-later row is self-contained and does not need Airtable to be read again).
- Index on `(base_id, field_id, decision_id)`.
- No record value, no token, no header. Names, IDs, formula text, hashes and classes only. Every text passes the existing secret filter.
"Rebuild later" never triggers a rebuild. It is a saved note with everything needed to do it by hand or in a later feature.
 
## 9. Tests (fabricated data)
- The A, B, C, D example from the owner: A out of scope, B reads A, C reads B and itself, D divides C by a local value. C and D are both flagged, D as downstream; D is NOT_REDUCIBLE (C is the numerator of a division, no remainder).
- `A + B + C + D` with C lost gives remainder `A + B + D`, REDUCIBLE_ADDITIVE, and the consequence text contains "partial total".
- `A - B - C - D - E` with C lost gives REDUCIBLE_CHANGED_MEANING, with the deduction sentence.
- C as factor, divisor, inside `IF`, inside `ROUND`: NOT_REDUCIBLE, no remainder.
- Two lost refs, one additive and one subtracted: class is CHANGED_MEANING. All refs lost: NOT_REDUCIBLE.
- Rollup, lookup and count are always NOT_REDUCIBLE. A bare link is "broken link, safe to lose".
- Names with brackets, quotes and dots render with one consistent escape; a duplicate name is told apart by the ID column.
- Same input twice gives byte-identical output. Bringing the out table back into scope removes the row.
- CSV: one row per candidate, the columns of section 5, deterministic order; it is in the zip under the new folder when there is something to show and absent when there is not; the zip is byte-identical across two builds.
- Ledger: decision requires a reason, name and initials; append-only (a second decision adds a row, never edits); the latest row wins; a changed formula marks the decision as predating a change; without the migration, controls are disabled and the page says so.
- No record value, token or header appears in the ledger, the report, the CSV or any response. `git status --short` and `ls *.db` show nothing new after the tests.
- Run `python test/run_regression.py` and report failures plainly. Do not commit a red tree.
## 10. Hard rules
Same as the prune spec section 8: standard library only, deterministic, no record values anywhere, public repo with fabricated test data only, feature branch not `main`, commit locally at the end of each stage with the message shown first and `git log -1 --stat` after, the owner pushes, update README.md, CLAUDE.md (a bullet with the decisions in force) and docs/LOADER_PLAN.md.
 
## 11. Open items
1. Planning formula reference syntax and every function name stay PROVISIONAL until tested in DEV.
2. Cross-table readable paths for lookups need the link field's name from the schema; confirm `refs_of` exposes link hops, or extend it.
3. Should a "rebuild later" row ever expire or be reviewed on a schedule? Draft says no; it stays open until a person records a new decision.
4. Where the decision controls live once the prune is done: draft puts them in Step 2 and saves at sign-off. A standalone page for revisiting decisions later is not in this version.