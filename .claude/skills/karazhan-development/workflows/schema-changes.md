# Workflow: schema changes

For a change to what a tower stores: a new table, column, index or trigger, or a change to `meta`.

**Ask first.** The schema of a merged migration is never changed, and a destructive step (dropping a
table or a column, deleting rows) waits for the owner. A new migration is shown at the phase's sign-off,
with sample rows.

1. **Write a new migration.** Add `src/karazhan/_migrations/NNNN_snake_case.sql`, numbered one above the
   last; the number is the schema version after it. Never edit a merged migration: the hash test in
   `tests/test_moroes.py` pins each one. Plain SQL only; the runner wraps it in one transaction and sets
   `user_version` itself. It turns foreign keys off for the migration and runs `foreign_key_check`
   before committing, so a table rebuild (create, copy, drop, rename) keeps the rows that point at it.
   A rebuild of `documents` or `passages` drops and re-creates the `passages_fts_*` triggers, which keep
   the search index in step; a passage's text is never updated in place.
2. **Keep Moroes the only writer.** Every statement that reads or writes the new shape lives in
   `_moroes.py`; the lint ban on `sqlite3` keeps it there (hard rule 5).
3. **Add the fixture.** Before merging, commit `tests/fixtures/towers/schema-NNNN.db` for the version
   the new migration leaves behind, with one row in each table, so the next migration is tested from it.
   The fixture test fails when a past version has none.
4. **Mind the fingerprint.** If the change alters what a passage or a document was built with, record
   it in `meta.fingerprint` and say what it makes stale (`ROADMAP.md`, scope rule "Reproducible index").
5. **Move the surfaces.** `status`, `doctor` and their `--json` (a field added is a release-notes entry,
   a field changed or removed bumps the output's `schema_version`), `README.md`, and an entry under
   "Unreleased" in `RELEASE_NOTES.md`.
6. **Fill in the pull request.** Under *Schema changes*: the migration, what it adds, and that
   `python tools/verify.py` migrated every fixture.
