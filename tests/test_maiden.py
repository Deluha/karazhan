"""Maiden of Virtue: the ruleset, the translation of its patterns and what is redacted."""

import base64
import hashlib
import json
import random
import re
import string
import subprocess
import sys
import time
import tomllib
from collections.abc import Callable
from importlib import resources
from typing import Any

import pytest
from hypothesis import assume, example, given, settings
from hypothesis import strategies as st

from karazhan import _maiden
from karazhan._maiden import REDACTION_VERSION, RULESET, Finding, redact, translate
from tests._documents import (
    AWS,
    AWS_KEY,
    BASE64,
    BEGIN,
    BODY,
    END,
    GITHUB,
    HEX,
    JWT,
    PRIVATE_KEY,
    SECRETS,
    SENTRY,
    SLACK,
    UUID,
    VALUE,
    key_block,
    pem_body,
)

VENDORED = resources.files("karazhan") / "_redaction"
GITLEAKS_SHA256 = "e163e53b9e7e8a8511e77271e2b323ed057759542a6d988258afe3a1fa329caf"


def test_the_vendored_ruleset_is_the_gitleaks_file_unchanged() -> None:
    assert hashlib.sha256((VENDORED / "gitleaks.toml").read_bytes()).hexdigest() == GITLEAKS_SHA256
    assert "MIT License" in (VENDORED / "LICENSE-gitleaks").read_text(encoding="utf-8")


def test_the_ruleset_is_named_once_and_the_document_version_is_made_of_it() -> None:
    assert RULESET == {"ruleset": "gitleaks-8.30.1", "karazhan": 1}
    assert REDACTION_VERSION == "gitleaks-8.30.1+1"


def test_the_rules_are_read_on_first_use_and_not_at_import() -> None:
    code = "import karazhan._maiden as m; print(m._ruleset.cache_info().currsize)"
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )

    assert done.stdout.strip() == "0"


def test_every_rule_with_a_regex_compiles_and_the_private_key_rule_is_ours() -> None:
    source = (VENDORED / "gitleaks.toml").read_text(encoding="utf-8")
    config = tomllib.loads(source)
    with_regex = [rule["id"] for rule in config["rules"] if "regex" in rule]
    assert "pkcs12-file" in {rule["id"] for rule in config["rules"]} - set(with_regex)

    rules = _maiden._ruleset().rules

    assert [rule.id for rule in rules] == [
        *(i for i in with_regex if i != "private-key"),
        "private-key",
        "private-key",
    ]
    overlay = [rule.pattern for rule in rules if rule.id == "private-key"]
    assert overlay == [_maiden.PRIVATE_KEY_PATTERN, _maiden.PRIVATE_KEY_ESCAPED_PATTERN]


@pytest.mark.parametrize(
    ("pattern", "expected"),
    [
        ("a(?i)b", "a(?i:b)"),
        ("(?i)ab", "(?i)ab"),
        ("(a(?i)b)c", "(a(?i:b))c"),
        ("a(?i)b|c", "a(?i:b)|(?i:c)"),
        ("(?:a(?i)b|c)d", "(?:a(?i:b)|(?i:c))d"),
        ("a(?i)b(?-i)c", "a(?i:b(?-i:c))"),
        (r"a\z", r"a\Z"),
        (r"a\\z", r"a\\z"),
        ("[[:alnum:]]x", "[0-9A-Za-z]x"),
        ("[^[:alnum:]_]", "[^0-9A-Za-z_]"),
        ("[(?i)]x", "[(?i)]x"),
        (r"\(?i\)", r"\(?i\)"),
        ("[]|)]x", "[]|)]x"),
        ("[\\]|)]x", "[\\]|)]x"),
    ],
)
def test_re2_syntax_becomes_python_syntax(pattern: str, expected: str) -> None:
    assert translate(pattern) == expected


@pytest.mark.parametrize(
    ("pattern", "text", "found"),
    [
        ("a(?i)b", "aB", True),
        ("a(?i)b", "Ab", False),
        ("a(?i)b|c", "C", True),  # RE2: the flag holds to the end of the group, alternatives too
        ("(?:a(?i)b|c)d", "Cd", True),
        ("(?:a(?i)b|c)d", "cD", False),
        ("x(?i)y(?-i)z", "xYz", True),
        ("x(?i)y(?-i)z", "xYZ", False),
        (r"^a\z", "a", True),
        (r"^a\z", "a\n", False),
        ("^[[:alnum:]]+$", "ab12", True),
    ],
)
def test_a_translated_pattern_means_what_it_means_in_re2(
    pattern: str, text: str, found: bool
) -> None:
    assert bool(_maiden._compile(pattern).search(text)) is found


def test_a_posix_class_that_has_no_translation_is_an_error() -> None:
    with pytest.raises(ValueError, match=r"\[:digit:\]"):
        translate("[[:digit:]]")


def test_a_pattern_is_ascii_as_re2_is() -> None:
    assert _maiden._compile(r"^\w+$").search("caf\u00e9") is None


@pytest.mark.parametrize(
    ("text", "rule", "path"),
    [
        pytest.param(f"aws_access_key_id = {AWS}\n", "aws-access-token", "a.md", id="aws"),
        pytest.param(f"token: {GITHUB}\n", "github-pat", "a.md", id="github"),
        pytest.param(f"slack {SLACK}\n", "slack-bot-token", "a.md", id="slack"),
        pytest.param(f"Authorization: {JWT}\n", "jwt", "a.md", id="jwt"),
        pytest.param(f'api_key = "{VALUE}"\n', "generic-api-key", "a.md", id="generic"),
        pytest.param(
            f'password = "{VALUE}"\n', "generic-api-key", "a.md", id="password-in-markdown"
        ),
        pytest.param(
            f'password = "{VALUE}"\n', "hashicorp-tf-password", "a.tf", id="password-in-tf"
        ),
    ],
)
def test_a_credential_is_replaced_by_a_marker_that_names_the_rule(
    text: str, rule: str, path: str
) -> None:
    redacted, findings = redact(text, path)

    assert findings == [Finding(rule, 1)]
    assert f"[REDACTED:{rule}]" in redacted
    for secret in (AWS, GITHUB, SLACK, JWT, VALUE):
        assert secret not in redacted


def test_only_the_secret_is_replaced_and_the_text_around_it_stays() -> None:
    redacted, _ = redact(f"before\n  aws_access_key_id = {AWS}  # key\nafter\n")

    assert redacted == "before\n  aws_access_key_id = [REDACTED:aws-access-token]  # key\nafter\n"


def test_a_text_with_nothing_to_find_comes_back_as_it_is() -> None:
    text = "# Title\n\nSome words about keys and tokens: use the api carefully.\n"

    assert redact(text) == (text, [])


def test_a_finding_names_the_line_it_starts_on() -> None:
    text = f"one\ntwo {AWS}\nthree\n{GITHUB}\n"

    _, findings = redact(text)

    assert findings == [Finding("aws-access-token", 2), Finding("github-pat", 4)]


def test_a_finding_after_a_private_key_still_names_its_own_line() -> None:
    text = f"top\n{key_block()}\nbottom {AWS}\n"  # the block's body starts on line 3

    _, findings = redact(text)

    assert findings == [Finding("private-key", 3), Finding("aws-access-token", 8)]


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_a_private_key_keeps_its_begin_and_end_lines_its_line_count_and_its_line_endings(
    newline: str,
) -> None:
    text = f"before{newline}{key_block(newline)}{newline}after{newline}"

    redacted, findings = redact(text)

    assert findings == [Finding("private-key", 3)]
    # The first line after BEGIN (a header here) is the marker and the others are empty; every line
    # ends as it did, so a CRLF file does not come out half LF.
    lines = ["before", BEGIN, "[REDACTED:private-key]", "", "", "", END, "after", ""]
    assert redacted == newline.join(lines)
    assert redacted.count("\n") == text.count("\n")
    assert not any(line in redacted for line in BODY)


def test_a_private_key_of_another_kind_is_found_too() -> None:
    text = (
        "-----BEGIN " + "PRIVATE KEY-----\n" + "\n".join(BODY) + "\n-----END " + "PRIVATE KEY-----"
    )

    assert redact(text)[1] == [Finding("private-key", 2)]


PGP_BEGIN = "-----BEGIN PGP " + "PRIVATE KEY BLOCK-----"
PGP_END = "-----END PGP " + "PRIVATE KEY BLOCK-----"


def key_of(size: int, newline: str = "\n", *, label: str = "") -> str:
    begin, end = (
        f"-----BEGIN {label}" + "PRIVATE KEY-----",
        f"-----END {label}" + "PRIVATE KEY-----",
    )
    return newline.join([begin, *pem_body(size), end])


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_a_key_of_any_size_is_redacted_whatever_the_length_of_its_last_line(newline: str) -> None:
    for size in range(16, 420):  # every length of the last line of 64 characters comes up
        text = f"top{newline}{key_of(size, newline)}{newline}bottom"

        redacted, findings = redact(text)

        assert [f.rule for f in findings] == ["private-key"], size
        assert redacted.count("\n") == text.count("\n")
        first, *rest = text.split(newline)[2:-2]  # what lies between the BEGIN and END lines
        assert first not in redacted
        assert not any(line in redacted for line in rest if len(line) >= 16)
        assert redacted.split(newline)[2] == "[REDACTED:private-key]"
        assert all(line == "" for line in redacted.split(newline)[3 : 3 + len(rest)])


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_a_pgp_private_key_block_with_its_headers_and_checksum_line_is_redacted(
    newline: str,
) -> None:
    body = pem_body(150)
    block = newline.join([PGP_BEGIN, "Version: GnuPG v2", "", *body, "=a1B2", PGP_END])

    redacted, findings = redact(f"{block}{newline}", "key.asc")

    assert findings == [Finding("private-key", 2)]
    lines = [PGP_BEGIN, "[REDACTED:private-key]", *[""] * (len(body) + 2), PGP_END, ""]
    assert redacted == newline.join(lines)


# Where a key is written in code or in a comment: the text before and after BEGIN, before and after
# each body line, and before and after END. A key of each shape is redacted down to its markers.
KEY_SHAPES = {
    "python": ('TEST_KEY = """', "", "", "", "", '"""'),
    "shell": ('export KEY="', "", "", "", "", '"'),
    "yaml": ('key: "', "", "  ", "", "", '"'),
    "comment": ("# ", "", "# ", "", "# ", ""),
    "concatenation": ('    "', '\\n" +', '    "', '\\n" +', '    "', '\\n"'),
    "blockquote": ("> ", "", "> ", "", "> ", ""),
}


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
@pytest.mark.parametrize("shape", KEY_SHAPES)
def test_a_key_written_in_code_or_a_comment_is_redacted_to_its_begin_and_end_lines(
    shape: str, newline: str
) -> None:
    lead, begin_end, before, after, end_lead, end_tail = KEY_SHAPES[shape]
    begin = lead + "-----BEGIN RSA " + "PRIVATE KEY-----" + begin_end
    end = end_lead + "-----END RSA " + "PRIVATE KEY-----" + end_tail
    for size in (20, 48, 1190, 1191, 1192):  # the last line holds 16 or more, or fewer, characters
        body = [before + line + after for line in pem_body(size)]
        text = newline.join(["top", begin, *body, end, "bottom", ""])

        redacted, findings = redact(text)

        assert findings == [Finding("private-key", 3)], (shape, size)
        # Each line of the body goes with its prefix and suffix: the first is the marker, the rest
        # are empty, and the BEGIN line (the text before BEGIN too) and the END line stay.
        expected = ["top", begin, "[REDACTED:private-key]", *[""] * (len(body) - 1), end]
        assert redacted == newline.join([*expected, "bottom", ""]), (shape, size)


@pytest.mark.parametrize(
    "text",
    [
        # How the header strings are quoted in pyasn1's ``pkcs1dump.py``, in a ``re`` pattern of
        # google-auth, in a comment and in a docstring.
        f"        ('{BEGIN}', '{END}'),\n        ('-----BEGIN DSA " + "PRIVATE KEY-----', ...)\n",
        f"b64 = '{BEGIN}\\n'\nb64 += b64encode(der_serialisation)\nb64 += '{END}\\n'\n",
        f're.compile(b"{BEGIN}.+{END}\\r?\\n?", re.DOTALL)\n',
        f'# "{BEGIN}...",\n# "-----BEGIN EC ' + 'PRIVATE KEY-----..."\n',
        f"    :param marker: when your file has '{BEGIN}' and\n        '{END}' markers.\n",
        f"    return (b'-----BEGIN ' + marker + b'-----',\n            b'{END}')\n",
    ],
)
def test_code_that_quotes_the_header_strings_is_not_a_key_whatever_comes_before_them(
    text: str,
) -> None:
    assert redact(text) == (text, [])


@pytest.mark.parametrize(
    "decorate",
    [
        pytest.param(lambda line: f"| {line}", id="a-prefix-outside-the-set"),
        pytest.param(lambda line: f"{line} |", id="a-suffix-outside-the-set"),
        pytest.param(lambda line: f"{'> ' * 5}{line}", id="five-prefix-characters"),
    ],
)
def test_a_key_whose_lines_carry_more_than_the_rule_allows_is_not_found(
    decorate: Callable[[str], str],
) -> None:
    body = pem_body(300)  # SECURITY.md says what the rule does not catch; this is the line it draws
    text = "\n".join(decorate(line) for line in [BEGIN, *body, END]) + "\n"

    assert redact(text) == (text, [])


def test_a_key_with_a_line_that_is_not_base64_between_its_lines_is_not_found() -> None:
    body = pem_body(300)
    text = "\n".join([BEGIN, *body[:2], "# a note", *body[2:], END]) + "\n"

    assert redact(text) == (text, [])


def mib(unit: str) -> str:
    """At least a mebibyte of ``unit`` repeated."""
    return unit * ((1 << 20) // len(unit) + 1)


@pytest.mark.parametrize(
    "build",
    [
        pytest.param(lambda: mib(BEGIN + "\n"), id="begin-lines"),
        pytest.param(lambda: mib("a: " + BEGIN + "\n"), id="begin-lines-that-are-headers"),
        pytest.param(lambda: BEGIN + "\n" + mib("# \n"), id="prefix-only-lines"),
        pytest.param(lambda: BEGIN + "\n" + mib('""\n') + "x", id="quote-pairs"),
        pytest.param(lambda: BEGIN + "\n" + mib("+") + "!", id="plus-signs"),
        pytest.param(lambda: BEGIN + "\n" + mib("//") + "!", id="slashes"),
        pytest.param(lambda: BEGIN + "\n" + mib(" ") + "x", id="spaces"),
        pytest.param(lambda: BEGIN + "\n" + mib("A" * 64 + '" +\n') + "!", id="long-body"),
    ],
)
def test_adversarial_input_does_not_make_the_private_key_rule_slow(
    build: Callable[[], str],
) -> None:
    text = build()

    started = time.perf_counter()
    redacted, findings = redact(text)

    assert time.perf_counter() - started < 5  # under a second here: no line is ever read twice
    assert (redacted, findings) == (text, [])


def test_a_key_on_one_line_with_escaped_newlines_keeps_its_markers_and_the_text_around_it() -> None:
    pem = key_of(1190, label="") + "\n"  # a 2048-bit RSA key is about this long
    document = json.dumps({"type": "service_account", "private_key": pem, "client_id": "1"})

    redacted, findings = redact(document, "service-account.json")

    assert findings == [Finding("private-key", 1)]
    assert json.loads(redacted) == {
        "type": "service_account",
        "private_key": "-----BEGIN " + "PRIVATE KEY-----\n[REDACTED:private-key]-----END "
        "PRIVATE KEY-----\n",
        "client_id": "1",
    }
    assert not any(line in redacted for line in pem.split("\n")[1:-2] if len(line) >= 16)


def test_an_escaped_key_is_redacted_whatever_its_size_and_its_line_endings() -> None:
    begin, end = "-----BEGIN " + "PRIVATE KEY-----", "-----END " + "PRIVATE KEY-----"
    for size in range(16, 220):
        for newline in ("\\n", "\\r\\n"):
            text = f'"{begin}{newline}{newline.join(pem_body(size))}{newline}{end}{newline}"'

            redacted, findings = redact(text)

            assert findings == [Finding("private-key", 1)], size
            assert redacted == f'"{begin}{newline}[REDACTED:private-key]{end}{newline}"'


def test_a_key_in_json_with_every_slash_escaped_is_redacted_as_php_writes_it() -> None:
    pem = key_of(1190, label="") + "\n"
    assert pem.count("/") > 10  # the body does hold slashes
    plain = json.dumps({"type": "service_account", "private_key": pem, "uri": "https://a.b/c"})
    document = plain.replace("/", "\\/")  # json_encode writes every slash as \/
    assert json.loads(document) == json.loads(plain)

    redacted, findings = redact(document, "service-account.json")

    assert findings == [Finding("private-key", 1)]
    assert json.loads(redacted) == {
        "type": "service_account",
        "private_key": "-----BEGIN " + "PRIVATE KEY-----\n[REDACTED:private-key]-----END "
        "PRIVATE KEY-----\n",
        "uri": "https://a.b/c",
    }
    assert "\\/" not in redacted.split("[REDACTED")[1].split("-----END")[0]
    assert not any(line in redacted for line in pem.split("\n")[1:-2] if len(line) >= 16)


@pytest.mark.parametrize("newline", ["\\n", "\\r\\n"])
@pytest.mark.parametrize(
    "last", ["A", "AB\\/C", "\\/\\/\\/\\/\\/\\/\\/\\/\\/\\/\\/\\/\\/\\/\\/", "A" * 15]
)
def test_an_escaped_slash_counts_as_one_character_of_a_line_of_the_escaped_key(
    newline: str, last: str
) -> None:
    begin, end = "-----BEGIN " + "PRIVATE KEY-----", "-----END " + "PRIVATE KEY-----"
    line = "AB\\/CD" * 4  # 16 characters, 4 of them escaped slashes
    text = f"{begin}{newline}{line}{newline}{line}{newline}{last}{newline}{end}"

    redacted, findings = redact(text)

    assert findings == [Finding("private-key", 1)]
    assert redacted == f"{begin}{newline}[REDACTED:private-key]{end}"


def test_a_backslash_that_is_not_an_escaped_slash_ends_the_body() -> None:
    begin, end = "-----BEGIN " + "PRIVATE KEY-----", "-----END " + "PRIVATE KEY-----"
    line = "AB\\/CD" * 4
    text = f"{begin}\\n{line}\\n{line}\\x\\n{end}"

    assert redact(text) == (text, [])


# What the global allowlist of gitleaks lets through: ``(?i)^true|false|null$`` (unanchored in its
# middle) and its stopwords. Karazhan's own private-key rules are not subject to it: a whole key
# block is never a placeholder, so a key that spells one of these is redacted all the same.
ALLOWLISTED = ["null", "NULL", "false", "true", "abcdefghijklmnopqrstuvwxyz", "aaaaaa"]
BODY_LINE = "MIIEowIBAAKCAQEA" + "x7Qm3ZkLp9Rt4YbN"


def test_a_private_key_holding_an_allowlisted_word_is_redacted_in_both_forms() -> None:
    full = "x7Qm{}3ZkLp9Rt4YbN"
    for newline in ("\n", "\r\n"):
        for word in ALLOWLISTED:
            variants = {
                "a full line": [full.format(word), BODY_LINE],
                "a short last line": [BODY_LINE, word[:15]],
                "a checksum line": [BODY_LINE, "=" + word[:4]],
                "every line": [full.format(word), word[:15], "=" + word[:4]],
            }
            for where, lines in variants.items():
                block = newline.join([BEGIN, *lines, END])
                escaped = block.replace("\r", "\\r").replace("\n", "\\n")
                texts = [f"top{newline}{block}{newline}end"]
                if where != "every line":  # the one-line form has at most one short line
                    texts.append(f'{{"key": "{escaped}"}}')
                for text in texts:
                    redacted, findings = redact(text)

                    assert [f.rule for f in findings] == ["private-key"], (where, word, text)
                    assert not any(line in redacted for line in lines if len(line) >= 16), text
                    assert redacted.count("\n") == text.count("\n")


@pytest.mark.parametrize(
    "text",
    [
        f'KEY_START = "{BEGIN}"\nKEY_END = "{END}"\n',
        f"The file starts with {BEGIN} and ends with {END}.\n",
        f"{BEGIN}\n{END}\n",
        f"{BEGIN}\nshort\n{END}\n",
        f"{BEGIN}\nshort\n=abcd\n{END}\n",
        f'KEY = "{BEGIN}\\nshort\\n{END}"\n',
        f"{BEGIN}\n" + "\n".join(BODY) + "\n-----END " + "EC PRIVATE KEY-----\n",
        f"{BEGIN}\n" + "\n".join(BODY) + "\nnot the end\n",
        f"if line.startswith('{BEGIN}'):\n    inside = True\n    body = []\n",
    ],
)
def test_code_and_prose_that_only_mention_a_private_key_are_not_redacted(text: str) -> None:
    assert redact(text) == (text, [])


@pytest.mark.parametrize(
    "text",
    [
        "x = self._private_key_pkcs12\n",
        "RSAPrivateKey = " + "rfc3447.RSAPrivateKey\n",
        "credentials._private_key_pkcs8_pem = " + "private_key_pkcs8_pem\n",
        "api_key = self.token_value\n",
        "api_key =\n    token_value\n",
    ],
)
def test_a_code_identifier_on_the_right_of_an_equals_sign_is_a_name_not_a_secret(
    text: str,
) -> None:
    assert redact(text) == (text, [])


@pytest.mark.parametrize(
    "text",
    [
        f"api_key: {VALUE}\n",  # YAML
        f"API_KEY={VALUE}\n",  # a .env file: a word with no _ or . is a value
        f"api_key = {VALUE}\n",
        f"token => {VALUE}\n",
        f"token := {VALUE}\n",
        f"api_key: self.{VALUE}\n",  # not after an equals sign
        f"api_key = 9{VALUE}\n",  # not an identifier
        f"api_key = {VALUE}-1\n",
        f"api_key = {VALUE[:6]}_{VALUE[6:]}-1\n",
    ],
    # Ids of their own: the default is the text, and .pytest_cache would keep the secret.
    ids=["yaml", "env", "equals", "arrow", "walrus", "member", "digit", "dash", "underscore-dash"],
)
def test_any_other_value_is_a_secret_whether_or_not_it_looks_like_a_name(text: str) -> None:
    redacted, findings = redact(text)

    assert [f.rule for f in findings] == ["generic-api-key"]
    assert VALUE[:6] not in redacted


@pytest.mark.parametrize(
    "text",
    [
        f'api_key = "{VALUE}"\n',
        f"api_key = `{VALUE}`\n",
        f"api_key = '{VALUE}'\n",
        f'api_key: "{VALUE[:6]}_{VALUE[6:]}"\n',
        f'api_key = "x_{VALUE}"\n',
    ],
    ids=["double", "backtick", "single", "yaml-underscore", "prefixed"],
)
def test_a_quoted_value_is_always_a_secret(text: str) -> None:
    assert [f.rule for f in redact(text)[1]] == ["generic-api-key"]


def test_a_value_below_the_rules_entropy_is_not_a_secret() -> None:
    low = "a1a1a1a1b2b2b2b2"  # 2 bits per character; the generic rule asks for 3.5

    assert redact(f'api_key = "{low}"\n')[1] == []
    assert redact(f'api_key = "{VALUE}"\n')[1] != []


def test_a_value_that_holds_a_stopword_or_matches_an_allowlist_is_not_a_secret() -> None:
    assert redact('api_key = "Xk9fQ2mZexamplepL7vRt4Y1"\n')[1] == []  # a stopword
    assert redact(f'api_key = "{VALUE}null"\n')[1] == []  # the global allowlist
    assert redact(f'rapid_api_key = "{VALUE}"\n')[1] == []  # the rule's, on the whole match


def rule_from(**table: Any) -> _maiden._Rule:
    return _maiden._rule({"id": "test-rule", "keywords": ["secret"], **table})


def redact_with(
    monkeypatch: pytest.MonkeyPatch,
    text: str,
    *rules: _maiden._Rule,
    path: str = "",
    **table: Any,
) -> Any:
    """``redact`` with a ruleset of the given rules and global allowlist ``table``."""
    allowlists = (_maiden._allowlist(table, with_paths=False),) if table else ()
    words = frozenset(word for rule in rules for word in rule.keywords)
    monkeypatch.setattr(_maiden, "_ruleset", lambda: _maiden._Ruleset(rules, words, allowlists))
    return redact(text, path)


def test_a_rule_runs_only_when_one_of_its_keywords_is_in_the_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rule = rule_from(regex="fo+", keywords=["Bar", "baz"])

    assert redact_with(monkeypatch, "foo", rule) == ("foo", [])
    assert redact_with(monkeypatch, "foo BAR", rule)[1] == [Finding("test-rule", 1)]
    assert redact_with(monkeypatch, "foo baz", rule)[1] == [Finding("test-rule", 1)]


def test_a_rule_with_no_keyword_always_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    rule = rule_from(regex="fo+", keywords=[])

    assert redact_with(monkeypatch, "foo", rule)[1] == [Finding("test-rule", 1)]


def test_the_secret_is_the_secret_group_else_the_first_group_that_took_part_else_the_match(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    text = "secret=abc"

    chosen = rule_from(regex=r"(secret)=(abc)", secretGroup=2)
    first = rule_from(regex=r"(zzz)|secret=(abc)")
    none = rule_from(regex=r"secret=abc")

    assert redact_with(monkeypatch, text, chosen)[0] == "secret=[REDACTED:test-rule]"
    assert redact_with(monkeypatch, text, first)[0] == "secret=[REDACTED:test-rule]"
    assert redact_with(monkeypatch, text, none)[0] == "[REDACTED:test-rule]"


@pytest.mark.parametrize("group", [2, 3])
def test_a_secret_group_that_took_no_part_or_does_not_exist_finds_nothing_as_in_gitleaks(
    monkeypatch: pytest.MonkeyPatch, group: int
) -> None:
    rule = rule_from(regex=r"secret=(?:(abc)|(x?))", secretGroup=group)

    assert redact_with(monkeypatch, "secret=abc", rule) == ("secret=abc", [])


def test_a_secret_that_ends_in_a_delimiter_leaves_it_in_the_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rule = rule_from(regex=r"secret=\w+[;\"]")  # no group: the delimiter is in the match
    inner = rule_from(id="inner", regex=r"secret=(\w+)[;\"]")  # a group: the secret only

    assert redact_with(monkeypatch, 'secret=abc"', rule)[0] == '[REDACTED:test-rule]"'
    assert redact_with(monkeypatch, "secret=abc;", rule)[0] == "[REDACTED:test-rule];"
    assert redact_with(monkeypatch, 'secret=abc"', inner)[0] == 'secret=[REDACTED:inner]"'


def test_a_token_followed_by_a_closing_character_keeps_it() -> None:
    text = f'SENTRY="{SENTRY}";\nSENTRY=({SENTRY})\nSENTRY={SENTRY}'

    redacted, findings = redact(text)

    assert redacted == (
        'SENTRY="[REDACTED:sentry-org-token]";\nSENTRY=([REDACTED:sentry-org-token])\n'
        "SENTRY=[REDACTED:sentry-org-token]"
    )
    assert [f.rule for f in findings] == ["sentry-org-token"] * 3


@pytest.mark.parametrize(
    ("text", "rule"),
    [
        pytest.param(f'sonar_token = "{HEX}"\n', "sonar-api-token", id="sonar"),
        pytest.param(f'heroku_api_key = "{UUID}"\n', "heroku-api-key", id="heroku"),
    ],
)
def test_when_a_specific_rule_and_the_generic_one_find_the_same_span_the_specific_one_names_it(
    text: str, rule: str
) -> None:
    redacted, findings = redact(text)

    assert findings == [Finding(rule, 1)]
    assert redacted == text.replace(text.split('"')[1], f"[REDACTED:{rule}]")


def test_a_value_at_the_entropy_threshold_is_not_a_secret_but_one_above_it_is(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rule = rule_from(regex=r"secret=(\w+)", entropy=2.0)

    assert redact_with(monkeypatch, "secret=abcd", rule)[1] == []  # 2 bits exactly, as in gitleaks
    assert redact_with(monkeypatch, "secret=abab", rule)[1] == []  # 1 bit
    assert redact_with(monkeypatch, "secret=abcde", rule)[1] != []  # 2.32 bits


@pytest.mark.parametrize(
    ("allowlist", "text", "found"),
    [
        ({"regexes": ["^abc$"]}, "secret=abc", False),
        ({"regexes": ["^abc$"]}, "secret=abcd", True),
        ({"regexTarget": "match", "regexes": ["^secret="]}, "secret=abc", False),
        ({"regexTarget": "match", "regexes": ["^abc$"]}, "secret=abc", True),
        ({"regexTarget": "line", "regexes": ["^# "]}, "# secret=abc\n", False),
        ({"regexTarget": "line", "regexes": ["^# "]}, "x\nsecret=abc\n", True),
        ({"regexTarget": "line", "regexes": ["^# "]}, "x\n# secret=abc\ny\n", False),
        ({"regexTarget": "line", "regexes": ["abc$"]}, "secret=abc\nmore", False),
        ({"stopwords": ["BC"]}, "secret=abc", False),
        ({"stopwords": ["xy"]}, "secret=abc", True),
        ({"regexes": ["^abc$"], "stopwords": ["xy"]}, "secret=abc", False),
        ({"condition": "AND", "regexes": ["^abc$"], "stopwords": ["xy"]}, "secret=abc", True),
        ({"condition": "AND", "regexes": ["^abc$"], "stopwords": ["b"]}, "secret=abc", False),
        ({"condition": "AND", "regexes": ["^abc$"], "paths": ["a"]}, "secret=abc", True),
    ],
)
def test_a_rules_allowlist_excludes_a_finding(
    monkeypatch: pytest.MonkeyPatch, allowlist: dict[str, Any], text: str, found: bool
) -> None:
    rule = rule_from(regex=r"secret=(\w+)", allowlists=[allowlist])

    assert bool(redact_with(monkeypatch, text, rule)[1]) is found


@pytest.mark.parametrize(
    ("allowlist", "path", "found"),
    [
        ({"paths": [r"\.md$"]}, "docs/a.md", False),
        ({"paths": [r"\.md$"]}, "docs/a.txt", True),
        ({"paths": [r"\.md$", r"^docs/"]}, "docs/a.txt", False),
        ({"paths": [r"^a$"]}, "docs/a", True),  # a search, so anchors are the rule's own
        ({"paths": [r"\.md$"], "regexes": ["^x$"]}, "a.md", False),  # OR: the path is enough
        ({"condition": "AND", "paths": [r"\.md$"], "regexes": ["^abc$"]}, "a.md", False),
        ({"condition": "AND", "paths": [r"\.md$"], "regexes": ["^abc$"]}, "a.txt", True),
        ({"condition": "AND", "paths": [r"\.md$"], "regexes": ["^x$"]}, "a.md", True),
    ],
)
def test_a_rules_allowlist_of_paths_holds_for_the_path_of_the_document(
    monkeypatch: pytest.MonkeyPatch, allowlist: dict[str, Any], path: str, found: bool
) -> None:
    rule = rule_from(regex=r"secret=(\w+)", allowlists=[allowlist])

    assert bool(redact_with(monkeypatch, "secret=abc", rule, path=path)[1]) is found


@pytest.mark.parametrize(
    ("path", "found"),
    [
        ("main.tf", True),
        ("a/b.TF", True),
        ("a.hcl", True),
        ("a.md", False),
        ("tf", False),
        ("", False),
    ],
)
def test_a_rule_with_a_path_runs_only_on_a_document_whose_path_matches(
    monkeypatch: pytest.MonkeyPatch, path: str, found: bool
) -> None:
    rule = rule_from(regex=r"secret=(\w+)", path=r"(?i)\.(?:tf|hcl)$")

    assert bool(redact_with(monkeypatch, "secret=abc", rule, path=path)[1]) is found


@pytest.mark.parametrize("path", ["go.sum", "gitleaks.toml", "logo.png", "node_modules/a/b.js", ""])
def test_the_global_allowlist_of_paths_is_not_applied_so_every_file_is_redacted(
    path: str,
) -> None:
    assert redact(f'api_key = "{VALUE}"\n', path)[1] != []
    assert _maiden._ruleset().allowlists[0].paths == ()


def test_the_global_allowlist_honours_its_target_and_condition(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rule = rule_from(regex=r"secret=(\w+)")

    assert (
        redact_with(monkeypatch, "secret=abc", rule, regexTarget="match", regexes=["^s"])[1] == []
    )
    assert (
        redact_with(monkeypatch, "secret=abc", rule, regexTarget="match", regexes=["^a"])[1] != []
    )
    assert (
        redact_with(monkeypatch, "x\nsecret=abc\n", rule, regexTarget="line", regexes=["^s"])[1]
        == []
    )
    both: dict[str, Any] = {"condition": "AND", "regexes": ["^abc$"], "stopwords": ["xy"]}
    assert redact_with(monkeypatch, "secret=abc", rule, **both)[1] != []
    assert redact_with(monkeypatch, "secret=abc", rule, **{**both, "stopwords": ["b"]})[1] == []


def test_the_global_allowlist_excludes_a_finding_by_regex_or_stopword(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rule = rule_from(regex=r"secret=(\w+)")

    assert redact_with(monkeypatch, "secret=abc", rule, regexes=["^abc$"])[1] == []
    assert redact_with(monkeypatch, "secret=abc", rule, stopwords=["B"])[1] == []
    assert redact_with(monkeypatch, "secret=abc", rule, regexes=["^x$"], stopwords=["y"])[1] != []


def test_a_secret_over_several_lines_keeps_its_newlines_after_the_marker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rule = rule_from(regex=r"secret=(\w+\n\w+\n\w+)")
    text = "a\nsecret=one\ntwo\nthree\nb\n"

    redacted, findings = redact_with(monkeypatch, text, rule)

    assert redacted == "a\nsecret=[REDACTED:test-rule]\n\n\nb\n"
    assert findings == [Finding("test-rule", 2)]


def test_findings_that_overlap_are_redacted_as_one_under_the_first_rule(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    left = rule_from(id="left", regex=r"secret=\w+ \w+")
    right = rule_from(id="right", regex=r"\w+ \w+ end")
    inside = rule_from(id="inside", regex=r"=\w+")

    redacted, findings = redact_with(monkeypatch, "x secret=one two end y", left, right, inside)

    assert redacted == "x [REDACTED:left] y"
    assert findings == [Finding("left", 1)]


def test_a_finding_inside_another_is_absorbed_and_the_longer_of_two_that_start_together_wins(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    long = rule_from(id="long", regex=r"secret=\w+ \w+")
    short = rule_from(id="short", regex=r"secret")
    inside = rule_from(id="inside", regex=r"=\w+")

    redacted, findings = redact_with(monkeypatch, "x secret=one two end", short, inside, long)

    assert (redacted, findings) == ("x [REDACTED:long] end", [Finding("long", 1)])


def test_findings_that_only_touch_stay_apart(monkeypatch: pytest.MonkeyPatch) -> None:
    rule = rule_from(regex=r"ab")

    redacted, findings = redact_with(monkeypatch, "abab secret", rule)

    assert redacted == "[REDACTED:test-rule][REDACTED:test-rule] secret"
    assert len(findings) == 2


TEXT = st.text(alphabet=st.sampled_from(list("ab \t\n\r=:\"'`-_.+/KEY secrettoken")), max_size=80)
PIECES = st.one_of(TEXT, SECRETS, AWS_KEY.map('password = "{}"'.format))
SEPARATORS = st.sampled_from(["\n", " ", "\n\n", "", "\r\n"])


@settings(max_examples=200)
@given(parts=st.lists(st.tuples(PIECES, SEPARATORS), max_size=6))
def test_the_lines_of_a_text_are_the_lines_of_its_redaction(parts: list[tuple[str, str]]) -> None:
    text = "".join(piece + separator for piece, separator in parts)

    redacted, findings = redact(text)

    assert redacted.count("\n") == text.count("\n")
    assert len(redacted.split("\n")) == len(text.split("\n"))
    lines = redacted.split("\n")
    for finding in findings:
        assert 1 <= finding.line <= len(lines)
        assert f"[REDACTED:{finding.rule}]" in lines[finding.line - 1]


@settings(max_examples=100)
@given(text=st.text(max_size=300))
def test_any_text_keeps_its_lines(text: str) -> None:
    redacted, _ = redact(text)

    assert redacted.count("\n") == text.count("\n")


@settings(max_examples=200)
@example(
    block="-----BEGIN "
    + "PRIVATE KEY-----\n0000000000000000\n=NULL\n-----END "
    + "PRIVATE KEY-----",
    around=("", "\n"),
)
@given(
    block=PRIVATE_KEY,
    around=st.tuples(
        st.sampled_from(["", "text\n", "\n\n"]), st.sampled_from(["", "\nmore", "\n"])
    ),
)
def test_a_planted_private_key_never_survives(block: str, around: tuple[str, str]) -> None:
    text = around[0] + block + around[1]

    redacted, findings = redact(text)

    assert [f.rule for f in findings] == ["private-key"]
    assert redacted.count("\n") == text.count("\n")
    lines = re.split(r"\r?\n", block)
    # Every run of base64 in the block: a line's prefix and suffix are not base64 (but a ``+`` is).
    body = re.findall(f"[{BASE64}]{{16,}}", block)
    assert body
    assert not any(run in redacted for run in body)
    # The first line after BEGIN is the marker and the rest of the block is empty up to END.
    after = re.split(r"\r?\n", redacted)
    begin = next(i for i, line in enumerate(after) if "-----BEGIN" in line)
    end = next(i for i, line in enumerate(after) if "-----END" in line)
    assert after[begin + 1] == "[REDACTED:private-key]"
    assert all(line == "" for line in after[begin + 2 : end])
    assert end - begin == len(lines) - 1


@settings(max_examples=100)
@given(key=AWS_KEY, before=TEXT.filter(lambda t: "AKIA" not in t), after=SEPARATORS)
def test_a_planted_key_never_survives(key: str, before: str, after: str) -> None:
    text = f"{before}\n{key}{after}"

    redacted, findings = redact(text)

    assert key not in redacted
    assert "aws-access-token" in {f.rule for f in findings}


# A rule that opens as most of gitleaks' keyword rules do is tried only near where its first group
# matches. These pin that it finds exactly what trying every start finds.
ANCHORED = [rule for rule in _maiden._ruleset().rules if rule.anchors]
KEYWORDS = sorted(_maiden._ruleset().keywords)
TOKEN = st.text(alphabet=string.ascii_letters + string.digits + "_.-=+/", min_size=8, max_size=60)
PIECES_OF_RULE_INPUT = st.one_of(
    st.sampled_from(KEYWORDS),
    st.sampled_from(["API", "Api", "OKTA", "Sumo", "JIRA", "ATATT3", "=", ":", "=>", ":="]),
    st.sampled_from([" ", "\n", "\t", '"', "'", "`", ";", ",", "-", ".", "_", "\\n", "00", "su"]),
    TOKEN,
    TOKEN.map("ATATT3".__add__),
    st.integers(0, 150).map(lambda n: "x" * n),
    # A whole assignment, with a name of any length in front of its keyword.
    st.tuples(
        st.integers(0, 110).map(lambda n: "x" * n),
        st.sampled_from(KEYWORDS),
        st.sampled_from(["", "_key", " ", "_id"]),
        st.sampled_from(["=", ":", " = ", '": "', "=>"]),
        TOKEN,
        st.sampled_from(["", " ", '"', ";", "\n"]),
    ).map("".join),
)


def spans(matches: Any) -> list[tuple[int, int, tuple[str | None, ...]]]:
    return [(match.start(), match.end(), match.groups()) for match in matches]


def test_the_rules_that_open_with_a_lazy_run_are_found_and_the_others_are_not() -> None:
    rules = {rule.id: rule for rule in _maiden._ruleset().rules}

    assert len(ANCHORED) > 90
    assert [anchor.reach for anchor in rules["generic-api-key"].anchors] == [50]
    assert [anchor.reach for anchor in rules["okta-access-token"].anchors] == [100]
    assert [anchor.reach for anchor in rules["atlassian-api-token"].anchors] == [50, 0]
    assert not rules["aws-access-token"].anchors
    assert not rules["private-key"].anchors


@settings(max_examples=150, deadline=None)
@given(parts=st.lists(PIECES_OF_RULE_INPUT, max_size=14))
def test_a_rule_tried_near_its_keywords_finds_what_trying_every_start_finds(
    parts: list[str],
) -> None:
    text = "".join(parts)

    for rule in ANCHORED:
        assert spans(_maiden._matches(rule, text)) == spans(rule.pattern.finditer(text)), rule.id


def test_a_rule_with_two_runs_before_its_group_starts_as_far_back_as_both_allow() -> None:
    [rule] = [rule for rule in _maiden._ruleset().rules if rule.id == "okta-access-token"]

    for run in (0, 49, 50, 51, 99, 100, 101):
        text = "x" * run + "okta = " + "00" + ("Ab3" * 14)[:40] + "\n"

        found = spans(_maiden._matches(rule, text))

        assert found == spans(rule.pattern.finditer(text)), run
        assert [start for start, _, _ in found] == [max(0, run - 100)]


# Two rewrites of the translator keep gitleaks' patterns from backtracking for minutes on a text of
# a megabyte (RE2 has no such cost, Python does). They must not change a match (but for a lone
# carriage return in the curl rules, pinned below), so each rewritten rule is compared with the same
# pattern translated without them.
RAW_REGEXES = {
    table["id"]: table["regex"]
    for table in tomllib.loads((VENDORED / "gitleaks.toml").read_text(encoding="utf-8"))["rules"]
    if "regex" in table
}
MERGED = (
    "cisco-meraki-api-key",
    "cohere-api-token",
    "okta-access-token",
    "privateai-api-token",
    "sumologic-access-id",
)
SPLIT = ("curl-auth-header", "curl-auth-user")
REWRITTEN = {rule.id: rule for rule in _maiden._ruleset().rules if rule.id in (*MERGED, *SPLIT)}
ORIGINAL = {rule_id: _maiden._compile(RAW_REGEXES[rule_id]) for rule_id in REWRITTEN}


@pytest.mark.parametrize(
    ("pattern", "expected"),
    [
        (r"[\w.-]{0,50}?(?i:[\w.-]{0,50}?(?:okta)", r"(?i:[\w.-]{0,100}?(?:okta)"),
        (r"x|[\w.-]{0,7}?(?i:[\w.-]{0,7}?a)", r"x|(?i:[\w.-]{0,14}?a)"),
        (r"[0-9]{0,5}?(?i:[0-9]{0,5}?a)", r"(?i:[0-9]{0,10}?a)"),
        (r"[a-z]{0,5}?(?i:[a-z]{0,5}?a)", r"[a-z]{0,5}?(?i:[a-z]{0,5}?a)"),  # (?i) widens it
        (r"[\w.-]{0,5}?(?i:[\w.]{0,5}?a)", r"[\w.-]{0,5}?(?i:[\w.]{0,5}?a)"),  # not one class
        (r"[\w.-]{0,5}?(?i:[\w.-]{0,6}?a)", r"[\w.-]{0,5}?(?i:[\w.-]{0,6}?a)"),  # not one size
        (r"[\w.-]{0,5}(?i:[\w.-]{0,5}a)", r"[\w.-]{0,5}(?i:[\w.-]{0,5}a)"),  # greedy
        (r"[\w.-]{0,5}?(?:[\w.-]{0,5}?a)", r"[\w.-]{0,5}?(?:[\w.-]{0,5}?a)"),  # no scoped flag
        (r"(?i)[\w.-]{0,50}?(?:okta)", r"(?i)[\w.-]{0,50}?(?:okta)"),  # one run already
    ],
)
def test_two_adjacent_lazy_runs_of_one_class_are_joined_when_the_flag_cannot_change_it(
    pattern: str, expected: str
) -> None:
    assert _maiden._merge_runs(pattern) == expected


def test_the_rules_the_translator_rewrites_are_these_and_no_others() -> None:
    changed = {
        rule_id
        for rule_id, raw in RAW_REGEXES.items()
        if _maiden._split_lines(_maiden._merge_runs(raw)) != raw
    }

    assert changed == {*MERGED, *SPLIT}
    assert all(rule.pattern.pattern != RAW_REGEXES[rule.id] for rule in REWRITTEN.values())


# What each merged rule takes in: its keyword spellings, how the secret may end up, and a secret.
SECRET_ALPHABETS = {
    "okta-access-token": ("okta Okta OKTA", string.ascii_letters + string.digits + "_=-", "00", 40),
    "sumologic-access-id": ("sumo Sumo SUMO", string.ascii_letters + string.digits, "su", 12),
    "cohere-api-token": ("cohere Cohere CO_API_KEY", string.ascii_letters + string.digits, "", 40),
    "cisco-meraki-api-key": ("meraki Meraki MERAKI", "0123456789abcdef", "", 40),
    "privateai-api-token": (
        "privateai private_ai Private-AI",
        string.ascii_lowercase + string.digits,
        "",
        32,
    ),
}


def assignment(rule_id: str, run: int) -> st.SearchStrategy[str]:
    """A name of up to ``run`` characters, the rule's keyword and a secret of about its length."""
    spellings, alphabet, prefix, size = SECRET_ALPHABETS[rule_id]
    return st.tuples(
        st.builds(
            lambda head, n: head + "aB_.-9"[: n % 6] + "a" * n,
            st.text(alphabet="x =", max_size=3),
            st.one_of(st.integers(0, run), st.integers(run - 6, run + 6)),
        ),
        st.sampled_from(spellings.split()),
        st.sampled_from(["", "_key", " token", ".x", " " * 21]),
        st.sampled_from(["=", ":", " = ", '": "', "=>", ":="]),
        st.text(alphabet=alphabet, min_size=size - 1, max_size=size + 1).map(prefix.__add__),
        st.sampled_from(["", " ", '"', ";", "\n", "\\n", "x"]),
    ).map("".join)


MERGED_INPUT = st.lists(
    st.one_of(
        *(assignment(rule_id, 120) for rule_id in MERGED),
        st.sampled_from(["okta", "sumo", "cohere", "meraki", "private_ai", "=", " ", "\n"]),
        st.integers(0, 130).map(lambda n: "x" * n),
    ),
    max_size=6,
)


@settings(max_examples=100, deadline=None)
@given(parts=MERGED_INPUT)
def test_a_rule_with_its_runs_joined_finds_what_the_two_runs_found(parts: list[str]) -> None:
    text = "".join(parts)

    for rule_id in MERGED:
        original = spans(ORIGINAL[rule_id].finditer(text))
        assert spans(REWRITTEN[rule_id].pattern.finditer(text)) == original, rule_id
        assert spans(_maiden._matches(REWRITTEN[rule_id], text)) == original, rule_id


@pytest.mark.parametrize("rule_id", MERGED)
@pytest.mark.parametrize("run", [0, 1, 49, 50, 51, 99, 100, 101, 150])
def test_a_name_of_any_length_up_to_the_two_runs_before_the_keyword_is_still_found(
    rule_id: str, run: int
) -> None:
    spellings, alphabet, prefix, size = SECRET_ALPHABETS[rule_id]
    secret = prefix + (alphabet * size)[:size]
    text = "x" * run + spellings.split()[0] + " = " + secret + "\n"

    found = spans(_maiden._matches(REWRITTEN[rule_id], text))

    assert found == spans(ORIGINAL[rule_id].finditer(text))
    assert [start for start, _, _ in found] == [max(0, run - 100)]


CURL_PIECES = st.sampled_from(
    [
        "curl", " curl ", "curl -u ", " -u ", "--user=", " -H ", "--header ", "-H", "user:pass12",
        '"user:pass12"', '"Authorization: Bearer abcdef12345"', '"X-Api-Key: abcdef12345"',
        "\n", "\r\n", "\n\n", " ", "x", "a b c",
    ]
)  # fmt: skip


# No piece holds a lone ``\r``: with one the rewritten lead takes another header (next test).
@settings(max_examples=400, deadline=None)
@given(parts=st.lists(CURL_PIECES, max_size=22))
def test_a_curl_rule_with_its_line_breaks_split_finds_what_the_original_found(
    parts: list[str],
) -> None:
    text = "".join(parts)
    assume(
        text.count("\r") <= 12
    )  # the original takes minutes beyond that: the reason for the split

    for rule_id in SPLIT:
        original = spans(ORIGINAL[rule_id].finditer(text))
        assert spans(REWRITTEN[rule_id].pattern.finditer(text)) == original, rule_id
        assert spans(_maiden._matches(REWRITTEN[rule_id], text)) == original, rule_id


def test_a_lone_cr_in_a_curl_command_redacts_the_first_header_not_the_second() -> None:
    first = "Xq7m" + "Zp2Lk9"  # built here so that no secret-like string is committed
    second = "Wr4t" + "Yu8Io1"
    header = '-H "Authorization: Bearer {}"'
    rule = REWRITTEN["curl-auth-header"]

    def text(end: str) -> str:
        return f"curl x\ny{end}{header.format(first)}{end}{header.format(second)}\n"

    for end in ("\n", "\r\n"):  # the same match, the second header's token
        [original] = ORIGINAL[rule.id].finditer(text(end))
        assert second in original.groups()
        assert spans(_maiden._matches(rule, text(end))) == spans([original])

    [original] = ORIGINAL[rule.id].finditer(text("\r"))
    assert second in original.groups()
    redacted, findings = redact(text("\r"), "a.md")
    assert redacted == text("\r").replace(first, "[REDACTED:curl-auth-header]")
    assert findings == [Finding("curl-auth-header", 2)]


@pytest.mark.parametrize("rule_id", SPLIT)
@pytest.mark.parametrize("breaks", ["\n", "\r\n", "\n\n", "\r", "\n\r", "\r\r\n"])
@pytest.mark.parametrize("count", range(8))
def test_a_curl_option_is_found_up_to_five_line_breaks_after_the_word(
    rule_id: str, breaks: str, count: int
) -> None:
    option = "-H" if rule_id == "curl-auth-header" else "-u"
    value = '"Authorization: Bearer abcdef12345"' if option == "-H" else "user:pass12"
    text = "curl http://a.b" + breaks * count + f" {option} {value}\n"
    again = "x curl y\n" + text  # a second curl on its own line, before the one that matches

    for each in (text, again):
        found = spans(_maiden._matches(REWRITTEN[rule_id], each))

        assert found == spans(ORIGINAL[rule_id].finditer(each))


def keywords_of(*rule_ids: str) -> list[str]:
    return sorted(
        {word for rule in REWRITTEN.values() if rule.id in rule_ids for word in rule.keywords}
    )


# The reviewer's timings, in seconds for a mebibyte, before and after: ``okta`` 586, ``sumo`` about
# 640 (measured at 64 KiB and scaled), ``curl `` hours, and a line of every keyword 22 now; all of
# them well under a second now, the last about two.
ADVERSARIAL_UNITS = [
    *keywords_of(*MERGED),
    *(word + "=" for word in keywords_of(*MERGED)),
    "key", "key=a", "api_", "token.", "password ", "secret:", "jira",
    "curl", "curl ", "curl -H ", "curl\r", "curl\r\n", "curl x\n", "curl\n\n\n\n\n\n\n",
]  # fmt: skip


@pytest.mark.parametrize("unit", ADVERSARIAL_UNITS)
def test_a_megabyte_of_one_keyword_repeated_is_redacted_in_seconds(unit: str) -> None:
    text = mib(unit)
    redact("warm up the rules\n")

    started = time.perf_counter()
    redacted, findings = redact(text, "a.md")

    assert time.perf_counter() - started < 5  # about half a second here
    assert (redacted, findings) == (text, [])


def test_a_megabyte_of_a_line_that_holds_every_keyword_is_redacted_in_seconds() -> None:
    text = mib(" ".join(sorted(_maiden._ruleset().keywords)) + " ")

    started = time.perf_counter()
    redacted, findings = redact(text, "a.md")

    assert (
        time.perf_counter() - started < 5
    )  # about two seconds here; the curl rules were ten of them
    assert (redacted, findings) == (text, [])


def test_redacting_a_megabyte_of_base64_on_one_line_takes_seconds_not_minutes() -> None:
    data = random.Random(7).randbytes(768 * 1024)  # noqa: S311
    text = "data:image/png;base64," + base64.b64encode(data).decode()
    assert len(text) > 1024 * 1024

    started = time.perf_counter()
    redacted, findings = redact(text, "page.html")

    assert time.perf_counter() - started < 3  # about half a second here; 90 s before
    assert (redacted, findings) == (text, [])


@pytest.mark.parametrize(
    ("table", "message"),
    [
        ({"id": "x", "regex": "a", "tags": ["t"]}, "tags in the rule x"),
        ({"id": "x", "regex": "a", "skipReport": True}, "skipReport in the rule x"),
        ({"id": "x", "keywords": ["a"]}, "the rule x with no regex"),
    ],
)
def test_a_rule_with_a_setting_that_is_not_read_fails_the_load(
    table: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        _maiden._rule(table)


@pytest.mark.parametrize(
    "table", [{"commits": ["a"]}, {"regexTarget": "file"}, {"condition": "XOR"}]
)
def test_an_allowlist_with_a_setting_that_is_not_read_fails_the_load(
    table: dict[str, Any],
) -> None:
    with pytest.raises(ValueError, match="redaction ruleset"):
        _maiden._allowlist(table)


# Karazhan's overlay of the vendored ruleset is version 1 of `RULESET["karazhan"]`. A change to what
# it holds changes what a document stores, so it makes every document stale. This hash covers the
# overlay's patterns and constants only (the two private-key patterns and their flags, the dropped
# rules, the identifier, delimiter and line-break patterns, the generic rule's id) and not its
# logic: a change to `_is_name`, to the entropy comparison or to the private-key rules' exemption
# from the allowlists needs a decision on the version by hand, this test cannot see it. The owner
# kept version 1 for the wider private-key rules (2026-12-17, Phase 5 reviews): the hash moved, the
# version did not.
OVERLAY_SHA256 = "c8e87aa92151000bb5ebbe3c8281e8fa68b7c58620c03d5cdabfd4981cd4d965"


def test_the_overlay_is_pinned_so_that_a_change_to_it_bumps_the_ruleset_version() -> None:
    overlay = {
        "dropped": _maiden.DROPPED_RULES,
        "private_key": _maiden.PRIVATE_KEY_PATTERN.pattern,
        "private_key_flags": int(_maiden.PRIVATE_KEY_PATTERN.flags),
        "private_key_escaped": _maiden.PRIVATE_KEY_ESCAPED_PATTERN.pattern,
        "identifier": _maiden.IDENTIFIER.pattern,
        "delimiter": _maiden.DELIMITER.pattern,
        "line_break": _maiden.LINE_BREAK.pattern,
        "generic": _maiden.GENERIC_KEY,
    }
    digest = hashlib.sha256(json.dumps(overlay, sort_keys=True).encode()).hexdigest()

    assert digest == OVERLAY_SHA256, (
        'a pattern or constant of the overlay changed: decide whether RULESET["karazhan"] in'
        f" _maiden.py is bumped, then set OVERLAY_SHA256 to {digest}. The hash does not cover the"
        " logic (_is_name, the entropy comparison, the private-key exemption from the allowlists):"
        " a change there needs that decision by hand"
    )
    assert RULESET["karazhan"] == 1
