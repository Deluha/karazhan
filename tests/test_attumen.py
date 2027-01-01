"""Attumen's full-text index and search: the index kept in step with the passages, the tokenizer,
the query built from a person's words, and the ranking."""

import ast
import dataclasses
import json
import random
import re
import sqlite3  # noqa: TID251 - reads and writes the index the API does not return
import time
from collections.abc import Iterator, Sequence
from contextlib import closing
from importlib import resources
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from karazhan import (
    KarazhanError,
    SearchResult,
    SearchResults,
    SourceNotFoundError,
    Tower,
    TowerNeedsMigrationError,
    _attumen,
    _moroes,
)
from karazhan._parsers import PARSERS
from tests._documents import AWS
from tests._git import commit, git, write_files
from tests._towers import old_tower

SECTIONS = "# Guide\n\n## Alpha\n\nalpha text\n\n## Beta\n\nbeta text\n"
OTHER = "# Other\n\nunrelated words\n"
Row = tuple[object, ...]


@pytest.fixture
def tower(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Tower]:
    monkeypatch.setenv("KARAZHAN_JOURNAL_MODE", "delete")
    with Tower.create(tmp_path / "tower") as opened:
        yield opened


def rows(tower: Tower, sql: str, *values: object) -> list[Row]:
    with closing(sqlite3.connect(tower.path)) as raw:
        return raw.execute(sql, values).fetchall()


def indexed(tower: Tower) -> list[Row]:
    return rows(
        tower, "SELECT rowid, text, heading_path, title, path FROM passages_fts ORDER BY rowid"
    )


def stored(tower: Tower) -> list[Row]:
    """What the index must hold: each passage with the title and path of its document."""
    return rows(
        tower,
        "SELECT p.id, p.text, p.heading_path, d.title, d.path FROM passages p"
        " JOIN documents d ON d.id = p.document_id ORDER BY p.id",
    )


def found(tower: Tower, query: str) -> list[str]:
    """The paths of the documents with a passage the index finds for an FTS5 query."""
    return [
        str(row[0])
        for row in rows(
            tower,
            "SELECT DISTINCT d.path FROM passages_fts f JOIN passages p ON p.id = f.rowid"
            " JOIN documents d ON d.id = p.document_id WHERE passages_fts MATCH ? ORDER BY d.path",
            query,
        )
    ]


def add_source(tower: Tower, tmp_path: Path, files: dict[str, str]) -> Path:
    root = tmp_path / "docs"
    root.mkdir(exist_ok=True)
    write_files(root, files)
    tower.add_source(root, name="docs")
    return root


def test_the_tokenizer_of_the_migration_is_the_one_the_fingerprint_records() -> None:
    sql = (resources.files("karazhan") / "_migrations" / "0004_search_index.sql").read_text("utf-8")

    assert re.findall(r"tokenize = '([^']*)'", sql) == [_attumen.TOKENIZER]
    assert _attumen.tokenizer_fingerprint() == {"tokenize": _attumen.TOKENIZER}


def test_a_new_tower_has_an_index_that_finds_nothing(tower: Tower) -> None:
    assert indexed(tower) == []
    assert rows(tower, "SELECT count(*) FROM passages_fts WHERE passages_fts MATCH 'a*'") == [(0,)]


def test_an_added_document_is_indexed_with_its_title_heading_path_and_file_path(
    tower: Tower, tmp_path: Path
) -> None:
    add_source(tower, tmp_path, {"guides/a.md": SECTIONS, "b.md": OTHER})

    tower.sync()

    assert indexed(tower) == stored(tower)
    assert len(indexed(tower)) > 2
    assert found(tower, "text: alpha") == ["guides/a.md"]
    assert found(tower, "heading_path: alpha") == ["guides/a.md"]
    assert found(tower, "title: other") == ["b.md"]
    assert found(tower, "path: guides") == ["guides/a.md"]


def test_the_index_stems_and_ignores_diacritics_and_case(tower: Tower, tmp_path: Path) -> None:
    add_source(tower, tmp_path, {"a.md": "# Café\n\nThe Resumés were running quickly.\n"})

    tower.sync()

    assert found(tower, "cafe") == found(tower, "RESUME") == found(tower, "run") == ["a.md"]


def test_a_changed_document_replaces_its_terms_and_leaves_the_others(
    tower: Tower, tmp_path: Path
) -> None:
    root = add_source(tower, tmp_path, {"a.md": SECTIONS, "b.md": OTHER})
    tower.sync()
    before = {row[0]: row for row in indexed(tower)}

    write_files(root, {"a.md": SECTIONS.replace("beta text", "gamma words")})
    tower.sync()

    assert indexed(tower) == stored(tower)
    assert found(tower, "gamma") == ["a.md"]
    assert found(tower, '"beta text"') == []
    assert found(tower, "alpha") == ["a.md"]
    assert [row for row in indexed(tower) if row[4] == "b.md"] == [
        before[row[0]] for row in indexed(tower) if row[4] == "b.md"
    ]


def test_a_renamed_document_is_found_under_its_new_path_only(tower: Tower, tmp_path: Path) -> None:
    root = add_source(tower, tmp_path, {"a.md": SECTIONS, "b.md": OTHER})
    tower.sync()
    (root / "moved").mkdir()
    (root / "a.md").rename(root / "moved" / "renamed.md")

    tower.sync()

    assert indexed(tower) == stored(tower)
    assert found(tower, "path: moved") == ["moved/renamed.md"]
    assert found(tower, "path: a") == []


def test_a_new_title_or_path_reaches_the_passages_of_that_document_alone(
    tower: Tower, tmp_path: Path
) -> None:
    add_source(tower, tmp_path, {"a.md": SECTIONS, "b.md": OTHER})
    tower.sync()

    with closing(sqlite3.connect(tower.path)) as raw:
        raw.execute("UPDATE documents SET title = 'Retitled' WHERE path = 'a.md'")
        raw.commit()
        assert indexed(tower) == stored(tower)
        raw.execute("UPDATE documents SET path = 'renamed.md' WHERE path = 'a.md'")
        raw.commit()

    assert indexed(tower) == stored(tower)
    assert {row[3:] for row in indexed(tower)} == {
        ("Retitled", "renamed.md"),
        ("Other", "b.md"),
    }


def test_a_removed_document_leaves_the_index(tower: Tower, tmp_path: Path) -> None:
    root = add_source(tower, tmp_path, {"a.md": SECTIONS, "b.md": OTHER})
    tower.sync()

    (root / "a.md").unlink()
    tower.sync()

    assert indexed(tower) == stored(tower)
    assert found(tower, "alpha OR beta OR guide") == []
    assert found(tower, "other") == ["b.md"]


def test_a_removed_source_takes_its_passages_out_of_the_index(tower: Tower, tmp_path: Path) -> None:
    add_source(tower, tmp_path, {"a.md": SECTIONS})
    other = tmp_path / "second"
    other.mkdir()
    write_files(other, {"b.md": OTHER})
    tower.add_source(other, name="second")
    tower.sync()

    tower.remove_source("docs")

    assert indexed(tower) == stored(tower)
    assert found(tower, "alpha") == []
    assert found(tower, "other") == ["b.md"]
    assert rows(tower, "SELECT count(*) FROM passages_fts_content") == [(1,)]


@pytest.mark.parametrize("selection", ["source", "path", "text"])
def test_a_purge_takes_what_it_removes_out_of_the_index(
    tower: Tower, tmp_path: Path, selection: str
) -> None:
    add_source(tower, tmp_path, {"a.md": SECTIONS, "b.txt": "# Other\n\nunrelated words\n"})
    tower.sync()

    if selection == "source":
        tower.purge(source="docs")
    elif selection == "path":
        tower.purge(path="a.md")
    else:
        tower.purge(text="alpha text")

    assert indexed(tower) == stored(tower)
    assert found(tower, "alpha") == []
    if selection != "source":
        assert found(tower, "unrelated") == ["b.txt"]


def test_the_index_holds_the_redacted_text_not_the_secret(tower: Tower, tmp_path: Path) -> None:
    add_source(tower, tmp_path, {"a.md": f"# Notes\n\nThe key is {AWS} for now.\n"})

    tower.sync()

    assert indexed(tower) == stored(tower)
    assert found(tower, f'"{AWS}"') == []
    assert found(tower, "REDACTED") == ["a.md"]
    assert found(tower, '"aws-access-token"') == ["a.md"]
    assert AWS.encode() not in tower.path.read_bytes()


def test_the_description_in_markdown_front_matter_is_found_and_cited_by_its_lines(
    tower: Tower, tmp_path: Path
) -> None:
    text = "---\ntitle: Rollout\ndescription: how the zeppelin is moored\n---\n# Steps\n\nDo it.\n"
    add_source(tower, tmp_path, {"a.md": text})
    tower.sync()

    [hit] = tower.search("zeppelin")

    assert hit.citation == "docs/a.md:1-4"
    assert hit.title == "Rollout"
    assert hit.text == "---\ntitle: Rollout\ndescription: how the zeppelin is moored\n---"


def test_a_secret_in_markdown_front_matter_is_redacted(tower: Tower, tmp_path: Path) -> None:
    add_source(tower, tmp_path, {"a.md": f"---\ndescription: the key is {AWS} for now\n---\n"})

    tower.sync()

    [hit] = tower.search("REDACTED")
    assert AWS not in hit.text
    assert hit.citation == "docs/a.md:1-3"
    assert AWS.encode() not in tower.path.read_bytes()


def test_a_sync_records_the_tokenizer_it_indexed_with(tower: Tower, tmp_path: Path) -> None:
    add_source(tower, tmp_path, {"a.md": SECTIONS})
    assert tower.status().fingerprint["tokenizer"] is None

    tower.sync()

    assert tower.status().fingerprint["tokenizer"] == {"tokenize": _attumen.TOKENIZER}
    assert tower.status().stale_documents == 0


def ask(tower: Tower, query: str, limit: int = 10, **filters: Any) -> list[SearchResult]:
    return list(tower.search(query, limit=limit, mode="lexical", **filters))


def named(hits: Sequence[SearchResult | _moroes.Hit]) -> list[str]:
    """The path of each hit's document, in the order of the hits."""
    return [hit.path for hit in hits]


def attumen(tower: Tower, query: str, limit: int) -> list[str]:
    """The paths Attumen finds for ``limit``; a search asks it for more, which shaping cuts."""
    with tower._working("read") as connection:
        return named(_attumen.search(connection, query, limit, _moroes.Filters()))


def library(tower: Tower, tmp_path: Path, texts: dict[str, str]) -> None:
    """A source with one note per entry (a heading, then the text), synced.

    Each heading has its number, so no note is a near duplicate of another, and all headings have
    as many words, so equal texts still score equal.
    """
    files = {
        f"{name}.md": f"# Note {number}\n\n{text}\n"
        for number, (name, text) in enumerate(texts.items())
    }
    add_source(tower, tmp_path, files)
    tower.sync()


def test_a_phrase_is_text_between_a_pair_of_quotes() -> None:
    assert _attumen.build_terms('say "hello   big\nworld" now') == [
        '"say"',
        '"hello big world"',
        '"now"',
    ]


@pytest.mark.parametrize(
    ("query", "terms"),
    [
        ('"a b', ['"a"', '"b"']),
        ('a b"', ['"a"', '"b"']),
        ('"a" "b', ['"a"', '"b"']),
        ('x"y', ['"x"', '"y"']),
        ('"a "b" c"', ['"a"', '"b"', '"c"']),
    ],
)
def test_a_quote_with_no_partner_is_ignored(query: str, terms: list[str]) -> None:
    assert _attumen.build_terms(query) == terms


def test_a_word_that_ends_in_stars_is_a_prefix_on_what_comes_before_them() -> None:
    assert _attumen.build_terms("run* jump** a*b *c") == ['"run"*', '"jump"*', '"a*b"', '"*c"']
    assert _attumen.build_terms('"a*" b') == ['"a*"', '"b"']


@pytest.mark.parametrize(
    "query",
    ["", " \t\n", "*", "**", '""', '" "', "!!! --- ???", '"-" "+"', "\u0301", '" * "'],
)
def test_a_word_or_phrase_with_no_letter_or_digit_is_dropped(query: str) -> None:
    assert _attumen.build_terms(query) == []


def test_a_term_keeps_its_letters_digits_and_private_use_characters() -> None:
    assert _attumen.build_terms("é 4 \u0663 \ue000 ½ x-y") == [
        '"é"',
        '"4"',
        '"\u0663"',
        '"\ue000"',
        '"½"',
        '"x-y"',
    ]


def test_every_term_is_a_string_so_no_word_is_query_syntax() -> None:
    query = "a AND b OR NOT c NEAR(d e) title:f ^g -h (i) +j {k} text:l*"

    assert _attumen.build_terms(query) == [
        '"a"',
        '"AND"',
        '"b"',
        '"OR"',
        '"NOT"',
        '"c"',
        '"NEAR(d"',
        '"e)"',
        '"title:f"',
        '"^g"',
        '"-h"',
        '"(i)"',
        '"+j"',
        '"{k}"',
        '"text:l"*',
    ]


def test_a_repeated_term_is_kept_once_whatever_its_case_or_form() -> None:
    assert _attumen.build_terms('Foo foo "foo" FOO  "Foo"') == ['"Foo"']
    assert _attumen.build_terms("foo foo* FOO*") == ['"foo"', '"foo"*']
    assert _attumen.build_terms('"a b" "A  B" a b') == ['"a b"', '"a"', '"b"']


def test_only_the_first_32_words_are_used() -> None:
    words = [f"w{i}" for i in range(100)]

    terms = _attumen.build_terms(" ".join(words))

    assert _attumen.MAX_WORDS == 32
    assert terms == [f'"{word}"' for word in words[:32]]
    assert _attumen.build_terms(" ".join(["!!!", *words, "a"] * 2)) == terms


def phrase(count: int, start: int = 0) -> str:
    return " ".join(f"w{i}" for i in range(start, start + count))


def test_a_phrase_is_cut_after_its_last_word_within_the_limit() -> None:
    assert _attumen.build_terms(f'"{phrase(40)}"') == [f'"{phrase(32)}"']
    assert _attumen.build_terms(f'"{phrase(32)}"') == [f'"{phrase(32)}"']
    assert _attumen.build_terms(f'"{phrase(33)}" w99') == [f'"{phrase(32)}"']


def test_the_limit_is_shared_by_every_term_of_the_query() -> None:
    assert _attumen.build_terms(f'{phrase(20)} "{phrase(20, 100)}"') == [
        *(f'"w{i}"' for i in range(20)),
        f'"{phrase(12, 100)}"',
    ]
    assert _attumen.build_terms(f'"{phrase(32)}" more words') == [f'"{phrase(32)}"']
    assert _attumen.build_terms(f'{phrase(31)} "x y z"') == [
        *(f'"w{i}"' for i in range(31)),
        '"x"',
    ]


def test_a_repeated_term_costs_no_words() -> None:
    assert _attumen.build_terms(f"{phrase(31)} {phrase(31)} last more") == [
        *(f'"w{i}"' for i in range(31)),
        '"last"',
    ]


def test_a_word_counts_one_per_run_of_letters_and_digits() -> None:
    letters = "_".join("abcdefghijklmnopqrstuvwxyz0123456789")

    assert _attumen.build_terms(letters) == [
        '"' + "_".join("abcdefghijklmnopqrstuvwxyz012345") + '"'
    ]
    assert _attumen.build_terms(f"{phrase(30)} parse_config") == [
        *(f'"w{i}"' for i in range(30)),
        '"parse_config"',
    ]
    assert _attumen.build_terms(f"{phrase(31)} parse_config") == [
        *(f'"w{i}"' for i in range(31)),
        '"parse"',
    ]


def test_a_term_that_is_cut_loses_its_star_and_one_that_fits_keeps_it() -> None:
    assert _attumen.build_terms(f"{phrase(31)} ab_cd*") == [
        *(f'"w{i}"' for i in range(31)),
        '"ab"',
    ]
    assert _attumen.build_terms(f"{phrase(30)} ab_cd*") == [
        *(f'"w{i}"' for i in range(30)),
        '"ab_cd"*',
    ]
    assert _attumen.build_terms(f"{phrase(31)} ab*") == [
        *(f'"w{i}"' for i in range(31)),
        '"ab"*',
    ]
    assert _attumen.build_terms(f"{phrase(32)} ab*") == [f'"w{i}"' for i in range(32)]


def test_the_limit_counts_private_use_characters_and_ignores_the_rest() -> None:
    private = "\ue000\ue001"
    assert _attumen.build_terms(f"{phrase(31)} {private}-x") == [
        *(f'"w{i}"' for i in range(31)),
        f'"{private}"',
    ]


def test_a_term_cut_short_ends_the_query_even_when_it_repeats_an_earlier_one() -> None:
    # The cut term collapses into one already held, so it adds nothing, yet the terms after it go.
    assert _attumen.build_terms(f'{phrase(31)} "w0 more" baz') == [f'"w{i}"' for i in range(31)]
    assert _attumen.build_terms(f'{phrase(30)} ab "AB more words" baz') == [
        *(f'"w{i}"' for i in range(30)),
        '"ab"',
    ]
    # A repeated term that fits is no cut: what follows it is still read.
    assert _attumen.build_terms(f"{phrase(30)} w0 baz") == [
        *(f'"w{i}"' for i in range(30)),
        '"baz"',
    ]


def tokens_read_by_fts5(texts: Sequence[str]) -> int:
    """How many tokens the index's tokenizer reads from ``texts``, counted by SQLite itself."""
    with closing(sqlite3.connect(":memory:")) as raw:
        raw.execute(f"CREATE VIRTUAL TABLE t USING fts5(text, tokenize = '{_attumen.TOKENIZER}')")
        raw.execute("CREATE VIRTUAL TABLE v USING fts5vocab(t, 'instance')")
        raw.executemany("INSERT INTO t (text) VALUES (?)", [(text,) for text in texts])
        return int(raw.execute("SELECT count(*) FROM v").fetchone()[0])


def words_in(terms: Sequence[str]) -> int:
    """The tokens FTS5 reads from the text of the terms: what a query costs."""
    texts = []
    for term in terms:
        found = re.fullmatch(r'"(.*)"\*?', term, re.DOTALL)
        assert found
        texts.append(found.group(1))
    return tokens_read_by_fts5(texts)


def test_ascii_token_characters_are_the_letters_and_digits_as_the_tokenizer_reads_them() -> None:
    for code in range(128):
        character = chr(code)
        read = tokens_read_by_fts5([f"x{character}x"])
        assert (read == 1) == character.isalnum(), hex(code)
    assert [c for c in map(chr, range(128)) if c.isalnum()] == [
        *"0123456789",
        *"ABCDEFGHIJKLMNOPQRSTUVWXYZ",
        *"abcdefghijklmnopqrstuvwxyz",
    ]


def test_the_tokenizer_decides_which_other_characters_are_token_characters() -> None:
    mismatching = [chr(code) for code in range(0x19B0, 0x19BA)]  # letters to Python, not to SQLite

    assert _moroes.token_characters(_attumen.TOKENIZER, mismatching) == set()
    assert _moroes.token_characters(_attumen.TOKENIZER, ["é", "日", "\ue000", "٣", "\u19b0"]) == {
        "é",
        "日",
        "\ue000",
        "٣",
    }
    assert _moroes.token_characters(_attumen.TOKENIZER, []) == set()
    # Asked again, the answers come from what was kept and stay the same.
    assert _moroes.token_characters(_attumen.TOKENIZER, ["日", "\u19b0"]) == {"日"}


def test_the_cache_of_token_characters_starts_over_when_full(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_moroes, "TOKEN_CHARACTERS_LIMIT", 3)
    monkeypatch.setattr(_moroes, "_TOKEN_CHARACTERS", {})

    assert _moroes.token_characters(_attumen.TOKENIZER, "éèêë\u19b0日") == set("éèêë日")
    assert len(_moroes._TOKEN_CHARACTERS) == 6
    assert _moroes.token_characters(_attumen.TOKENIZER, "éñ") == set("éñ")
    assert len(_moroes._TOKEN_CHARACTERS) == 1  # only ñ was new: the rest was dropped, then asked
    assert _moroes.token_characters(_attumen.TOKENIZER, "éñ\u19b0") == set("éñ")


def test_a_cache_cleared_by_another_thread_between_two_reads_does_not_break_a_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Cleared(dict[tuple[str, str], bool]):
        """A cache that another thread empties right after it said it held a key."""

        def __contains__(self, key: object) -> bool:
            held = super().__contains__(key)
            self.clear()
            return held

    cache = Cleared()
    monkeypatch.setattr(_moroes, "_TOKEN_CHARACTERS", cache)
    assert _moroes.token_characters(_attumen.TOKENIZER, "é\u19b0") == {"é"}
    cache.update({(_attumen.TOKENIZER, "é"): True, (_attumen.TOKENIZER, "\u19b0"): False})

    assert _moroes.token_characters(_attumen.TOKENIZER, "é\u19b0") == {"é"}


def test_no_statement_of_the_store_updates_the_text_or_the_heading_of_a_passage() -> None:
    # The index's triggers fire on an insert and a delete of a passage, and on an update of the
    # columns the index holds only if a migration says so: an UPDATE of ``text`` or ``heading_path``
    # would leave the index with the old words. A change that needs one adds the trigger first.
    source = (resources.files("karazhan") / "_moroes.py").read_text(encoding="utf-8")
    statements = [
        node.value
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]
    assignments = [
        found.group(1)
        for statement in statements
        if (found := re.match(r"UPDATE passages SET (.*?)(?: WHERE |$)", statement, re.DOTALL))
    ]

    assert assignments  # the guard sees the statements it guards
    for assigned in assignments:
        columns = re.findall(r"(\w+) = ", assigned)
        assert columns
        assert not {"text", "heading_path"} & set(columns), assigned


def test_a_character_the_tokenizer_cannot_see_does_not_glue_words() -> None:
    glued = "the\u19b0of\u19b0" * 1000

    terms = _attumen.build_terms(glued)

    assert terms == ['"' + ("the\u19b0of\u19b0" * 16)[:-1] + '"']
    assert words_in(terms) == _attumen.MAX_WORDS
    assert words_in([f'"{glued}"']) == 2000  # what the term would have cost


def test_a_combining_mark_never_makes_the_count_fall_below_what_fts5_reads() -> None:
    # FTS5 folds U+0301 away alone and joins it to its word, so "e\u0301x" is one token to it and
    # two words here: the count errs high, never low.
    assert _attumen.build_terms("e\u0301x") == ['"e\u0301x"']
    assert _attumen.build_terms("\u0301") == []
    assert _attumen.build_terms(f"{phrase(31)} e\u0301x y") == [
        *(f'"w{i}"' for i in range(31)),
        '"e"',
    ]
    for text in [
        "e\u0301x",
        "\u0301",
        "a \u0301 b",
        "e\u0301\u0301",
        "x\u0301 y\u0301",
        "1\u0301\u20dd2",
    ]:
        for before in (0, 1, 30, 31, 32):
            terms = _attumen.build_terms(f'{phrase(before)} "{text}" tail')
            assert words_in(terms) <= _attumen.MAX_WORDS, (text, before)


def test_a_query_of_thousands_of_different_characters_is_built_fast(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_moroes, "_TOKEN_CHARACTERS", {})
    query = " ".join(chr(code) for code in range(0x4E00, 0x4E00 + 8000))  # 16,000 characters

    started = time.perf_counter()
    terms = _attumen.build_terms(query)

    # About 0.02 s here, 0.1 s under coverage on a busy machine.
    assert time.perf_counter() - started < 0.25
    assert len(terms) == _attumen.MAX_WORDS


@pytest.mark.parametrize("separator", ["\x00", chr(0xD800), chr(0xDFFF)])
def test_a_nul_or_a_lone_surrogate_is_read_as_a_space(separator: str) -> None:
    assert _attumen.build_terms(f"a{separator}b") == ['"a"', '"b"']
    assert _attumen.build_terms(f'"a{separator}b"') == ['"a b"']
    assert _attumen.build_terms(separator * 3) == []


def test_a_question_with_no_term_finds_nothing_and_is_no_error(
    tower: Tower, tmp_path: Path
) -> None:
    library(tower, tmp_path, {"a": "alpha"})

    assert [ask(tower, query) for query in ("", "   ", "!!!", '"', "*")] == [[]] * 5


def test_the_hits_come_best_first_with_the_negated_bm25_as_the_score(
    tower: Tower, tmp_path: Path
) -> None:
    library(
        tower,
        tmp_path,
        {"once": "alpha filler filler filler", "often": "alpha alpha alpha", "none": "beta"},
    )

    hits = ask(tower, "alpha")

    assert named(hits) == ["often.md", "once.md"]
    assert hits[0].score > hits[1].score > 0
    [(rank,)] = rows(
        tower,
        "SELECT bm25(passages_fts, 1.0, 2.0, 2.0, 1.0) FROM passages_fts"
        " WHERE passages_fts MATCH 'alpha' AND rowid = (SELECT id FROM passages WHERE text LIKE ?)",
        "%alpha alpha alpha%",
    )
    assert isinstance(rank, float)
    assert hits[0].score == -rank


def test_the_weights_of_the_columns_are_text_heading_path_title_path_in_that_order(
    tower: Tower, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_source(
        tower,
        tmp_path,
        {
            "text.txt": "zebra\n",
            "heading.md": "# Note\n\n## zebra\n\nfiller words\n",
            "title.txt": "filler\n",
            "zebra.txt": "filler\n",
        },
    )
    tower.sync()
    with closing(sqlite3.connect(tower.path)) as raw:
        raw.execute("UPDATE documents SET title = 'zebra' WHERE path = 'title.txt'")
        raw.commit()
    assert _attumen.COLUMN_WEIGHTS == (1.0, 2.0, 2.0, 1.0)

    tops = []
    for weights in [
        (1.0, 0.0, 0.0, 0.0),
        (0.0, 1.0, 0.0, 0.0),
        (0.0, 0.0, 1.0, 0.0),
        (0.0, 0.0, 0.0, 1.0),
    ]:
        monkeypatch.setattr(_attumen, "COLUMN_WEIGHTS", weights)  # one column counts at a time
        tops.append(named(ask(tower, "zebra"))[0])

    assert tops[0] in ("text.txt", "heading.md")  # the heading's own passage holds the word too
    assert tops[1:] == ["heading.md", "title.txt", "zebra.txt"]


def test_equal_scores_keep_the_order_of_the_passages(tower: Tower, tmp_path: Path) -> None:
    library(tower, tmp_path, dict.fromkeys(("c", "a", "b"), "alpha"))

    hits = ask(tower, "alpha")

    ids = {
        str(path): int(str(id_))
        for path, id_ in rows(
            tower, "SELECT d.path, p.id FROM passages p JOIN documents d ON d.id = p.document_id"
        )
    }
    assert len({hit.score for hit in hits}) == 1
    assert [ids[hit.path] for hit in hits] == sorted(ids.values())


def test_a_question_whose_words_are_not_all_in_one_passage_still_finds_passages(
    tower: Tower, tmp_path: Path
) -> None:
    library(
        tower,
        tmp_path,
        {"one": "alpha beta", "two": "beta gamma", "both": "alpha gamma", "other": "delta"},
    )

    hits = named(ask(tower, "alpha gamma"))

    assert hits[0] == "both.md"
    assert sorted(hits[1:]) == ["one.md", "two.md"]


def test_the_passages_with_every_term_come_first_even_when_others_rank_higher(
    tower: Tower, tmp_path: Path
) -> None:
    library(
        tower,
        tmp_path,
        {"both": "alpha gamma " + "filler " * 100}
        | {f"often{i}": "alpha " * (12 + i) for i in range(3)}
        | {f"f{i}": "short" for i in range(10)},
    )
    with tower._working("read") as connection:
        by_any = _moroes.search(
            connection, '"alpha" OR "gamma"', 10, _attumen.COLUMN_WEIGHTS, _moroes.Filters()
        )

    assert named(by_any)[-1] == "both.md"  # any term alone ranks it last
    assert named(ask(tower, "alpha gamma", 10)) == [
        "both.md",
        "often2.md",
        "often1.md",
        "often0.md",
    ]
    assert named(ask(tower, "alpha gamma", 3)) == ["both.md", "often2.md", "often1.md"]


def test_the_passages_with_any_term_fill_only_what_every_term_leaves_of_the_limit(
    tower: Tower, tmp_path: Path
) -> None:
    library(
        tower,
        tmp_path,
        {
            "both1": "alpha gamma",
            "both2": "alpha gamma gamma",
            "alpha1": "alpha",
            "alpha2": "alpha alpha",
            "gamma1": "gamma",
        }
        | {f"x{i}": "unrelated" for i in range(5)},
    )

    full = named(ask(tower, "alpha gamma"))

    assert sorted(full[:2]) == ["both1.md", "both2.md"]
    assert sorted(full[2:]) == ["alpha1.md", "alpha2.md", "gamma1.md"]
    # Whatever depth a search asks for, its first results are the same.
    for limit in (1, 2, 3, 4, 5):
        assert attumen(tower, "alpha gamma", limit) == full[:limit]
        assert named(ask(tower, "alpha gamma", limit)) == full[:limit]
    assert len(ask(tower, "alpha gamma", 20)) == 5


def test_no_fallback_is_searched_when_every_term_fills_the_limit(
    tower: Tower, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    library(tower, tmp_path, {"a": "alpha gamma", "b": "alpha gamma", "c": "alpha"})

    def fail(*arguments: object) -> int:
        raise AssertionError("the fallback ran")

    monkeypatch.setattr(_moroes, "term_passages", fail)

    assert len(attumen(tower, "alpha gamma", 2)) == 2
    assert len(attumen(tower, "alpha gamma", 1)) == 1


def test_both_tiers_of_a_search_read_one_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KARAZHAN_JOURNAL_MODE", "wal")  # a reader there does not stop a writer
    monkeypatch.setattr(_moroes, "BUSY_TIMEOUT_SECONDS", 0.1)  # the sync's checkpoint waits for it
    with Tower.create(tmp_path / "tower") as tower:
        library(tower, tmp_path, {"a": "alpha beta", "z": "unrelated"})  # z: a is not the last id
        real, calls = _moroes.search, list[list[_moroes.Hit]]()

        def search_then_rewrite(*arguments: Any) -> list[_moroes.Hit]:
            hits = real(*arguments)
            calls.append(hits)
            if len(calls) == 1:  # a sync of another process commits between the two tiers
                (tmp_path / "docs" / "a.md").write_text("# Note 0\n\nalpha beta gamma delta\n")
                with Tower.open(tmp_path / "tower") as other:
                    other.sync()
            return hits

        monkeypatch.setattr(_moroes, "search", search_then_rewrite)

        results = ask(tower, "alpha beta")

        assert len(calls) == 2  # the any-term tier ran, after the rewrite was committed
        assert [r.text for r in results] == ["# Note 0\n\nalpha beta"]  # the old passage, once
        assert [r.text for r in ask(tower, "alpha beta")] == ["# Note 0\n\nalpha beta gamma delta"]


def test_a_phrase_and_a_prefix_are_honoured_when_typed(tower: Tower, tmp_path: Path) -> None:
    library(tower, tmp_path, {"d1": "red apple pie", "d2": "apple red", "d3": "antelope"})

    assert named(ask(tower, '"red apple"')) == ["d1.md"]
    assert sorted(named(ask(tower, "red apple"))) == ["d1.md", "d2.md"]
    assert named(ask(tower, "ant*")) == ["d3.md"]
    assert named(ask(tower, "an*")) == ["d3.md"]
    assert named(ask(tower, "ant")) == []


def test_no_word_of_a_question_is_query_syntax(tower: Tower, tmp_path: Path) -> None:
    library(tower, tmp_path, {"other": "unrelated words", "alpha": "alpha beta"})

    assert named(ask(tower, "title:note")) == []  # the column filter would find both
    assert named(ask(tower, "alpha NOT beta")) == ["alpha.md"]  # an operator finds none
    assert named(ask(tower, "NOT")) == []
    assert named(ask(tower, 'alpha " beta')) == ["alpha.md"]
    assert named(ask(tower, "^alpha ( beta ) +gamma -delta")) == ["alpha.md"]


def test_a_term_found_in_more_than_half_the_passages_is_left_out_of_the_fallback(
    tower: Tower, tmp_path: Path
) -> None:
    library(
        tower,
        tmp_path,
        {"both": "common rareword", "rare": "rareword", "x": "unrelated", "y": "unrelated"}
        | {f"c{i}": "common" for i in range(3)},
    )

    # "common" is in 4 of 7 passages: the first search needs it, the fallback does not
    assert named(ask(tower, "common rareword")) == ["both.md", "rare.md"]
    assert sorted(named(ask(tower, "common"))) == ["both.md", "c0.md", "c1.md", "c2.md"]


def test_a_term_in_exactly_half_the_passages_is_still_used(tower: Tower, tmp_path: Path) -> None:
    library(
        tower,
        tmp_path,
        {"both": "half rareword", "half": "half", "x": "unrelated", "y": "unrelated"},
    )

    assert named(ask(tower, "half rareword")) == ["both.md", "half.md"]


def test_every_term_that_is_common_is_kept(tower: Tower, tmp_path: Path) -> None:
    library(
        tower,
        tmp_path,
        {f"b{i}": "common also" for i in range(4)} | {"c": "common", "a": "also", "x": "unrelated"},
    )

    hits = named(ask(tower, "common also"))

    assert sorted(hits[:4]) == ["b0.md", "b1.md", "b2.md", "b3.md"]
    assert sorted(hits[4:]) == ["a.md", "c.md"]


# "the" is in two of seven passages, so only the stop word rule can leave it out of the second step.
OTTERS = {"both": "the otter", "swim": "otter otter otter", "cat": "the cat"} | {
    f"x{i}": "unrelated" for i in range(4)
}


@pytest.mark.parametrize("query", ["the otter", "THE otter", '"the" otter', "(the), otter"])
def test_a_stop_word_counts_for_every_term_and_not_for_any_term(
    tower: Tower, tmp_path: Path, query: str
) -> None:
    library(tower, tmp_path, OTTERS)

    # every term first, although "swim" says "otter" more often; "cat" shares only the stop word
    assert named(ask(tower, query)) == ["both.md", "swim.md"]


@pytest.mark.parametrize("query", ["the* otter", '"the cat" otter'])
def test_a_prefix_or_a_phrase_of_several_words_is_no_stop_word(
    tower: Tower, tmp_path: Path, query: str
) -> None:
    library(tower, tmp_path, OTTERS)

    assert "cat.md" in named(ask(tower, query))


def test_a_question_of_stop_words_alone_keeps_them(tower: Tower, tmp_path: Path) -> None:
    library(tower, tmp_path, {"a": "the cat", "b": "of mice"} | {f"x{i}": "x" for i in range(4)})

    assert sorted(named(ask(tower, "the of"))) == ["a.md", "b.md"]


def test_a_stop_word_does_not_come_back_when_every_other_term_is_common(
    tower: Tower, tmp_path: Path
) -> None:
    library(
        tower,
        tmp_path,
        {f"c{i}": "common" for i in range(4)} | {"cat": "the cat", "x": "unrelated"},
    )

    assert sorted(named(ask(tower, "the common"))) == ["c0.md", "c1.md", "c2.md", "c3.md"]


def test_a_stop_word_that_is_left_out_is_not_counted(
    tower: Tower, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    library(tower, tmp_path, OTTERS)
    real, counted = _moroes.term_passages, list[str]()

    def count(connection: _moroes.Connection, term: str) -> int:
        counted.append(term)
        return real(connection, term)

    monkeypatch.setattr(_moroes, "term_passages", count)

    ask(tower, "how is the otter")

    assert counted == ['"otter"']


def test_the_one_term_left_fills_the_rest_without_repeating_a_passage(
    tower: Tower, tmp_path: Path
) -> None:
    library(
        tower,
        tmp_path,
        {"both": "the otter " + "filler " * 100}
        | {f"often{i}": "otter " * (12 + i) for i in range(3)}
        | {f"x{i}": "unrelated" for i in range(6)},
    )
    everything = ["both.md", "often2.md", "often1.md", "often0.md"]

    for limit in (1, 2, 3, 4, 10):
        assert attumen(tower, "the otter", limit) == everything[:limit]
        assert named(ask(tower, "the otter", limit)) == everything[:limit]


# Inputs that shaped the query builder: quotes, stars, the words of FTS5's syntax, NUL, lone
# surrogates, and text that is not a word at all. Hypothesis mixes them with all of Unicode.
SPECIAL = st.sampled_from(
    [
        *"\"'* ()^+-:{}\n\x00\u0301\u200b\U0010ffff",
        *("**", "AND", "OR", "NOT", "NEAR", "title:", "path", "alpha"),
        chr(0xD800),
        chr(0xDFFF),
    ]
)
# Characters that Python's Unicode tables and SQLite's older ones class differently (U+19B0 to
# U+19B9 are letters to one and separators to the other), among words and quotes.
MISMATCHES = st.text(
    alphabet=st.one_of(
        st.characters(),
        st.sampled_from([*map(chr, range(0x19B0, 0x19BA)), *'\u0301\u20dd "ab1_*']),
    ),
    max_size=300,
)
# Words with such a character between them: more than the cap if they are read apart, one if glued.
GLUED = st.tuples(
    st.lists(
        st.tuples(
            st.sampled_from(["a", "bc", "日", "é"]),
            st.one_of(st.sampled_from([*map(chr, range(0x19B0, 0x19BA)), " "]), st.characters()),
        ),
        min_size=30,
        max_size=80,
    ),
    st.sampled_from(["", '"']),
).map(lambda made: made[1] + "".join(word + gap for word, gap in made[0]) + made[1])
QUESTIONS = st.one_of(
    st.text(),
    st.text(alphabet=st.characters(exclude_categories=[])),  # surrogates too
    MISMATCHES,
    GLUED,
    st.lists(SPECIAL, max_size=40).map("".join),
)


@pytest.fixture(scope="module")
def small_tower(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Tower]:
    root = tmp_path_factory.mktemp("small")
    write_files(
        root,
        {
            "a.md": "# Alpha\n\nalpha beta AND NOT gamma\n\n## Title\n\npath title: alpha\n",
            "b.txt": 'unrelated words with "quotes" and stars * ** and (parentheses)\n',
        },
    )
    with Tower.create(root / "tower") as opened:
        opened.add_source(root, name="docs")
        opened.sync()
        yield opened


@given(QUESTIONS, st.integers(min_value=1, max_value=20))
def test_no_input_breaks_the_query_or_the_search(
    small_tower: Tower, query: str, limit: int
) -> None:
    hits = ask(small_tower, query, limit)

    assert isinstance(hits, list)
    assert len(hits) <= limit
    assert len({(hit.path, hit.start_line, hit.end_line) for hit in hits}) == len(hits)
    terms = _attumen.build_terms(query)
    assert words_in(terms) <= _attumen.MAX_WORDS
    assert all(re.fullmatch(r'"[^"]*"\*?', term, re.DOTALL) for term in terms)


@given(st.sampled_from(["beta", "unrelated", "quotes"]), QUESTIONS)
def test_a_word_that_is_in_the_tower_is_found_whatever_noise_follows_it(
    small_tower: Tower, word: str, noise: str
) -> None:
    assert ask(small_tower, f"{word} {noise}")


@pytest.mark.parametrize(
    "query",
    [
        '"' * 100_000,
        "*" * 100_000,
        "a" * 1_000_000,
        "a" * 1_000_000 + "*",
        "!" * 1_000_000,
        '"' + "a " * 100_000,
        " ".join(["ab"] * 10_000),
        " ".join(f"w{i}" for i in range(10_000)),
        "AND " * 100_000,
        '"' + "alpha beta " * 50_000 + '"',
        "alpha_" * 100_000,
        "the\u19b0of\u19b0" * 1000,
        '"' + "the\u19b0of\u19b0" * 1000 + '"',
    ],
    ids=[
        "quotes",
        "stars",
        "one-megabyte-word",
        "one-megabyte-prefix",
        "one-megabyte-of-symbols",
        "open-quote",
        "repeated-words",
        "many-words",
        "operators",
        "long-phrase",
        "long-word-of-runs",
        "glued-by-separators-python-misreads",
        "phrase-glued-by-separators-python-misreads",
    ],
)
def test_adversarial_input_is_searched_in_well_under_a_second(
    tower: Tower, tmp_path: Path, query: str
) -> None:
    library(tower, tmp_path, {"a": "alpha beta", "b": "gamma", "c": "the of"})

    started = time.perf_counter()
    hits = ask(tower, query)

    assert time.perf_counter() - started < 2  # about 0.1 s here
    assert isinstance(hits, list)


def result(**changes: object) -> SearchResult:
    fields: dict[str, object] = {
        "source": "docs",
        "path": "guides/a.md",
        "title": "Guide",
        "heading_path": ("Guide", "Alpha"),
        "start_line": 3,
        "end_line": 7,
        "text": "alpha text",
        "snippet": "alpha...",
        "score": 1.5,
        "content_hash": "abc",
        "synced_at": "2026-01-02T03:04:05Z",
        "revision": None,
        "revision_dirty": None,
    }
    return SearchResult(**{**fields, **changes})  # type: ignore[arg-type]


def test_a_citation_is_the_source_the_path_and_the_line_or_the_range_of_lines() -> None:
    assert result(start_line=3, end_line=7).citation == "docs/guides/a.md:3-7"
    assert result(start_line=3, end_line=4).citation == "docs/guides/a.md:3-4"
    assert result(start_line=3, end_line=3).citation == "docs/guides/a.md:3"


def test_a_result_holds_the_fields_of_its_passage_its_document_and_its_source(
    tower: Tower, tmp_path: Path
) -> None:
    add_source(tower, tmp_path, {"guides/a.md": SECTIONS, "b.md": OTHER})
    tower.sync()

    [found] = ask(tower, "beta")

    [(passage_id, text, start, end, hash_, synced)] = rows(
        tower,
        "SELECT p.id, p.text, p.start_line, p.end_line, d.content_hash, d.synced_at"
        " FROM passages p JOIN documents d ON d.id = p.document_id"
        " WHERE d.path = 'guides/a.md' AND p.heading_path LIKE '%Beta%'",
    )
    assert passage_id
    assert found.source == "docs"
    assert found.path == "guides/a.md"
    assert found.title == "Guide"
    assert found.heading_path == ("Guide", "Beta")
    assert (found.start_line, found.end_line) == (start, end)
    assert found.start_line < found.end_line
    assert found.text == text == "## Beta\n\nbeta text"
    assert found.snippet == text
    assert found.score > 0
    assert found.content_hash == hash_
    assert found.synced_at == synced
    assert (found.revision, found.revision_dirty) == (None, None)
    assert found.citation == f"docs/guides/a.md:{start}-{end}"
    assert dataclasses.is_dataclass(found)
    assert [f.name for f in dataclasses.fields(found)] == [
        "source",
        "path",
        "title",
        "heading_path",
        "start_line",
        "end_line",
        "text",
        "snippet",
        "score",
        "content_hash",
        "synced_at",
        "revision",
        "revision_dirty",
        "duplicates",
    ]
    assert found.duplicates == ()
    with pytest.raises(dataclasses.FrozenInstanceError):
        found.score = 0.0  # type: ignore[misc]


def test_a_passage_of_one_line_is_cited_by_that_line(tower: Tower, tmp_path: Path) -> None:
    add_source(tower, tmp_path, {"one.txt": "just a line\n"})
    tower.sync()

    [found] = ask(tower, "line")

    assert (found.start_line, found.end_line) == (1, 1)
    assert found.citation == "docs/one.txt:1"
    assert found.heading_path == ()


def test_a_heading_path_with_quotes_and_unicode_is_decoded(tower: Tower, tmp_path: Path) -> None:
    add_source(tower, tmp_path, {"a.md": '# Café "Ünï"\n\n## 日本語 \\ x\n\nzebra\n'})
    tower.sync()

    [found] = ask(tower, "zebra")

    assert found.heading_path == ('Café "Ünï"', "日本語 \\ x")


def test_a_git_source_gives_its_commit_and_whether_it_was_dirty_and_a_folder_gives_none(
    tower: Tower, tmp_path: Path
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    commit(repo, {"r.md": "# Repo\n\nzebra\n"}, "first")
    head = git(repo, "rev-parse", "HEAD").strip()
    tower.add_source(repo, name="repo")
    add_source(tower, tmp_path, {"d.md": "# Dir\n\nzebra\n"})
    tower.sync()

    by_source = {r.source: r for r in ask(tower, "zebra")}
    write_files(repo, {"r.md": "# Repo\n\nzebra again\n"})
    tower.sync()
    dirty = {r.source: r for r in ask(tower, "zebra")}

    assert by_source["repo"].revision == dirty["repo"].revision == head
    assert by_source["repo"].revision_dirty is False
    assert dirty["repo"].revision_dirty is True
    assert (by_source["docs"].revision, by_source["docs"].revision_dirty) == (None, None)
    assert (dirty["docs"].revision, dirty["docs"].revision_dirty) == (None, None)


def test_the_snippet_is_the_text_around_the_match_cut_with_dots_and_no_markers(
    tower: Tower, tmp_path: Path
) -> None:
    long_text = (
        " ".join(f"before{i}" for i in range(40))
        + " zebra "
        + " ".join(f"after{i}" for i in range(40))
    )
    add_source(tower, tmp_path, {"a.txt": long_text + "\n", "b.txt": "zebra\n"})
    tower.sync()

    found = {r.path: r for r in ask(tower, "zebra")}
    cut, short = found["a.txt"], found["b.txt"]

    assert short.snippet == short.text == "zebra"
    assert cut.text == long_text
    assert cut.snippet.startswith("...")
    assert cut.snippet.endswith("...")
    assert "zebra" in cut.snippet
    assert not set("<>[]") & set(cut.snippet)
    assert 20 <= len(cut.snippet.split()) <= 26


# A line with its match at the end, of so many characters.
def ends_in_zebra(characters: int, word: str = "word ") -> str:
    return (word * characters)[: characters - 6] + " zebra"


# Of 5,000 characters, but more bytes; and a NUL, after the 8 KiB that tell a binary file, which
# ends SQLite's count of characters early.
ACCENTED = ends_in_zebra(5_000, "wörd ")
WITH_NUL = "word\n" * 2_000 + "\n# \x00 " + ends_in_zebra(6_000)


@pytest.mark.parametrize(
    ("text", "around_the_match"),
    [
        (ends_in_zebra(5_000), True),
        (ends_in_zebra(5_001), False),
        (ACCENTED, True),
        (WITH_NUL, False),
    ],
    ids=["5000-characters", "5001-characters", "accented", "nul"],
)
def test_a_passage_too_long_for_fts5s_snippet_is_shown_by_its_first_words(
    tower: Tower, tmp_path: Path, text: str, around_the_match: bool
) -> None:
    add_source(tower, tmp_path, {"a.txt": text + "\n"})
    tower.sync()

    [found] = ask(tower, "zebra")

    assert len(found.text) >= 5_000
    assert ("zebra" in found.snippet) is around_the_match
    if not around_the_match:
        words = found.text.split()[:24]
        assert found.snippet == " ".join(words) + "..."


def test_the_json_document_holds_the_query_and_each_result_with_its_citation(
    tower: Tower, tmp_path: Path
) -> None:
    add_source(tower, tmp_path, {"a.md": SECTIONS})
    tower.sync()
    found = tower.search("beta", mode="lexical")

    document = found.to_dict()

    [one] = found
    assert document == {
        "schema_version": 1,
        "query": "beta",
        "mode": "lexical",
        "reranker": None,
        "results": [
            {
                "citation": one.citation,
                "duplicates": [],
                "source": "docs",
                "path": "a.md",
                "title": "Guide",
                "heading_path": ["Guide", "Beta"],
                "start_line": one.start_line,
                "end_line": one.end_line,
                "score": one.score,
                "snippet": one.snippet,
                "text": one.text,
                "content_hash": one.content_hash,
                "synced_at": one.synced_at,
                "revision": None,
                "revision_dirty": None,
            }
        ],
        "omitted": [],
    }
    assert list(document["results"][0]) == [  # type: ignore[index]
        "citation",
        "duplicates",
        "source",
        "path",
        "title",
        "heading_path",
        "start_line",
        "end_line",
        "score",
        "snippet",
        "text",
        "content_hash",
        "synced_at",
        "revision",
        "revision_dirty",
    ]
    assert json.loads(json.dumps(document)) == document
    empty = tower.search("none", mode="lexical").to_dict()
    assert empty == {
        "schema_version": 1,
        "query": "none",
        "mode": "lexical",
        "reranker": None,
        "results": [],
        "omitted": [],
    }


FILES = {
    "guides/a.md": "# Guide\n\nzebra\n",
    "guides/deep/b.md": "# Deep\n\nzebra\n",
    "c.txt": "zebra\n",
    "d.rst": "Dee\n===\n\nzebra\n",
    "E.MD": "# Upper\n\nzebra\n",
}


@pytest.fixture
def two_sources(tower: Tower, tmp_path: Path) -> Tower:
    add_source(tower, tmp_path, FILES)
    other = tmp_path / "other"
    other.mkdir()
    write_files(other, {"guides/a.md": "# Other guide\n\nzebra\n", "z.md": "# Z\n\nzebra\n"})
    tower.add_source(other, name="other")
    tower.sync()
    return tower


def where(found: Sequence[SearchResult]) -> list[str]:
    return sorted(f.citation.rsplit(":", 1)[0] for f in found)


def test_without_a_filter_every_passage_is_a_candidate(two_sources: Tower) -> None:
    assert len(ask(two_sources, "zebra")) == 7
    assert len(ask(two_sources, "zebra", sources=[], paths=[], types=[])) == 7


def test_a_source_filter_keeps_the_passages_of_the_sources_named(two_sources: Tower) -> None:
    assert where(ask(two_sources, "zebra", sources=["other"])) == [
        "other/guides/a.md",
        "other/z.md",
    ]
    assert len(ask(two_sources, "zebra", sources=["docs"])) == 5
    assert len(ask(two_sources, "zebra", sources=["docs", "other"])) == 7
    assert len(ask(two_sources, "zebra", sources=["docs", "docs"])) == 5


def test_an_unknown_source_is_an_error_even_among_known_ones(two_sources: Tower) -> None:
    with pytest.raises(SourceNotFoundError, match="no source named 'nope'"):
        ask(two_sources, "zebra", sources=["docs", "nope"])
    with pytest.raises(SourceNotFoundError):
        ask(two_sources, "", sources=["nope"])
    with pytest.raises(SourceNotFoundError):
        ask(two_sources, "zebra", sources=["\udc80"])


def test_a_path_filter_is_an_fnmatch_glob_on_the_path_in_the_source(two_sources: Tower) -> None:
    assert where(ask(two_sources, "zebra", paths=["guides/*"])) == [
        "docs/guides/a.md",
        "docs/guides/deep/b.md",
        "other/guides/a.md",
    ]
    assert where(ask(two_sources, "zebra", paths=["*/b.md"])) == ["docs/guides/deep/b.md"]
    assert where(ask(two_sources, "zebra", paths=["c.t?t", "z.md"])) == ["docs/c.txt", "other/z.md"]
    assert where(ask(two_sources, "zebra", paths=["*.md"])) == [
        "docs/guides/a.md",
        "docs/guides/deep/b.md",
        "other/guides/a.md",
        "other/z.md",
    ]
    assert ask(two_sources, "zebra", paths=["nothing"]) == []


def test_a_path_glob_is_case_sensitive_and_a_path_has_no_leading_folder(
    two_sources: Tower,
) -> None:
    assert where(ask(two_sources, "zebra", paths=["e.md"])) == []
    assert where(ask(two_sources, "zebra", paths=["E.MD"])) == ["docs/E.MD"]
    assert where(ask(two_sources, "zebra", paths=["docs/*"])) == []


def test_a_glob_that_is_not_utf8_matches_nothing(two_sources: Tower) -> None:
    assert ask(two_sources, "zebra", paths=["\udc80"]) == []
    assert len(ask(two_sources, "zebra", paths=["\udc80", "z.md"])) == 1


def test_a_type_filter_is_the_name_of_a_parser(two_sources: Tower) -> None:
    assert where(ask(two_sources, "zebra", types=["text"])) == ["docs/c.txt"]
    assert where(ask(two_sources, "zebra", types=["rst"])) == ["docs/d.rst"]
    assert len(ask(two_sources, "zebra", types=["markdown"])) == 5  # E.MD too: suffixes fold case
    assert len(ask(two_sources, "zebra", types=["text", "rst"])) == 2
    assert ask(two_sources, "zebra", types=["python"]) == []


def test_an_unknown_type_is_an_error_that_names_the_types(two_sources: Tower) -> None:
    with pytest.raises(KarazhanError) as caught:
        ask(two_sources, "zebra", types=["markdown", "docx"])

    message = str(caught.value)
    assert "'docx'" in message
    assert all(name in message for name in PARSERS)
    with pytest.raises(KarazhanError):
        ask(two_sources, "", types=["docx"])


def test_the_filters_combine_with_and_between_them_and_or_within_one(two_sources: Tower) -> None:
    assert where(ask(two_sources, "zebra", sources=["docs"], paths=["guides/*"])) == [
        "docs/guides/a.md",
        "docs/guides/deep/b.md",
    ]
    assert where(ask(two_sources, "zebra", paths=["guides/*"], types=["markdown"])) == [
        "docs/guides/a.md",
        "docs/guides/deep/b.md",
        "other/guides/a.md",
    ]
    assert where(
        ask(
            two_sources, "zebra", sources=["other"], paths=["guides/*", "c.txt"], types=["markdown"]
        )
    ) == ["other/guides/a.md"]
    assert ask(two_sources, "zebra", sources=["other"], types=["text"]) == []
    assert where(
        ask(
            two_sources,
            "zebra",
            sources=["docs", "other"],
            paths=["z.md", "d.rst"],
            types=["rst", "markdown"],
        )
    ) == ["docs/d.rst", "other/z.md"]


def test_the_limit_applies_after_the_filters(tower: Tower, tmp_path: Path) -> None:
    # More better ones than a search ranks, so that filtering after the cut would find nothing.
    library(tower, tmp_path, {f"better{i}": "zebra zebra zebra" for i in range(25)})
    other = tmp_path / "other"
    other.mkdir()
    write_files(other, {"worse.md": "# Note\n\nzebra filler filler filler filler\n"})
    tower.add_source(other, name="other")
    tower.sync()

    assert named(ask(tower, "zebra", limit=2)) != ["worse.md"]
    assert named(ask(tower, "zebra", limit=1, sources=["other"])) == ["worse.md"]
    assert named(ask(tower, "zebra", limit=3, paths=["w*"])) == ["worse.md"]


def test_the_fallback_honours_the_filters_too(tower: Tower, tmp_path: Path) -> None:
    library(tower, tmp_path, {"both": "alpha beta", "docs-alpha": "alpha"})
    other = tmp_path / "other"
    other.mkdir()
    write_files(
        other,
        {"alpha.md": "# Note\n\nalpha\n", "beta.md": "# Note\n\nbeta\n"}
        | {f"f{i}.md": "# Note\n\nfiller\n" for i in range(6)},
    )
    tower.add_source(other, name="other")
    tower.sync()

    everywhere = named(ask(tower, "alpha beta"))
    assert everywhere[0] == "both.md"
    assert sorted(everywhere) == ["alpha.md", "beta.md", "both.md", "docs-alpha.md"]
    assert sorted(named(ask(tower, "alpha beta", sources=["other"]))) == ["alpha.md", "beta.md"]


def test_tower_search_returns_the_search_results_of_the_engine(
    tower: Tower, tmp_path: Path
) -> None:
    library(tower, tmp_path, {"a": "alpha", "b": "alpha alpha"})

    found = tower.search("alpha")

    assert isinstance(found, SearchResults)
    assert (found.query, found.mode) == ("alpha", "lexical")  # no model, so auto is by words
    assert all(isinstance(result, SearchResult) for result in found)
    assert named(list(found)) == ["b.md", "a.md"]
    assert list(found) == ask(tower, "alpha")


def test_tower_search_shows_ten_by_default_and_the_limit_caps_it(
    tower: Tower, tmp_path: Path
) -> None:
    library(tower, tmp_path, {f"n{i:02d}": "alpha" for i in range(12)})

    assert len(tower.search("alpha")) == 10
    assert len(tower.search("alpha", limit=3)) == 3
    assert len(tower.search("alpha", limit=50)) == 12


@pytest.mark.parametrize("limit", [0, -1])
def test_tower_search_refuses_a_limit_below_one(tower: Tower, limit: int) -> None:
    with pytest.raises(ValueError, match="limit must be at least 1"):
        tower.search("alpha", limit=limit)


def test_tower_search_refuses_a_limit_no_integer_of_sqlite_holds(tower: Tower) -> None:
    assert list(tower.search("alpha", limit=2**63 - 1)) == []
    with pytest.raises(ValueError, match="limit must be at most 9223372036854775807"):
        tower.search("alpha", limit=2**63)


@pytest.mark.parametrize("limit", [2.5, 3.0, True, False, "3", None])
def test_tower_search_refuses_a_limit_that_is_not_an_int(tower: Tower, limit: Any) -> None:
    with pytest.raises(TypeError, match="limit must be an int"):
        tower.search("alpha", limit=limit)


def test_tower_search_takes_a_filter_as_one_string_or_as_a_sequence(
    two_sources: Tower,
) -> None:
    assert where(two_sources.search("zebra", sources="other")) == [
        "other/guides/a.md",
        "other/z.md",
    ]  # never the letters o, t, h, e and r, which would be unknown sources
    assert where(two_sources.search("zebra", sources=("other",))) == where(
        two_sources.search("zebra", sources=["other"])
    )
    assert where(two_sources.search("zebra", paths="c.txt")) == ["docs/c.txt"]
    assert where(two_sources.search("zebra", types="rst")) == ["docs/d.rst"]
    assert where(two_sources.search("zebra", paths="z.md", types=["markdown"])) == ["other/z.md"]
    assert len(two_sources.search("zebra", sources=None, paths=None, types=None)) == 7


def test_tower_search_takes_only_keywords_after_the_query(tower: Tower) -> None:
    with pytest.raises(TypeError):
        tower.search("alpha", 5)  # type: ignore[call-arg]


def test_tower_search_on_a_closed_tower_is_an_error(tmp_path: Path) -> None:
    opened = Tower.create(tmp_path / "t")
    opened.close()

    with pytest.raises(KarazhanError, match="is closed"):
        opened.search("alpha")


def test_tower_search_on_an_older_tower_needs_a_migration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = old_tower(tmp_path, monkeypatch)

    with Tower.open(layout.root) as opened, pytest.raises(TowerNeedsMigrationError):
        opened.search("alpha")


def test_a_search_writes_nothing(tower: Tower, tmp_path: Path) -> None:
    library(tower, tmp_path, {"a": "alpha"})
    before = tower.path.read_bytes()

    tower.search("alpha beta")

    assert tower.path.read_bytes() == before


# The query as it was before the index ranked and cut first: every matching passage is joined to its
# document and source, then ranked. The new query must give the same hits in the same order.
UNCUT_SELECT = (
    "SELECT p.id, s.name, d.path, d.title, p.heading_path, p.start_line, p.end_line, p.text,"
    " snippet(passages_fts, 0, '', '', '...', 24), bm25(passages_fts, ?, ?, ?, ?) AS rank,"
    " d.content_hash, d.synced_at, s.revision, s.revision_dirty, p.ordinal"
    " FROM passages_fts JOIN passages p ON p.id = passages_fts.rowid"
    " JOIN documents d ON d.id = p.document_id JOIN sources s ON s.id = d.source_id"
    " WHERE passages_fts MATCH ?"
)
WORDS = ["alpha", "beta", "gamma", "delta", "common", "river", "stone", "lamp", "the", "of"]
SECTION_FILES = {
    "md": ("{}.md", "# {title}\n\n{body}\n\n## Part\n\n{more}\n"),
    "text": ("{}.txt", "{body}\n\n{more}\n"),
    "rst": ("{}.rst", "{title}\n=====\n\n{body}\n\n{more}\n"),
}
FILTERS: list[dict[str, tuple[str, ...]]] = [
    {},
    {"sources": ("docs",)},
    {"sources": ("docs", "other")},
    {"paths": ("guides/*",)},
    {"paths": ("*.md", "z*")},
    {"types": ("markdown",)},
    {"types": ("text", "rst")},
    {"sources": ("other",), "paths": ("guides/*", "a*"), "types": ("markdown",)},
    {"sources": ("docs",), "types": ("rst",)},
    {"paths": ("nothing",)},
]


def uncut_search(
    connection: _moroes.Connection, match: str, limit: int, filters: _moroes.Filters
) -> list[_moroes.Hit]:
    where, values = _moroes._filter_clauses(filters)
    rows = connection.execute(
        f"{UNCUT_SELECT}{where} ORDER BY rank, p.id LIMIT ?",
        (*_attumen.COLUMN_WEIGHTS, match, *values, limit),
    )
    return [
        _moroes.Hit(
            id_, source, path, title, heading_path, start, end, text, snippet, -rank,
            content_hash, synced_at, revision, None if dirty is None else bool(dirty), ordinal,
        )
        for (
            id_, source, path, title, heading_path, start, end, text, snippet, rank,
            content_hash, synced_at, revision, dirty, ordinal,
        ) in rows
    ]  # fmt: skip


def test_ranking_and_cutting_first_gives_the_hits_of_ranking_every_passage(
    tower: Tower, tmp_path: Path
) -> None:
    chance = random.Random(2026)  # noqa: S311 - a seeded generator of test data

    def text() -> str:
        return " ".join(chance.choices(WORDS, k=chance.randint(1, 12)))

    for name in ("docs", "other"):
        root = tmp_path / name
        root.mkdir()
        files: dict[str, str] = {}
        for number in range(30):
            pattern, layout = SECTION_FILES[chance.choice(sorted(SECTION_FILES))]
            folder = chance.choice(["", "guides/", "guides/deep/"])
            files[folder + pattern.format(f"{name}{number}")] = layout.format(
                title=text(), body=text(), more=text()
            )
        files["z.md"] = files["a.md"] = (
            "# Same\n\nalpha beta\n"  # equal scores: the order of the ids
        )
        write_files(root, files)
        tower.add_source(root, name=name)
    tower.sync()
    pieces = [f'"{word}"' for word in WORDS]
    pieces += [f'"{a} {b}"' for a in WORDS[:4] for b in WORDS[:4]] + ['"al"*', '"st"*', '"c"*']
    compared = 0
    with tower._working("read") as connection:
        for _ in range(400):
            match = chance.choice([" AND ", " OR "]).join(
                chance.sample(pieces, chance.randint(1, 4))
            )
            filters = _moroes.Filters(**chance.choice(FILTERS))
            limit = chance.choice([1, 2, 5, 10, 50])
            weights = _attumen.COLUMN_WEIGHTS

            expected = uncut_search(connection, match, limit, filters)

            assert _moroes.search(connection, match, limit, weights, filters) == expected
            compared += len(expected)
    assert compared > 1000  # the comparison saw hits, not only empty answers
