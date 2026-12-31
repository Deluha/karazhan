"""Shade of Aran's embedders: the ``Embedder`` protocol, the ``EMBEDDERS`` registry, the pinned
models with their pull, GPT-2's tokenizer, and the embedders that turn text into unit vectors.

``numpy`` and ``onnxruntime`` are imported only inside functions: they come with the ``embeddings``
extra, and the core has neither.
"""

import functools
import hashlib
import importlib.util
import itertools
import json
import logging
import math
import os
import re
import struct
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from karazhan._download import cache_directory, download, pull_into_place
from karazhan._errors import JSON_SCHEMA_VERSION, KarazhanError, printable

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "granite-embedding-small-english-r2"
TOKENIZER_FILE = "tokenizer.json"
GRAPH_FILE = "model_quantized.onnx"  # it names the file that holds its weights, beside it
NEEDS_EXTRA = "vector search needs the embeddings extra; run \"pip install 'karazhan[embeddings]'\""
# Characters of one kind that are read as one word at most: a word's merging is quadratic, and a
# base64 blob can be a megabyte with no other kind in it. No word of a language is this long.
LONGEST_WORD = 1000
CACHED_WORDS = 1 << 16
CACHED_CHARACTERS = 64  # a longer word is not cached, so the cache is bounded in bytes too
_CONTRACTION = re.compile(r"'(?:s|t|re|ve|m|ll|d)")
_NOT_IN_UTF8 = frozenset({0xC0, 0xC1, *range(0xF5, 0x100)})  # bytes no text is encoded to


@dataclass(frozen=True)
class Embedded:
    """The vectors of some documents, in their order, and whether each was over the input limit."""

    vectors: list[bytes]
    truncated: list[bool]


class Embedder(Protocol):
    """What turns text into L2-normalised vectors, each as little-endian float32 bytes.

    Queries and documents have an entry point each, as each gets its own prefix: by name, the two
    cannot be mixed up.
    """

    name: str
    dimensions: int

    def fingerprint(self) -> dict[str, object]:
        """Everything that decides a vector, ready for JSON."""
        ...

    def embed_query(self, text: str) -> bytes:
        """The vector of a query."""
        ...

    def embed_documents(self, texts: Sequence[str]) -> Embedded:
        """The vectors of documents."""
        ...


@dataclass(frozen=True)
class ModelFile:
    """One file of a pinned model: its path below the model's URL, its size and its SHA-256."""

    path: str
    size: int
    sha256: str

    @property
    def name(self) -> str:
        """The name it is kept under: all the files of a model sit in one folder."""
        return self.path.rsplit("/", 1)[-1]


@dataclass(frozen=True)
class Model:
    """A pinned model: where it comes from, what its files must hash to and how it is fed."""

    name: str
    revision: str
    license: str
    homepage: str
    url: str  # of the revision's files, ending in "/"
    files: tuple[ModelFile, ...]
    dimensions: int
    max_tokens: int  # [CLS] and [SEP] included
    query_prefix: str
    document_prefix: str


# IBM publishes the model; the ONNX files are Hugging Face's conversion of it.
_GRANITE_HOME = "https://huggingface.co/ibm-granite/granite-embedding-small-english-r2"
_GRANITE_ONNX = "https://huggingface.co/onnx-community/granite-embedding-small-english-r2-ONNX"
_GRANITE_REVISION = "1dc7835ba0cb9c76a3618d0bf0c427c97671b3c8"  # of the conversion
MODELS: dict[str, Model] = {
    DEFAULT_MODEL: Model(
        name=DEFAULT_MODEL,
        revision=_GRANITE_REVISION,
        license="Apache-2.0",
        homepage=_GRANITE_HOME,
        url=f"{_GRANITE_ONNX}/resolve/{_GRANITE_REVISION}/",
        files=(
            ModelFile(
                TOKENIZER_FILE,
                2_128_614,
                "feeb83348dcb033bc6b9d2e1f7906ca9eb2d122845000c9416d894d7c2927149",
            ),
            ModelFile(
                f"onnx/{GRAPH_FILE}",
                598_902,
                "a3fad524afc3f060216a8ddbb1ac89c9b6498fba8995b5718bde879076a2e9ba",
            ),
            ModelFile(
                f"onnx/{GRAPH_FILE}_data",
                51_885_568,
                "1f4cf47e4adec7f7ae09db03d071ba8667e07f9a4203142c7efa8d37fe453597",
            ),
        ),
        dimensions=384,
        max_tokens=2048,  # the model reads 8,192; this covers nearly every passage and bounds cost
        query_prefix="",
        document_prefix="",
    ),
}


def _byte_symbols() -> list[str]:
    """The character that stands for each byte in a byte-level vocabulary (GPT-2's table)."""
    visible = {*range(33, 127), *range(161, 173), *range(174, 256)}
    others = itertools.count(256)
    return [chr(byte if byte in visible else next(others)) for byte in range(256)]


def _kind(char: str) -> str:
    """Letter (L), number (N), white space (S) or other (O): the classes of GPT-2's pattern."""
    if char.isascii():
        if char.isalpha():
            return "L"
        if char.isdigit():
            return "N"
        return "S" if char in " \t\n\r\x0b\x0c" else "O"
    category = unicodedata.category(char)[0]
    if category in "LN":
        return category
    return "S" if char.isspace() else "O"


def _words(text: str) -> Iterator[str]:
    """``text`` cut as GPT-2 cuts it: contractions, and runs of one kind of character, each with
    the space before it."""
    start = 0
    while start < len(text):
        if contraction := _CONTRACTION.match(text, start):
            yield contraction.group()
            start = contraction.end()
            continue
        first = start
        if text[start] == " " and start + 1 < len(text) and _kind(text[start + 1]) != "S":
            first += 1
        kind = _kind(text[first])
        end, stop = first + 1, min(len(text), first + LONGEST_WORD)
        while end < stop and _kind(text[end]) == kind:
            end += 1
        # Of the white space before a word, the last character is left to go with it.
        if kind == "S" and end - start > 1 and end < len(text) and _kind(text[end]) != "S":
            end -= 1
        yield text[start:end]
        start = end


class ByteLevelBPE:
    """GPT-2's byte-level BPE, as a ``tokenizer.json`` describes it.

    The text is NFC-normalised, then the added tokens that are not special (runs of spaces among
    them) are taken out, the longest first. A special token written in a text, such as ``[SEP]``,
    stays ordinary text.
    """

    def __init__(self, document: Any) -> None:
        model, cut_by = document["model"], document["pre_tokenizer"]
        kinds = (model["type"], document["normalizer"]["type"], cut_by["type"])
        if kinds != ("BPE", "NFC", "ByteLevel") or cut_by["add_prefix_space"]:
            raise ValueError("not a byte-level BPE tokenizer over NFC text")
        self._vocabulary: dict[str, int] = model["vocab"]
        self._symbols = _byte_symbols()
        self._ranks = {(left, right): rank for rank, (left, right) in enumerate(model["merges"])}
        # So that no text can lead to a token that has no id.
        single = (s for byte, s in enumerate(self._symbols) if byte not in _NOT_IN_UTF8)
        spelled = itertools.chain(single, (left + right for left, right in self._ranks))
        if not all(isinstance(self._vocabulary.get(token), int) for token in spelled):
            raise ValueError("the vocabulary lacks a byte or a merge")
        added = document["added_tokens"]
        ids = {token["content"]: token["id"] for token in added}
        self._first, self._last = ids["[CLS]"], ids["[SEP]"]
        self._added = {token["content"]: token["id"] for token in added if not token["special"]}
        longest_first = sorted(self._added, key=len, reverse=True)
        # "(?!)" matches nothing: an empty pattern would match everywhere.
        self._split = re.compile("|".join(map(re.escape, longest_first)) or "(?!)")
        self._cached = functools.lru_cache(maxsize=CACHED_WORDS)(self._merge)

    def _merge(self, word: str) -> tuple[int, ...]:
        """The ids of one word: its bytes, joined pair by pair in the order of the merges."""
        parts = [self._symbols[byte] for byte in word.encode("utf-8", "replace")]
        while len(parts) > 1:
            rank, at = min(
                (self._ranks.get(pair, math.inf), at)
                for at, pair in enumerate(itertools.pairwise(parts))
            )
            if rank == math.inf:
                break
            left, right = parts[at], parts[at + 1]
            joined: list[str] = []
            index = 0
            while index < len(parts):
                if parts[index] == left and index + 1 < len(parts) and parts[index + 1] == right:
                    joined.append(left + right)
                    index += 2
                else:
                    joined.append(parts[index])
                    index += 1
            parts = joined
        return tuple(self._vocabulary[part] for part in parts)

    def _plain(self, text: str) -> Iterator[int]:
        """The ids of a text that holds no added token."""
        for word in _words(text):
            yield from (self._cached if len(word) <= CACHED_CHARACTERS else self._merge)(word)

    def _ids(self, text: str) -> Iterator[int]:
        """The ids of ``text``, as they are asked for."""
        text = unicodedata.normalize("NFC", text)
        start = 0
        for found in self._split.finditer(text):
            yield from self._plain(text[start : found.start()])
            yield self._added[found.group()]
            start = found.end()
        yield from self._plain(text[start:])

    def encode(self, text: str, limit: int) -> tuple[list[int], bool]:
        """``[CLS]``, the tokens of ``text`` and ``[SEP]``, ``limit`` ids at most; and whether
        tokens were cut off to keep to that. A long text is read no further than it takes."""
        room = limit - 2
        found = list(itertools.islice(self._ids(text), room + 1))
        return [self._first, *found[:room], self._last], len(found) > room


class HashingEmbedder:
    """Words and their character trigrams hashed into signed buckets: no model, numpy or download.

    It is for the test suite and the offline retrieval gate only, never for real use: it finds
    shared letters, not meaning.
    """

    name = "hashing"
    dimensions = 256

    def fingerprint(self) -> dict[str, object]:
        # The version is of the features, their weights and the hash.
        return {"name": self.name, "version": 1, "dimensions": self.dimensions}

    def embed_query(self, text: str) -> bytes:
        return self._vector(text)

    def embed_documents(self, texts: Sequence[str]) -> Embedded:
        return Embedded([self._vector(text) for text in texts], [False] * len(texts))

    def _vector(self, text: str) -> bytes:
        counts: Counter[str] = Counter()
        for word in re.findall(r"\w+", text.casefold()):
            counts[f"word {word}"] += 1
            counts.update(f"trigram {word[i : i + 3]}" for i in range(len(word) - 2))
        values = [0.0] * self.dimensions
        for feature, count in counts.items():
            digest = hashlib.blake2b(feature.encode(), digest_size=8).digest()
            hashed = int.from_bytes(digest, "little")
            weight = 1 + math.log(count)
            values[hashed % self.dimensions] += weight if hashed >> 63 else -weight
        if not any(values):  # no word at all, or features that cancel: a fixed unit vector
            values = [1.0] * self.dimensions
        norm = math.hypot(*values)
        return struct.pack(f"<{self.dimensions}f", *(value / norm for value in values))


class OnnxEmbedder:
    """A pinned model run by onnxruntime on the CPU.

    Making one costs nothing and needs neither the extra nor the model, so that its fingerprint can
    always be asked for; the model is loaded when the first text is embedded.
    """

    def __init__(self, name: str) -> None:
        self._model = MODELS[name]
        self.name = name
        self.dimensions = self._model.dimensions

    def fingerprint(self) -> dict[str, object]:
        model = self._model
        return {
            "name": model.name,
            "revision": model.revision,
            "dimensions": model.dimensions,
            "max_tokens": model.max_tokens,
            "query_prefix": model.query_prefix,
            "document_prefix": model.document_prefix,
        }

    def embed_query(self, text: str) -> bytes:
        return self._embed([self._model.query_prefix + text]).vectors[0]

    def embed_documents(self, texts: Sequence[str]) -> Embedded:
        return self._embed([self._model.document_prefix + text for text in texts])

    @functools.cached_property
    def _loaded(self) -> tuple[Any, ByteLevelBPE]:
        """The session and the tokenizer of the pulled model."""
        if why := unavailable(self.name):
            raise KarazhanError(why)
        # onnxruntime reads this as it is imported, and otherwise starts its telemetry then: a
        # device ID on disk and, later, uploads. The call below does not stop that, and is kept for
        # the Windows builds. Not setdefault: an inherited "0" must not win.
        os.environ["ORT_DISABLE_TELEMETRY"] = "1"
        try:
            import numpy  # noqa: F401 - a broken install must fail here, with a message
            import onnxruntime

            onnxruntime.disable_telemetry_events()
            options = onnxruntime.SessionOptions()
            # The int8 weights overflow on x86 processors without VNNI otherwise.
            options.add_session_config_entry("session.x64quantprecision", "1")
        except (ImportError, AttributeError) as error:  # a broken install, not a damaged model
            raise KarazhanError(f"cannot load the embeddings extra: {error}") from error
        directory = model_directory(self._model)
        try:
            tokenizer = ByteLevelBPE(json.loads((directory / TOKENIZER_FILE).read_bytes()))
            session = onnxruntime.InferenceSession(
                str(directory / GRAPH_FILE),
                sess_options=options,
                providers=["CPUExecutionProvider"],
            )
        except Exception as error:  # onnxruntime's errors share no narrower base
            said = printable(" ".join(str(error).split()))
            raise KarazhanError(
                f"cannot load the model {self.name}: {said}; remove {directory} and run"
                ' "karazhan model pull"'
            ) from error
        return session, tokenizer

    def _embed(self, texts: Sequence[str]) -> Embedded:
        """Each text's vector, one text to a run.

        The int8 model scales its activations over the whole batch, so in one a vector would depend
        on the texts beside it, and an interrupted sync would not end with a whole one's vectors.
        """
        session, tokenizer = self._loaded
        import numpy as np

        vectors, truncated = [], []
        for text in texts:
            tokens, cut = tokenizer.encode(text, self._model.max_tokens)
            ids = np.array([tokens], dtype=np.int64)
            [output] = session.run(
                ["last_hidden_state"], {"input_ids": ids, "attention_mask": np.ones_like(ids)}
            )
            first = np.asarray(output, dtype=np.float32)[0, 0]  # the row of [CLS] pools the text
            unit = first / max(float(np.linalg.norm(first)), 1e-12)
            vectors.append(unit.astype("<f4").tobytes())
            truncated.append(cut)
        return Embedded(vectors, truncated)


# The one registry of embedders: a name to what makes one.
EMBEDDERS: dict[str, Callable[[], Embedder]] = {
    **{name: functools.partial(OnnxEmbedder, name) for name in MODELS},
    HashingEmbedder.name: HashingEmbedder,
}


def model_directory(model: Model) -> Path:
    """Where the model is kept once pulled."""
    return cache_directory() / "models" / f"{model.name}-{model.revision[:12]}"


def _is_whole(model: Model, directory: Path) -> bool:
    """Whether every file of the model is there; a pull moves them into place only together."""
    return all(os.path.isfile(directory / file.name) for file in model.files)


def is_model_pulled(model: Model) -> bool:
    """Whether the model is in the cache."""
    return _is_whole(model, model_directory(model))


def unavailable(name: str) -> str | None:
    """Why the embedder ``name`` cannot run here, with the remedy; None when it can."""
    model = MODELS.get(name)
    if model is None:  # it needs nothing
        return None
    if not all(importlib.util.find_spec(module) for module in ("numpy", "onnxruntime")):
        return NEEDS_EXTRA
    if not is_model_pulled(model):
        return f'the model {name} is not here yet; run "karazhan model pull"'
    return None


def pinned_model(name: str | None = None) -> Model:
    """The model a pull of ``name`` fetches; the default model when it is None."""
    name = DEFAULT_MODEL if name is None else name
    if name in MODELS:
        return MODELS[name]
    if name in EMBEDDERS:
        raise KarazhanError(f"the {name} embedder has nothing to pull")
    raise KarazhanError(f"no model named {name!r}; the models are {', '.join(MODELS)}")


def pull_model(name: str | None = None) -> Path:
    """Download the embedding model ``name``, by default the default model; return its folder.

    This is the one call of embedding that uses the network. A model already there is not
    downloaded again. Its files are fetched beside its place and moved there together at the end,
    so an interrupted pull leaves nothing that looks whole.
    """
    model = pinned_model(name)

    def build(scratch: Path) -> Path:
        built = scratch / "model"
        built.mkdir()
        # Warnings, so that a caller sees them without setting up logging: what is about to be
        # fetched is others' work, under its own terms.
        logger.warning("%s licence: %s (%s)", model.name, model.license, model.homepage)
        for file in model.files:
            url = f"{model.url}{file.path}"
            logger.warning("downloading %s", url)
            download(url, file.sha256, file.size, built / file.name)
        return built

    return pull_into_place(
        model_directory(model), functools.partial(_is_whole, model), "model", build
    )


def model_to_dict(model: Model, path: Path, downloaded: bool) -> dict[str, object]:
    """The ``--json`` document of ``model pull``."""
    return {
        "schema_version": JSON_SCHEMA_VERSION,
        "name": model.name,
        "revision": model.revision,
        "license": model.license,
        "homepage": model.homepage,
        "path": str(path),
        "downloaded": downloaded,
    }
