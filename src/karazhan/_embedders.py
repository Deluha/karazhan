"""Shade of Aran's embedders: the ``Embedder`` protocol, the ``EMBEDDERS`` registry, the pinned
models with their pull, BERT's tokenizer, and the embedders that turn text into unit vectors.

``numpy`` and ``onnxruntime`` are imported only inside functions: they come with the ``embeddings``
extra, and the core has neither.
"""

import functools
import hashlib
import importlib.util
import logging
import math
import os
import re
import struct
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from karazhan._download import cache_directory, download, pull_into_place
from karazhan._errors import JSON_SCHEMA_VERSION, KarazhanError, printable

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "mdbr-leaf-ir"
VOCAB_FILE = "vocab.txt"
GRAPH_FILE = "model_quantized.onnx"  # it names the file that holds its weights, beside it
NEEDS_EXTRA = "vector search needs the embeddings extra; run \"pip install 'karazhan[embeddings]'\""
MAX_WORD_CHARACTERS = 100  # BERT reads a longer word as unknown
CACHED_WORDS = 1 << 16
# The blocks of Chinese characters that BERT reads one by one.
_CJK = (
    (0x3400, 0x4DBF),
    (0x4E00, 0x9FFF),
    (0xF900, 0xFAFF),
    (0x20000, 0x2A6DF),
    (0x2A700, 0x2B73F),
    (0x2B740, 0x2B81F),
    (0x2B920, 0x2CEAF),
    (0x2F800, 0x2FA1F),
)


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


_LEAF_HOME = "https://huggingface.co/MongoDB/mdbr-leaf-ir"
_LEAF_REVISION = "4262131b32c3182bd06e67e92ae69d7bd66e0c5c"
MODELS: dict[str, Model] = {
    DEFAULT_MODEL: Model(
        name=DEFAULT_MODEL,
        revision=_LEAF_REVISION,
        license="Apache-2.0",
        homepage=_LEAF_HOME,
        url=f"{_LEAF_HOME}/resolve/{_LEAF_REVISION}/",
        files=(
            ModelFile(
                VOCAB_FILE,
                231_508,
                "07eced375cec144d27c900241f3e339478dec958f92fddbc551f295c992038a3",
            ),
            ModelFile(
                f"onnx/{GRAPH_FILE}",
                220_597,
                "8c08cb4ecc00bad721b117a85738c537ceb9b85b3eedc52d9c6906fddaa55718",
            ),
            ModelFile(
                f"onnx/{GRAPH_FILE}_data",
                22_954_752,
                "e77ea96a124230e23e5bac8e26c3ffe5410154973d8635673fa0220b06c13f8b",
            ),
        ),
        dimensions=256,  # the model is trained to be cut to its first components
        max_tokens=512,
        query_prefix="Represent this sentence for searching relevant passages: ",
        document_prefix="",
    ),
}


def _clean(char: str) -> str:
    """One character as BERT takes it in: a space, nothing, itself, or a Chinese one set apart."""
    if char.isascii():
        if char in " \t\n\r":
            return " "
        return "" if char < " " or char == "\x7f" else char
    if char == "\ufffd":
        return ""
    category = unicodedata.category(char)
    if char.isspace() or category == "Zs":
        return " "
    if category[0] == "C":
        return ""
    if any(first <= ord(char) <= last for first, last in _CJK):
        return f" {char} "
    return char


def _words(text: str) -> Iterator[str]:
    """The words of ``text``, lower case and without accents; each punctuation mark is one."""
    word: list[str] = []
    for char in unicodedata.normalize("NFD", "".join(map(_clean, text)).lower()):
        if char.isascii():
            if char.isalnum():
                word.append(char)
                continue
            mark = "" if char == " " else char
        else:
            category = unicodedata.category(char)
            if category == "Mn":  # an accent, which NFD set apart
                continue
            if category[0] != "P":
                word.append(char)
                continue
            mark = char
        if word:
            yield "".join(word)
            word.clear()
        if mark:
            yield mark
    if word:
        yield "".join(word)


class WordPiece:
    """BERT's uncased WordPiece tokenizer (the rules of ``bert-base-uncased``).

    A special token written in a text, such as ``[SEP]``, stays ordinary text: its brackets are
    punctuation.
    """

    def __init__(self, vocabulary: Mapping[str, int]) -> None:
        self._vocabulary = vocabulary
        self._unknown = vocabulary["[UNK]"]
        self._first, self._last = vocabulary["[CLS]"], vocabulary["[SEP]"]
        self._pieces = functools.lru_cache(maxsize=CACHED_WORDS)(self._split)

    def _split(self, word: str) -> tuple[int, ...]:
        """The longest pieces of the vocabulary that spell ``word``, from the left."""
        found: list[int] = []
        start = 0
        while start < len(word):
            for end in range(len(word), start, -1):
                piece = self._vocabulary.get(f"##{word[start:end]}" if start else word[:end])
                if piece is not None:
                    break
            else:
                return (self._unknown,)
            found.append(piece)
            start = end
        return tuple(found)

    def encode(self, text: str, limit: int) -> tuple[list[int], bool]:
        """``[CLS]``, the tokens of ``text`` and ``[SEP]``, ``limit`` ids at most; and whether
        tokens were cut off to keep to that."""
        found: list[int] = []
        for word in _words(text):
            # A longer word is kept from the cache, whose keys are so bounded too.
            if len(word) > MAX_WORD_CHARACTERS:
                found.append(self._unknown)
            else:
                found.extend(self._pieces(word))
        room = limit - 2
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
    def _loaded(self) -> tuple[Any, WordPiece]:
        """The session and the tokenizer of the pulled model."""
        if why := unavailable(self.name):
            raise KarazhanError(why)
        try:
            import numpy  # noqa: F401 - a broken install must fail here, with a message
            import onnxruntime
        except ImportError as error:
            raise KarazhanError(f"cannot load the embeddings extra: {error}") from error
        directory = model_directory(self._model)
        try:
            lines = (directory / VOCAB_FILE).read_bytes().decode("utf-8")
            vocabulary = lines.removesuffix("\n").split("\n")  # not at U+2028, a token's text
            tokenizer = WordPiece({token: number for number, token in enumerate(vocabulary)})
            onnxruntime.disable_telemetry_events()
            options = onnxruntime.SessionOptions()
            # The int8 weights overflow on x86 processors without VNNI otherwise.
            options.add_session_config_entry("session.x64quantprecision", "1")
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
                ["sentence_embedding"],
                {
                    "input_ids": ids,
                    "attention_mask": np.ones_like(ids),
                    "token_type_ids": np.zeros_like(ids),
                },
            )
            kept = np.asarray(output, dtype=np.float32)[0, : self.dimensions]
            unit = kept / max(float(np.linalg.norm(kept)), 1e-12)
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
