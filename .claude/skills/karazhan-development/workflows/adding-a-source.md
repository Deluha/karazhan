# Workflow: adding a source

For a new kind of source (a place documents are read from), or a change to how one is scanned.

**Ask first.** A new kind is a new value of `--kind` and of `kind` in the `--json` output, which the
stability policy calls public, and it widens what the Phase 4 sign-off in `ROADMAP.md` confirmed. It is
also ask-first when it sends or downloads data (remote git cloning is deferred under *Not in v0.1*, and
Terestian Illhoof is reserved for fetching), when it needs a package, or when it runs a program other
than git. Show the owner the design before writing it.

1. **Implement the protocol.** In `src/karazhan/_sources.py`, a class with `kind`, `needs` (what a folder
   must be, for the error when it is not), `detect(root)` and `scan(rules)`; follow `DirectorySource` and
   `GitSource`. `detect` answers false rather than raising, also when a tool it needs is missing.
2. **Register it once.** Add the class to the tuple that builds `SOURCES`. The order is the order of
   `--kind auto`: the first `detect` that accepts a folder wins, so the fallback stays last.
3. **Scan, never read.** `scan` returns files with a POSIX path from the root, a size and a modification
   time, sorted by path through `_scan`, and does not open their contents. Apply the `IgnoreRules` it is
   given (the built-in exclusions are part of them and are never re-included) and count what they remove
   in `ignored`. A link out of the root is a `SkippedFile` with the reason `symlink_outside`, an
   unreadable entry one with `unreadable`; a bad file is skipped and reported, never fatal to the scan.
4. **Never write to the source.** Karazhan is read-only towards sources (`ROADMAP.md`, scope rule). Any
   git call goes through `_git`, which passes `--no-optional-locks` so `git status` does not refresh the
   index. `revision` is the version the source was read at, `revision_dirty` whether the files differ from
   it; both are None where the kind has no such thing.
5. **Test it.** Mirror `tests/test_sources.py`: registration and the order of `SOURCES` (the registry
   test lists the kinds, so it changes with yours), `detect`, the scan in path order, each ignore rule,
   links, the never-writes test, and the error when its tool is missing. A repository comes from the helpers
   in `tests/_git.py`, which isolate git from the machine's configuration; tests run offline.
6. **Let the registry do the rest.** `--kind` choices, the refusal text and `source add` all read
   `SOURCES`; do not name the kind anywhere else. The registry rule of `tools/check_conventions.py`
   (`registry`, hard rule 1; see [../checkers.md](../checkers.md)) rejects a `kind` compared with a literal
   name in `src/karazhan/`, and it takes its names from `SOURCES`, so yours is covered once registered.
7. **Move the docs.** The `Sources` section of `README.md` and an entry under "Unreleased" in
   `RELEASE_NOTES.md`; the module map of [../architecture.md](../architecture.md) only if a module is added.
