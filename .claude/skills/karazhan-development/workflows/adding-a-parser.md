# Workflow: adding or changing a parser or the chunker

For a new file type, a change to what a parser returns, or a change to how passages are cut.

**Ask first.** A new file type changes the list the Phase 4 sign-off in `ROADMAP.md` confirmed and the file
types the README lists, so show it to the owner. So are a new dependency (the v0.1 parsers use the standard
library only) and any chunking default: the unit, the target, the cap and the overlap of `_chunker.py`.
Changing a parser's output or the chunker makes the documents it built stale (`ROADMAP.md`, scope rule
"Reproducible index"): `status` counts them and the next `sync` rebuilds them. So does a change to the
redaction ruleset or its overlay (`RULESET` in `_maiden.py`), which every document records.

1. **Write the module.** `src/karazhan/_parsers/<name>.py`, a class with `name`, `version` (start at 1),
   `suffixes` (lower case, with the dot), `verbatim` and `parse(text, path)`, as the `Parser` protocol of
   `_parsers/_model.py` says. It returns a title and blocks in document order; each block has a kind, a
   1-based inclusive line range, non-empty text, its heading path and its level. Reuse the line helpers of
   `_model.py` rather than write new ones; the standard library only.
2. **Set `verbatim` honestly.** True when a block's text is its source lines exactly, so a passage can be
   cut from the file's lines (Markdown, text, reStructuredText); False when the text is extracted (HTML,
   Python), where only the line range is promised. The property tests check the lines of a verbatim parser.
3. **Register it once.** Add the class to `PARSERS` in `_parsers/__init__.py`; `parser_for` finds it by
   suffix, so no suffix may belong to two parsers (`test_no_suffix_belongs_to_two_parsers`). The registry
   rule of `tools/check_conventions.py` rejects a `parser` compared with a literal name; see
   [../checkers.md](../checkers.md).
4. **Test it.** In `tests/test_parsers.py`, a unit test per construct and one for the suffix lookup; the
   registry test lists the parsers and their versions, so it changes with yours. For a verbatim parser add
   a generator to `tests/_documents.py` and its suffix to `FILES` in `tests/test_curator_properties.py`,
   so the property tests hold it to "every passage lies inside its document and reproduces its text".
5. **Bump `version` on any output change.** A different title, block, line range or heading path for the
   same text is a new `version`. Nothing checks that you did, so the reviewer asks; the registry test pins
   today's numbers, so a bump edits it. The same goes for the chunker: any change to how passages are cut
   raises `CHUNKER_VERSION` in `_chunker.py`; `chunker_fingerprint` carries the sizes.
6. **Mind the sizes.** A change of the unit, target, cap or overlap is ask-first and carries its
   Chess Event scores before and after ([retrieval-changes.md](retrieval-changes.md)); the chunker's unit is provisional until the
   embedding model of Phase 8 is chosen.
7. **Move the docs.** The *File types* entry of `README.md` and an entry under "Unreleased" in
   `RELEASE_NOTES.md` that says what becomes stale.
8. **Path rules.** A redaction rule with a `path` condition starts to run when a parser adds its suffix.
