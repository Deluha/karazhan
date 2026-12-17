"""Attumen's lexical search: the tokenizer of the full-text index, and later the query building."""

# Provisional until Phase 7 sweeps it (ROADMAP.md, Phase 6). Migration 0004 spells the same text,
# and a test pins the two together: a change of it ships as a migration that rebuilds the index.
TOKENIZER = "porter unicode61 remove_diacritics 2"


def tokenizer_fingerprint() -> dict[str, object]:
    """What decides how the index reads text, for the fingerprint."""
    return {"tokenize": TOKENIZER}
