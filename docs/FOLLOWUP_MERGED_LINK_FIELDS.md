# Follow-up: a merged link field keeps a table from ever counting as done

Written 28 November 2026 at the end of the Run everything work, for a later Claude Code session. Read README.md, CLAUDE.md and docs/LOADER_PLAN.md first; the standing rules apply (tests with fabricated data, the regression suite before each commit, show the commit message, the owner pushes unless told otherwise).

**Branch: `feature/GitRDoneMergedLinkFields`.** It already exists: it was made from `main` with this document as its first commit. Work on it (`git checkout feature/GitRDoneMergedLinkFields`, after `git fetch` if it was pushed); do not start another branch, and do not work on `main`. If `main` has moved on since, merge or rebase it into this branch first and say so. When the fix is done, update the status line below rather than deleting this document.

**Status:** done, 29 November 2026, on this branch. `emergency_links.handles_link` is the one rule for which link fields the links pass handles; `link_fields` and `table_states` both use it, and `table_states` works out the merged set once per base with `emergency.merged_field_ids` (no field counts as merged without migration 009). `tableflush.linking_fields` and `inbound_tables` were checked and left as they are: a merged or abandoned link there only reopens a record's links marker, and the links pass then resends only the links it handles, which is harmless. Tests: `emergency_links_test.py` (a merged, an abandoned and an ordinary link; without the group; without migration 009) and `orchestrator_test.py` (`orchfake.build(merged=True)` converges with every table done). Both fail with the old rule.

## The problem

Two pieces of code disagree on which link fields of a table still need work:

| Where | What it does with a link field that a consolidation group **merged** into another field |
| --- | --- |
| `src/emergency_links.py`, `link_fields(schema)` (used by `run_links`, `revisit`, and by `src/orchestrator.py` through `link_fields_of`) | Leaves it out: `not f["abandoned"] and not f["merged"]`. `merged` comes from `emergency.load_schema`, which asks `fieldgroups.merged_ids(fieldnames_store._live_groups(groups, data))`. |
| `src/emergency_links.py`, `table_states(conn, base_id, env_name, ws, order)` | Leaves out only **abandoned** link fields (`field_names.abandoned = 1`). A merged link field is still counted, so its reference field is "not made yet" for ever. |

The links pass never creates a reference field for a merged link field, so `table_states` reports the table as `again` ("N reference field(s) are not made yet") however often it runs.

## Effect

- **Git-R-Done table picker** (`/emergency`): the table stays yellow, and `visit_order` keeps moving it after the tables it waits on.
- **Run everything** (`/runall`, `src/orchestrator.py`): the table never reaches `done`. Its links step ends `done`, but its table state stays `again`, so `table_summary` lists it as not done (class `waiting`, "load the target table") with no real unblocker. The run can still stop correctly (no progress), but the table is reported wrongly, and Plan and round 1 keep visiting it.
- **Migration reports** do not use `table_states` and are not affected.

Nothing is sent wrongly and no data is harmed: it is a reporting and selection error only.

## The fix to build

1. In `table_states`, leave out merged link fields as well as abandoned ones, using the same rule as `link_fields`. Work out the merged set **once per base** (not once per table): `fs.load_fields(conn, base_id)`, `fs.read_groups(conn, base_id)`, then `fgp.merged_ids(fs._live_groups(groups, data))`. Treat a failure to read the groups the way `emergency.load_schema` does (no field counts as merged), so an older database without migration 009 still works.
2. Better still, put the "which link fields does the links pass handle" rule in ONE helper and call it from both `link_fields` and `table_states`, so they cannot drift apart again. Keep rules small, separate and testable (CLAUDE.md).
3. Check `tableflush.linking_fields` and `inbound_tables` the same way. They decide which links to reopen after a flush, so a merged link field there only reopens records needlessly, which is harmless; decide and say so in the commit.
4. Do not change what the links pass sends; it is already right.

## Tests to add (fabricated data only)

- In `test/regression/emergency_links_test.py`: a table with one ordinary link field and one link field merged by a consolidation group (`field_groups` and `field_group_members`, migration 009). After Go and the links pass, `table_states` says `done`, and `revisit` agrees.
- In `test/regression/orchestrator_test.py`: the same shape in `orchfake.build` (an option, so the existing checks keep their counts). Run everything converges with the table `done` and no `waiting` cause for the merged field.
- An abandoned link field still counts as before (left out), and a field that is neither merged nor abandoned is still counted.
- Run `python test/run_regression.py`; all suites must pass. After the tests, `git status --short` and `ls *.db` in the root show nothing new.

## Done when

A table whose only unfinished link field is merged shows green in the Git-R-Done table picker and `done` in a Run everything result, and the regression suite passes. Update README.md (the links pass and Run everything bullets) and the CLAUDE.md links bullet with the rule in force. No schema change is needed.
