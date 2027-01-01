# Third-party notices

Karazhan itself is under the MIT license ([`LICENSE`](LICENSE)). This file lists what the repository holds,
and what a command downloads, that others wrote. A run-time dependency is not copied here; it carries its own
licence.

## In the published package

The secret-redaction rules, `src/karazhan/_redaction/gitleaks.toml`, are the default configuration of
[gitleaks](https://github.com/gitleaks/gitleaks) v8.30.1, unchanged, under the MIT license, which stands
beside it as `LICENSE-gitleaks`.

## Downloaded, not shipped

The embedding model that `karazhan model pull` fetches is neither in the repository nor in the published
package: it goes from its publisher to your cache.

| What | By | Licence | Where |
|---|---|---|---|
| `granite-embedding-small-english-r2`, the model | IBM | Apache-2.0 | <https://huggingface.co/ibm-granite/granite-embedding-small-english-r2> |
| Its ONNX conversion, which is what is downloaded, at commit `1dc7835ba0cb9c76a3618d0bf0c427c97671b3c8`: the tokenizer and the int8 ONNX weights (about 55 MB) | Hugging Face (`onnx-community`) | Apache-2.0 | <https://huggingface.co/onnx-community/granite-embedding-small-english-r2-ONNX> |

The public benchmark sets that `karazhan eval pull` fetches are neither in the repository nor in the published
package either: each comes in its BEIR packaging, from `public.ukp.informatik.tu-darmstadt.de`, into your cache.

| What | Licence | Home page |
|---|---|---|
| `scifact` | claims CC BY 4.0, abstracts ODC-By 1.0 | <https://github.com/allenai/scifact> |
| `nfcorpus` | none is named here: see its home page for the terms | <https://www.cl.uni-heidelberg.de/statnlpgroup/nfcorpus/> |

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
