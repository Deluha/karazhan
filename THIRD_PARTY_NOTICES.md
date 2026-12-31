# Third-party notices

Karazhan itself is under the MIT license ([`LICENSE`](LICENSE)). This file lists what the repository holds
that others wrote. A run-time dependency is not copied here; it carries its own licence.

## In the published package

The secret-redaction rules, `src/karazhan/_redaction/gitleaks.toml`, are the default configuration of
[gitleaks](https://github.com/gitleaks/gitleaks) v8.30.1, unchanged, under the MIT license, which stands
beside it as `LICENSE-gitleaks`.

## In the repository only

The documents under `tests/evaluation/corpus/` are the corpus of the bundled evaluation set. They are not in
the published package. They were taken from the source distributions on PyPI, and for SQLite from Ubuntu's
`sqlite3-doc` package; a selection of files, their contents unchanged. The projects neither endorse nor take
part in Karazhan.

| Folder | What | Licence | Where |
|---|---|---|---|
| `attrs/` | documentation of attrs 26.1.0 | MIT | `tests/evaluation/corpus/attrs/` holds its licence |
| `click/` | documentation and nine source modules (`src/*.py`) of click 8.5.1 | BSD-3-Clause | `tests/evaluation/corpus/click/` holds its licence |
| `flask/` | documentation of flask 3.1.3 | BSD-3-Clause | `tests/evaluation/corpus/flask/` holds its licence |
| `jinja2/` | documentation of jinja2 3.1.6 | BSD-3-Clause | `tests/evaluation/corpus/jinja2/` holds its licence |
| `pytest/` | documentation of pytest 9.2.0 | MIT | `tests/evaluation/corpus/pytest/` holds its licence |
| `starlette/` | documentation of starlette 1.11.2 | BSD-3-Clause | `tests/evaluation/corpus/starlette/` holds its licence |
| `structlog/` | documentation of structlog 26.1.0 | MIT (or Apache-2.0; used here under MIT) | `tests/evaluation/corpus/structlog/` holds its licence |
| `trio/` | documentation of trio 0.35.0 | MIT (or Apache-2.0; used here under MIT) | `tests/evaluation/corpus/trio/` holds its licence |
| `sqlite/` | pages of the documentation of SQLite 3.45.1 | public domain | no licence is needed |
