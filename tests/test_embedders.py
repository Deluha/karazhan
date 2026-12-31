"""Shade of Aran's embedders: the registry, the tokenizer, the two embedders and ``model pull``."""

import importlib.util
import json
import logging
import math
import struct
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import onnxruntime
import pytest
from click.testing import CliRunner, Result

from karazhan import KarazhanError, pull_model
from karazhan._cli import main
from karazhan._embedders import (
    DEFAULT_MODEL,
    EMBEDDERS,
    MODELS,
    NEEDS_EXTRA,
    Embedded,
    HashingEmbedder,
    OnnxEmbedder,
    WordPiece,
    model_directory,
    unavailable,
)
from tests._models import KEPT, VOCABULARY, fake_model, model_files, put_model, row
from tests._sets import serving

IDS = {token: number for number, token in enumerate(VOCABULARY)}
NOT_HERE = f'the model {DEFAULT_MODEL} is not here yet; run "karazhan model pull"'


@pytest.fixture(autouse=True)
def cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty cache, never the developer's own."""
    directory = tmp_path / "cache"
    monkeypatch.setenv("KARAZHAN_CACHE", str(directory))
    return directory.resolve()


def floats(vector: bytes) -> list[float]:
    return list(struct.unpack(f"<{len(vector) // 4}f", vector))


def cosine(first: bytes, second: bytes) -> float:
    """Of two unit vectors."""
    return sum(a * b for a, b in zip(floats(first), floats(second), strict=True))


# The registry and the pinned model.


def test_every_embedder_is_made_without_the_extra_or_the_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(sys.modules, "numpy", None)  # an import of it now fails
    monkeypatch.setitem(sys.modules, "onnxruntime", None)

    assert DEFAULT_MODEL in EMBEDDERS
    for name, make in EMBEDDERS.items():
        embedder = make()
        assert embedder.name == name
        assert embedder.fingerprint()["name"] == name
        assert embedder.fingerprint()["dimensions"] == embedder.dimensions == 256
        json.dumps(embedder.fingerprint())


def test_importing_karazhan_imports_neither_numpy_nor_onnxruntime() -> None:
    code = "import sys, karazhan._cli; print({'numpy', 'onnxruntime'} & set(sys.modules))"
    done = subprocess.run(  # noqa: S603 - this interpreter, running the line above
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )

    assert done.stdout == "set()\n"


def test_the_fingerprint_of_the_default_model_holds_what_decides_a_vector() -> None:
    assert EMBEDDERS[DEFAULT_MODEL]().fingerprint() == {
        "name": "mdbr-leaf-ir",
        "revision": "4262131b32c3182bd06e67e92ae69d7bd66e0c5c",
        "dimensions": 256,
        "max_tokens": 512,
        "query_prefix": "Represent this sentence for searching relevant passages: ",
        "document_prefix": "",
    }


@pytest.mark.parametrize("name", list(MODELS))
def test_every_model_is_pinned_and_fetched_over_https(name: str) -> None:
    model = MODELS[name]

    assert model.url.startswith("https://")
    assert model.url.endswith("/resolve/" + model.revision + "/")
    assert len(model.revision) == 40
    assert all(len(file.sha256) == 64 and file.size > 0 for file in model.files)
    assert [file.name for file in model.files] == [
        "vocab.txt",
        "model_quantized.onnx",
        "model_quantized.onnx_data",  # the graph names it: these two keep their names
    ]


# The tokenizer.


def tokens(text: str) -> list[str]:
    ids, _cut = WordPiece(IDS).encode(text, 1000)
    assert [ids[0], ids[-1]] == [IDS["[CLS]"], IDS["[SEP]"]]
    return [VOCABULARY[number] for number in ids[1:-1]]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Résumé, PARSE_config!", ["resume", ",", "parse", "_", "config", "!"]),
        ("RE\u0301SUME\u0301", ["resume"]),  # an accent written apart goes too
        ("中文oak", ["中", "文", "oak"]),  # each Chinese character is a word
        ("ot\x00t\x07er\u200b \ufffd", ["otter"]),  # controls and the replacement character vanish
        ("otter\triver\r\noak\u00a0the\u3000a", ["otter", "river", "oak", "the", "a"]),
        ("otters aaa", ["otter", "##s", "a", "##a", "##a"]),  # the longest pieces, from the left
        ("zebra otterz", ["[UNK]", "[UNK]"]),  # a word that no pieces spell is one unknown
        ("[SEP]", ["[", "sep", "]"]),  # a special token in a text is text
        ("otter\u2014river\u2026", ["otter", "[UNK]", "river", "[UNK]"]),  # marks beyond ASCII
        (" \n ", []),
    ],
)
def test_a_text_is_read_as_bert_reads_it(text: str, expected: list[str]) -> None:
    assert tokens(text) == expected


def test_a_word_of_over_100_characters_is_unknown() -> None:
    assert tokens("a" * 100) == ["a", *["##a"] * 99]
    assert tokens("a" * 101) == ["[UNK]"]


def test_a_text_over_the_limit_is_cut_and_flagged() -> None:
    tokenizer = WordPiece(IDS)
    cls, sep, otter = IDS["[CLS]"], IDS["[SEP]"], IDS["otter"]

    assert tokenizer.encode("otter " * 4, 6) == ([cls, *[otter] * 4, sep], False)
    assert tokenizer.encode("otter " * 5, 6) == ([cls, *[otter] * 4, sep], True)
    assert tokenizer.encode("otter " * 600, 512) == ([cls, *[otter] * 510, sep], True)


# The hashing embedder.


def test_the_hashing_embedder_gives_the_same_unit_vector_every_time() -> None:
    text = "The otter swims in the river."
    vector = HashingEmbedder().embed_query(text)

    assert len(floats(vector)) == 256
    assert math.hypot(*floats(vector)) == pytest.approx(1)
    assert HashingEmbedder().embed_documents([text]) == Embedded([vector], [False])


def test_the_hashing_embedder_finds_shared_words_and_letters() -> None:
    embedder = HashingEmbedder()
    query = embedder.embed_query("Swimming OTTERS")
    otter, oak = embedder.embed_documents(["An otter swims.", "The oak drops acorns."]).vectors

    assert cosine(query, otter) > cosine(query, oak) + 0.2


def test_a_text_with_no_word_has_a_fixed_unit_vector() -> None:
    embedder = HashingEmbedder()
    empty, marks = embedder.embed_documents(["", " ?! "]).vectors

    assert empty == marks
    assert floats(empty) == [0.0625] * 256  # of length 1, and no NaN


# The ONNX embedder, over a tiny model.


def expected(text: str) -> list[float]:
    """The vector the tiny model and the embedder make of ``text``."""
    ids, _cut = WordPiece(IDS).encode(text, 512)
    summed = [sum(row(number)[column] for number in ids) for column in range(KEPT)]
    norm = math.hypot(*summed)
    return [value / norm for value in summed]


@pytest.fixture
def pulled(monkeypatch: pytest.MonkeyPatch) -> Path:
    files = model_files()
    return put_model(fake_model(monkeypatch, files), files)


def test_a_query_gets_its_prefix_and_a_document_none(pulled: Path) -> None:
    embedder = EMBEDDERS[DEFAULT_MODEL]()
    query = embedder.embed_query("otter")
    [document] = embedder.embed_documents(["otter"]).vectors

    prefixed = "Represent this sentence for searching relevant passages: otter"
    assert floats(query) == pytest.approx(expected(prefixed), abs=1e-6)
    # The first components only, normalised again.
    assert floats(document) == pytest.approx(expected("otter"), abs=1e-6)
    assert len(floats(document)) == KEPT


def test_each_document_runs_alone_so_its_vector_depends_on_no_other(
    pulled: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    words = ("otter", "river", "oak", "the", "in")
    texts = [" ".join([words[i % 5]] * (1 + i * 7 % 11)) for i in range(12)]
    shapes: list[tuple[int, ...]] = []
    run = onnxruntime.InferenceSession.run

    def recording(session: Any, outputs: Sequence[str], feed: dict[str, Any]) -> Any:
        shapes.append(feed["input_ids"].shape)
        return run(session, outputs, feed)

    monkeypatch.setattr(onnxruntime.InferenceSession, "run", recording)
    embedder = OnnxEmbedder(DEFAULT_MODEL)

    found = embedder.embed_documents(texts)

    assert [size for size, _length in shapes] == [1] * 12
    assert found.truncated == [False] * 12
    for text, vector in zip(texts, found.vectors, strict=True):
        assert floats(vector) == pytest.approx(expected(text), abs=1e-6)
    assert embedder.embed_documents([]) == Embedded([], [])


def test_a_document_over_the_input_limit_is_embedded_from_its_start_and_flagged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    files = model_files()
    put_model(fake_model(monkeypatch, files, max_tokens=4), files)

    found = OnnxEmbedder(DEFAULT_MODEL).embed_documents(["otter river oak", "otter river"])

    assert found.truncated == [True, False]
    assert found.vectors[0] == found.vectors[1]


def test_the_session_runs_on_the_cpu_at_full_precision_without_telemetry(
    pulled: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    sessions: list[Any] = []
    make = onnxruntime.InferenceSession

    def recording(*args: Any, **kwargs: Any) -> Any:
        calls.append("session")
        sessions.append(make(*args, **kwargs))
        return sessions[-1]

    monkeypatch.setattr(onnxruntime, "InferenceSession", recording)
    monkeypatch.setattr(onnxruntime, "disable_telemetry_events", lambda: calls.append("off"))
    embedder = OnnxEmbedder(DEFAULT_MODEL)

    embedder.embed_query("otter")
    embedder.embed_query("river")

    assert calls == ["off", "session"]  # loaded once
    assert sessions[0].get_providers() == ["CPUExecutionProvider"]
    options = sessions[0].get_session_options()
    assert options.get_session_config_entry("session.x64quantprecision") == "1"


@pytest.mark.parametrize("missing", ["numpy", "onnxruntime"])
def test_without_the_extra_the_message_says_how_to_get_it(
    missing: str, pulled: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(sys.modules, missing, None)

    assert unavailable(DEFAULT_MODEL) == NEEDS_EXTRA
    assert unavailable(HashingEmbedder.name) is None
    with pytest.raises(KarazhanError, match=r"pip install 'karazhan\[embeddings\]'"):
        OnnxEmbedder(DEFAULT_MODEL).embed_query("otter")


def test_an_extra_that_is_installed_but_cannot_be_imported_is_a_karazhan_error(
    pulled: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(importlib.util, "find_spec", lambda _name: True)
    monkeypatch.setitem(sys.modules, "onnxruntime", None)

    with pytest.raises(KarazhanError, match=r"cannot load the embeddings extra: .*onnxruntime"):
        OnnxEmbedder(DEFAULT_MODEL).embed_query("otter")


def test_a_model_that_is_not_pulled_names_the_pull() -> None:
    assert unavailable(DEFAULT_MODEL) == NOT_HERE
    with pytest.raises(KarazhanError) as error:
        OnnxEmbedder(DEFAULT_MODEL).embed_documents(["otter"])

    assert str(error.value) == NOT_HERE


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("vocab.txt", b"no\nspecial\ntokens\n"),
        ("vocab.txt", b"\xff"),
        ("model_quantized.onnx", b"not a graph"),
        ("model_quantized.onnx_data", b"cut short"),
    ],
)
def test_a_damaged_model_says_to_remove_it_and_pull_again(
    name: str, content: bytes, pulled: Path
) -> None:
    (pulled / name).write_bytes(content)

    with pytest.raises(KarazhanError) as error:
        OnnxEmbedder(DEFAULT_MODEL).embed_query("otter")

    message = str(error.value)
    assert message.startswith(f"cannot load the model {DEFAULT_MODEL}: ")
    assert message.endswith(f'; remove {pulled} and run "karazhan model pull"')
    assert "\n" not in message


# The pull.


def test_a_pull_fetches_the_model_once_and_says_what_and_from_where(
    cache: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    files = model_files()
    with caplog.at_level(logging.WARNING), serving(files, monkeypatch) as url:
        model = fake_model(monkeypatch, files, url)
        directory = pull_model()

    assert directory == cache / "models" / "mdbr-leaf-ir-4262131b32c3" == model_directory(model)
    assert {path.name: path.read_bytes() for path in directory.iterdir()} == {
        path.rsplit("/", 1)[-1]: content for path, content in files.items()
    }
    assert [path.name for path in directory.parent.iterdir()] == [directory.name]
    assert caplog.messages == [
        "mdbr-leaf-ir licence: Apache-2.0 (https://huggingface.co/MongoDB/mdbr-leaf-ir)",
        *[f"downloading {url}{path}" for path in files],
    ]
    # The server is gone: a second pull downloads nothing.
    assert pull_model(DEFAULT_MODEL) == directory
    assert OnnxEmbedder(DEFAULT_MODEL).embed_query("otter")


def test_a_pull_that_fails_on_its_last_file_leaves_nothing(
    cache: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = model_files()
    served = dict(files)
    last = list(served)[-1]
    served[last] = bytes(len(served[last]))
    with serving(served, monkeypatch) as url:
        fake_model(monkeypatch, files, url)
        with pytest.raises(KarazhanError, match="does not match its checksum"):
            pull_model()

    assert list((cache / "models").iterdir()) == []


def test_a_half_made_model_folder_is_named_not_overwritten(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    directory = model_directory(fake_model(monkeypatch, model_files()))
    directory.mkdir(parents=True)

    with pytest.raises(KarazhanError, match="is not a whole model; remove it and pull again"):
        pull_model()


@pytest.mark.parametrize(
    ("name", "message"),
    [
        ("hashing", "the hashing embedder has nothing to pull"),
        ("word2vec", "no model named 'word2vec'; the models are mdbr-leaf-ir"),
    ],
)
def test_only_a_pinned_model_is_pulled(name: str, message: str) -> None:
    with pytest.raises(KarazhanError, match=message):
        pull_model(name)


# The command line.


def run(*args: str) -> Result:
    return CliRunner().invoke(main, list(args))


def test_model_pull_prints_the_folder_and_says_when_it_was_there(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    files = model_files()
    with serving(files, monkeypatch) as url:
        directory = model_directory(fake_model(monkeypatch, files, url))
        first = run("model", "pull")
        again = run("model", "pull", DEFAULT_MODEL)
        document = json.loads(run("model", "pull", "--json").stdout)

    assert (first.exit_code, first.stdout) == (0, f"{directory}\n")
    assert f"karazhan: downloading {url}vocab.txt" in first.stderr
    assert "nothing was downloaded" not in first.stderr
    assert (again.exit_code, again.stdout) == (0, f"{directory}\n")
    assert again.stderr == f"karazhan: {DEFAULT_MODEL} is already there; nothing was downloaded\n"
    assert document == {
        "schema_version": 1,
        "name": DEFAULT_MODEL,
        "revision": "4262131b32c3182bd06e67e92ae69d7bd66e0c5c",
        "license": "Apache-2.0",
        "homepage": "https://huggingface.co/MongoDB/mdbr-leaf-ir",
        "path": str(directory),
        "downloaded": False,
    }


def test_model_pull_of_the_hashing_embedder_fails_and_takes_no_tower() -> None:
    nothing = run("model", "pull", "hashing")
    towered = run("model", "pull", "--tower", ".")

    assert (nothing.exit_code, nothing.stdout) == (1, "")
    assert nothing.stderr == "karazhan: the hashing embedder has nothing to pull\n"
    assert towered.exit_code == 2
    assert "No such option" in towered.stderr
