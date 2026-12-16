"""Hypothesis generators of documents in each parser syntax, shared by two test files."""

import string

from hypothesis import strategies as st

WORD = st.text(alphabet=string.ascii_lowercase, min_size=1, max_size=8)
SENTENCE = st.lists(WORD, min_size=1, max_size=5).map(" ".join)
# A heading title that often repeats, as "Notes" or "Usage" does in a real document.
TITLE = st.one_of(SENTENCE, st.sampled_from(["Notes", "Setup", "Usage"]))
LINES = st.lists(SENTENCE, min_size=1, max_size=3).map("\n".join)
CODE_LINE = st.one_of(SENTENCE, SENTENCE.map("# ".join), st.just(""), st.just("    "))
GAPS = st.sampled_from(["\n\n", "\n\n\n", "\n \n", "\n"])
ENDINGS = st.sampled_from(["", "\n", "\n\n"])


def document_of(elements: st.SearchStrategy[str], max_elements: int = 8) -> st.SearchStrategy[str]:
    return st.tuples(st.lists(elements, max_size=max_elements), GAPS, ENDINGS).map(
        lambda parts: parts[1].join(parts[0]) + parts[2]
    )


MARKDOWN_ELEMENTS = st.one_of(
    LINES,
    st.tuples(st.integers(1, 6), TITLE).map(lambda t: "#" * t[0] + " " + t[1]),
    st.tuples(TITLE, st.sampled_from(["===", "---", "-----"])).map("\n".join),
    st.tuples(st.sampled_from(["```", "~~~", "````"]), st.lists(CODE_LINE, max_size=4)).map(
        lambda t: "\n".join([t[0], *t[1], t[0]])
    ),
    st.tuples(st.sampled_from(["- ", "* ", "+ ", "1. ", "2) "]), LINES, st.booleans()).map(
        lambda t: t[0] + t[1].replace("\n", "\n  ") + ("\n\n  more" if t[2] else "")
    ),
    st.tuples(WORD, WORD).map(lambda t: f"| {t[0]} | {t[1]} |\n|---|---|\n| 1 | 2 |"),
    st.sampled_from(["***", "- - -", "> quote", "<div>html</div>"]),
)
RST_ELEMENTS = st.one_of(
    LINES,
    st.tuples(TITLE, st.sampled_from("=-~^"), st.booleans(), st.integers(0, 3)).map(
        lambda t: (
            (t[1] * (len(t[0]) + t[3]) + "\n" if t[2] else "")
            + t[0]
            + "\n"
            + t[1] * (len(t[0]) + t[3])
        )
    ),
    st.tuples(SENTENCE, st.lists(CODE_LINE, min_size=1, max_size=3)).map(
        lambda t: t[0] + "::\n\n" + "\n".join("    " + line for line in t[1]) + "\n    end"
    ),
    st.tuples(WORD, LINES).map(lambda t: f".. {t[0]}:: arg\n\n   " + t[1].replace("\n", "\n   ")),
    SENTENCE.map(lambda s: ".. " + s),
    st.tuples(st.sampled_from(["- ", "* ", "#. ", "1. "]), LINES).map(
        lambda t: t[0] + t[1].replace("\n", "\n" + " " * len(t[0]))
    ),
    st.just("+---+---+\n| a | b |\n+---+---+"),
    st.just("=== ===\na   b\n=== ==="),
    st.just("-------"),
)
TEXT_ELEMENTS = st.one_of(LINES, SENTENCE.map(lambda s: "# " + s), st.just("   "))

HTML_ELEMENTS = st.one_of(
    LINES.map(lambda s: f"<p>{s}</p>"),
    st.tuples(st.integers(1, 6), TITLE).map(lambda t: f"<h{t[0]}>{t[1]}</h{t[0]}>"),
    LINES.map(lambda s: f"<pre>\n{s}\n</pre>"),
    st.tuples(WORD, WORD).map(
        lambda t: f"<table>\n<tr><td>{t[0]}</td><td>{t[1]}</td></tr>\n</table>"
    ),
    st.lists(SENTENCE, min_size=1, max_size=3).map(
        lambda items: "<ul>\n" + "\n".join(f"<li>{item}</li>" for item in items) + "\n</ul>"
    ),
    SENTENCE.map(lambda s: f"<script>\n{s}\n</script>"),
    LINES,
)
# Elements with no line break, to be joined with none: a page minified onto one line.
MINIFIED_HTML_ELEMENTS = st.one_of(
    SENTENCE.map(lambda s: f"<p>{s}</p>"),
    st.lists(SENTENCE, min_size=1, max_size=40).map(lambda s: f"<div>{'<br>'.join(s)}</div>"),
    st.tuples(st.integers(1, 6), TITLE).map(lambda t: f"<h{t[0]}>{t[1]}</h{t[0]}>"),
    st.lists(SENTENCE, min_size=1, max_size=3).map(
        lambda items: "<ul>" + "".join(f"<li>{item}</li>" for item in items) + "</ul>"
    ),
    SENTENCE.map(lambda s: f"<pre>{s}</pre>"),
    st.tuples(WORD, WORD).map(lambda t: f"<table><tr><td>{t[0]}</td><td>{t[1]}</td></tr></table>"),
)
PYTHON_ELEMENTS = st.one_of(
    SENTENCE.map(lambda s: "# " + s),
    st.lists(SENTENCE, min_size=1, max_size=3).map(lambda s: "# " + "\n# ".join(s)),
    st.tuples(WORD, LINES).map(
        lambda t: f'def {t[0]}():\n    """{t[1]}"""\n    # {t[1].splitlines()[0]}\n    return 1'
    ),
    st.tuples(WORD, SENTENCE).map(lambda t: f'class {t[0].capitalize()}:\n    """{t[1]}"""'),
    WORD.map(lambda w: f"{w} = 1  # inline"),
)
