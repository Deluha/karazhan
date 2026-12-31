"""A tiny embedding model for the tests: a real ONNX graph and ``tokenizer.json``, written by hand.

The graph has the inputs and the output of the pinned model. Its row for a text's first token is
that token's row of a table plus the sum of the rows of all its tokens, so a test can work the
pooled vector out, and only the first token's row gives it.
"""

import hashlib
import json
import math
import struct
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from karazhan._embedders import (
    DEFAULT_MODEL,
    GRAPH_FILE,
    MODELS,
    TOKENIZER_FILE,
    Model,
    ModelFile,
    _byte_symbols,
    model_directory,
)

# In the byte-level alphabet "\u0120" is a space, and "\u00c3\u00a9" the two bytes of an e acute.
_MERGES = (
    "r e|u r|t u|\u0120 re|ur n|t ur|\u0120 t|\u0120 o|t t|e r|tt er|\u0120o tter|o tter|a a|aa aa|"
    "\u00c3 \u00a9|f \u00c3\u00a9|1 4|2 0|20 2|' s|' re|\u0120 (|) :|\u010a \u010a|\u0120 \u0120"
)
MERGES = [pair.split(" ") for pair in _MERGES.split("|")]
# Added tokens: runs of spaces and a placeholder, which are taken out of a text, and the special
# ones, which are not.
ADDED = ("  ", "    ", "|||IP_ADDRESS|||")
SPECIAL = ("[CLS]", "[SEP]", "[PAD]")
WIDTH = 8  # of the graph's output, the model's dimensions

_FLOAT, _INT64 = 1, 7  # ONNX's element types


def tokenizer_document() -> dict[str, Any]:
    """The tiny ``tokenizer.json``: ids 0 to 255 are the bytes, then the merges, then the rest."""
    symbols = [*_byte_symbols(), *(left + right for left, right in MERGES)]
    vocabulary = {token: number for number, token in enumerate(symbols)}
    added = [
        {
            "id": len(vocabulary) + number,
            "content": content,
            "single_word": False,
            "lstrip": False,
            "rstrip": False,
            "normalized": content not in SPECIAL,
            "special": content in SPECIAL,
        }
        for number, content in enumerate((*ADDED, *SPECIAL))
    ]
    return {
        "version": "1.0",
        "truncation": None,
        "padding": None,
        "added_tokens": added,
        "normalizer": {"type": "NFC"},
        "pre_tokenizer": {
            "type": "ByteLevel",
            "add_prefix_space": False,
            "trim_offsets": True,
            "use_regex": True,
        },
        "post_processor": None,
        "decoder": None,
        "model": {"type": "BPE", "vocab": vocabulary, "merges": MERGES},
    }


def _varint(number: int) -> bytes:
    out = bytearray()
    while True:
        low, number = number & 0x7F, number >> 7
        out.append(low | (0x80 if number else 0))
        if not number:
            return bytes(out)


def _field(number: int, value: int | str | bytes) -> bytes:
    """One field of a protocol buffer message: an integer, or a length and bytes."""
    if isinstance(value, int):
        return _varint(number << 3) + _varint(value)
    data = value.encode() if isinstance(value, str) else value
    return _varint(number << 3 | 2) + _varint(len(data)) + data


def _node(op: str, inputs: Sequence[str], output: str, **attributes: int) -> bytes:
    node = b"".join(_field(1, name) for name in inputs) + _field(2, output) + _field(4, op)
    for name, value in attributes.items():
        node += _field(5, _field(1, name) + _field(3, value) + _field(20, 2))  # an INT
    return _field(1, node)


def _value(name: str, kind: int, *shape: str | int) -> bytes:
    """A graph input or output: its name, element type and shape."""
    dimensions = b"".join(_field(1, _field(2 if isinstance(d, str) else 1, d)) for d in shape)
    tensor = _field(1, kind) + _field(2, dimensions)
    return _field(1, name) + _field(2, _field(1, tensor))


def _axes(name: str, axis: int) -> bytes:
    tensor = _field(1, 1) + _field(2, _INT64) + _field(8, name) + _field(9, struct.pack("<q", axis))
    return _field(5, tensor)


def row(token: int) -> list[float]:
    """The table's row of one token; padding's is not zero, so that a mask that fails shows."""
    return [math.sin((token + 1) * (column + 1)) for column in range(WIDTH)]


def _table(size: int) -> tuple[bytes, bytes]:
    """The table as an initializer whose data is in the file beside the graph, and that data."""
    data = b"".join(struct.pack(f"<{WIDTH}f", *row(token)) for token in range(size))
    tensor = _field(1, size) + _field(1, WIDTH) + _field(2, _FLOAT) + _field(8, "table")
    tensor += _field(13, _field(1, "location") + _field(2, f"{GRAPH_FILE}_data"))
    tensor += _field(14, 1)  # the data is external
    return _field(5, tensor), data


def _graph(size: int) -> tuple[bytes, bytes]:
    table, data = _table(size)
    graph = (
        _node("Gather", ["table", "input_ids"], "rows")
        + _node("Cast", ["attention_mask"], "weights", to=_FLOAT)
        + _node("Unsqueeze", ["weights", "last"], "column")
        + _node("Mul", ["rows", "column"], "weighted")
        + _node("ReduceSum", ["weighted", "tokens"], "total", keepdims=1)
        + _node("Add", ["rows", "total"], "last_hidden_state")
        + _field(2, "tiny")
        + table
        + _axes("last", 2)
        + _axes("tokens", 1)
    )
    for name in ("input_ids", "attention_mask"):
        graph += _field(11, _value(name, _INT64, "batch", "length"))
    graph += _field(12, _value("last_hidden_state", _FLOAT, "batch", "length", WIDTH))
    model = _field(1, 8) + _field(7, graph) + _field(8, _field(2, 17))  # IR 8, opset 17
    return model, data


def model_files() -> dict[str, bytes]:
    """The files of the tiny model, by their paths below its URL."""
    document = tokenizer_document()
    graph, data = _graph(len(document["model"]["vocab"]) + len(document["added_tokens"]))
    return {
        TOKENIZER_FILE: json.dumps(document).encode(),
        f"onnx/{GRAPH_FILE}": graph,
        f"onnx/{GRAPH_FILE}_data": data,
    }


def fake_model(
    monkeypatch: pytest.MonkeyPatch,
    files: dict[str, bytes],
    url: str = "https://models.invalid/",
    **changes: Any,
) -> Model:
    """Register the default model as these ``files`` at ``url``, pinned to their content."""
    pinned = tuple(
        ModelFile(path, len(content), hashlib.sha256(content).hexdigest())
        for path, content in files.items()
    )
    fake = replace(MODELS[DEFAULT_MODEL], url=url, files=pinned, dimensions=WIDTH)
    fake = replace(fake, **changes)
    monkeypatch.setitem(MODELS, DEFAULT_MODEL, fake)
    return fake


def put_model(model: Model, files: dict[str, bytes]) -> Path:
    """Write the files where a pull would have put them; return that folder."""
    directory = model_directory(model)
    directory.mkdir(parents=True)
    for path, content in files.items():
        (directory / path.rsplit("/", 1)[-1]).write_bytes(content)
    return directory
