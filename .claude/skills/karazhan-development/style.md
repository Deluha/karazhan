# Style

What ruff and mypy do not decide: comments, console messages, command-line flags and exit codes.

## Comments and docstrings

- A comment says why, not what: the constraint, the decision or the trap the code avoids. Delete a
  comment that restates the code.
- Every module starts with a docstring of one sentence that names its system (its codename where it has
  one) and its responsibility. Public functions and classes have a docstring; private ones have one when
  the name is not enough.
- Point to the roadmap for a decision (`ROADMAP.md`, *Phase 3*) instead of copying it.
- British or American spelling, whichever the surrounding text uses; plain words over jargon.

## Console messages

- Results go to standard output; everything else (banners, progress, warnings, errors) to standard error.
- A message is one sentence, lower case after the program name, no trailing full stop on a single line,
  and names the remedy when there is one: `karazhan: tower not found in /path or its parents; run
  "karazhan init"`.
- The codename banner of an interactive command goes to standard error only, and only when standard error
  is a terminal.
- No colour or progress bar when the stream is not a terminal, or when `NO_COLOR` is set.

## Command-line flags

- Commands and flags are plain English words in kebab case (`--dry-run`), never a codename.
- Every command that returns data has `--json`. Its output is one JSON document on standard output that
  carries `schema_version`; the human layout may change, the JSON follows the stability policy.
- Short flags only for the few used constantly (`-n` for `--limit` is a candidate, decided at sign-off).
- A flag, its default and its output are public: adding or changing one is an ask-first item and a
  release-notes entry.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Success |
| 1 | Failure |
| 2 | Usage error (click's own) |
| One more | "Tower needs migration", its number set at the Phase 3 sign-off |

The table is public once Phase 3 publishes it; a new code is an ask-first item.
