"""Medivh's rerankers: the ``Reranker`` protocol and the ``RERANKERS`` registry, with no reranking
model bundled."""

import re
from collections.abc import Callable, Sequence
from typing import Protocol


class Reranker(Protocol):
    """What reads a question and some passages together and says how well each answers it.

    Making one costs nothing: a model is loaded when the first texts are scored.
    """

    name: str

    def score(self, query: str, texts: Sequence[str]) -> Sequence[float]:
        """One score for each text, in their order; higher is better."""
        ...


def _words(text: str) -> set[str]:
    return set(re.findall(r"\w+", text.casefold()))


class OverlapReranker:
    """The share of the question's distinct words that a text holds: no model or download.

    It is for the test suite only, never for real use: it finds shared words, not meaning.
    """

    name = "overlap"

    def score(self, query: str, texts: Sequence[str]) -> list[float]:
        asked = _words(query)
        return [len(asked & _words(text)) / max(len(asked), 1) for text in texts]


# The one registry of rerankers: a name to what makes one.
RERANKERS: dict[str, Callable[[], Reranker]] = {OverlapReranker.name: OverlapReranker}
