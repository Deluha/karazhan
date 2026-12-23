"""The Curator's parsers: the registry, the decoding of bytes and what each parser reads."""

import codecs
import logging
import re
from collections.abc import Iterable

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from karazhan._parsers import PARSERS, Block, ParsedDocument, decode, looks_binary, parser_for
from karazhan._parsers.html import _FURNITURE, _ROOTS, _read, _root_of
from tests._documents import (
    GLUED_WORDS,
    HTML_BODIES,
    HTML_ELEMENTS,
    HTML_HEADS,
    HTML_RUN,
    MALFORMED_HTML,
    MARKDOWN_ELEMENTS,
    PYTHON_ELEMENTS,
    RST_ELEMENTS,
    TEXT_ELEMENTS,
    WORDS_IN_HTML,
    document_of,
)


def parse(name: str, text: str, path: str = "doc") -> ParsedDocument:
    return PARSERS[name]().parse(text, path)


def kinds(document: ParsedDocument) -> list[str]:
    return [block.kind for block in document.blocks]


def texts(document: ParsedDocument) -> list[str]:
    return [block.text for block in document.blocks]


def ranges(document: ParsedDocument) -> list[tuple[int, int]]:
    return [(block.start_line, block.end_line) for block in document.blocks]


# The registry and the decoding


def test_every_parser_is_registered_under_its_name_with_its_version() -> None:
    assert {name: parser.version for name, parser in PARSERS.items()} == {
        "html": 1,
        "markdown": 2,
        "python": 1,
        "rst": 1,
        "text": 1,
    }
    for name, parser in PARSERS.items():
        assert parser.name == name


def test_only_the_line_based_parsers_return_their_source_lines_verbatim() -> None:
    assert {name for name, parser in PARSERS.items() if parser.verbatim} == {
        "markdown",
        "rst",
        "text",
    }


def test_a_file_finds_its_parser_by_suffix_without_regard_to_case() -> None:
    expected = {
        "a.md": "markdown",
        "a.markdown": "markdown",
        "dir/A.MD": "markdown",
        "a.txt": "text",
        "a.text": "text",
        "a.rst": "rst",
        "a.html": "html",
        "a.HTM": "html",
        "src/a.py": "python",
        "a.pyi": "python",
    }
    for path, name in expected.items():
        parser = parser_for(path)
        assert parser is not None
        assert parser.name == name


def test_a_file_with_another_suffix_has_no_parser() -> None:
    for path in ("a.png", "Makefile", "a.md.bak", ".md", "dir.md/file"):
        assert parser_for(path) is None


def test_no_suffix_belongs_to_two_parsers() -> None:
    suffixes = [suffix for parser in PARSERS.values() for suffix in parser.suffixes]

    assert len(suffixes) == len(set(suffixes))


@pytest.mark.parametrize(
    ("data", "binary"),
    [
        (b"plain text\n", False),
        (b"", False),
        (b"ab\x00cd", True),
        (b"x" * 8192 + b"\x00", False),  # the NUL byte is past the first 8 KiB
        (b"x" * 8191 + b"\x00", True),
        ("hello\n".encode("utf-16"), False),  # UTF-16 is full of NUL bytes and says so
        (codecs.BOM_UTF16_BE + b"\x00h", False),
        (b"\xef\xbb\xbf\x00", True),  # a UTF-8 mark does not excuse a NUL byte
    ],
)
def test_a_nul_byte_in_the_first_8_kib_marks_a_file_binary_unless_it_is_utf16(
    data: bytes, binary: bool
) -> None:
    assert looks_binary(data) is binary


def test_utf8_is_read_as_it_is() -> None:
    assert decode("café".encode()) == ("café", "utf-8")


def test_a_utf8_byte_order_mark_is_removed() -> None:
    assert decode(codecs.BOM_UTF8 + "café".encode()) == ("café", "utf-8")


def test_utf16_is_found_by_its_byte_order_mark() -> None:
    assert decode("héllo\nworld".encode("utf-16-le").join([codecs.BOM_UTF16_LE, b""])) == (
        "héllo\nworld",
        "utf-16",
    )
    assert decode(codecs.BOM_UTF16_BE + "héllo".encode("utf-16-be")) == ("héllo", "utf-16")


def test_bytes_that_are_not_utf8_fall_back_to_cp1252() -> None:
    assert decode(b"caf\xe9 \x93quoted\x94") == ("café “quoted”", "cp1252")


def test_bytes_that_cp1252_leaves_undefined_fall_back_to_latin1() -> None:
    assert decode(b"a\x81b") == ("a\x81b", "latin-1")


def test_broken_utf16_falls_back_to_a_single_byte_encoding() -> None:
    text, encoding = decode(codecs.BOM_UTF16_LE + b"\x00\xd8")

    assert encoding == "cp1252"
    assert text.startswith("ÿþ")


def test_line_endings_become_newlines_so_line_numbers_match_an_editor() -> None:
    assert decode(b"a\r\nb\rc\nd") == ("a\nb\nc\nd", "utf-8")
    assert decode("a\r\nb".encode("utf-16"))[0] == "a\nb"


# Markdown


def test_markdown_reads_every_construct_as_its_own_block() -> None:
    text = """# Title
intro

## Section ##
- one
  continued
- two
1. first
2) second

| a | b |
|---|---|
| 1 | 2 |

```py
code
```
"""
    document = parse("markdown", text, "guide.md")

    assert kinds(document) == [
        "heading",
        "paragraph",
        "heading",
        "list_item",
        "list_item",
        "list_item",
        "list_item",
        "table",
        "code",
    ]
    assert [b.level for b in document.blocks][:3] == [1, 0, 2]
    assert document.blocks[2].heading_path == ("Title", "Section")
    assert document.blocks[3].text == "- one\n  continued"
    assert document.blocks[7].text == "| a | b |\n|---|---|\n| 1 | 2 |"
    assert document.blocks[8].text == "```py\ncode\n```"


def test_markdown_title_is_the_first_level_one_heading() -> None:
    assert parse("markdown", "## Later\n# Main\n").title == "Main"


def test_markdown_title_falls_back_to_the_first_heading_then_the_file_name() -> None:
    assert parse("markdown", "text\n\n### Deep\n").title == "Deep"
    assert parse("markdown", "just text\n", "notes/readme.md").title == "readme"


def test_markdown_front_matter_is_one_paragraph_over_its_lines_and_gives_the_title() -> None:
    text = "---\ntitle: 'Quoted title'\ntags: [a]\n---\n# Heading\n"

    document = parse("markdown", text)

    assert document.title == "Quoted title"
    assert kinds(document) == ["paragraph", "heading"]
    assert ranges(document) == [(1, 4), (5, 5)]
    front_matter = document.blocks[0]
    assert front_matter.text == "---\ntitle: 'Quoted title'\ntags: [a]\n---"
    assert (front_matter.heading_path, front_matter.level) == ((), 0)


@pytest.mark.parametrize("text", ["---\n---\nbody\n", "---\n\n  \n...\nbody\n"])
def test_empty_markdown_front_matter_is_no_block(text: str) -> None:
    assert texts(parse("markdown", text)) == ["body"]


def test_markdown_front_matter_without_a_title_leaves_the_heading_to_name_it() -> None:
    document = parse("markdown", "---\nauthor: me\n...\n# Heading\n")

    assert document.title == "Heading"
    assert ranges(document) == [(1, 3), (4, 4)]


def test_a_markdown_rule_on_the_first_line_without_a_closing_one_is_not_front_matter() -> None:
    document = parse("markdown", "---\ntext\n")

    assert texts(document) == ["text"]


def test_markdown_headings_inside_a_fence_are_not_headings() -> None:
    document = parse("markdown", "# Real\n\n```\n# not a heading\n\n## nor this\n```\nafter\n")

    assert kinds(document) == ["heading", "code", "paragraph"]
    assert document.blocks[1].text == "```\n# not a heading\n\n## nor this\n```"
    assert document.blocks[2].heading_path == ("Real",)


def test_markdown_a_fence_closes_only_with_its_own_character_and_enough_of_it() -> None:
    document = parse("markdown", "````\n```\ninner\n```\n````\nafter\n")

    assert kinds(document) == ["code", "paragraph"]
    assert ranges(document) == [(1, 5), (6, 6)]
    assert kinds(parse("markdown", "~~~\n```\n~~~\n")) == ["code"]


def test_markdown_an_unclosed_fence_runs_to_the_end_of_the_file() -> None:
    document = parse("markdown", "text\n\n```\ncode\n\n# still code\n\n")

    assert kinds(document) == ["paragraph", "code"]
    assert document.blocks[1].text == "```\ncode\n\n# still code"
    assert document.blocks[1].end_line == 6


def test_markdown_setext_headings_have_levels_one_and_two() -> None:
    document = parse("markdown", "Top\n===\n\nSub\n---\n\ntext\n")

    assert [(b.kind, b.level, b.text) for b in document.blocks] == [
        ("heading", 1, "Top\n==="),
        ("heading", 2, "Sub\n---"),
        ("paragraph", 0, "text"),
    ]
    assert document.blocks[1].heading_path == ("Top", "Sub")


def test_a_markdown_setext_underline_makes_the_line_above_it_the_heading() -> None:
    document = parse("markdown", "first line\nsecond line\n---\n")

    assert [(b.kind, b.text) for b in document.blocks] == [
        ("paragraph", "first line"),
        ("heading", "second line\n---"),
    ]


def test_markdown_a_thematic_break_is_not_a_block() -> None:
    document = parse("markdown", "one\n\n***\n\ntwo\n\n- - -\n")

    assert texts(document) == ["one", "two"]


def test_markdown_closing_hashes_leave_the_heading_text() -> None:
    document = parse("markdown", "## Title ##\n### Other #\n#\n")

    assert document.blocks[0].heading_path == ("Title",)
    assert document.blocks[1].heading_path == ("Title", "Other")


def test_markdown_a_heading_closes_the_headings_at_its_level_and_below() -> None:
    document = parse("markdown", "# A\n## B\n### C\n## D\n# E\ntext\n")

    assert [b.heading_path for b in document.blocks] == [
        ("A",),
        ("A", "B"),
        ("A", "B", "C"),
        ("A", "D"),
        ("E",),
        ("E",),
    ]


def test_markdown_a_list_item_keeps_its_indented_lines_and_blank_lines_between() -> None:
    text = "- item\n\n  second paragraph\n  - nested\n- next\n\nafter\n"

    document = parse("markdown", text)

    assert [(b.kind, b.start_line, b.end_line) for b in document.blocks] == [
        ("list_item", 1, 4),
        ("list_item", 5, 5),
        ("paragraph", 7, 7),
    ]


def test_markdown_a_table_ends_at_the_first_line_without_a_pipe() -> None:
    document = parse("markdown", "intro\n| a | b |\n| - | - |\n| 1 | 2 |\n| 3 | 4 |\nafter\n")

    assert kinds(document) == ["paragraph", "table", "paragraph"]
    assert ranges(document) == [(1, 1), (2, 5), (6, 6)]


def test_markdown_a_line_with_a_pipe_but_no_delimiter_row_is_a_paragraph() -> None:
    assert kinds(parse("markdown", "a | b\nc | d\n")) == ["paragraph"]


def test_markdown_an_ordered_list_cuts_a_paragraph_only_from_one() -> None:
    assert kinds(parse("markdown", "text\n2. not a list\n")) == ["paragraph"]
    assert kinds(parse("markdown", "text\n1. a list\n")) == ["paragraph", "list_item"]


def test_markdown_text_is_the_source_lines_with_the_line_endings_of_decode() -> None:
    source, _ = decode(b"# Title\r\n\r\nline one\r\nline two\r\n")

    document = parse("markdown", source)

    assert texts(document) == ["# Title", "line one\nline two"]
    assert ranges(document) == [(1, 1), (3, 4)]


def test_markdown_an_empty_file_has_no_blocks_and_the_stem_for_a_title() -> None:
    document = parse("markdown", "", "empty.md")

    assert document.blocks == ()
    assert document.title == "empty"


# Plain text


def test_text_splits_paragraphs_at_blank_lines_and_keeps_them_verbatim() -> None:
    document = parse("text", "# not a heading\nsecond\n\n  \n\nthird\n", "notes/todo.txt")

    assert document.title == "todo"
    assert [
        (b.kind, b.start_line, b.end_line, b.text, b.heading_path) for b in document.blocks
    ] == [
        ("paragraph", 1, 2, "# not a heading\nsecond", ()),
        ("paragraph", 6, 6, "third", ()),
    ]


# reStructuredText


RST = """Title
=====

Intro paragraph.

Section
-------

- item
  more
#. auto
1. numbered

Text ending with::

    literal line

      indented more

.. code-block:: python

   print("hi")

   print("again")

.. a comment
   spanning two lines

+-----+-----+
| a   | b   |
+=====+=====+
| 1   | 2   |
+-----+-----+

=====  =====
a      b
=====  =====
1      2
=====  =====

After.
"""


def test_rst_reads_every_construct_as_its_own_block() -> None:
    document = parse("rst", RST, "guide.rst")

    assert [(b.kind, b.start_line, b.end_line) for b in document.blocks] == [
        ("heading", 1, 2),
        ("paragraph", 4, 4),
        ("heading", 6, 7),
        ("list_item", 9, 10),
        ("list_item", 11, 11),
        ("list_item", 12, 12),
        ("paragraph", 14, 14),
        ("code", 16, 18),
        ("code", 20, 24),
        ("table", 29, 33),
        ("table", 35, 39),
        ("paragraph", 41, 41),
    ]
    assert document.blocks[7].text == "    literal line\n\n      indented more"
    assert (
        document.blocks[8].text == '.. code-block:: python\n\n   print("hi")\n\n   print("again")'
    )
    assert document.blocks[11].heading_path == ("Title", "Section")


def test_rst_heading_text_keeps_its_adornment_and_the_title_is_the_first_section() -> None:
    document = parse("rst", "Intro\n\n=====\nTitle\n=====\n\nSub\n---\n", "x.rst")

    assert document.title == "Title"
    assert [(b.text, b.level) for b in document.blocks if b.kind == "heading"] == [
        ("=====\nTitle\n=====", 1),
        ("Sub\n---", 2),
    ]


def test_rst_levels_follow_the_order_each_adornment_style_first_appears() -> None:
    text = "AAA\n===\n\nBBB\n---\n\nCCC\n===\n\nDDD\n~~~\n\nEEE\n---\n\n===\nFFF\n===\n"

    levels = [(b.heading_path[-1], b.level) for b in parse("rst", text).blocks]

    assert levels == [("AAA", 1), ("BBB", 2), ("CCC", 1), ("DDD", 3), ("EEE", 2), ("FFF", 4)]


def test_rst_an_underline_shorter_than_its_title_is_no_heading() -> None:
    document = parse("rst", "A long title\n====\n\ntext\n")

    assert [b.kind for b in document.blocks] == ["paragraph", "paragraph"]


def test_rst_without_a_section_the_title_is_the_file_name() -> None:
    assert parse("rst", "text only\n", "docs/notes.rst").title == "notes"


def test_rst_comments_and_transitions_are_dropped_and_other_markup_is_not_a_directive() -> None:
    text = "text\n\n..\n   hidden comment\n\n.. _target: http://example.org\n\n----------\n\nmore\n"

    document = parse("rst", text)

    assert texts(document) == ["text", "more"]


def test_rst_a_directive_with_options_is_one_block() -> None:
    text = ".. image:: pic.png\n   :alt: a picture\n\n   caption words\n\nnext\n"

    document = parse("rst", text)

    assert kinds(document) == ["code", "paragraph"]
    assert ranges(document) == [(1, 4), (6, 6)]


def test_rst_a_paragraph_ending_in_two_colons_without_an_indented_block_stands_alone() -> None:
    document = parse("rst", "Look::\n\nnot indented\n")

    assert kinds(document) == ["paragraph", "paragraph"]


def test_rst_a_list_item_does_not_take_the_paragraph_after_a_blank_line() -> None:
    document = parse("rst", "- one\n\n  inside\n\noutside\n")

    assert [(b.kind, b.end_line) for b in document.blocks] == [("list_item", 3), ("paragraph", 5)]


# HTML


def test_html_reads_headings_paragraphs_code_lists_and_tables() -> None:
    page = """<html><head><title>Page &amp; more</title></head>
<body>
<h1>Main   <em>heading</em></h1>
<p>One
 and &lt;two&gt;.</p>
<pre>
  indented
    code
</pre>
<ul>
<li>apple</li>
<li>pear</li>
</ul>
<table>
<tr><th>Name</th><th>Qty</th></tr>
<tr><td>apple</td><td>3</td></tr>
</table>
<h2>Next</h2>
<div>loose div</div>
</body></html>
"""
    document = parse("html", page, "page.html")

    assert document.title == "Page & more"
    assert [(b.kind, b.text, b.level) for b in document.blocks] == [
        ("heading", "Main heading", 1),
        ("paragraph", "One and <two>.", 0),
        ("code", "  indented\n    code", 0),
        ("list_item", "apple", 0),
        ("list_item", "pear", 0),
        ("table", "Name | Qty\napple | 3", 0),
        ("heading", "Next", 2),
        ("paragraph", "loose div", 0),
    ]
    assert document.blocks[1].heading_path == ("Main heading",)
    assert document.blocks[7].heading_path == ("Main heading", "Next")


def test_html_blocks_carry_the_lines_of_their_tags_and_text() -> None:
    page = (
        "<body>\n<h1>Head</h1>\n\n<p>\n  one\n  two\n</p>\n<pre>\ncode\n\nmore\n</pre>\n</body>\n"
    )

    document = parse("html", page)

    assert ranges(document) == [(2, 2), (4, 6), (8, 11)]


def test_html_title_falls_back_to_the_first_h1_then_the_file_name() -> None:
    assert parse("html", "<h2>Two</h2><h1>One</h1>", "a.html").title == "One"
    assert parse("html", "<p>text</p>", "dir/a.html").title == "a"
    assert parse("html", "<title> </title><h1>One</h1>").title == "One"


def test_html_reads_only_main_when_the_page_has_one() -> None:
    page = (
        "<body><article>article text</article><div>outside</div>"
        "<main><p>main text</p><article>inner</article></main><p>after</p></body>"
    )

    assert texts(parse("html", page)) == ["main text", "inner"]


def test_html_reads_every_top_level_article_when_there_is_no_main() -> None:
    page = (
        "<body><p>before</p><article><p>first</p></article><div>between</div>"
        "<article>second</article><article><h2>Third</h2><p>third text</p></article>"
        "<p>after</p></body>"
    )

    document = parse("html", page)

    assert texts(document) == ["first", "second", "Third", "third text"]
    assert document.blocks[-1].heading_path == ("Third",)


def test_html_drops_the_page_chrome_between_articles() -> None:
    page = (
        "<body><header>site</header><nav>menu</nav><article><p>one</p></article>"
        "<aside>side</aside><footer>foot</footer><article><p>two</p></article></body>"
    )

    assert texts(parse("html", page)) == ["one", "two"]


@pytest.mark.parametrize("furniture", ["aside", "nav", "header", "footer"])
def test_html_an_article_inside_the_page_furniture_is_not_read(furniture: str) -> None:
    page = (
        f"<body><article><p>one</p></article><{furniture}><article>teaser</article></{furniture}>"
        "<article><p>two</p></article></body>"
    )

    assert texts(parse("html", page)) == ["one", "two"]


def test_html_a_page_whose_only_article_is_in_an_aside_is_read_from_its_body() -> None:
    page = "<body><p>real</p><aside><article>teaser</article></aside></body>"

    assert texts(parse("html", page)) == ["real"]


def test_html_an_article_inside_an_aside_inside_an_article_leaves_the_outer_one_closing() -> None:
    page = (
        "<body><article><aside><article>x</article></aside><p>y</p></article>"
        "<p>outside</p><article><p>z</p></article></body>"
    )

    assert texts(parse("html", page)) == ["y", "z"]


def test_html_an_article_in_another_article_is_read_once() -> None:
    page = (
        "<body><article><p>outer</p><article><p>inner</p></article><p>tail</p></article>"
        "<article><p>next</p></article></body>"
    )

    assert texts(parse("html", page)) == ["outer", "inner", "tail", "next"]


def test_html_the_headings_of_one_article_do_not_sit_over_the_next() -> None:
    page = "<article><h1>One</h1><p>a</p></article><article><p>b</p></article>"

    assert [b.heading_path for b in parse("html", page).blocks] == [("One",), ("One",), ()]


def test_html_reads_only_main_even_when_articles_and_sections_lie_beside_it() -> None:
    page = (
        "<body><article>one</article><section><p>section text</p></section>"
        "<main><p>main text</p></main><article>two</article></body>"
    )

    assert texts(parse("html", page)) == ["main text"]


def test_html_reads_the_body_when_there_is_neither_main_nor_article() -> None:
    page = "<html><head><title>T</title></head><body><p>in body</p></body></html><p>trailing</p>"

    assert texts(parse("html", page)) == ["in body"]


def test_html_without_a_body_reads_everything_but_the_head() -> None:
    page = "<head><title>T</title><style>p {}</style></head><h1>H</h1>loose<p>para</p>"

    document = parse("html", page)

    assert texts(document) == ["H", "loose", "para"]
    assert kinds(document) == ["heading", "paragraph", "paragraph"]


def test_html_drops_the_content_of_page_furniture() -> None:
    page = """<header><p>site header</p></header>
<main>
<nav><ul><li>menu <nav>inner</nav> item</li></ul></nav>
<script>var a = "<p>not text</p>";</script>
<style>p { color: red }</style>
<noscript>enable scripts</noscript>
<template><p>template text</p></template>
<aside>side note</aside>
<p>kept</p>
</main>
<footer>footer text</footer>"""

    assert texts(parse("html", page)) == ["kept"]


def test_html_a_page_header_and_footer_are_dropped_when_there_is_no_main_or_article() -> None:
    page = "<body><header><h1>Site</h1></header><p>kept</p><footer>footer text</footer></body>"

    assert texts(parse("html", page)) == ["kept"]


def test_html_an_articles_own_header_and_footer_are_kept_and_the_page_ones_are_not() -> None:
    page = """<body>
<header><h1>Site name</h1><nav>menu</nav></header>
<article>
<header><h1>Install guide</h1><p>by the team</p></header>
<h2>Linux</h2>
<p>linux steps</p>
<footer>last edited today</footer>
</article>
<footer>copyright</footer>
</body>"""

    document = parse("html", page)

    assert document.title == "Install guide"
    assert texts(document) == [
        "Install guide",
        "by the team",
        "Linux",
        "linux steps",
        "last edited today",
    ]
    assert document.blocks[-1].heading_path == ("Install guide", "Linux")


def test_html_the_header_inside_main_is_kept_too() -> None:
    page = "<header>site</header><main><header><h1>Doc</h1></header><p>text</p></main>"

    assert texts(parse("html", page)) == ["Doc", "text"]


@pytest.mark.parametrize("furniture", ["header", "footer", "nav", "aside"])
@pytest.mark.parametrize("root", ["main", "article"])
def test_html_furniture_that_is_never_closed_does_not_empty_the_page(
    furniture: str, root: str
) -> None:
    page = f"<body><{furniture}><p>site</p><{root}><p>content</p></{root}></body>"

    assert texts(parse("html", page)) == ["content"]


def test_html_furniture_closed_out_of_order_does_not_empty_the_page() -> None:
    page = "<body><nav><p>n</p></aside><main><p>m</p></main></nav></body>"

    assert texts(parse("html", page)) == ["m"]


def test_html_both_passes_end_furniture_at_the_end_tag_of_its_own_tag() -> None:
    # A stray end tag of another element does not close it, and a nested one does not open another.
    page = "<body><aside><nav>x</aside><main><p>m</p></main><p>after</p></body>"

    assert texts(parse("html", page)) == ["m"]


def test_html_a_page_with_text_only_in_its_furniture_is_read_from_it() -> None:
    page = "<body><nav><p>menu</p></nav><script>var a;</script></body>"

    assert texts(parse("html", page)) == ["menu"]


def test_html_a_head_that_is_never_closed_ends_at_the_body() -> None:
    page = "<html><head><title>T</title><body><p>text</p></body>"

    assert texts(parse("html", page)) == ["text"]


def test_html_a_head_that_is_never_closed_ends_at_the_first_tag_not_of_a_head() -> None:
    # Valid HTML5 with the optional tags left out: no </head>, no <body>.
    page = (
        "<!doctype html><html><head><meta charset=utf-8><title>T</title>"
        "<h1>Hi</h1><p>text</p></html>"
    )

    document = parse("html", page)

    assert texts(document) == ["Hi", "text"]
    assert document.title == "T"


@pytest.mark.parametrize(
    "head_tag",
    [
        "<meta charset=utf-8>",
        "<link rel=x>",
        "<base href=/>",
        "<title>T</title>",
        "<style>c</style>",
        "<script>s</script>",
    ],
)
def test_html_a_head_never_closed_holds_each_of_its_own_tags(head_tag: str) -> None:
    # No <body>: only the head rule keeps the text between a head's tags out of the page.
    page = f"<head>{head_tag}stray<p>text</p>"

    assert texts(parse("html", page)) == ["text"]


@pytest.mark.parametrize("holder", ["noscript", "template"])
def test_html_a_head_never_closed_holds_its_noscript_and_template(holder: str) -> None:
    # An <img> inside the holder must not end the head: the text after it is still the head's.
    page = f"<head><title>T</title><{holder}><img src=x></{holder}>stray<p>text</p>"

    assert texts(parse("html", page)) == ["text"]


@pytest.mark.parametrize(
    ("page", "expected"),
    [
        (
            "<html><head><title>T</title><template><body></body></template></head>"
            "<body><h1>Post</h1><p>Real content</p></body></html>",
            ["Post", "Real content"],
        ),
        (
            "<html><head><title>T</title><template><body><p>card</p></body></template></head>"
            "<body><h1>Post</h1><p>Real content</p></body></html>",
            ["Post", "Real content"],
        ),
        (
            "<html><head><title>T</title><noscript><body><p>Please enable JavaScript</p></body>"
            "</noscript></head><body><h1>Post</h1><p>Real content</p></body></html>",
            ["Post", "Real content"],
        ),
        (
            "<head><title>T</title><noscript><body></body></noscript><p>Real content</p>",
            ["Real content"],
        ),
    ],
)
def test_html_a_body_inside_a_heads_noscript_or_template_does_not_end_it(
    page: str, expected: list[str]
) -> None:
    assert texts(parse("html", page)) == expected


@pytest.mark.parametrize(
    ("page", "expected"),
    [
        (
            "<html><head><title>T</title><noscript><img src=x><body><h1>Post</h1>"
            "<p>Real content</p></body></html>",
            ["Post", "Real content"],
        ),
        (
            "<head><title>T</title><template><div>x</div><body><h1>Post</h1><p>Real content</p>",
            ["Post", "Real content"],
        ),
        (  # read from its <main> as any page is, not from the whole body
            "<head><title>T</title><noscript><img src=x><body><p>outside</p>"
            "<main><p>Post</p></main>",
            ["Post"],
        ),
    ],
)
def test_html_a_body_ends_a_head_inside_its_noscript_or_template_when_nothing_else_reads(
    page: str, expected: list[str]
) -> None:
    assert texts(parse("html", page)) == expected


@pytest.mark.parametrize(
    ("page", "expected"),
    [
        (  # a site header, then a nav never closed
            "<html><head><title>T</title><noscript><img src=x><body><header><h1>Blog</h1></header>"
            "<nav><a>Home</a><p>The real post text.</p></body></html>",
            ["Home", "The real post text."],
        ),
        (
            "<html><head><title>T</title><noscript><img src=x><body><h1>Post</h1>"
            "<aside><a>Home</a><p>The real post text.</p></body></html>",
            ["Post", "Home", "The real post text."],
        ),
        (
            "<html><head><title>T</title><noscript><img src=x><body><p>Lede</p>"
            "<header><p>Site</p></header><header><main><p>Body</p></main>",
            ["Lede", "Body"],
        ),
        (  # the body that ends the head is met only once the nav is kept, in the last steps
            "<nav><head><noscript><body>H <body><article><div><div>A</div><footer>B<br></nav>"
            "</article>",
            ["A", "B"],
        ),
        (  # a body met in an earlier read still gates the second pass, not only the last read's
            "<aside><noscript></aside><head><noscript><body><p>Text</p>",
            ["Text"],
        ),
    ],
)
def test_html_a_body_ending_a_head_reads_the_chrome_never_closed_after_it(
    page: str, expected: list[str]
) -> None:
    assert texts(parse("html", page)) == expected


@pytest.mark.parametrize(
    ("torn", "closed"),
    [
        (
            "<head><title>T</title><noscript><img src=x>",
            "<head><title>T</title><noscript><img src=x></noscript></head>",
        ),
        (
            "<head><title>T</title><template><div>x</div>",
            "<head><title>T</title><template><div>x</div></template></head>",
        ),
    ],
)
@settings(max_examples=200)
@given(body=HTML_BODIES)
def test_html_a_head_holder_left_open_before_the_body_reads_the_words_it_does_closed(
    torn: str, closed: str, body: str
) -> None:
    def words(head: str) -> list[str]:
        document = parse("html", f"<html>{head}<body>{body}</body></html>")
        return [w for block in document.blocks for w in WORDS_IN_HTML.findall(block.text)]

    assert words(torn) == words(closed)


@settings(max_examples=200)
@given(st.sampled_from(HTML_HEADS), HTML_RUN, st.sampled_from(["", "</body></html>"]))
def test_html_a_page_whose_body_has_text_is_never_empty(head: str, run: str, end: str) -> None:
    page = f"<html>{head}<body>{run}{end}"

    document = parse("html", page)

    assert bool(document.blocks) == bool(WORDS_IN_HTML.search(run))


@pytest.mark.parametrize("site", ["header", "footer"])
@pytest.mark.parametrize("chrome", ["nav", "aside"])
def test_html_chrome_that_is_never_closed_is_read_after_a_site_header_or_footer(
    site: str, chrome: str
) -> None:
    page = (
        "<html><head><title>Post</title></head><body>"
        f"<{site}><h1>Blog</h1></{site}><{chrome}><a>Home</a><p>The real post text.</p>"
        "</body></html>"
    )

    document = parse("html", page)

    assert texts(document) == ["Home", "The real post text."]
    assert document.title == "Post"


def test_html_a_heading_in_the_site_header_is_not_the_title_of_a_page_without_one() -> None:
    page = "<body><header><h1>Blog</h1></header><nav><a>Home</a><p>The real post text.</p></body>"

    document = parse("html", page)

    assert "The real post text." in texts(document)
    assert document.title == "doc"  # no <title> and no heading left: the file name


@pytest.mark.parametrize("chrome", ["nav", "aside", "header", "footer"])
def test_html_chrome_that_is_never_closed_is_read_with_the_text_before_it(chrome: str) -> None:
    page = f"<p>intro</p><{chrome}>menu<p>real</p>"

    assert texts(parse("html", page)) == ["intro", "menu", "real"]


def test_html_an_empty_article_does_not_hide_the_body_when_the_teaser_is_in_an_aside() -> None:
    page = (
        "<body><aside><article><p>Related teaser</p></article></aside><article></article>"
        "<div>Real text</div></body>"
    )

    assert texts(parse("html", page)) == ["Real text"]


def test_html_an_empty_main_does_not_hide_the_body() -> None:
    assert texts(parse("html", "<body><p>text</p><main></main></body>")) == ["text"]


def test_html_only_the_chrome_that_is_never_closed_is_read_and_the_closed_before_it_is_not() -> (
    None
):
    page = "<body><nav>menu</nav><p>a</p><nav>more<p>b</p></body>"

    assert texts(parse("html", page)) == ["a", "more", "b"]


def test_html_chrome_never_closed_in_turn_is_read_one_name_at_a_time() -> None:
    page = "<body><header>h</header><p>a</p><aside>s<nav>n<p>b</p></body>"

    assert texts(parse("html", page)) == ["a", "s", "n", "b"]


def test_html_kept_furniture_does_not_run_into_its_neighbours() -> None:
    page = "<header>Site title</header><footer>Copyright</footer>"

    assert texts(parse("html", page)) == ["Site title", "Copyright"]


@pytest.mark.parametrize("tag", ["header", "footer"])
def test_html_an_articles_own_header_or_footer_does_not_run_into_its_text(tag: str) -> None:
    page = f"<article><{tag}><span>By Ann</span></{tag}>Body text</article>"

    assert texts(parse("html", page)) == ["By Ann", "Body text"]


@pytest.mark.parametrize("tag", ["header", "footer"])
def test_html_a_kept_header_or_footer_inside_a_heading_leaves_it_a_heading(tag: str) -> None:
    page = f"<article><h1>A<{tag}>B</{tag}>C</h1><p>x</p></article>"

    document = parse("html", page)

    assert [(b.kind, b.text) for b in document.blocks] == [("heading", "A B C"), ("paragraph", "x")]
    assert document.title == "A B C"


@pytest.mark.parametrize("tag", ["header", "footer", "nav", "aside"])
def test_html_chrome_never_closed_inside_a_heading_leaves_it_a_heading(tag: str) -> None:
    page = f"<article><h1>A<{tag}>B</h1><p>x</p></article>"

    document = parse("html", page)

    assert [(b.kind, b.text) for b in document.blocks] == [("heading", "A B"), ("paragraph", "x")]


def test_html_a_div_inside_a_heading_still_ends_it() -> None:
    document = parse("html", "<body><h1>A<div>B</div></h1></body>")

    assert [(b.kind, b.text) for b in document.blocks] == [("heading", "A"), ("paragraph", "B")]


@pytest.mark.parametrize("chrome", ["nav", "aside", "header", "footer"])
def test_html_chrome_that_is_never_closed_does_not_run_into_the_text_before_it(
    chrome: str,
) -> None:
    page = f"<span>intro</span><{chrome}>menu"

    assert texts(parse("html", page)) == ["intro", "menu"]


def test_html_a_script_that_is_never_closed_is_not_read_as_text() -> None:
    assert texts(parse("html", "<p>a</p><script>var x = 1;")) == ["a"]


@pytest.mark.parametrize("chrome", ["nav", "aside", "header", "footer"])
def test_html_closed_chrome_is_left_out_as_before(chrome: str) -> None:
    page = f"<body><p>a</p><{chrome}><p>junk</p></{chrome}><p>b</p></body>"

    assert texts(parse("html", page)) == ["a", "b"]


def test_html_a_kept_element_does_not_change_the_root_the_first_read_chose() -> None:
    page = (
        "<body><h1>Post</h1><p>Real content</p><aside><h2>Related</h2>"
        "<article><p>Teaser</p></article></body>"
    )

    document = parse("html", page)

    assert texts(document) == ["Post", "Real content", "Related", "Teaser"]
    assert document.title == "Post"


@pytest.mark.parametrize("chrome", ["footer", "nav"])
def test_html_teasers_in_a_kept_element_do_not_replace_the_page(chrome: str) -> None:
    page = (
        f"<body><h1>Post</h1><p>Real content</p><{chrome}>"
        "<article><p>One</p></article><article><p>Two</p></article></body>"
    )

    document = parse("html", page)

    assert texts(document) == ["Post", "Real content", "One", "Two"]
    assert document.title == "Post"


def test_html_a_main_inside_a_kept_element_does_not_replace_the_page_without_a_root() -> None:
    page = "<p>Real content</p><nav>menu<main><p>Teaser</p></main>"

    assert texts(parse("html", page)) == ["Real content", "menu", "Teaser"]


@pytest.mark.parametrize(
    "page",
    [
        "<body><nav>menu<h1>Post</h1><p>Real content</p><aside>Related"
        "<article><p>Teaser</p></article></body>",
        "<body><header>Site<h1>Post</h1><p>Real content</p><footer>more"
        "<main><p>Teaser</p></main></body>",
    ],
)
def test_html_the_first_read_that_has_text_keeps_its_root_when_the_reads_before_it_were_empty(
    page: str,
) -> None:
    # The first read, with no kept element, has no text; the second has, and the root it chose
    # stays: a teaser in the element the third read adds does not replace the page.
    assert {"Post", "Real content"} <= set(texts(parse("html", page)))


def test_html_an_empty_first_read_lets_the_reads_after_it_choose_the_root() -> None:
    page = "<header>site</header><nav>menu<main>Post"

    assert texts(parse("html", page)) == ["Post"]


def test_html_a_page_with_text_in_its_header_does_not_index_its_menus() -> None:
    page = "<nav>Home About</nav><header>Site title</header>"

    assert texts(parse("html", page)) == ["Site title"]


def test_html_an_empty_main_does_not_bring_the_menus_back_when_the_header_has_text() -> None:
    page = "<main></main><nav>Home About</nav><header>Site title</header>"

    assert texts(parse("html", page)) == ["Site title"]


def test_html_a_page_with_text_only_in_its_menus_is_read_from_them() -> None:
    assert texts(parse("html", "<header></header><nav>Home About</nav>")) == ["Home About"]


def test_html_an_empty_main_is_not_read_when_the_body_has_text_beside_the_furniture() -> None:
    page = "<body><header>Site</header><p>text</p><main></main><footer>Copyright</footer></body>"

    assert texts(parse("html", page)) == ["text"]


def test_html_an_article_in_the_header_is_read_when_the_page_has_no_other_text() -> None:
    page = "<header><h1>Site</h1><article><p>Post</p></article></header><nav>menu</nav>"

    assert texts(parse("html", page)) == ["Post"]


def test_html_an_empty_main_in_the_menus_does_not_hide_their_text() -> None:
    assert texts(parse("html", "<nav><main></main>Home About</nav>")) == ["Home About"]


def _words(blocks: Iterable[Block]) -> set[str]:
    return {w for block in blocks for w in WORDS_IN_HTML.findall(block.text)}


def _first_read_with_text(page: str) -> set[str]:
    """The words of the first read of the page that has text, as the parser makes its reads."""
    kept: dict[str, int] = {}
    root = _root_of(page, _FURNITURE, kept, _ROOTS)
    read = _read(page, _FURNITURE, kept, root)
    while not read.blocks and (open_chrome := read.open_chrome) and open_chrome[0] not in kept:
        kept[open_chrome[0]] = open_chrome[1]
        root = _root_of(page, _FURNITURE, kept, _ROOTS)
        read = _read(page, _FURNITURE, kept, root)
    return _words(read.blocks)


@settings(max_examples=300)
@given(MALFORMED_HTML)
def test_html_a_page_never_loses_a_word_of_the_first_read_that_has_text(page: str) -> None:
    assert _first_read_with_text(page) <= _words(parse("html", page).blocks)


@settings(max_examples=300)
@given(MALFORMED_HTML)
def test_html_a_page_never_runs_two_words_together(page: str) -> None:
    for block in parse("html", page).blocks:
        assert not GLUED_WORDS.search(block.text)


def test_html_nested_lists_give_each_item_its_own_block() -> None:
    page = "<ul><li>outer<ul><li>inner</li></ul>tail</li><li>second<p>para in item</p></li></ul>"

    document = parse("html", page)

    assert [(b.kind, b.text) for b in document.blocks] == [
        ("list_item", "outer"),
        ("list_item", "inner"),
        ("paragraph", "tail"),
        ("list_item", "second para in item"),
    ]


def test_html_a_table_cell_may_hold_markup_and_a_nested_table_that_runs_on_in_it() -> None:
    inner = "<table><tr><td>x</td></tr></table>"
    page = f"<table><tr><td><b>a</b> b</td><td>{inner}</td></tr></table>after"

    document = parse("html", page)

    assert [(b.kind, b.text) for b in document.blocks] == [
        ("table", "a b | x"),
        ("paragraph", "after"),
    ]


def test_html_a_script_inside_a_table_does_not_end_the_table() -> None:
    page = "<table><tr><td>a<script>var x;</script></td><td>b</td></tr></table>"

    assert texts(parse("html", page)) == ["a | b"]


def test_html_a_page_with_only_a_comment_has_no_blocks() -> None:
    assert parse("html", "<!-- nothing --><!doctype html>").blocks == ()


# Python


PYTHON = '''#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Tower things.

More about them.
"""
# top comment
# continues here
import os  # trailing comment

# noqa: E501
# type: ignore
# pragma: no cover
# fmt: off
# ruff: noqa

class Tower:
    """The tower."""

    # about open
    #
    #   indented
    def open(self):
        """Open it.

            Indented detail.
        """
        def helper():
            """Help."""
        # inside open
        return os

    async def close(self):
        """Close it."""
'''


def test_python_docstrings_and_comments_become_blocks_in_document_order() -> None:
    document = parse("python", PYTHON, "pkg/tower.py")

    assert [(b.kind, b.start_line, b.end_line, b.heading_path) for b in document.blocks] == [
        ("docstring", 3, 6, ()),
        ("comment", 7, 8, ()),
        ("docstring", 18, 18, ("Tower",)),
        ("comment", 20, 22, ("Tower",)),
        ("docstring", 24, 27, ("Tower", "open")),
        ("docstring", 29, 29, ("Tower", "open", "helper")),
        ("comment", 30, 30, ("Tower", "open")),
        ("docstring", 34, 34, ("Tower", "close")),
    ]


def test_python_docstrings_are_cleaned_and_comments_lose_their_marker() -> None:
    document = parse("python", PYTHON, "tower.py")

    assert document.blocks[0].text == "Tower things.\n\nMore about them."
    assert document.blocks[1].text == "top comment\ncontinues here"
    assert document.blocks[3].text == "about open\n\n  indented"
    assert document.blocks[4].text == "Open it.\n\nIndented detail."


def test_python_title_is_the_first_line_of_the_module_docstring_or_the_file_name() -> None:
    assert parse("python", PYTHON, "pkg/tower.py").title == "Tower things."
    assert parse("python", "x = 1\n", "pkg/tower.py").title == "tower.py"
    assert parse("python", "def f():\n    '''Not module.'''\n", "a/b.pyi").title == "b.pyi"


def test_python_shebang_encoding_declaration_tool_directives_and_inline_comments_are_dropped() -> (
    None
):
    text = (
        "#!/usr/bin/python\n# coding=latin-1\nx = 1  # inline\n# noqa\n# ruff: noqa: E501\n# kept\n"
    )

    document = parse("python", text)

    assert texts(document) == ["kept"]


def test_python_a_dropped_directive_ends_the_run_of_comments_before_it() -> None:
    document = parse("python", "# one\n# noqa\n# two\n")

    assert [(b.start_line, b.text) for b in document.blocks] == [(1, "one"), (3, "two")]


def test_python_a_comment_run_is_not_continued_across_a_code_line() -> None:
    document = parse("python", "# one\nx = 1\n# two\n")

    assert [(b.start_line, b.end_line) for b in document.blocks] == [(1, 1), (3, 3)]


def test_python_a_comment_between_defs_belongs_to_the_enclosing_scope() -> None:
    text = (
        "class A:\n    def f(self):\n        pass\n    # between\n"
        "    def g(self):\n        pass\n# after\n"
    )

    document = parse("python", text)

    assert [(b.text, b.heading_path) for b in document.blocks] == [
        ("between", ("A",)),
        ("after", ()),
    ]


def test_python_a_file_that_is_not_valid_python_logs_and_keeps_the_comments(
    caplog: pytest.LogCaptureFixture,
) -> None:
    text = '"""Doc."""\n# a comment\nx = = 1\n'

    with caplog.at_level(logging.WARNING, logger="karazhan._parsers.python"):
        document = parse("python", text, "broken.py")

    assert texts(document) == ["a comment"]
    assert document.title == "broken.py"
    assert caplog.messages == [
        "broken.py is not valid Python (line 3): its docstrings are not read"
    ]


def test_python_a_file_that_cannot_even_be_tokenized_has_no_blocks_and_does_not_raise(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING, logger="karazhan._parsers.python"):
        document = parse("python", "# a comment\nx = (\n", "open.py")

    assert document.blocks == ()
    assert document.title == "open.py"
    syntax, tokens = caplog.messages
    assert syntax == "open.py is not valid Python (line 2): its docstrings are not read"
    # The tokenizer names line 3 on Python 3.11 and line 2 from 3.12 on.
    assert re.fullmatch(
        r"open\.py cannot be tokenized \(line [23]\): its comments are not read", tokens
    )


def test_python_a_null_byte_does_not_raise() -> None:
    document = parse("python", '"""Doc."""\n# a\x00b\n', "nul.py")

    assert "docstring" not in kinds(document)


def test_python_a_docstring_with_only_white_space_is_no_block() -> None:
    assert parse("python", 'def f():\n    """   """\n').blocks == ()


# Properties of what a parser returns


def verbatim_structure(text: str, document: ParsedDocument) -> None:
    lines = text.split("\n")
    previous_end = 0
    for block in document.blocks:
        assert 1 <= block.start_line <= block.end_line <= len(lines)
        assert block.start_line > previous_end
        previous_end = block.end_line
        assert block.text.strip()
        assert block.text == "\n".join(lines[block.start_line - 1 : block.end_line])
        inside = [
            other
            for other in document.blocks
            if block.start_line <= other.start_line and other.end_line <= block.end_line
        ]
        assert inside == [block]


@given(document_of(MARKDOWN_ELEMENTS))
def test_markdown_blocks_are_ordered_in_bounds_verbatim_and_deterministic(text: str) -> None:
    document = parse("markdown", text)

    verbatim_structure(text, document)
    assert parse("markdown", text) == document


@given(document_of(TEXT_ELEMENTS))
def test_text_blocks_are_ordered_in_bounds_verbatim_and_deterministic(text: str) -> None:
    document = parse("text", text)

    verbatim_structure(text, document)
    assert parse("text", text) == document


@given(document_of(RST_ELEMENTS))
def test_rst_blocks_are_ordered_in_bounds_verbatim_and_deterministic(text: str) -> None:
    document = parse("rst", text)

    verbatim_structure(text, document)
    assert parse("rst", text) == document


@given(document_of(HTML_ELEMENTS))
def test_html_blocks_are_in_bounds_in_order_and_deterministic(text: str) -> None:
    document = parse("html", text)

    lines = text.split("\n")
    starts = [block.start_line for block in document.blocks]
    assert starts == sorted(starts)
    for block in document.blocks:
        assert 1 <= block.start_line <= block.end_line <= len(lines)
        assert block.text.strip()
    assert parse("html", text) == document


@given(document_of(PYTHON_ELEMENTS))
def test_python_blocks_are_in_bounds_apart_in_order_and_deterministic(text: str) -> None:
    document = parse("python", text)

    lines = text.split("\n")
    previous_end = 0
    for block in document.blocks:
        assert 1 <= block.start_line <= block.end_line <= len(lines)
        assert block.start_line > previous_end
        previous_end = block.end_line
        assert block.text.strip()
        assert block.level == 0
    assert parse("python", text) == document


@given(st.text(max_size=300))
def test_no_parser_raises_on_any_text(text: str) -> None:
    for parser in PARSERS.values():
        document = parser().parse(text.replace("\r", "\n"), "any")
        assert isinstance(document, ParsedDocument)
        assert all(isinstance(block, Block) for block in document.blocks)


@given(st.binary(max_size=200))
def test_decode_always_returns_text_without_carriage_returns(data: bytes) -> None:
    text, encoding = decode(data)

    assert "\r" not in text
    assert encoding in {"utf-8", "utf-16", "cp1252", "latin-1"}
