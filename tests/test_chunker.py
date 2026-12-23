"""The Curator's chunker: the rules that cut a parsed document into passages."""

import hashlib
import json
import re
from itertools import pairwise

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from karazhan._chunker import (
    CHUNKER_VERSION,
    MAX,
    OVERLAP,
    Passage,
    chunk,
    chunker_fingerprint,
    content_hash,
)
from karazhan._parsers import PARSERS, Block, ParsedDocument
from tests._documents import (
    HTML_ELEMENTS,
    MARKDOWN_ELEMENTS,
    MINIFIED_HTML_ELEMENTS,
    PYTHON_ELEMENTS,
    RST_ELEMENTS,
    SENTENCE,
    TEXT_ELEMENTS,
    document_of,
)


def passages_of(name: str, text: str) -> tuple[Passage, ...]:
    parser = PARSERS[name]()
    return chunk(parser.parse(text, "doc"), text.split("\n"), verbatim=parser.verbatim)


def markdown(text: str) -> tuple[Passage, ...]:
    return passages_of("markdown", text)


def words(count: int, tag: str = "w") -> str:
    return " ".join(f"{tag}{i}" for i in range(count))


def count(text: str) -> int:
    return len(text.split())


def spans(passages: tuple[Passage, ...]) -> list[tuple[int, int]]:
    return [(p.start_line, p.end_line) for p in passages]


def test_front_matter_longer_than_the_cap_is_cut_between_its_lines() -> None:
    lines = ["---", *(f"key{i}: {words(20, f'k{i}w')}" for i in range(30)), "---"]
    text = "\n".join(lines)

    passages = markdown(text)

    assert len(passages) > 1
    assert all(count(p.text) <= 300 for p in passages)
    assert not any(p.oversized for p in passages)
    assert (passages[0].start_line, passages[-1].end_line) == (1, len(lines))
    for passage in passages:
        assert passage.text == "\n".join(lines[passage.start_line - 1 : passage.end_line])


# The fingerprint and the identity


def test_the_fingerprint_names_the_version_and_every_size_setting() -> None:
    assert chunker_fingerprint() == {
        "version": 1,
        "unit": "words",
        "target": 200,
        "max": 300,
        "overlap": 40,
    }
    assert CHUNKER_VERSION == 1


def test_a_passage_is_identified_by_its_heading_path_and_text_alone() -> None:
    expected = hashlib.sha256(
        (json.dumps(["Café", "B"], ensure_ascii=False) + "\n" + "some text ü").encode()
    ).hexdigest()

    assert content_hash(("Café", "B"), "some text ü") == expected
    assert content_hash(("Café",), "some text ü") != expected


def test_a_passage_keeps_its_hash_when_it_moves_down_the_document() -> None:
    first = markdown("# T\nsame words here")
    moved = markdown("intro\n\n# T\nsame words here")

    assert moved[1].start_line != first[0].start_line
    assert first[0].content_hash == moved[1].content_hash == content_hash(("T",), first[0].text)


def test_a_lone_surrogate_in_a_passage_still_has_a_hash() -> None:
    assert len(content_hash(("a",), "\ud800")) == 64


def test_a_document_with_no_blocks_has_no_passages() -> None:
    assert markdown("") == ()
    assert markdown("\n\n---\n") == ()
    assert chunk(ParsedDocument("t", ()), [], verbatim=False) == ()


def test_ordinals_count_the_passages_from_zero() -> None:
    passages = markdown("# A\none\n\n# B\ntwo\n\n# C\nthree")

    assert [p.ordinal for p in passages] == [0, 1, 2]


# Merging, headings and boundaries


def test_small_sections_under_one_level_two_heading_merge_into_one_passage() -> None:
    text = "# Top\n## Part\n### One\nfirst\n### Two\nsecond\n#### Deeper\nthird"

    passages = markdown(text)

    assert [p.heading_path for p in passages[1:]] == [("Top", "Part")]
    assert passages[1].text == "## Part\n### One\nfirst\n### Two\nsecond\n#### Deeper\nthird"


def test_a_passage_closes_when_the_next_block_would_pass_the_target() -> None:
    text = f"{words(120, 'a')}\n\n{words(80, 'b')}\n\n{words(1, 'c')}"

    passages = markdown(text)

    assert [count(p.text) for p in passages] == [200, 1]
    assert passages[0].text == f"{words(120, 'a')}\n\n{words(80, 'b')}"


def test_a_level_two_heading_is_never_crossed() -> None:
    passages = markdown("# T\n## A\nshort one\n\n## B\nshort two")

    assert [p.text for p in passages] == ["# T", "## A\nshort one", "## B\nshort two"]
    assert [p.heading_path for p in passages] == [("T",), ("T", "A"), ("T", "B")]


def test_a_repeated_level_two_title_is_still_a_new_section() -> None:
    passages = markdown("# Doc\n\n## Notes\n\nfirst part.\n\n## Notes\n\nsecond part.\n")

    assert [p.text for p in passages] == [
        "# Doc",
        "## Notes\n\nfirst part.",
        "## Notes\n\nsecond part.",
    ]
    assert [p.heading_path for p in passages] == [("Doc",), ("Doc", "Notes"), ("Doc", "Notes")]


def test_level_three_sections_under_a_level_one_heading_merge_whatever_their_titles() -> None:
    passages = markdown("# Guide\n\n### Linux\n\nlinux words.\n\n### Mac\n\nmac words.\n")

    assert len(passages) == 1
    assert passages[0].heading_path == ("Guide",)
    assert spans(passages) == [(1, 9)]


def test_a_level_two_heading_stays_with_the_level_three_heading_under_it() -> None:
    passages = markdown("## Setup\n\n### Linux\n\nlinux words.\n\n### Mac\n\nmac words.\n")

    assert [p.text for p in passages] == [
        "## Setup\n\n### Linux\n\nlinux words.\n\n### Mac\n\nmac words."
    ]


def test_a_level_one_heading_is_never_crossed() -> None:
    passages = markdown("# A\nshort one\n\n# B\nshort two")

    assert [p.text for p in passages] == ["# A\nshort one", "# B\nshort two"]


def test_a_heading_goes_with_the_block_after_it_not_with_the_one_before() -> None:
    text = f"## A\n{words(150)}\n\n### B\n{words(100, 'b')}"

    passages = markdown(text)

    assert len(passages) == 2
    assert passages[1].text.startswith("### B\nb0 ")
    assert passages[1].heading_path == ("A", "B")


def test_a_heading_goes_with_the_block_after_it_even_past_the_target() -> None:
    passages = markdown(f"## A\n{words(250)}")

    assert len(passages) == 1
    assert not passages[0].oversized


def test_a_document_that_ends_on_a_heading_gives_the_heading_a_passage_of_its_own() -> None:
    passages = markdown("## S\npara\n### Deep")

    assert [p.text for p in passages] == ["## S\npara", "### Deep"]


def test_a_heading_directly_followed_by_a_higher_heading_is_a_passage_of_its_own() -> None:
    passages = markdown("# A\n## B\ntext")

    assert [p.text for p in passages] == ["# A", "## B\ntext"]


def test_a_passage_heading_path_is_the_common_prefix_of_its_blocks() -> None:
    passages = markdown("## A\ntext\n### B\nmore\n### C\nlast")

    assert passages[0].heading_path == ("A",)


def test_verbatim_text_is_the_source_lines_with_the_blank_lines_between_blocks() -> None:
    text = "one\n\n\ntwo\n  \nthree\n\n"

    passages = passages_of("text", text)

    assert [(p.start_line, p.end_line, p.text) for p in passages] == [
        (1, 6, "one\n\n\ntwo\n  \nthree")
    ]


# Blocks that are never cut


@pytest.mark.parametrize(
    "block",
    [
        "```\n" + "\n".join(words(10, f"l{i}x") for i in range(35)) + "\n```",
        "| a | b |\n|---|---|\n" + "\n".join(f"| {words(10, f'r{i}x')} | b |" for i in range(32)),
        "- item\n  " + "\n  ".join(words(10, f"l{i}x") for i in range(35)),
    ],
    ids=["fence", "table", "list item"],
)
def test_a_fence_table_or_list_item_over_the_cap_is_one_oversized_passage(block: str) -> None:
    passages = markdown(f"before\n\n{block}\n\nafter")

    assert [p.oversized for p in passages] == [False, True, False]
    assert passages[1].text == block


def test_a_fence_between_the_target_and_the_cap_is_whole_and_not_oversized() -> None:
    fence = f"```\n{words(250)}\n```"

    passages = markdown(f"# T\n\n## S\n\n{fence}")

    assert [p.text for p in passages] == ["# T", f"## S\n\n{fence}"]
    assert not passages[1].oversized


def test_a_paragraph_over_the_cap_whose_text_does_not_map_onto_its_lines_is_cut_at_words() -> None:
    page = f"<p>{words(200, 'a')}\n{words(200, 'b')}</p>"

    passages = passages_of("html", page)

    assert [count(p.text) for p in passages] == [200, 200]
    assert passages[0].text == words(200, "a")
    assert passages[1].text == words(200, "b")
    assert spans(passages) == [(1, 2), (1, 2)]
    assert not any(p.oversized for p in passages)


def test_a_block_cut_at_words_ends_a_piece_at_a_sentence_end_in_the_second_half() -> None:
    sentences = f"{words(149, 'a')}. {words(150, 'b')}. {words(100, 'c')}"

    passages = passages_of("html", f"<p>{sentences}</p>")

    assert [count(p.text) for p in passages] == [149, 150, 100]
    assert passages[0].text.endswith("a148.")
    assert passages[1].text.endswith("b149.")


def test_a_sentence_end_in_the_first_half_of_a_piece_is_not_a_place_to_cut() -> None:
    sentences = f"{words(10, 'a')}. {words(390, 'b')}"

    passages = passages_of("html", f"<p>{sentences}</p>")

    assert [count(p.text) for p in passages] == [200, 200]


def test_a_python_docstring_over_the_cap_is_cut_at_words_and_cites_its_lines() -> None:
    source = f'def f():\n    """{words(1001)}"""\n'

    passages = passages_of("python", source)

    assert [count(p.text) for p in passages] == [200, 200, 200, 200, 200, 1]
    assert spans(passages) == [(2, 2)] * 6
    assert {p.heading_path for p in passages} == {("f",)}
    assert not any(p.oversized for p in passages)
    assert " ".join(p.text for p in passages) == words(1001)


def test_a_div_of_two_hundred_line_breaks_is_cut_into_passages_within_the_cap() -> None:
    page = "<div>" + "<br>".join(f"line{i} word{i} more{i} end{i}" for i in range(200)) + "</div>"

    passages = passages_of("html", page)

    assert len(passages) == 4
    assert all(count(p.text) <= MAX for p in passages)
    assert sum(count(p.text) for p in passages) == 800
    assert not any(p.oversized for p in passages)


# The cap holds with the headings that go with a block


@pytest.mark.parametrize("joiner", ["", "\n", "\n\n"], ids=["minified", "lines", "blank lines"])
def test_a_heading_and_a_paragraph_that_together_pass_the_cap_are_cut_within_it(
    joiner: str,
) -> None:
    page = joiner.join(["<h1>Title</h1>", f"<p>{words(300)}</p>"])

    passages = passages_of("html", page)

    assert [count(p.text) for p in passages] == [201, 100]
    assert passages[0].text.startswith("Title\n\nw0 ")
    assert not any(p.oversized for p in passages)
    assert " ".join(p.text for p in passages).split()[1:] == words(300).split()


def test_a_heading_of_ten_words_leaves_the_paragraph_after_it_room_for_the_rest_of_the_cap() -> (
    None
):
    page = f"<h2>{words(10, 'h')}</h2><p>{words(295)}</p>"

    passages = passages_of("html", page)

    assert [count(p.text) for p in passages] == [210, 95]
    assert not any(p.oversized for p in passages)


def test_headings_one_above_another_all_count_towards_the_cap_of_the_block_after_them() -> None:
    page = f"<h1>{words(60, 'a')}</h1><h3>{words(60, 'b')}</h3><p>{words(200)}</p>"

    passages = passages_of("html", page)

    assert [count(p.text) for p in passages] == [300, 20]
    assert not any(p.oversized for p in passages)


def test_a_line_of_a_python_comment_over_the_cap_is_cut_at_words_and_cites_its_line() -> None:
    passages = passages_of("python", f"# {words(400)}\nx = 1\n")

    assert [count(p.text) for p in passages] == [200, 200]
    assert spans(passages) == [(1, 1)] * 2
    assert not any(p.oversized for p in passages)


def test_the_long_line_of_a_comment_is_cut_where_the_rest_is_cut_at_lines() -> None:
    rows = [words(10, "a"), words(350, "b"), words(10, "c")]

    passages = passages_of("python", "".join(f"# {row}\n" for row in rows))

    assert all(count(p.text) <= MAX for p in passages)
    assert not any(p.oversized for p in passages)
    assert (spans(passages)[0][0], spans(passages)[-1][1]) == (1, 3)
    assert {w for p in passages for w in p.text.split()} == {w for r in rows for w in r.split()}


def test_a_markdown_heading_and_a_paragraph_that_can_be_cut_at_lines_stay_within_the_cap() -> None:
    passages = markdown(f"# Title\n\n{long_paragraph(30, 10)}")

    assert all(count(p.text) <= MAX for p in passages)
    assert not any(p.oversized for p in passages)
    assert passages[0].text.startswith("# Title\n\nl0x0 ")


def test_a_single_line_over_the_cap_in_a_verbatim_source_stays_whole_and_oversized() -> None:
    for name, text in [
        ("markdown", f"# Title\n\n{words(400)}"),
        ("text", words(400)),
        ("rst", f"Title\n=====\n\n{words(400)}"),
        ("markdown", f"## {words(10, 'h')}\n\n{words(295)}"),
    ]:
        passages = passages_of(name, text)

        assert [p.oversized for p in passages] == [True], name
        assert passages[0].text == text


# Long paragraphs: line cuts and overlap


def long_paragraph(lines: int, per_line: int) -> str:
    return "\n".join(words(per_line, f"l{i}x") for i in range(lines))


def test_a_paragraph_over_the_cap_is_cut_at_lines_into_pieces_within_the_target() -> None:
    passages = markdown(f"# T\n\n{long_paragraph(60, 10)}")

    assert [count(p.text) for p in passages] == [202, 240, 240]
    assert passages[0].text.startswith("# T\n\nl0x0 ")
    assert {p.heading_path for p in passages} == {("T",)}
    assert not any(p.oversized for p in passages)


def test_each_passage_of_a_split_section_starts_with_the_last_lines_of_the_one_before() -> None:
    lines = [words(10, f"l{i}x") for i in range(60)]

    passages = markdown("\n".join(lines))

    assert spans(passages) == [(1, 20), (17, 40), (37, 60)]
    assert [count(p.text) for p in passages] == [200, 240, 240]
    for before, after in pairwise(passages):
        tail = before.text.split("\n")[-4:]
        assert after.text.split("\n")[:4] == tail
        assert count("\n".join(tail)) <= OVERLAP


def test_the_overlap_takes_only_whole_lines_so_a_long_last_line_gives_none() -> None:
    lines = [words(150, f"l{i}x") for i in range(3)]

    passages = markdown("\n".join(lines))

    assert [p.text for p in passages] == lines
    assert spans(passages) == [(1, 1), (2, 2), (3, 3)]


def test_the_overlap_is_cut_to_keep_the_passage_within_the_cap() -> None:
    first = long_paragraph(1, 190)
    second = long_paragraph(1, 285)

    passages = markdown(f"{first}\n\n{second.replace('l0x', 'm0x')}")

    assert [count(p.text) for p in passages] == [190, 285]
    assert passages[1].start_line == 3


def test_no_overlap_follows_a_fence_or_a_heading() -> None:
    fence = f"```\n{words(190)}\n```"
    after = long_paragraph(1, 190).replace("l0x", "z")

    passages = markdown(f"{fence}\n\n{after}")

    assert [p.text for p in passages] == [fence, after]


def test_no_overlap_crosses_into_another_section() -> None:
    text = f"## A\n{long_paragraph(1, 190)}\n\n## B\n{long_paragraph(1, 190)}"

    passages = markdown(text)

    assert [p.start_line for p in passages] == [1, 4]


def test_overlap_applies_to_a_python_comment_whose_text_maps_onto_its_lines() -> None:
    rows = [words(10, f"l{i}x") for i in range(40)]
    source = "".join(f"# {row}\n" for row in rows)

    passages = passages_of("python", source)

    assert [count(p.text) for p in passages] == [200, 240]
    assert passages[1].text == "\n".join(rows[16:20]) + "\n\n" + "\n".join(rows[20:])
    assert spans(passages) == [(1, 20), (17, 40)]


# Blocks on one line, and Python


def test_a_docstring_with_the_lines_of_its_range_but_not_their_places_is_cut_at_words() -> None:
    # The escaped newline adds a text line the closing quotes' line took away: the counts agree,
    # yet both text lines are on line 1 of the file, so it is not cut at lines.
    source = f'"""{words(150, "a")}\\n{words(200, "b")}\n"""\n'

    passages = passages_of("python", source)

    assert spans(passages) == [(1, 2), (1, 2)]
    assert [count(p.text) for p in passages] == [200, 150]
    assert not any(p.oversized for p in passages)


def test_blocks_that_share_a_line_are_parted_like_any_others() -> None:
    page = (
        f"<p>{words(100, 'a')}</p>\n"
        f"<p>{words(100, 'b')}</p><p>{words(100, 'c')}</p>\n"
        f"<p>{words(10, 'd')}</p>"
    )

    passages = passages_of("html", page)

    assert spans(passages) == [(1, 2), (2, 3)]
    assert [count(p.text) for p in passages] == [200, 110]
    assert passages[0].text == f"{words(100, 'a')}\n\n{words(100, 'b')}"
    assert passages[1].text == f"{words(100, 'c')}\n\n{words(10, 'd')}"


def test_minified_html_is_cut_at_blocks_into_passages_within_the_cap() -> None:
    page = "".join(f"<p>{words(80, f'p{i}x')}</p>" for i in range(5))

    passages = passages_of("html", page)

    assert [count(p.text) for p in passages] == [160, 160, 80]
    assert spans(passages) == [(1, 1)] * 3
    assert not any(p.oversized for p in passages)


def test_a_minified_page_gets_one_section_per_heading() -> None:
    page = "".join(f"<h1>Part {i}</h1><p>{words(150, f's{i}x')}</p>" for i in range(6))

    passages = passages_of("html", page)

    assert [p.heading_path for p in passages] == [(f"Part {i}",) for i in range(6)]
    assert all(p.text.startswith(f"Part {i}\n\ns{i}x0 ") for i, p in enumerate(passages))
    assert all(count(p.text) <= MAX and not p.oversized for p in passages)


def test_html_blocks_are_joined_by_blank_lines() -> None:
    passages = passages_of("html", "<h1>Title</h1>\n<p>one</p>\n<p>two</p>")

    assert [p.text for p in passages] == ["Title\n\none\n\ntwo"]
    assert passages[0].heading_path == ("Title",)


def test_python_definitions_each_have_a_passage_and_so_does_each_method() -> None:
    source = '''"""The module."""


def first():
    """Doc of first."""


class Tower:
    """Doc of Tower."""

    def open(self):
        """Doc of open."""

    def close(self):
        """Doc of close."""
'''

    passages = passages_of("python", source)

    assert [(p.heading_path, p.text) for p in passages] == [
        ((), "The module."),
        (("first",), "Doc of first."),
        (("Tower",), "Doc of Tower."),
        (("Tower", "open"), "Doc of open."),
        (("Tower", "close"), "Doc of close."),
    ]
    assert spans(passages) == [(1, 1), (5, 5), (9, 9), (12, 12), (15, 15)]


def test_a_document_with_no_headings_is_cut_at_each_definition_and_member() -> None:
    source = """# about the module

def a():
    # first in a
    x = 1
    # more in a
    pass

class B:
    def c(self):
        # in c
        pass
    def d(self):
        # in d
        pass
"""

    passages = passages_of("python", source)

    assert [(p.heading_path, p.text) for p in passages] == [
        ((), "about the module"),
        (("a",), "first in a\n\nmore in a"),
        (("B", "c"), "in c"),
        (("B", "d"), "in d"),
    ]


# Properties


def check_passages(
    text: str, document: ParsedDocument, passages: tuple[Passage, ...], *, verbatim: bool = True
) -> None:
    lines = text.split("\n")
    # Where blocks share a line, a range cannot tell which blocks a passage holds.
    apart = all(before.end_line < after.start_line for before, after in pairwise(document.blocks))
    assert [p.ordinal for p in passages] == list(range(len(passages)))
    assert bool(passages) == bool(document.blocks)
    for before, after in pairwise(passages):
        assert before.start_line <= after.start_line
        # Extracted text cites a block's lines for each piece of it, so ranges may repeat.
        assert before.end_line < after.end_line or not verbatim
        if verbatim and after.start_line <= before.end_line:
            overlap = lines[after.start_line - 1 : before.end_line]
            assert count("\n".join(overlap)) <= OVERLAP
    for passage in passages:
        assert 1 <= passage.start_line <= passage.end_line <= len(lines)
        assert passage.text.strip()
        assert passage.oversized or count(passage.text) <= MAX
        assert not passage.oversized or count(passage.text) > MAX
        assert passage.content_hash == content_hash(passage.heading_path, passage.text)
        inside = [
            block
            for block in document.blocks
            if passage.start_line <= block.start_line and block.end_line <= passage.end_line
        ]
        for block in inside if apart else []:
            assert block.heading_path[: len(passage.heading_path)] == passage.heading_path
    # Nothing is lost: every line of every block is in some passage.
    for block in document.blocks:
        for row in range(block.start_line, block.end_line + 1):
            assert any(p.start_line <= row <= p.end_line for p in passages)
    # A block that is never cut lies wholly in one passage or wholly outside it.
    for block in document.blocks:
        if block.kind in ("heading", "code", "table", "list_item"):
            for passage in passages:
                assert not block.start_line < passage.start_line <= block.end_line
                assert not block.start_line <= passage.end_line < block.end_line


def check_headings(inside: list[Block]) -> None:
    """A level 1 or 2 heading opens a section, so only the first block of a passage may be one."""
    assert all(
        block is inside[0] for block in inside if block.kind == "heading" and block.level <= 2
    )
    if inside and inside[-1].kind == "heading":
        assert all(block.kind == "heading" for block in inside)


def check_verbatim(text: str, passages: tuple[Passage, ...], document: ParsedDocument) -> None:
    lines = text.split("\n")
    for passage in passages:
        assert passage.text == "\n".join(lines[passage.start_line - 1 : passage.end_line])
        inside = [
            block
            for block in document.blocks
            if passage.start_line <= block.start_line and block.end_line <= passage.end_line
        ]
        check_headings(inside)


LONG_PARAGRAPH = st.lists(SENTENCE, min_size=30, max_size=80).map("\n".join)


def big(elements: st.SearchStrategy[str]) -> st.SearchStrategy[str]:
    return document_of(st.one_of(elements, LONG_PARAGRAPH), 30)


@pytest.mark.parametrize(
    ("name", "elements"),
    [("markdown", MARKDOWN_ELEMENTS), ("text", TEXT_ELEMENTS), ("rst", RST_ELEMENTS)],
)
def test_verbatim_passages_are_in_bounds_ascending_exact_and_capped(
    name: str, elements: st.SearchStrategy[str]
) -> None:
    @given(big(elements))
    def check(text: str) -> None:
        parser = PARSERS[name]()
        document = parser.parse(text, "doc")
        passages = chunk(document, text.split("\n"), verbatim=parser.verbatim)

        check_passages(text, document, passages)
        check_verbatim(text, passages, document)
        assert chunk(document, text.split("\n"), verbatim=parser.verbatim) == passages

    check()


@pytest.mark.parametrize(
    ("name", "elements"),
    [
        ("html", HTML_ELEMENTS),
        ("html", MINIFIED_HTML_ELEMENTS),
        ("python", PYTHON_ELEMENTS),
    ],
    ids=["html", "minified html", "python"],
)
def test_extracted_text_passages_are_in_bounds_ascending_capped_and_the_joined_blocks(
    name: str, elements: st.SearchStrategy[str]
) -> None:
    minified = elements is MINIFIED_HTML_ELEMENTS

    @given(st.lists(elements, max_size=60).map("".join) if minified else document_of(elements, 60))
    def check(text: str) -> None:
        parser = PARSERS[name]()
        document = parser.parse(text, "doc.py")
        passages = chunk(document, text.split("\n"), verbatim=parser.verbatim)

        check_passages(text, document, passages, verbatim=False)
        # Blocks that share a line, or one cut at words, are not told apart by their lines.
        alone = all(count(block.text) <= MAX for block in document.blocks) and all(
            before.end_line < after.start_line for before, after in pairwise(document.blocks)
        )
        for passage in passages:
            inside = [
                block
                for block in document.blocks
                if passage.start_line <= block.start_line and block.end_line <= passage.end_line
            ]
            if alone:
                check_headings(inside)
            if alone and inside and inside[0].start_line == passage.start_line:
                assert passage.text == "\n\n".join(block.text for block in inside)
        assert chunk(document, text.split("\n"), verbatim=parser.verbatim) == passages

    check()


@pytest.mark.parametrize("joiner", ["", "\n", "\n\n"], ids=["minified", "lines", "blank lines"])
def test_html_passages_start_at_every_level_one_or_two_heading_and_keep_the_cap(
    joiner: str,
) -> None:
    # Paragraph lengths crowd round the cap, where a heading welded to a paragraph tips it over; the
    # heading lengths reach it too, where the first piece of a paragraph has room for one word.
    length = st.one_of(st.integers(270, 301), st.integers(1, 450))
    extra = st.one_of(st.integers(0, 15), st.integers(280, 310))
    sections = st.tuples(st.integers(1, 6), extra, st.lists(length, max_size=3))

    @example([(1, 0, [300])])
    @example([(2, 9, [295])])
    @example([(3, 298, [252])])
    @example([(3, 298, [2])])
    @example([(3, 297, [252])])
    @example([(3, 299, [252])])
    @example([(3, 300, [252])])
    @example([(3, 149, []), (4, 149, [252])])
    @given(st.lists(sections, min_size=1, max_size=8))
    def check(parts: list[tuple[int, int, list[int]]]) -> None:
        def paragraph(size: int) -> str:
            return " ".join(
                f"w{i}." if i % 9 == 8 or i == size - 1 else f"w{i}" for i in range(size)
            )

        page = joiner.join(
            f"<h{level}>mark{index}{' h' * extra}</h{level}>"
            + joiner.join(f"<p>{paragraph(size)}</p>" for size in sizes)
            for index, (level, extra, sizes) in enumerate(parts)
        )
        passages = passages_of("html", page)

        for passage in passages:
            assert passage.oversized == (count(passage.text) > MAX)
            if passage.oversized:
                # Headings are never cut: only headings of the cap's size leave no room for a word.
                assert len(re.findall(r"mark\d+|\bh\b", passage.text)) >= MAX
            # Only a passage's first block may be a level 1 or 2 heading.
            for mark in re.findall(r"mark\d+", passage.text):
                if parts[int(mark[4:])][0] <= 2:
                    assert passage.text.startswith(mark)
        assert {m for p in passages for m in re.findall(r"mark\d+", p.text)} == {
            f"mark{index}" for index in range(len(parts))
        }
        # Extracted text has no overlap, so every word of the page is in exactly one passage.
        source = [
            word
            for index, (_, extra, sizes) in enumerate(parts)
            for word in [f"mark{index}", *["h"] * extra, *(paragraph(size) for size in sizes)]
        ]
        assert [w for p in passages for w in p.text.split()] == " ".join(source).split()

    check()


@pytest.mark.parametrize(
    ("headings", "body"),
    [
        ([299], 252),
        ([299], 2),
        ([150, 150], 252),
    ],
    ids=["a paragraph ending in a sentence", "two words", "a chain of headings"],
)
def test_a_heading_that_leaves_room_for_one_word_does_not_repeat_the_paragraph(
    headings: list[int], body: int
) -> None:
    # The first piece holds the one word the heading leaves room for; it once repeated the block.
    levels = "".join(f"<h{3 + i}>{words(n, f'h{i}x')}</h{3 + i}>" for i, n in enumerate(headings))
    paragraph = " ".join(f"w{i}" for i in range(body - 1)) + " end."

    passages = passages_of("html", f"{levels}<p>{paragraph}</p>")

    assert [w for p in passages for w in p.text.split()] == (
        " ".join([*(words(n, f"h{i}x") for i, n in enumerate(headings)), paragraph]).split()
    )
    assert all(p.oversized == (count(p.text) > MAX) for p in passages)
    assert [p.oversized for p in passages] == [sum(headings) + 1 > MAX] + [False] * (
        len(passages) - 1
    )


def test_small_paragraphs_make_passages_that_each_repeat_the_last_one_before() -> None:
    paragraphs = [words(30, f"p{i}x") for i in range(40)]

    passages = passages_of("text", "\n\n".join(paragraphs))

    assert len(passages) > 4
    assert all(count(p.text) <= MAX for p in passages)
    for before, after in pairwise(passages):
        assert after.text.startswith(before.text.split("\n\n")[-1])
