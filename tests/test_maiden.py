"""Maiden of Virtue: the ruleset, the translation of its patterns and what is redacted."""

import hashlib
import re
import subprocess
import sys
import tomllib
from importlib import resources
from typing import Any

import pytest
from hypothesis import given, settings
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
    JWT,
    PRIVATE_KEY,
    SECRETS,
    SLACK,
    VALUE,
    key_block,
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
    ]
    [overlay] = [rule for rule in rules if rule.id == "private-key"]
    assert overlay.pattern is _maiden.PRIVATE_KEY_PATTERN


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
    ("text", "rule"),
    [
        (f"aws_access_key_id = {AWS}\n", "aws-access-token"),
        (f"token: {GITHUB}\n", "github-pat"),
        (f"slack {SLACK}\n", "slack-bot-token"),
        (f"Authorization: {JWT}\n", "jwt"),
        (f'api_key = "{VALUE}"\n', "generic-api-key"),
        (f'password = "{VALUE}"\n', "hashicorp-tf-password"),
    ],
)
def test_a_credential_is_replaced_by_a_marker_that_names_the_rule(text: str, rule: str) -> None:
    redacted, findings = redact(text)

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
def test_a_private_key_keeps_its_begin_and_end_lines_and_its_line_count(newline: str) -> None:
    text = f"before{newline}{key_block(newline)}{newline}after{newline}"

    redacted, findings = redact(text)

    assert findings == [Finding("private-key", 3)]
    lines = redacted.split("\n")
    assert [line.rstrip("\r") for line in lines] == [
        "before",
        BEGIN,
        "[REDACTED:private-key]",
        "",
        "",
        "",
        END,
        "after",
        "",
    ]
    assert redacted.count("\n") == text.count("\n")
    assert not any(line in redacted for line in BODY)


def test_a_private_key_of_another_kind_is_found_too() -> None:
    text = (
        "-----BEGIN " + "PRIVATE KEY-----\n" + "\n".join(BODY) + "\n-----END " + "PRIVATE KEY-----"
    )

    assert redact(text)[1] == [Finding("private-key", 2)]


@pytest.mark.parametrize(
    "text",
    [
        f'KEY_START = "{BEGIN}"\nKEY_END = "{END}"\n',
        f"The file starts with {BEGIN} and ends with {END}.\n",
        f"{BEGIN}\n{END}\n",
        f"{BEGIN}\nshort\n{END}\n",
        f"{BEGIN}\n" + "\n".join(BODY) + "\n-----END " + "EC PRIVATE KEY-----\n",
        f"{BEGIN}\n" + "\n".join(BODY) + "\nnot the end\n",
        f"if line.startswith('{BEGIN}'):\n    inside = True\n    body = []\n",
    ],
)
def test_code_and_prose_that_only_mention_a_private_key_are_not_redacted(text: str) -> None:
    assert redact(text) == (text, [])


def test_a_bare_identifier_on_the_right_of_a_sign_is_not_a_secret_but_a_quoted_one_is() -> None:
    assert redact(f"api_key = {VALUE}\n")[1] == []
    assert redact(f"api_key = self.{VALUE}\n")[1] == []
    assert [f.rule for f in redact(f'api_key = "{VALUE}"\n')[1]] == ["generic-api-key"]
    assert [f.rule for f in redact(f"api_key = `{VALUE}`\n")[1]] == ["generic-api-key"]
    assert [f.rule for f in redact(f"api_key = 9{VALUE}\n")[1]] == ["generic-api-key"]
    assert [f.rule for f in redact(f"api_key = {VALUE}-1\n")[1]] == ["generic-api-key"]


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
    monkeypatch: pytest.MonkeyPatch, text: str, *rules: _maiden._Rule, **table: Any
) -> Any:
    """``redact`` with a ruleset of the given rules and global allowlist ``table``."""
    allowlist = _maiden._allowlist(table)
    words = frozenset(word for rule in rules for word in rule.keywords)
    ruleset = _maiden._Ruleset(rules, words, allowlist.regexes, allowlist.stopwords)
    monkeypatch.setattr(_maiden, "_ruleset", lambda: ruleset)
    return redact(text)


def test_a_rule_runs_only_when_one_of_its_keywords_is_in_the_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rule = rule_from(regex="fo+", keywords=["Bar", "baz"])

    assert redact_with(monkeypatch, "foo", rule) == ("foo", [])
    assert redact_with(monkeypatch, "foo BAR", rule)[1] == [Finding("test-rule", 1)]
    assert redact_with(monkeypatch, "foo baz", rule)[1] == [Finding("test-rule", 1)]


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


def test_an_entropy_threshold_is_met_by_a_value_at_it_or_above_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rule = rule_from(regex=r"secret=(\w+)", entropy=2.0)

    assert redact_with(monkeypatch, "secret=abcd", rule)[1] != []  # 2 bits exactly
    assert redact_with(monkeypatch, "secret=abab", rule)[1] == []  # 1 bit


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


@settings(max_examples=100)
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
    body = [line for line in re.split(r"\r?\n", block) if re.fullmatch(f"[{BASE64}]{{16,}}", line)]
    assert body
    assert not any(line in redacted for line in body)
    assert "-----BEGIN" in redacted
    assert "-----END" in redacted


@settings(max_examples=100)
@given(key=AWS_KEY, before=TEXT.filter(lambda t: "AKIA" not in t), after=SEPARATORS)
def test_a_planted_key_never_survives(key: str, before: str, after: str) -> None:
    text = f"{before}\n{key}{after}"

    redacted, findings = redact(text)

    assert key not in redacted
    assert "aws-access-token" in {f.rule for f in findings}
