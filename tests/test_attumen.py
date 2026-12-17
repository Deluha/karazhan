"""Attumen's full-text index and search: the index kept in step with the passages, the tokenizer,
the query built from a person's words, and the ranking."""

import re
import sqlite3  # noqa: TID251 - reads and writes the index the API does not return
import time
from collections.abc import Iterator
from contextlib import closing
from importlib import resources
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from karazhan import Tower, _attumen, _moroes
from tests._documents import AWS
from tests._git import write_files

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


def test_a_sync_records_the_tokenizer_it_indexed_with(tower: Tower, tmp_path: Path) -> None:
    add_source(tower, tmp_path, {"a.md": SECTIONS})
    assert tower.status().fingerprint["tokenizer"] is None

    tower.sync()

    assert tower.status().fingerprint["tokenizer"] == {"tokenize": _attumen.TOKENIZER}
    assert tower.status().stale_documents == 0


def ask(tower: Tower, query: str, limit: int = 10) -> list[_moroes.Hit]:
    with tower._working("read") as connection:
        return _attumen.search(connection, query, limit)


def named(tower: Tower, hits: list[_moroes.Hit]) -> list[str]:
    """The path of each hit's document, in the order of the hits."""
    paths = {
        row[0]: str(row[1])
        for row in rows(
            tower,
            "SELECT p.id, d.path FROM passages p JOIN documents d ON d.id = p.document_id",
        )
    }
    return [paths[hit.id] for hit in hits]


def library(tower: Tower, tmp_path: Path, texts: dict[str, str]) -> None:
    """A source with one note per entry (a heading, then the text), synced."""
    add_source(
        tower, tmp_path, {f"{name}.md": f"# Note\n\n{text}\n" for name, text in texts.items()}
    )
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


def test_only_the_first_32_terms_are_used() -> None:
    words = [f"w{i}" for i in range(100)]

    terms = _attumen.build_terms(" ".join(words))

    assert _attumen.MAX_TERMS == 32
    assert terms == [f'"{word}"' for word in words[:32]]
    assert _attumen.build_terms(" ".join(["!!!", *words, "a"] * 2)) == terms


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

    assert named(tower, hits) == ["often.md", "once.md"]
    assert hits[0].score > hits[1].score > 0
    with tower._working("read") as connection:
        (rank,) = connection.execute(
            "SELECT bm25(passages_fts, 1.0, 2.0, 2.0, 1.0) FROM passages_fts"
            " WHERE passages_fts MATCH 'alpha' AND rowid = ?",
            (hits[0].id,),
        ).fetchone()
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
        tops.append(named(tower, ask(tower, "zebra"))[0])

    assert tops[0] in ("text.txt", "heading.md")  # the heading's own passage holds the word too
    assert tops[1:] == ["heading.md", "title.txt", "zebra.txt"]


def test_equal_scores_keep_the_order_of_the_passages(tower: Tower, tmp_path: Path) -> None:
    library(tower, tmp_path, dict.fromkeys(("c", "a", "b"), "alpha"))

    hits = ask(tower, "alpha")

    assert len({hit.score for hit in hits}) == 1
    assert [hit.id for hit in hits] == sorted(hit.id for hit in hits)


def test_a_question_whose_words_are_not_all_in_one_passage_still_finds_passages(
    tower: Tower, tmp_path: Path
) -> None:
    library(
        tower,
        tmp_path,
        {"one": "alpha beta", "two": "beta gamma", "both": "alpha gamma", "other": "delta"},
    )

    hits = named(tower, ask(tower, "alpha gamma"))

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
        by_any = _moroes.search(connection, '"alpha" OR "gamma"', 10, _attumen.COLUMN_WEIGHTS)

    assert named(tower, by_any)[-1] == "both.md"  # any term alone ranks it last
    assert named(tower, ask(tower, "alpha gamma", 10)) == [
        "both.md",
        "often2.md",
        "often1.md",
        "often0.md",
    ]
    assert named(tower, ask(tower, "alpha gamma", 3)) == ["both.md", "often2.md", "often1.md"]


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

    full = named(tower, ask(tower, "alpha gamma"))

    assert sorted(full[:2]) == ["both1.md", "both2.md"]
    assert sorted(full[2:]) == ["alpha1.md", "alpha2.md", "gamma1.md"]
    for limit in (1, 2, 3, 4, 5):
        assert named(tower, ask(tower, "alpha gamma", limit)) == full[:limit]
    assert len({hit.id for hit in ask(tower, "alpha gamma", 20)}) == 5


def test_no_fallback_is_searched_when_every_term_fills_the_limit(
    tower: Tower, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    library(tower, tmp_path, {"a": "alpha gamma", "b": "alpha gamma", "c": "alpha"})

    def fail(*arguments: object) -> int:
        raise AssertionError("the fallback ran")

    monkeypatch.setattr(_moroes, "term_passages", fail)

    assert len(ask(tower, "alpha gamma", limit=2)) == 2
    assert len(ask(tower, "alpha gamma", limit=1)) == 1


def test_a_phrase_and_a_prefix_are_honoured_when_typed(tower: Tower, tmp_path: Path) -> None:
    library(tower, tmp_path, {"d1": "red apple pie", "d2": "apple red", "d3": "antelope"})

    assert named(tower, ask(tower, '"red apple"')) == ["d1.md"]
    assert sorted(named(tower, ask(tower, "red apple"))) == ["d1.md", "d2.md"]
    assert named(tower, ask(tower, "ant*")) == ["d3.md"]
    assert named(tower, ask(tower, "an*")) == ["d3.md"]
    assert named(tower, ask(tower, "ant")) == []


def test_no_word_of_a_question_is_query_syntax(tower: Tower, tmp_path: Path) -> None:
    library(tower, tmp_path, {"other": "unrelated words", "alpha": "alpha beta"})

    assert named(tower, ask(tower, "title:note")) == []  # the column filter would find both
    assert named(tower, ask(tower, "alpha NOT beta")) == ["alpha.md"]  # an operator finds none
    assert named(tower, ask(tower, "NOT")) == []
    assert named(tower, ask(tower, 'alpha " beta')) == ["alpha.md"]
    assert named(tower, ask(tower, "^alpha ( beta ) +gamma -delta")) == ["alpha.md"]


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
    assert named(tower, ask(tower, "common rareword")) == ["both.md", "rare.md"]
    assert sorted(named(tower, ask(tower, "common"))) == ["both.md", "c0.md", "c1.md", "c2.md"]


def test_a_term_in_exactly_half_the_passages_is_still_used(tower: Tower, tmp_path: Path) -> None:
    library(
        tower,
        tmp_path,
        {"both": "half rareword", "half": "half", "x": "unrelated", "y": "unrelated"},
    )

    assert named(tower, ask(tower, "half rareword")) == ["both.md", "half.md"]


def test_every_term_that_is_common_is_kept(tower: Tower, tmp_path: Path) -> None:
    library(
        tower,
        tmp_path,
        {f"b{i}": "common also" for i in range(4)} | {"c": "common", "a": "also", "x": "unrelated"},
    )

    hits = named(tower, ask(tower, "common also"))

    assert sorted(hits[:4]) == ["b0.md", "b1.md", "b2.md", "b3.md"]
    assert sorted(hits[4:]) == ["a.md", "c.md"]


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
QUESTIONS = st.one_of(
    st.text(),
    st.text(alphabet=st.characters(exclude_categories=[])),  # surrogates too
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
    assert len({hit.id for hit in hits}) == len(hits)
    terms = _attumen.build_terms(query)
    assert len(terms) <= _attumen.MAX_TERMS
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
    ],
)
def test_adversarial_input_is_searched_in_well_under_a_second(
    tower: Tower, tmp_path: Path, query: str
) -> None:
    library(tower, tmp_path, {"a": "alpha beta", "b": "gamma"})

    started = time.perf_counter()
    hits = ask(tower, query)

    assert time.perf_counter() - started < 2  # about 0.1 s here
    assert isinstance(hits, list)
