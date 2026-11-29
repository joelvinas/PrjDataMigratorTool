# Follow-up: link directions and out-of-scope tables, and the missing pair name

Written 29 November 2026 for a later Claude Code session. Read README.md, CLAUDE.md and docs/LOADER_PLAN.md first; the standing rules apply (tests with fabricated data, the regression suite before each commit, show the commit message, the owner pushes unless told otherwise).

**Branch: `feature/LinkDirectionsOutOfScope`.** It already exists: it was made from `main` (at the merge of PR #57) with this document as its first commit. Work on it; do not start another branch, and do not work on `main`. If `main` has moved on since, merge it into this branch first and say so. When the work is done, update the status line below rather than deleting this document.

**Status:** A, A.5 and B done on branch `feature/LinkDirectionsScopeFix` (made from `main` after PR #59 merged this brief's own branch). For A.5 the owner decided (29 November 2026) that out-of-scope tables are always called out explicitly. A.5 (the optional out-of-scope reason in the load plan) is waiting for the owner's answer.

There are two separate changes. Make them as **two commits** (A, then B).

## Background

The owner saw a Run everything report say a link could not be set because "the direction of this link pair has not been decided", then could not find that field on the Link directions page (Stage 1, step 4). The cause was a link from an in-scope table to a table a person had set out of scope:

- The Link directions page (`src/server.py`, `_link_direction_rows` and `_direction_payload`) leaves out every table whose `table_scope.decision` is `out`, and drops any pair that touches one. Nobody can decide that pair.
- `linkdirections.field_states(conn)` reads every non-stale field of every table and never looks at `table_scope`, so it reports the pair as undecided (`False`).

The out-of-scope cascade (`src/scopecascade.py`, PR #54) already fixed this for Git-R-Done, the links pass and Run everything: `emergency_links.run_links`, `revisit`, `table_states` and `orchestrator.link_fields_of` leave such links out before they look at directions. Two things remain.

## A. Make `field_states` use the same tables as the Link directions page

**Where it still shows.** `field_states` also feeds the Stage 4 load plan: `src/loader.py` (`plan`, `run`) and `src/tableload.py` (the Load a table page) pass it to `loadplan.build_plan` as `link_state`. There, a link field whose state is `False` gets status `blocked` with `LINK_UNDECIDED` ("the schema cannot be built until a person decides"). A link from an in-scope table to an out-of-scope table is therefore blocked for a decision nobody can make.

**The fix.**

1. Put the rule "which tables do link directions consider" in ONE small function in `src/linkdirections.py` (for example `out_table_ids(conn)`: the table IDs with a signed `out` decision in `table_scope`; an empty set when the database has no `table_scope` table). Only a signed `out` counts; an undecided table is in scope (owner, 28 November 2026, same rule as `scopecascade.out_decisions`).
2. `field_states` leaves out the fields of those tables before `build_units`, exactly as `_link_direction_rows` does. Its existing filter (every field of a unit must link to a table in the set) then drops the pair, so the field has no entry (`None`), not `False`.
3. `server._link_direction_rows` calls the same function, so the page and `field_states` cannot drift apart again. Keep its behaviour unchanged otherwise (it still uses `STALE_SQL`).
4. Effect in the load plan with no change to `loadplan.py`: the link field is `hold` with the plain link reason, not `blocked`, and `second_pass` stays false because its target is not in the plan.
5. **Optional, ask the owner first:** give such a link the "out of scope by proxy" reason in the load plan instead of the generic link hold. `build_plan` already knows each table's scope and each link's `linked_table_id` (`field_facts`), so this can stay a pure function in `loadplan.py`; reuse the wording of `scopecascade.reason_text` where it fits.

**Do not change:** the direction decisions themselves (`decide`, `sync`), the `field_relationships` rows (a row for such a field may already exist; leave it), what the links pass sends, or the Run everything fingerprint (`orchestrator.fingerprint` reads directions only for links that `link_fields_of` keeps, and those never point at an out table). No schema change.

**Tests (fabricated data only).** In `test/regression/linkdirections_test.py` (and `loadplan` checks wherever its suite lives):

- Table A (in scope) has a two-way link with table B (set out, with who, when and why). `field_states` has no entry for either field, and the Link directions payload has no pair for them.
- The same base with B undecided (no scope row): the pair IS in `field_states` (`False` until decided) and on the page. An undecided table is in scope.
- A decided in-scope pair is still `True`; an undecided in-scope pair is still `False`.
- `loadplan.build_plan` with that `link_state`: A's link field is not `blocked` for `LINK_UNDECIDED`; an undecided in-scope pair still is.

## B. Show the partner field and its table when a link is blocked

**The bug.** `emergency_links._pair(f, schema_fields)` looks for the partner (`inverse_link_field_id`) among the fields of the table being run (`em.load_schema` returns that table's fields only). The partner of a two-way link lives in the OTHER table, so it is never found: the "(pair: …)" part of the blocked reason in `run_links` never appears, and `revisit` always returns `partner: None` in its `undecided` list. Only a self-link would find its partner, and self-links have no direction to decide.

**The fix.**

1. Look the partner up across the base, not the table: the formula catalog `run_links` and `revisit` already build (`em.formula_catalog(conn, base_id)`) is enough, with no new query. Its `cat.f` holds every `airtable_fields` row of the base (with `table_id`) and `cat.tables` the table names. Pass `cat` to `_pair` instead of `schema["fields"]`.
2. The reason reads, for example: `the direction of this link pair has not been decided on the Link directions page (pair: [Partner field] in [Other table])`. Names only, as now.
3. `revisit`'s `undecided` entries get `partner` (the field name, as now) and `partner_table_name`. Check `web/js/emergency.js` and the Git-R-Done and Run everything reports for anything that shows these and show the table too where the partner is shown.
4. A one-way link (no inverse, or an inverse that is not a real pair back) keeps the reason without the "(pair: …)" part.

**Tests (fabricated data only).** In `test/regression/emergency_links_test.py`: an undecided two-way pair between two in-scope tables; a dry run of `run_links` on one side says `(pair: <partner> in <other table>)`, and `revisit` returns the partner and its table. A one-way undecided link has no "(pair: …)".

## Done when

- A link from an in-scope table to a table set out of scope is never reported as an undecided direction anywhere (Link directions page, Stage 4 load plan, Load a table, Git-R-Done, Run everything), and an undecided in-scope pair still is everywhere.
- A blocked link names its partner field and the partner's table.
- `python test/run_regression.py` passes; after it, `git status --short` and `ls *.db` in the root show nothing new.
- README.md and the CLAUDE.md link directions bullet say that link directions consider only tables not set out of scope. No schema change.
