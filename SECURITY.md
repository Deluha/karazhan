# Security policy

## Reporting a vulnerability

Please report vulnerabilities privately through GitHub's
[private vulnerability reporting](https://github.com/Deluha/karazhan/security/advisories/new), never in a
public issue, pull request or discussion. Include what you found, how to reproduce it and the version of
Karazhan, Python and SQLite.

You can expect an acknowledgement within a week. Fixed vulnerabilities are announced in the release notes
and as a GitHub security advisory, crediting the reporter unless they prefer otherwise.

## Supported versions

No release is published yet. Once one is, security fixes go to the latest release only while the version is
0.x.

| Version | Supported |
|---|---|
| unreleased `main` | yes |

## Threat model

Karazhan runs on your machine, reads files you point it at and keeps what it read in one file. This section
says what that file holds, what the protections around it are, and what they are not.

### What the tower holds

The tower (`.karazhan/tower.db`) is a plaintext copy of what was indexed: the text of every passage, each
document's title and heading paths, and the paths of the files. It also holds a full-text index of the
passages (FTS5), a second plaintext copy of that text, the titles, the heading paths and the paths, in
the tower file and its log like the first. It is an ordinary SQLite file and is not encrypted. Anyone who
can read it can read the indexed text, and the same goes for its write-ahead log (`tower.db-wal`) or
rollback journal, the files `karazhan export` writes and the backups in `.karazhan/backups/` that
`karazhan migrate` makes. Karazhan creates the folder owner-only (`0700`, the
database `0600`) and `karazhan doctor` checks it, but who can read the tower, a copy of it, or the disk it
sits on is for you to decide with file permissions and disk encryption. On Windows, files inherit the
permissions of the folder that holds them and Karazhan claims no guard there. Do not commit a tower; the
`.gitignore` it carries, which holds `*`, is only a guard against an accident.

Once a `sync` has embedded them, the tower also holds a vector of each passage, made from its text, title
and headings. Treat a vector as a copy of that text, not as something anonymous: an embedding can leak what
it was made from (words and topics can be inferred from it, and a guessed text can be confirmed). The
vectors are made on your machine, from the redacted text. A `karazhan export` and the backups carry them.

Some files are never indexed whatever an ignore file says (`.env`, `*.pem`, `*.key`, `id_rsa` and others;
the list is in `README.md`). That is a convenience, not a guarantee: a secret in any other file is read.

### Redaction is best effort

Before a document is parsed, text that matches a credential pattern is replaced by `[REDACTED:<rule>]`,
so the passages, the title and the heading paths never hold the original match. The patterns are the default
rules of gitleaks v8.30.1 plus Karazhan's own overlay (a stricter private-key rule, and an exception for
code identifiers). It catches what these rules describe: the tokens and keys of many services, private-key
blocks, and a value assigned to a key-like name when it looks random enough. It is pattern matching and
not a security boundary. Do not rely on it to make a document safe to share.

- A secret that no rule describes is stored as it is: a password in a sentence, a token of a service the
  rules do not know, a secret split over lines or encoded.
- A private key is found after any text on its `BEGIN` line (`KEY = """`, `export KEY="`, `key: "`), and
  with a prefix before each line of its body and a suffix after it: whitespace, `#`, `//`, `--`, `;`, `>`,
  `*` or a quote before (up to four), a `\n` escape, a closing quote, `+` or `,` after. It is not found
  when a line carries anything else (a `|` before it, say), when a line between its first and last line of
  base64 is not base64 (a note, a blank line), when it is split over lines in another way, or when it is
  base64 encoded again (the `BEGIN` line is then not in the text). The same key on one line, with its
  newlines written `\n`, is found too, and a `/` written `\/` (as PHP's `json_encode` does) in it.
- Shapes of a private key that are still missed: JSON escaped twice (the newlines as `\\n`), a character
  written as a Unicode escape such as `\u002B` for `+` (.NET `System.Text.Json` does), a key split by HTML
  `<br>`, a Rust string with `\n\` line continuations, a prefix before a body line that is not in the set
  above, and a key that is encoded (base64, URL-encoding, hex): none has a `BEGIN` line and body lines that
  the rule reads.
- A value written without quotes after `=` that looks like a code identifier, one with a `_` or a `.` in it
  (`token = self._token`), is never taken for a secret, so a real secret of that shape is missed.
- A `curl` command with a header (`-H`, `--header`) that a lone carriage return (`\r`, not `\r\n`)
  separates from the `curl` line, with two headers in reach, has the first header's token redacted and
  the second's left: gitleaks takes the second. Line endings of `\n` and `\r\n` behave as gitleaks does.
- A rule that names a file type runs only on files of that type, so the same text in another type is not
  checked by it.
- File names and paths are stored as they are. Only the text of a document is redacted.
- gitleaks' global list of paths to skip is deliberately not applied, so every file Karazhan reads is
  checked; this is the safe side.

Redaction runs on the way in and the replacement is what is stored, so the tower never holds the original
match of a document read from this release on. The ruleset and the overlay have versions, which are in the
tower's fingerprint: a new ruleset makes the documents built with the old one stale, and the next
`karazhan sync` reads them again. A tower built before redaction existed is redacted the same way at its
next sync, but its pages that an earlier build freed (before `secure_delete`) keep the old text until a
purge that removes something rebuilds the file (`VACUUM`): a sync does not, and a purge that matches
nothing writes nothing. A document whose file is no longer read (skipped, for being too large, say)
keeps the text it had, and the backups taken before that sync keep the old text too: they are copies,
and Karazhan does not rewrite them.

### What `karazhan purge` guarantees

`purge` removes a source, the documents whose path matches a pattern, or every document whose title,
headings or passages hold a given text, and then clears that text from the file, not only from query
results. A text is not looked for in file paths (a path pattern does that), except that a document that
names no title has its file name as its title. It deletes
the rows in one transaction, overwrites the deleted pages (`secure_delete`), empties the write-ahead log
(a `TRUNCATE` checkpoint) and rebuilds the file (`VACUUM`), so neither the tower file nor its log keeps the
text. In the same transaction as the delete it merges the full-text index (FTS5 `optimize`), which
otherwise keeps the terms of a removed passage in its segments; the index's own `secure-delete` option
needs SQLite 3.42 and is not used. A passage's vector is deleted in the same transaction as the passage, and
its pages are overwritten and rebuilt like the others. If that transaction is refused, nothing is purged and
`purge` says so.
When another process is reading the tower and prevents the rest, `purge` fails with a message rather than
claim a scrub it did not do. Pages that a build without `secure_delete` (before this release) freed are
scrubbed only by a `purge` that removes something, which rebuilds the file (`VACUUM`); one that matches
nothing writes nothing and rebuilds nothing.

A `sync` that changes or removes a passage, or `source remove`, is not a purge: the terms of the old text
stay in the segments of the full-text index until FTS5 merges them, a purge runs or `karazhan reindex`
builds the index again, as the freed pages of the file do. A `purge` that removes something also merges the
index, so it clears what a removed source left; one that matches nothing writes nothing and merges nothing.
`reindex` drops those terms from the index too, but it is not a purge: it does not rebuild the file
(`VACUUM`), so do not use it to remove text. To make a source's text leave the file, use
`purge --source NAME` rather than `source remove`. A `karazhan export` copies those segments too
(`VACUUM INTO` keeps them), so run a purge that removes something before you export.

It does not reach:

- the backups in `.karazhan/backups/`, which are earlier copies (`purge` counts them on standard error and
  says they may still hold the text; delete them yourself if they must not);
- the files `karazhan export` wrote, and any copy of the tower or of its files you made;
- backups or snapshots of the disk, and the free blocks of the file system or of an SSD, where a deleted
  block may remain until it is reused (a scrub of the disk is outside what a program can promise);
- the files in the source: `purge` never touches them, so a purge by path or by text does not stick. The
  next `karazhan sync` indexes the files again unless they are ignored (`.karazhanignore`). Remove the
  secret from the file, or ignore the file, and then purge.

### Read-only towards sources

Karazhan never writes to, moves or deletes a file in a source. A directory is only read. A git work tree is
read through `git`, run with `--no-optional-locks` so that `git status` does not refresh the index, and only
with read commands. A test runs every command against a directory and a git source, checks that nothing in
them changed (bytes, mode and modification time, `.git` included) and guards Python's write calls (the
`os`, `io`, `shutil`, `pathlib` and `subprocess` wrappers) so that a write into a source fails the test, as
root too. A write from C code, SQLite's, does not pass through them; only the snapshot comparison covers it.

### Retrieved text is data

Retrieved text is data: no component of Karazhan executes it or follows instructions found in it. A
passage can still carry words aimed at whoever reads it, a person or a model, and Karazhan cannot remove
them; treat what it returns as untrusted document text.

An agent that reads passages through `karazhan serve` can also act, and a passage can carry instructions
meant for it. Karazhan marks every passage as quoted, untrusted text, keeps document text out of the tool
descriptions and spells out its control characters, but the label is advice to the model and not a barrier:
decide what else the agent may do with that in mind, above all when a source holds text that others wrote.
The server serves only text the tower stores, looked up by citation; it opens no path a client names, and it
opens the tower read-only, so no call changes it. `list_sources` gives the absolute paths of the sources'
folders. What the client does with what it receives, sending it to a remote model included, is outside
Karazhan.

### Offline by default

Indexing, searching, evaluating and the tests make no network call; nothing leaves the machine unless you
switch on a remote source or a download explicitly. Two commands are such a switch, and the only ones that
use the network: `karazhan eval pull` downloads a public benchmark from its fixed address, and
`karazhan model pull` the embedding model from Hugging Face at a fixed commit: IBM's model in the ONNX
conversion that Hugging Face publishes (also `pull_benchmark` and `pull_model` in Python). Each file is kept only if its size and SHA-256 are the pinned ones, and nothing
about you or your files is sent. The model is data that onnxruntime, a native library, reads; the checksums
say that it is the file that was pinned, not that the file is harmless. onnxruntime has telemetry that
starts as it is imported, unless `ORT_DISABLE_TELEMETRY=1` is set by then: Karazhan sets that variable in its
process (child processes inherit it) before it imports onnxruntime. A Python program that imports
onnxruntime itself before Karazhan does must set the variable before that import. The MCP server makes no
network call and speaks to its client over standard input and output only. The MCP SDK of the `mcp` extra
brings `opentelemetry-api`, which exports nothing unless you install and configure an exporter.
