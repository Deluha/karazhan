"""Shade of Aran's embedders: the registry, the tokenizer, the two embedders and ``model pull``."""

import importlib.util
import json
import logging
import math
import os
import struct
import subprocess
import sys
import types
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
    ByteLevelBPE,
    Embedded,
    HashingEmbedder,
    OnnxEmbedder,
    model_directory,
    unavailable,
)
from tests._git import write_files
from tests._models import WIDTH, fake_model, model_files, put_model, row, tokenizer_document
from tests._sets import serving

CLS, SEP = (
    token["id"]
    for token in tokenizer_document()["added_tokens"]
    if token["content"] in ("[CLS]", "[SEP]")
)
HOMEPAGE = "https://huggingface.co/ibm-granite/granite-embedding-small-english-r2"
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
        assert embedder.fingerprint()["dimensions"] == embedder.dimensions
        json.dumps(embedder.fingerprint())


def test_importing_karazhan_imports_neither_numpy_nor_onnxruntime() -> None:
    code = "import sys, karazhan._cli; print({'numpy', 'onnxruntime'} & set(sys.modules))"
    done = subprocess.run(  # noqa: S603 - this interpreter, running the line above
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )

    assert done.stdout == "set()\n"


def test_the_fingerprint_of_the_default_model_holds_what_decides_a_vector() -> None:
    assert EMBEDDERS[DEFAULT_MODEL]().fingerprint() == {
        "name": "granite-embedding-small-english-r2",
        "revision": "1dc7835ba0cb9c76a3618d0bf0c427c97671b3c8",
        "dimensions": 384,
        "max_tokens": 2048,
        "query_prefix": "",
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
        "tokenizer.json",
        "model_quantized.onnx",
        "model_quantized.onnx_data",  # the graph names it: these two keep their names
    ]


# The tokenizer.


def tokenizer() -> ByteLevelBPE:
    return ByteLevelBPE(tokenizer_document())


# The ids the ``tokenizers`` library (the reference) gives for the tiny ``tokenizer.json``, with
# special tokens read as text. Below 256 an id is the byte it stands for.
@pytest.mark.parametrize(
    ("text", "ids"),
    [
        # An accent written apart is composed first (NFC).
        (
            "Caf\u00e9 naive, Cafe\u0301",
            [67, 97, 272, 32, 110, 97, 105, 118, 101, 44, 32, 67, 97, 272],
        ),
        (
            "\u4e2d\u6587 \u691c\u7d22",
            [228, 184, 173, 230, 150, 135, 32, 230, 164, 156, 231, 180, 162],
        ),
        ("ok \U0001f389\U0001f44d", [111, 107, 32, 240, 159, 142, 137, 240, 159, 145, 141]),
        (
            "def f(x):\n    return x  # done",  # indentation and a run of spaces
            [100, 101, 102, 32, 102, 40, 120, 279, 10, 283, 256, 116, 260,
             32, 120, 282, 35, 32, 100, 111, 110, 101],
        ),
        (
            "it's we're I'll they've don't 'd",  # contractions are words of their own
            [105, 116, 276, 32, 119, 101, 277, 32, 73, 39, 108, 108, 262, 104,
             101, 121, 39, 118, 101, 32, 100, 111, 110, 39, 116, 32, 39, 100],
        ),
        (
            "version 3.14 of 2026, x2",
            [118, 265, 115, 105, 111, 110, 32, 51, 46, 273, 263, 102, 32, 275, 54, 44, 32, 120, 50],
        ),
        ("a\tb\n\nc \n d\r\n", [97, 9, 98, 10, 10, 99, 32, 10, 32, 100, 13, 10]),
        (
            "see [SEP] and [CLS].",  # a special token written in a text is text
            [115, 101, 101, 32, 91, 83, 69, 80, 93, 32, 97, 110, 100, 32, 91, 67, 76, 83, 93, 46],
        ),
        (
            " otter  return   otter       aaaaaaa",  # merges, and runs of spaces taken out first
            [267, 282, 256, 116, 260, 282, 267, 283, 282, 32, 270, 269, 97],
        ),
        (
            "ping |||IP_ADDRESS||| twice",  # another added token
            [112, 105, 110, 103, 32, 284, 262, 119, 105, 99, 101],
        ),
        ("", []),
    ],
)  # fmt: skip
def test_a_text_is_read_as_the_reference_library_reads_it(text: str, ids: list[int]) -> None:
    assert tokenizer().encode(text, 1000) == ([CLS, *ids, SEP], False)


def test_a_lone_surrogate_of_a_command_line_is_read_as_a_question_mark() -> None:
    assert tokenizer().encode("a\udcff", 1000) == tokenizer().encode("a?", 1000)


def test_a_text_over_the_limit_is_cut_and_flagged() -> None:
    read = tokenizer()

    assert read.encode("abcd", 6) == ([CLS, 97, 98, 99, 100, SEP], False)
    assert read.encode("abcde", 6) == ([CLS, 97, 98, 99, 100, SEP], True)


def words_merged(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The words a tokenizer made afterwards works out."""
    words: list[str] = []
    merge = ByteLevelBPE._merge

    def recording(self: ByteLevelBPE, word: str) -> tuple[int, ...]:
        words.append(word)
        return merge(self, word)

    monkeypatch.setattr(ByteLevelBPE, "_merge", recording)
    return words


def test_a_long_text_is_read_no_further_than_the_limit_takes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    words = words_merged(monkeypatch)
    text = " ".join(map(str, range(100_000)))

    ids, cut = tokenizer().encode(text, 20)

    assert (len(ids), cut) == (20, True)
    assert len(words) < 20


def test_a_run_of_one_kind_is_read_in_words_of_bounded_length(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    words = words_merged(monkeypatch)

    tokenizer().encode("x" * 3500 + "\t" * 1500 + "y", 100_000)

    # The last white space before a word is left to go with it, as in a short run.
    assert [len(word) for word in words] == [1000, 1000, 1000, 500, 1000, 499, 1, 1]


def test_only_short_words_are_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    words = words_merged(monkeypatch)
    read = tokenizer()

    for _ in range(2):
        read.encode("x" * 64, 1000)
        read.encode("y" * 65, 1000)

    assert words == ["x" * 64, "y" * 65, "y" * 65]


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
    """The vector of ``text``: the normalised first row of what the tiny model gives for it."""
    ids, _cut = tokenizer().encode(text, 2048)
    pooled = [
        row(CLS)[column] + sum(row(number)[column] for number in ids) for column in range(WIDTH)
    ]
    norm = math.hypot(*pooled)
    return [value / norm for value in pooled]


@pytest.fixture
def pulled(monkeypatch: pytest.MonkeyPatch) -> Path:
    files = model_files()
    return put_model(fake_model(monkeypatch, files), files)


def test_a_query_and_a_document_get_the_models_prefixes_and_the_first_tokens_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    files = model_files()
    put_model(
        fake_model(monkeypatch, files, query_prefix="query: ", document_prefix="passage: "), files
    )
    embedder = EMBEDDERS[DEFAULT_MODEL]()

    query = embedder.embed_query("otter")
    [document] = embedder.embed_documents(["otter"]).vectors

    assert floats(query) == pytest.approx(expected("query: otter"), abs=1e-6)
    assert floats(document) == pytest.approx(expected("passage: otter"), abs=1e-6)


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

    found = OnnxEmbedder(DEFAULT_MODEL).embed_documents(["abc", "ab"])

    assert found.truncated == [True, False]
    assert found.vectors[0] == found.vectors[1]


def test_a_query_is_read_no_further_than_a_passage(monkeypatch: pytest.MonkeyPatch) -> None:
    files = model_files()
    put_model(fake_model(monkeypatch, files, max_tokens=4), files)
    embedder = OnnxEmbedder(DEFAULT_MODEL)

    assert embedder.embed_query("abc") == embedder.embed_query("ab")
    assert embedder.embed_query("ab") != embedder.embed_query("a")


def test_the_session_runs_on_the_cpu_at_full_precision_with_its_events_off(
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


@pytest.mark.parametrize(
    "module", [None, types.ModuleType("onnxruntime")], ids=["cannot-be-imported", "empty"]
)
def test_an_extra_that_is_installed_but_broken_is_not_blamed_on_the_model(
    module: types.ModuleType | None, pulled: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(importlib.util, "find_spec", lambda _name: True)
    monkeypatch.setitem(sys.modules, "onnxruntime", module)

    with pytest.raises(
        KarazhanError, match=r"cannot load the embeddings extra: .*onnxruntime"
    ) as e:
        OnnxEmbedder(DEFAULT_MODEL).embed_query("otter")

    assert "model pull" not in str(e.value)


# Says what the variable is when it is imported, and offers nothing else.
STAND_IN = 'import os\n\nprint(os.environ.get("ORT_DISABLE_TELEMETRY"))\n'
# Loads the default model, with the stand-in for onnxruntime or not at all.
LOAD_WITH_THE_STAND_IN = """\
import importlib.util, sys
from pathlib import Path

if Path(importlib.util.find_spec("onnxruntime").origin).resolve() != Path(sys.argv[1]).resolve():
    sys.exit("the real onnxruntime must not be imported here")

from karazhan import KarazhanError
from karazhan._embedders import DEFAULT_MODEL, OnnxEmbedder

try:
    OnnxEmbedder(DEFAULT_MODEL).embed_query("otter")
except KarazhanError as error:
    print(error)
"""


@pytest.mark.parametrize("inherited", [None, "0"], ids=["unset", "set-to-0"])
def test_onnxruntime_is_imported_with_its_telemetry_switched_off(
    inherited: str | None, tmp_path: Path
) -> None:
    """onnxruntime starts its telemetry as it is imported, before any call can stop it.

    A stand-in records what the import would see. The real one must never be run without the
    variable: it opens network connections, which the tests' guard cannot see.
    """
    write_files(tmp_path, {"stand_in/onnxruntime.py": STAND_IN})
    stand_in = tmp_path / "stand_in" / "onnxruntime.py"
    model = MODELS[DEFAULT_MODEL]
    put_model(model, {file.path: b"" for file in model.files})
    environment = {k: v for k, v in os.environ.items() if k != "ORT_DISABLE_TELEMETRY"}
    environment["PYTHONPATH"] = str(stand_in.parent)
    if inherited is not None:
        environment["ORT_DISABLE_TELEMETRY"] = inherited

    done = subprocess.run(  # noqa: S603 - this interpreter, running the lines above
        [sys.executable, "-c", LOAD_WITH_THE_STAND_IN, str(stand_in)],
        capture_output=True,
        text=True,
        check=True,
        env=environment,
    )

    assert done.stdout.splitlines()[0] == "1"


def test_a_model_that_is_not_pulled_names_the_pull() -> None:
    assert unavailable(DEFAULT_MODEL) == NOT_HERE
    with pytest.raises(KarazhanError) as error:
        OnnxEmbedder(DEFAULT_MODEL).embed_documents(["otter"])

    assert str(error.value) == NOT_HERE


def damaged_tokenizer(part: str, value: object) -> bytes:
    """The tiny ``tokenizer.json`` with one part replaced."""
    document = tokenizer_document()
    if part in document["model"]:
        document["model"][part] = value
    else:
        document[part] = value
    return json.dumps(document).encode()


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("tokenizer.json", b"\xff"),
        ("tokenizer.json", b"not json"),
        ("tokenizer.json", b"[]"),
        ("tokenizer.json", damaged_tokenizer("type", "WordPiece")),
        ("tokenizer.json", damaged_tokenizer("normalizer", None)),
        ("tokenizer.json", damaged_tokenizer("vocab", {"a": 0})),  # bytes without an id
        ("tokenizer.json", damaged_tokenizer("merges", [["q", "z"]])),  # a merge without one
        ("tokenizer.json", damaged_tokenizer("added_tokens", [])),  # no [CLS]
        ("model_quantized.onnx", b"not a graph"),
        ("model_quantized.onnx_data", b"cut short"),
    ],
    ids=lambda value: value[:20] if isinstance(value, str) else None,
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

    assert directory == cache / "models" / f"{DEFAULT_MODEL}-1dc7835ba0cb" == model_directory(model)
    assert {path.name: path.read_bytes() for path in directory.iterdir()} == {
        path.rsplit("/", 1)[-1]: content for path, content in files.items()
    }
    assert [path.name for path in directory.parent.iterdir()] == [directory.name]
    assert caplog.messages == [
        f"{DEFAULT_MODEL} licence: Apache-2.0 ({HOMEPAGE})",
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
        (
            "word2vec",
            "no model named 'word2vec'; the models are granite-embedding-small-english-r2",
        ),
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
    assert f"karazhan: downloading {url}tokenizer.json" in first.stderr
    assert "nothing was downloaded" not in first.stderr
    assert (again.exit_code, again.stdout) == (0, f"{directory}\n")
    assert again.stderr == f"karazhan: {DEFAULT_MODEL} is already there; nothing was downloaded\n"
    assert document == {
        "schema_version": 1,
        "name": DEFAULT_MODEL,
        "revision": "1dc7835ba0cb9c76a3618d0bf0c427c97671b3c8",
        "license": "Apache-2.0",
        "homepage": HOMEPAGE,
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
