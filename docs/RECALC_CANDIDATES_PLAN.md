# Recalculation candidates: implementation plan (DRAFT, revised 30 November 2026 after the prune merged)

Plan for [RECALC_CANDIDATES_SPEC.md](RECALC_CANDIDATES_SPEC.md). It follows Prune stale fields
([PRUNE_STALE_FIELDS_SPEC.md](PRUNE_STALE_FIELDS_SPEC.md)), which has merged into `main` (PR #63). Its
ledger, migration 032, is approved but not applied and not folded in. The branch
`feature/RecalcCandidates` now sits on that `main`.

## 0. Where the code really is (checked against `main` at `baa6df5`)

| Spec says | What the code has | Effect on the plan |
|---|---|---|
| `scopecascade.compute()` gives kind, depth, chain, origins | Yes, plus `parent_id`, `chain_ids` and the finished `reason` sentence | `parent_id` gives "downstream of" for free. `chain_ids` and the schema's `source_link_field_id` / `source_field_id` give the readable path through a link. **Open item 2 is settled: no change to `refs_of`.** |
| Inputs come from `refs_of` | `emergency.formula_catalog(conn, base_id)` builds the Catalog and fills `cat.out_of_scope`, which is the same call the prune audit makes. `Catalog.id_by_name(table_id, name)` resolves `{Name}` references | Phase C calls `formula_catalog` once and passes `cat.out_of_scope`, `cat.f`, `cat.tables` and `cat.id_by_name` straight into `recalcflag.candidates` |
| `calcparse.parse()` tree | It also has `("ident", ...)`. A `ref` is `("ref", key, "id"\|"name")` | A name that does not resolve gives NOT_REDUCIBLE and is never guessed |
| `planformula.translate()` makes the Planning form | It takes formula text, not a tree | `calcparse.unparse(tree, ref_fn)` (new, additive) writes the tree back, then `translate()` is called as it is |
| Text join `&`, `CONCAT` | Airtable's name is `CONCATENATE` | `&` and `CONCATENATE` count as text joins |
| Candidates also include "every field the prune proposes to delete that carries a calculation" | Rule 3 of the prune audit makes a prune candidate out of scope by proxy (`fid in scoped`), so every prune candidate is already in `scoped` | No second source. The prune audit adds only the Planning IDs: a prune candidate gives "created in Planning" with its record type and field ID |
| Add the section to the prune report "after unrecognized fields" | `prunestale_report.SECTIONS` is a list of small section functions. Unrecognized fields sit in `sec_read_only`, followed by `sec_fingerprint` | `sec_recalc` goes between `sec_read_only` and `sec_fingerprint`. The prune spec kept the report in sections for exactly this |
| Report per prune run | The report is written only when a prune RUN ends (`_run_prune_job`), which needs migration 032 applied | On their own, the section and the CSV would be invisible until 032 is applied and a run is done. Most recalculation candidates were never created in Planning and are never prune candidates. So the candidates are also shown on Step 2 after the audit, and the CSV is downloadable from there (see Phase C) |
| Decisions "saved at sign-off with the prune run"; `prune_item_id` links to the prune ledger | Sign-off is only written when the run starts (the `signed_off` event, inside `prunestale.run`), and only when 032 is applied. A `prune_items` row is written only when the field's outcome is final, so no item ID exists at sign-off. `prune_runs.run_id` is TEXT (`P<UTC>`) | **Q5 below.** Proposal: save each recalculation decision on its own, needing only 033. Keep `prune_run_id` as TEXT (the open audit's run ID). Drop `prune_item_id`: the link to the item is `(prune_run_id, field_id)`, which matches `prune_items(run_id, source_field_id)` |
| Ledger is 033 | `sql/` has 032 (prune, draft) as the last file | 033 confirmed. No foreign key to the prune tables, because 033 must work whether or not 032 is applied |
| Planning display name for the Planning form | Git-R-Done resolves names from its own run results (`final_name`, outcome clean, not a multi-select) | For the remainder's inputs (which are in scope), Phase C uses the same rule: the name the field has in Planning when created, otherwise the name the tool would give it (the approved Planning name, else the Airtable name). The cell is labelled "as it would be written" |
| `migrationreports` adds a part only when it has data | Unchanged by the prune. `5_Run_everything/` is the last folder | `6_Recalculation_candidates/` is still free |

## 1. Phasing

Each phase ends in one commit, after a green regression run, with the message shown first.

**Phase A: pure core. Committed (`3febef1`).**
- `src/recalcflag.py`, `calcparse.unparse`, and `test/regression/recalcflag_test.py` (51 checks, in the `names` suite).
- Pure functions, with no database and no page.

**Phase B: ledger draft and store. Committed (`7ef1032`); migration 033 waits for the owner.**
- `sql/migration_033_add_recalc_decisions.sql`, in the style of 031 and 032, with the library text as comments. Not folded in.
- `src/recalcstore.py`:
  - `ready(conn)`, `latest(conn, base_id)` and `status(rows, saved)`. A row never saved shows Drop with its default reason; a saved one shows who, when and why, and "predates a change" when its hash differs.
  - `check_choices` and `save`: INSERT only, one transaction. Name and initials are required, and typed text goes through the secret filter. Production is refused.
  - `open_rebuild_later(rows, saved)`.
- `test/regression/recalcstore_test.py` (25 checks) runs the draft migration in a temp folder.

**Phase C: on the Git-R-Done page, beside the prune. Committed.** Endpoints: `POST /api/prune/recalc` (the rows with their choices), `POST /api/prune/recalc/save`, `GET /api/prune/recalc.csv`. `web/js/recalc.js` (a `STATIC` entry) draws the panel. Tests: `recalc_api_test.py` (21 checks, `loadtable` suite) and `recalc_ui_test.py` (13 checks, `loadtableui` suite).
- *Data.* `POST /api/prune/recalc` (read only, no Workfront call; the save recomputes the rows itself and never trusts the copy on the page):
  - It computes the rows from `formula_catalog`.
  - "Created in Planning" comes from the open audit's candidates, or else from `load_id_map`.
  - It adds the latest decisions when 033 exists.
  - The prune audit itself is not changed.
- *Step 2.* A "Recalculation candidates" panel under the prune review, using the same pattern as the prune's own checkboxes (owner, 30 November 2026):
  - Grouped by table, in a `tablewin` grid.
  - Each formula, lookup, rollup or count row has a **Drop** checkbox, ticked by default. Unticking means "rebuild later" and needs a typed reason. A ticked box carries the default reason ("Default: dropped with its out-of-scope source [Table] (tbl…)"), which the person may overwrite.
  - A table checkbox sets all of a table's rows (level `table`). Changing one row sets level `field`; untouched rows stay `default`.
  - Link rows have no checkbox.
  - Formula cells are shown as plain text (`textContent`), never through `richText`, because `Table[Field]` would become a bold reference. Sentences do go through `richText`.
  - **Save recalculation choices** (one button, using the Setup name and initials) saves every candidate on the first save, and after that only the rows whose choice, reason or formula changed.
  - Run prune also saves the choices first, so both carry the audit's run ID.
  - Without 033 the boxes are disabled, with the plain message, and the panel says the choices are not being saved.
- *Prune report.*
  - `sec_recalc` goes into `SECTIONS`.
  - `_run_prune_job` adds the rows, computed as the run ends, to the report data.
  - The provisional notes are listed once at the top of the section.
- *CSV.* `GET /api/prune/recalc.csv` gives `recalc_candidates.csv`, built from `recalcflag.COLUMNS` plus the decision columns (decision, who, when, reason, predates a change).

**Phase D: the `/reports` zip. Committed.** The server adds `facts["recalc"]` (every base loaded into the Workspace); `migrationreports.recalc_files` writes it out with a `base_id` column, and the overview gains section 6 (the file list becomes 7).
- `migrationreports.recalc_files(...)` adds `6_Recalculation_candidates/recalc_candidates.csv` and `rebuild_later_open.csv`.
- They are added only when there is a candidate or a decision.
- It also adds the `FILE_NOTES` entries and an overview section with counts by class and by decision.
- Fixed timestamps; two builds must be byte-identical.

**Phase E: docs. Done.** Update the README, a CLAUDE.md bullet (decisions in force, and that this branch never sends anything to Workfront), and docs/LOADER_PLAN.md.

## 2. `recalcflag.py` (Phase A, as built)

It imports `hashlib`, `json`, `calcparse`, `namedrefs` and `planformula` only, and a test checks
that.

```
classify(tree, lost_ids, resolve)            -> (class | None, remainder tree | None, findings)
render_readable(tree, label, resolve)        -> Table[Field] text
render_planning(tree, planning_name, rtype)  -> {expression, return_type, note, warnings}
consequence(cls, findings, fields, kind, origin) -> sentence(s), names via namedrefs.ref
formula_hash(source_text, lost_ids)          -> sha256 of json [text, sorted ids]
candidates(scoped, fields, table_names, resolve, planning_name, planning_status) -> [row with COLUMNS]
csv_rows(rows), provisional_notes(), COLUMNS
```

**Which fields count.**
- Every field in the `scopecascade` result.
- Formulas are classified.
- Lookups, rollups and counts are always NOT_REDUCIBLE, with "rebuild it only if [Table] (tbl) comes back into scope".
- A plain link is a "broken link, safe to lose" row with no class (owner, Q4).
- A formula that cannot be parsed is NOT_REDUCIBLE and says so.

**Lost set.** The formula's references that are in the `scopecascade` result. Airtable formulas only
read their own table, so a lost "table" never arises separately.

**Classify, path by path** (worst place wins):

| Step on the path to a lost input | Effect |
|---|---|
| `+` (either side), argument of `SUM` | stays additive |
| right side of `-`, unary minus | deduction: CHANGED_MEANING |
| the lost term (or `-term`) is itself the left operand of `-` (`C - A`) | NOT_REDUCIBLE, "the first term of a subtraction" (owner, Q2) |
| a larger group on the left of `-` (`(C + X) - A`, or `A - C - D` read as `(A - C) - D`) | CHANGED_MEANING |
| `&`, argument of `CONCATENATE` | text: CHANGED_MEANING |
| `+` or `-` below a text join | CHANGED_MEANING |
| a text join below `+`, `-` or `SUM` | NOT_REDUCIBLE, shape not recognised |
| `*`, `/`, comparisons, `&&`, `\|\|`, any other function | NOT_REDUCIBLE, naming the role (a factor, a divisor, the numerator of a division, inside IF(), ...) |

Any minus on the path counts, even when two minus signs cancel (`A - (B - C)`). An unresolved
`{Name}` makes the formula NOT_REDUCIBLE.

**Remainder.**
- Built on the tree, never on text: a lost operand is removed and its parent replaced with the other side.
- A unary minus goes with its term.
- `SUM` and `CONCATENATE` drop the argument.
- Nothing left, or no field reference left (`SUM(C) + 1`), means NOT_REDUCIBLE, "nothing left to compute".

**Renderings.**
- *Readable.* Each field is written `Table[Field]`. A lookup or rollup is written `Table[link] -> Other[Field]`, and a count `Table[link] -> Other`. One escape rule: `\`, `[` and `]` get a backslash.
- *Planning.* The exact expression `planformula.translate` writes, plus its returnType. If it cannot be written, its BLOCKED reason is shown instead. For the original formula, the reason names the lost input that Planning will not have.

**Sentences.**
- The spec's templates are kept, with names bracketed with their IDs.
- The additive sentence always says "partial total", even when a deduction or text sentence sits beside it (owner decision 2).

**Determinism.** Rows are sorted by table name, field name and ID, and there is no clock. Tests
check that the same input in any order gives byte-identical output.

## 3. Ledger draft (Phase B), shown to the owner and not applied

Drafted as `sql/migration_033_add_recalc_decisions.sql`. `recalc_decisions` follows the spec's section 8, except as noted:
- `decision_id` PK autoincrement; `decided_at` UTC.
- `actor_name` and `actor_initials`: NOT NULL.
- `base_id`, `table_id`, `field_id`.
- `environment` CHECK (dev, uat); `workspace_key`.
- `prune_run_id` TEXT, can be empty. **`prune_item_id` is dropped** (Q5).
- `class` CHECK (ADDITIVE, CHANGED_MEANING, NOT_REDUCIBLE).
- `decision` CHECK (drop, rebuild_later); `reason` NOT NULL, with a CHECK that the trimmed value is not empty.
- **`decided_by_level`** CHECK (default, table, field), so the ledger tells a left-alone default from a person's choice.
- `actor_name` and `actor_initials` also have a CHECK that the trimmed value is not empty.
- `formula_hash`, `source_formula`, **`source_readable`** (a lookup's path, since it has no formula), `remainder_readable`, `remainder_planning`.
- `created_at`.
- An index on `(base_id, field_id, decision_id)`.
- Append-only: the tool writes nothing but INSERT statements, and a test requires that.

**Lookup, rollup and count rows.**
- These are not formulas, and their source text is the readable path.
- The hash is taken over that path and the field's own ID, so a changed source still shows as "predates a change".

## 4. Tests

The cases from spec section 9 and the owner's answers are in `recalcflag_test.py`. Phases B to D
add:
- *Ledger:* a reason, name and initials are required; append-only; the latest row wins; a change shows "predates a change"; without the migration the controls are disabled and say so.
- *API:* never calls Workfront; no record value, token or header in any response.
- *UI:* formula cells are plain text; the panel stays keyboard-focusable.
- *CSV and zip:* present only when there is something to show; byte-identical across two builds.

## 5. Owner answers and open questions

Answered on 30 November 2026:
1. **Branch.** Build Phase A now; rework after the prune merges. The prune has merged, and the branch is on `main`.
2. **`C - A`:** NOT_REDUCIBLE.
3. **A, B, C, D.** C reads B and a field of its own table.
4. **Plain broken links** get a CSV row (class empty, no decision).
5. **Spec open items 3 and 4.** A "rebuild later" decision never expires, and decisions are made only on Git-R-Done for now.
6. **Q5, checkboxes.** Each candidate gets a Drop checkbox, ticked by default; unticking means rebuild later, with a reason. 033 records every candidate's choice, defaults included. The first save writes all of them, and later saves write only what changed. An untouched Drop gets a default reason the person may overwrite. The choices are saved from their own button and also when Run prune is pressed. `prune_item_id` is dropped.

Open: none. Migration 033 was approved by the owner on 1 December 2026; it is folded into the library, the embedded DDL and `apply_migrations.py` once the owner confirms it is applied.
