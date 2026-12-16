"""The Curator's Python parser: the docstrings and comments of a source file."""

import ast
import inspect
import io
import logging
import re
import tokenize
from typing import ClassVar

from karazhan._parsers._model import Block, ParsedDocument

log = logging.getLogger(__name__)

_ENCODING_DECLARATION = re.compile(r"^[ \t\f]*#.*?coding[:=][ \t]*[-\w.]+")
# Comments that only talk to a tool carry nothing a reader searches for.
_DIRECTIVE = re.compile(r"^(?:noqa\b|type:\s*ignore\b|pragma:|fmt:|ruff:)", re.IGNORECASE)

_Definition = ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef


def _docstring(body: list[ast.stmt]) -> ast.Constant | None:
    if body and isinstance(body[0], ast.Expr):
        value = body[0].value
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            return value
    return None


def _docstring_blocks(
    tree: ast.Module,
) -> tuple[list[Block], list[tuple[int, int, tuple[str, ...]]]]:
    """The docstring blocks, and the line span and qualified name of every definition."""
    blocks: list[Block] = []
    spans: list[tuple[int, int, tuple[str, ...]]] = []

    def visit(node: ast.AST, parts: tuple[str, ...]) -> None:
        if isinstance(node, _Definition):
            parts = (*parts, node.name)
            spans.append((node.lineno, node.end_lineno or node.lineno, parts))
        if isinstance(node, ast.Module | _Definition):
            doc = _docstring(node.body)
            if doc is not None:
                text = inspect.cleandoc(str(doc.value))
                if text.strip():
                    end = doc.end_lineno or doc.lineno
                    blocks.append(Block("docstring", doc.lineno, end, text, parts, 0))
        for child in ast.iter_child_nodes(node):
            visit(child, parts)

    visit(tree, ())
    return blocks, spans


def _comment_blocks(text: str, spans: list[tuple[int, int, tuple[str, ...]]]) -> list[Block]:
    """One block per run of comment-only lines; a ``tokenize`` error is the caller's to handle."""
    lines = text.split("\n")
    owner: dict[int, tuple[str, ...]] = {}
    for start, end, parts in sorted(spans):  # an inner definition starts later, so it overwrites
        for row in range(start, end + 1):
            owner[row] = parts
    runs: list[list[tuple[int, str]]] = []
    previous = 0
    for token in tokenize.generate_tokens(io.StringIO(text).readline):
        if token.type != tokenize.COMMENT:
            continue
        row, column = token.start
        if lines[row - 1][:column].strip():  # a comment after code on its line
            continue
        text = token.string[1:]
        text = text.removeprefix(" ")
        keep = not (
            (row == 1 and token.string.startswith("#!"))
            or (row <= 2 and _ENCODING_DECLARATION.match(lines[row - 1]))
            or _DIRECTIVE.match(text.strip())
        )
        if keep and runs and previous == row - 1 and runs[-1]:
            runs[-1].append((row, text))
        elif keep:
            runs.append([(row, text)])
        else:
            runs.append([])  # a dropped comment still ends the run before it
        previous = row
    blocks: list[Block] = []
    for run in runs:
        text = "\n".join(line for _, line in run).strip()
        if text:
            blocks.append(
                Block("comment", run[0][0], run[-1][0], text, owner.get(run[0][0], ()), 0)
            )
    return blocks


def _where(error: Exception) -> str:
    """Where a parse error is, as ``line 6`` when it says; else what it says, once."""
    if isinstance(error, SyntaxError) and error.lineno:
        return f"line {error.lineno}"
    if isinstance(error, tokenize.TokenError) and len(error.args) > 1:
        return f"line {error.args[1][0]}"
    return str(error)


class PythonParser:
    name: ClassVar[str] = "python"
    version: ClassVar[int] = 1
    suffixes: ClassVar[tuple[str, ...]] = (".py", ".pyi")
    verbatim: ClassVar[bool] = False

    def parse(self, text: str, path: str) -> ParsedDocument:
        file_name = path.rsplit("/", 1)[-1]
        blocks: list[Block] = []
        spans: list[tuple[int, int, tuple[str, ...]]] = []
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError, RecursionError) as error:
            log.warning(
                "%s is not valid Python (%s): its docstrings are not read", path, _where(error)
            )
        else:
            blocks, spans = _docstring_blocks(tree)
        try:
            blocks.extend(_comment_blocks(text, spans))
        except (tokenize.TokenError, SyntaxError, ValueError) as error:
            log.warning(
                "%s cannot be tokenized (%s): its comments are not read", path, _where(error)
            )
        blocks.sort(key=lambda block: (block.start_line, block.end_line))
        module = next((b for b in blocks if b.kind == "docstring" and not b.heading_path), None)
        title = module.text.splitlines()[0] if module else file_name
        return ParsedDocument(title, tuple(blocks))
