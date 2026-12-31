"""A tiny embedding model for the tests: a real ONNX graph and a vocabulary, written by hand.

The graph has the inputs and the output of the pinned model. Its vector of a text is the sum of one
row of a table for each token that the attention mask keeps, so a test can work it out.
"""

import hashlib
import math
import struct
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

import pytest

from karazhan._embedders import (
    DEFAULT_MODEL,
    GRAPH_FILE,
    MODELS,
    VOCAB_FILE,
    Model,
    ModelFile,
    model_directory,
)

_TOKENS = (
    "[PAD] [UNK] [CLS] [SEP] represent this sentence for searching relevant passages : "
    "the otter swims in river oak a ##a ##s resume parse config _ , ! . [ ] sep 中 文"
)
VOCABULARY = _TOKENS.split()
WIDTH = 8  # of the graph's output
KEPT = 4  # of its components, the model's dimensions

_FLOAT, _INT64 = 1, 7  # ONNX's element types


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
        + _node("Add", ["attention_mask", "token_type_ids"], "kept")
        + _node("Cast", ["kept"], "weights", to=_FLOAT)
        + _node("Unsqueeze", ["weights", "last"], "column")
        + _node("Mul", ["rows", "column"], "weighted")
        + _node("ReduceSum", ["weighted", "tokens"], "sentence_embedding", keepdims=0)
        + _field(2, "tiny")
        + table
        + _axes("last", 2)
        + _axes("tokens", 1)
    )
    for name in ("input_ids", "attention_mask", "token_type_ids"):
        graph += _field(11, _value(name, _INT64, "batch", "length"))
    graph += _field(12, _value("sentence_embedding", _FLOAT, "batch", WIDTH))
    model = _field(1, 8) + _field(7, graph) + _field(8, _field(2, 17))  # IR 8, opset 17
    return model, data


def model_files(vocabulary: Sequence[str] = VOCABULARY) -> dict[str, bytes]:
    """The files of the tiny model, by their paths below its URL."""
    graph, data = _graph(len(vocabulary))
    return {
        VOCAB_FILE: "".join(f"{token}\n" for token in vocabulary).encode(),
        f"onnx/{GRAPH_FILE}": graph,
        f"onnx/{GRAPH_FILE}_data": data,
    }


def fake_model(
    monkeypatch: pytest.MonkeyPatch,
    files: dict[str, bytes],
    url: str = "https://models.invalid/",
    max_tokens: int = 512,
) -> Model:
    """Register the default model as these ``files`` at ``url``, pinned to their content."""
    fake = replace(
        MODELS[DEFAULT_MODEL],
        url=url,
        files=tuple(
            ModelFile(path, len(content), hashlib.sha256(content).hexdigest())
            for path, content in files.items()
        ),
        dimensions=KEPT,
        max_tokens=max_tokens,
    )
    monkeypatch.setitem(MODELS, DEFAULT_MODEL, fake)
    return fake


def put_model(model: Model, files: dict[str, bytes]) -> Path:
    """Write the files where a pull would have put them; return that folder."""
    directory = model_directory(model)
    directory.mkdir(parents=True)
    for path, content in files.items():
        (directory / path.rsplit("/", 1)[-1]).write_bytes(content)
    return directory
