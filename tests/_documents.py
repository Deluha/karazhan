"""Hypothesis generators of documents in each parser syntax, shared by the parser, chunker and
curator property tests, and the reading of the fences of Markdown that quotes documents."""

import base64
import os
import re
import string
from pathlib import Path

from hypothesis import strategies as st

WORD = st.text(alphabet=string.ascii_lowercase, min_size=1, max_size=8)
SENTENCE = st.lists(WORD, min_size=1, max_size=5).map(" ".join)
# A heading title that often repeats, as "Notes" or "Usage" does in a real document.
TITLE = st.one_of(SENTENCE, st.sampled_from(["Notes", "Setup", "Usage"]))
LINES = st.lists(SENTENCE, min_size=1, max_size=3).map("\n".join)
CODE_LINE = st.one_of(SENTENCE, SENTENCE.map("# ".join), st.just(""), st.just("    "))
GAPS = st.sampled_from(["\n\n", "\n\n\n", "\n \n", "\n"])
ENDINGS = st.sampled_from(["", "\n", "\n\n"])


# Fake credentials, put together here so that no line of the repository looks like one. The AWS key
# has distinct characters, as a real one is as good as random: nothing makes it a low-entropy match.
# One of each, for the tests that look for them by name.
AWS = "AKIA" + "QYLPMN5HHHFPZAM2"
GITHUB = "ghp_" + "Xk9fQ2mZpL7vRt4YbN8cD3hJ6sW1aE5uTgFo"
SLACK = "xoxb-" + "2748192038471-8374019283746-" + "Qm3Zk8Xp1Lw7Rt4Yb9NcD2hJ"
JWT = (
    "eyJhbGciOiJI" + "UzI1NiIsInR5cCI6IkpXVCJ9"
    ".eyJzdWIiOiIxMjM0NTY3ODkwIiwibmFtZSI6IkpvaG4gRG9lIn0"
    ".SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"
)
VALUE = "Xk9fQ2mZpL7vRt4Y"  # high entropy, and no word of the stopword list in it
HEX = "fef5525205" + "1a46857367" + "a9058677b8" + "76c5ac0074"  # 40 hex digits
UUID = "9f434815-7724-4e20-" + "9d3a-5940eed68dea"
_ALNUM = (string.digits + string.ascii_letters)[::-1]
SENTRY = (  # a Sentry organization token: base64 of a JSON object, then its signature
    "sntrys_" + "eyJpYXQiO" + _ALNUM[:20] + "LCJyZWdpb25fdXJs" + _ALNUM[20:40] + "_" + _ALNUM[10:53]
)
BEGIN = "-----BEGIN RSA " + "PRIVATE KEY-----"
END = "-----END RSA " + "PRIVATE KEY-----"
BODY = [
    "MIIEowIBAAKCAQEA" + "x7Qm3ZkLp9Rt4YbN",
    "8cD2hJ6sW1aE5uTg" + "FoXk9fQ2mZpL7vRt",
]


def key_block(newline: str = "\n") -> str:
    return newline.join([BEGIN, "Proc-Type: 4,ENCRYPTED", "", *BODY, END])


def pem_body(size: int) -> list[str]:
    """A key body as OpenSSL writes it: ``size`` random bytes of base64, 64 characters a line."""
    text = base64.b64encode(os.urandom(size)).decode()
    return [text[start : start + 64] for start in range(0, len(text), 64)]


BASE64 = string.ascii_letters + string.digits + "+/="
AWS_KEY = st.permutations("ABCDEFGHIJKLMNOPQRSTUVWXYZ234567").map(
    lambda p: "AKIA" + "".join(p[:16])
)
PRIVATE_KEY_LABELS = st.sampled_from(["", "RSA ", "EC ", "OPENSSH ", "ENCRYPTED "])
PRIVATE_KEY_NEWLINES = st.sampled_from(["\n", "\r\n"])
# Full lines, then as often as not a short last line and a PGP checksum line, as a real key has.
PRIVATE_KEY_BODY = st.tuples(
    st.lists(st.text(alphabet=BASE64, min_size=16, max_size=64), min_size=1, max_size=5),
    st.one_of(st.none(), st.text(alphabet=BASE64, min_size=1, max_size=15)),
    st.one_of(st.none(), st.text(alphabet=BASE64[:-1], min_size=4, max_size=4).map("=".__add__)),
).map(lambda parts: [*parts[0], *(line for line in parts[1:] if line)])
PRIVATE_KEY_HEADERS = st.lists(
    st.sampled_from(["Proc-Type: 4,ENCRYPTED", "DEK-Info: AES-128-CBC,AB", ""]), max_size=3
)


# What a key may follow on its BEGIN line, and what each of its lines may carry before its text and
# after it (``_maiden``): code, a shell, YAML, a comment, a string split over lines, a blockquote.
KEY_LEADS = st.sampled_from(
    ["", " ", '    KEY = """', 'export KEY="', 'key: "', "echo '", "// ", "x = (", "> "]
)
_PREFIX_PARTS = [" ", "    ", "\t", "#", "// ", "-- ", ";", ">", "* ", '"', "'", "`"]
LINE_PREFIXES = st.lists(st.sampled_from(_PREFIX_PARTS), max_size=4).map("".join)
LINE_SUFFIXES = st.lists(
    st.sampled_from([" ", "\\n", "\\r\\n", '"', "'", "`", "+", ","]), max_size=4
).map("".join)


@st.composite
def _private_key(draw: st.DrawFn) -> str:
    label = draw(PRIVATE_KEY_LABELS)
    newline = draw(PRIVATE_KEY_NEWLINES)
    lines = [*draw(PRIVATE_KEY_HEADERS), *draw(PRIVATE_KEY_BODY)]
    begin = draw(KEY_LEADS) + f"-----BEGIN {label}" + "PRIVATE KEY-----" + draw(LINE_SUFFIXES)
    end = draw(LINE_PREFIXES) + f"-----END {label}" + "PRIVATE KEY-----" + draw(LINE_SUFFIXES)
    return newline.join(
        [begin, *(draw(LINE_PREFIXES) + line + draw(LINE_SUFFIXES) for line in lines), end]
    )


PRIVATE_KEY = _private_key()
# A block of lines that holds a credential, or none, as a document of prose might.
SECRETS = st.one_of(
    AWS_KEY.map("aws_access_key_id = {}".format), PRIVATE_KEY, AWS_KEY.map("Token {}".format)
)


def document_of(elements: st.SearchStrategy[str], max_elements: int = 8) -> st.SearchStrategy[str]:
    return st.tuples(st.lists(elements, max_size=max_elements), GAPS, ENDINGS).map(
        lambda parts: parts[1].join(parts[0]) + parts[2]
    )


LONG_PARAGRAPH = st.lists(SENTENCE, min_size=30, max_size=80).map("\n".join)


def big(elements: st.SearchStrategy[str]) -> st.SearchStrategy[str]:
    """Documents long enough to be cut into several passages."""
    return document_of(st.one_of(elements, LONG_PARAGRAPH), 30)


# Front matter, when it is the document's first element; further down it is a rule and some text.
FRONT_MATTER = st.tuples(
    st.lists(
        st.one_of(
            TITLE.map("title: {}".format), SENTENCE.map("description: {}".format), st.just("")
        ),
        max_size=4,
    ),
    st.sampled_from(["---", "..."]),
).map(lambda t: "\n".join(["---", *t[0], t[1]]))

MARKDOWN_ELEMENTS = st.one_of(
    FRONT_MATTER,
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
# Pages that may be torn: end tags left out or wrong, furniture never closed, a head left open.
_MALFORMED_TAGS = [
    "div", "p", "main", "article", "section", "nav", "aside", "header", "footer", "h1", "h2",
    "ul", "li", "pre", "table", "tr", "td", "script", "title", "span", "noscript", "template",
    "style",
]  # fmt: skip
# Each word is numbered, so a word lost from a page is told from another one that remains. No page
# has two words run together, so ``GLUED_WORDS`` (as in ``w1w2``) finds a merge the reader made.
WORDS_IN_HTML = re.compile(r"w\d+")
GLUED_WORDS = re.compile(r"\dw\d")
_HTML_WORD = st.integers(0, 10**6).map(lambda n: f"w{n}")
# A leaf ends in a space, so no two leaves run together in the page itself.
_HTML_LEAF = st.one_of(
    _HTML_WORD.map(lambda w: f"{w} "),
    st.tuples(_HTML_WORD, _HTML_WORD).map(lambda t: f"{t[0]} &amp; {t[1]} "),
    st.just("\n"),
    st.just("<br>"),
)
# None closes an element rightly; "" leaves it open; a tag name closes another element instead.
_HTML_CLOSING = st.one_of(*[st.none()] * 6, *[st.just("")] * 3, st.sampled_from(_MALFORMED_TAGS))
# The page's furniture is torn more often than the rest, as a reader of it must meet.
_FURNITURE_TAGS = ["nav", "aside", "header", "footer", "article", "main"]


def _torn(tag: str, inner: list[str], closing: str | None) -> str:
    end = f"</{tag if closing is None else closing}>" if closing != "" else ""
    return f"<{tag}>{''.join(inner)}{end}"


def _torn_element(children: st.SearchStrategy[str]) -> st.SearchStrategy[str]:
    return st.tuples(
        st.sampled_from(_MALFORMED_TAGS + _FURNITURE_TAGS * 2),
        st.lists(children, max_size=3),
        _HTML_CLOSING,
    ).map(lambda t: _torn(*t))


# A run of pieces where the furniture is opened and often never closed, so what follows lies in it.
_HTML_PIECE = st.one_of(
    _HTML_WORD.map(lambda w: f"<p>{w}</p>"),
    _HTML_WORD.map(lambda w: f"<h1>{w}</h1>"),
    st.tuples(st.sampled_from(["article", "main", "div"]), _HTML_WORD).map(
        lambda t: f"<{t[0]}><p>{t[1]}</p></{t[0]}>"
    ),
    st.tuples(st.sampled_from(_FURNITURE_TAGS[:4]), _HTML_WORD).map(
        lambda t: f"<{t[0]}>{t[1]}</{t[0]}>"
    ),
    st.sampled_from([*_FURNITURE_TAGS[:4], "article"]).map(lambda t: f"<{t}>"),
)
HTML_RUN = st.lists(_HTML_PIECE, max_size=8).map("".join)
# Furniture opened one inside another and never closed, each holding some text or a root element.
_HTML_LAYER = st.tuples(
    st.sampled_from(_FURNITURE_TAGS[:4]),
    st.sampled_from(["<p>{}</p>", "<article><p>{}</p></article>", "<main><p>{}</p></main>"]),
    _HTML_WORD,
).map(lambda t: f"<{t[0]}>{t[1].format(t[2])}")
_HTML_LAYERS = st.lists(_HTML_LAYER, min_size=2, max_size=4).map("".join)
# Closed furniture side by side: the whole of a page, of an article or of a main.
_HTML_NEIGHBOURS = st.tuples(
    st.lists(
        st.tuples(st.sampled_from(_FURNITURE_TAGS[:4]), _HTML_WORD).map(
            lambda t: f"<{t[0]}>{t[1]}</{t[0]}>"
        ),
        min_size=2,
        max_size=4,
    ).map("".join),
    st.sampled_from(["{}", "<article>{}</article>", "<main><header>{}</header>w1000001 </main>"]),
).map(lambda t: t[1].format(t[0]))

# The head a page may start with, closed or not; a holder (noscript, template) may be left open.
HTML_HEADS = [
    "",
    "<head><title>T</title></head>",
    "<head><meta charset=utf-8><title>T</title>",
    "<head><title>T</title><noscript><img src=x></noscript></head>",
    "<head><title>T</title><noscript><img src=x>",
    "<head><title>T</title><template><div>x</div>",
    "<head><title>T</title><template><body></body></template></head>",
    "<head><title>T</title><noscript><body></body></noscript></head>",
]
HTML_BODIES = st.one_of(HTML_RUN, _HTML_LAYERS, _HTML_NEIGHBOURS)
MALFORMED_HTML = st.tuples(
    st.sampled_from(HTML_HEADS),
    st.one_of(st.recursive(_HTML_LEAF, _torn_element, max_leaves=12), HTML_BODIES),
    st.sampled_from(["body", "html", "bare"]),
).map(
    lambda t: {
        "body": f"<html>{t[0]}<body>{t[1]}</body></html>",
        "html": f"<html>{t[0]}{t[1]}</html>",
        "bare": t[0] + t[1],
    }[t[2]]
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


# A name that no built-in exclusion matches: a directory called "build" or "venv" is left out.
NAME = st.text(alphabet="abcdefghij", min_size=1, max_size=4).map("n{}".format)
STEMS = st.one_of(NAME, st.tuples(NAME, NAME).map("/".join))
FILES = st.one_of(
    st.tuples(st.just(".md"), document_of(MARKDOWN_ELEMENTS)),
    st.tuples(st.just(".txt"), document_of(TEXT_ELEMENTS)),
    st.tuples(st.just(".rst"), document_of(RST_ELEMENTS)),
    # Documents with credentials in them, which the sync redacts before it cuts passages.
    st.tuples(st.just(".md"), document_of(st.one_of(MARKDOWN_ELEMENTS, SECRETS))),
    st.tuples(st.just(".txt"), document_of(st.one_of(TEXT_ELEMENTS, SECRETS))),
    st.tuples(st.just(".rst"), document_of(st.one_of(RST_ELEMENTS, SECRETS))),
    st.tuples(st.just(".html"), document_of(HTML_ELEMENTS)),
    st.tuples(st.just(".htm"), st.lists(MINIFIED_HTML_ELEMENTS, max_size=30).map("".join)),
    st.tuples(st.just(".py"), document_of(PYTHON_ELEMENTS)),
)
TREES = st.dictionaries(STEMS, FILES, min_size=1, max_size=4)


def fences(markdown: str) -> tuple[list[str], list[str]]:
    """The lines outside every fence and what each fence holds, as CommonMark reads them."""
    outside: list[str] = []
    held: list[str] = []
    fence, body = "", list[str]()
    for line in markdown.split("\n"):
        if not fence:
            opening = re.match(r" {0,3}(`{3,}(?=[^`]*$)|~{3,})", line)
            if opening:
                fence, body = opening[1], []
            else:
                outside.append(line)
        elif re.fullmatch(rf" {{0,3}}{fence[0]}{{{len(fence)},}}[ \t]*", line):
            held.append("\n".join(body))
            fence = ""
        else:
            body.append(line)
    assert not fence
    return outside, held


def write_tree(root: Path, tree: dict[str, tuple[str, str]]) -> dict[str, str]:
    """Write the files below ``root`` as they are, without newline translation; paths to texts."""
    texts = {}
    for stem, (suffix, text) in tree.items():
        path = root / f"{stem}{suffix}"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))
        texts[f"{stem}{suffix}"] = text
    return texts
