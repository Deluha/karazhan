"""Maiden of Virtue: finds credentials in a document's text and replaces them before storage."""

import functools
import math
import re
import tomllib
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from importlib import resources
from typing import Any

# What the redaction was built with: the gitleaks ruleset vendored in ``_redaction/`` and the
# version of Karazhan's own overlay below. It is recorded in the fingerprint; a change makes every
# document stale (``ROADMAP.md``, *Phase 5*).
RULESET: dict[str, object] = {"ruleset": "gitleaks-8.30.1", "karazhan": 1}
# The same identity as one string, which a document records as the version that redacted it.
REDACTION_VERSION = f"{RULESET['ruleset']}+{RULESET['karazhan']}"

PRIVATE_KEY = "private-key"
GENERIC_KEY = "generic-api-key"
UNQUOTED_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*")
QUOTES = "\"'`"
# Karazhan's strict replacement for gitleaks' ``private-key`` rule: a BEGIN line, optional headers,
# base64 lines and the matching END line. ``body`` is what is replaced, so both lines stay. Code
# that only quotes the header strings has no body of base64 lines, so it never matches.
PRIVATE_KEY_PATTERN = re.compile(
    r"^[ \t]*-----BEGIN (?P<label>(?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?)-----[ \t]*\r?\n"
    r"(?P<body>(?:[A-Za-z0-9-]+:.*\r?\n|[ \t]*\r?\n)*(?:[ \t]*[A-Za-z0-9+/=]{16,}[ \t]*\r?\n)+)"
    r"[ \t]*-----END (?P=label)-----",
    re.MULTILINE,
)
POSIX_CLASSES = {"alnum": "0-9A-Za-z"}
BARE_FLAGS = re.compile(r"\(\?([a-z]*(?:-[a-z]+)?)\)")
POSIX_CLASS = re.compile(r"\[:(\w+):\]")


@dataclass(frozen=True)
class Finding:
    """A secret that was replaced: the rule that found it and the 1-based line it starts on."""

    rule: str
    line: int


@dataclass(frozen=True)
class _Allowlist:
    """A rule's allowlist; ``target`` is what its regexes are matched against."""

    target: str  # "secret", "match" or "line"
    regexes: tuple[re.Pattern[str], ...]
    stopwords: tuple[str, ...]
    has_paths: bool
    require_all: bool  # condition AND: every criterion must hold, else any one


@dataclass(frozen=True)
class _Rule:
    id: str
    pattern: re.Pattern[str]
    keywords: frozenset[str]
    entropy: float
    secret_group: int | str | None
    allowlists: tuple[_Allowlist, ...]


@dataclass(frozen=True)
class _Ruleset:
    rules: tuple[_Rule, ...]
    keywords: frozenset[str]  # every rule's keywords, so a text is searched for each only once
    regexes: tuple[re.Pattern[str], ...]  # the global allowlist
    stopwords: tuple[str, ...]


def _class_end(pattern: str, start: int) -> int:
    """The index after the character class that opens at ``start``."""
    index = start + 1
    if pattern.startswith("^", index):
        index += 1
    if pattern.startswith("]", index):
        index += 1
    while pattern[index] != "]":
        if pattern[index] == "\\":
            index += 1
        elif pattern.startswith("[:", index):
            index = pattern.index(":]", index) + 1
        index += 1
    return index + 1


def _posix(match: re.Match[str]) -> str:
    try:
        return POSIX_CLASSES[match[1]]
    except KeyError:
        raise ValueError(f"no translation for the POSIX class [:{match[1]}:]") from None


def translate(pattern: str) -> str:
    """A Go (RE2) pattern as a Python one: what the gitleaks rules use and Python does not.

    An inline flag group such as ``(?i)`` that is not at the very start covers the rest of its group
    in RE2, but is an error in Python: it becomes a scoped ``(?i:`` closed at the end of the group.
    An alternation inside the group splits the scope, which is closed before each ``|`` and opened
    again after it, so the flag still covers every alternative. ``\\z`` is ``\\Z`` and a POSIX class
    such as ``[[:alnum:]]`` is spelled out.
    """
    out: list[str] = []
    scopes: list[list[str]] = [[]]  # per open group, the flags of the scoped groups it holds open
    index = 0
    while index < len(pattern):
        char = pattern[index]
        flags = BARE_FLAGS.match(pattern, index)
        if char == "\\":
            out.append("\\Z" if pattern[index + 1] == "z" else pattern[index : index + 2])
            index += 2
        elif char == "[":
            end = _class_end(pattern, index)
            out.append(POSIX_CLASS.sub(_posix, pattern[index:end]))
            index = end
        elif flags and index == 0:
            out.append(flags[0])  # at the start it is global in Python too
            index = flags.end()
        elif flags:
            out.append(f"(?{flags[1]}:")
            scopes[-1].append(flags[1])
            index = flags.end()
        else:
            if char == "(":
                scopes.append([])
            elif char == ")":
                out.append(")" * len(scopes.pop()))
            elif char == "|":
                out.append(")" * len(scopes[-1]))
                out.append("|" + "".join(f"(?{flag}:" for flag in scopes[-1]))
                index += 1
                continue
            out.append(char)
            index += 1
    out.append(")" * len(scopes[0]))
    return "".join(out)


def _compile(pattern: str) -> re.Pattern[str]:
    # ASCII, as RE2 is: \w, \s and \b mean the same in a text of any script.
    return re.compile(translate(pattern), re.ASCII)


def _allowlist(table: dict[str, Any]) -> _Allowlist:
    return _Allowlist(
        target=table.get("regexTarget", "secret"),
        regexes=tuple(_compile(regex) for regex in table.get("regexes", [])),
        stopwords=tuple(word.lower() for word in table.get("stopwords", [])),
        has_paths=bool(table.get("paths")),
        require_all=table.get("condition") == "AND",
    )


def _rule(table: dict[str, Any]) -> _Rule:
    return _Rule(
        id=table["id"],
        pattern=_compile(table["regex"]),
        keywords=frozenset(word.lower() for word in table.get("keywords", [])),
        entropy=table.get("entropy", 0.0),
        secret_group=table.get("secretGroup"),
        allowlists=tuple(_allowlist(item) for item in table.get("allowlists", [])),
    )


@functools.cache
def _ruleset() -> _Ruleset:
    """The rules, read from the vendored file on first use: never at import."""
    source = resources.files("karazhan") / "_redaction" / "gitleaks.toml"
    config = tomllib.loads(source.read_text(encoding="utf-8"))
    # A rule with no regex looks at file paths only, which a text has none of; the private key rule
    # is replaced by the overlay's.
    kept = [r for r in config["rules"] if "regex" in r and r["id"] != PRIVATE_KEY]
    overlay = _Rule(PRIVATE_KEY, PRIVATE_KEY_PATTERN, frozenset({"-----begin"}), 0.0, "body", ())
    rules = (*(_rule(table) for table in kept), overlay)
    allowlist = _allowlist(config["allowlist"])
    return _Ruleset(
        rules,
        frozenset(word for rule in rules for word in rule.keywords),
        allowlist.regexes,
        allowlist.stopwords,
    )


def _entropy(text: str) -> float:
    """Shannon entropy of ``text`` in bits per character."""
    size = len(text)
    return -sum(n / size * math.log2(n / size) for n in Counter(text).values())


def _secret_group(rule: _Rule, match: re.Match[str]) -> int | str:
    """The group that holds the secret: the rule's own, else the first that took part, else all."""
    if rule.secret_group is not None:
        return rule.secret_group
    return next((i for i in range(1, rule.pattern.groups + 1) if match[i]), 0)


def _allowed(rule: _Rule, match: re.Match[str], secret: str, text: str, ruleset: _Ruleset) -> bool:
    """Whether an allowlist, the rule's or the global one, lets this finding through."""
    lowered = secret.lower()
    if any(regex.search(secret) for regex in ruleset.regexes):
        return True
    if any(word in lowered for word in ruleset.stopwords):
        return True
    for allowlist in rule.allowlists:
        if allowlist.target == "match":
            target = match[0]
        elif allowlist.target == "line":
            start = text.rfind("\n", 0, match.start()) + 1
            end = text.find("\n", match.end())
            target = text[start : end if end >= 0 else len(text)]
        else:
            target = secret
        checks = []
        if allowlist.regexes:
            checks.append(any(regex.search(target) for regex in allowlist.regexes))
        if allowlist.stopwords:
            checks.append(any(word in lowered for word in allowlist.stopwords))
        if allowlist.has_paths:
            checks.append(False)  # a text has no path, so a condition on one never holds
        if checks and (all(checks) if allowlist.require_all else any(checks)):
            return True
    return False


def _is_secret(rule: _Rule, secret: str, start: int, text: str) -> bool:
    if rule.entropy and _entropy(secret) < rule.entropy:
        return False
    # Karazhan's overlay: a bare code identifier is a name, not a value (`token = self.token`).
    quoted = start > 0 and text[start - 1] in QUOTES
    return not (rule.id == GENERIC_KEY and not quoted and UNQUOTED_IDENTIFIER.fullmatch(secret))


def _spans(text: str, ruleset: _Ruleset) -> Iterator[tuple[int, int, str]]:
    """The span of every secret in ``text`` with the id of the rule that found it."""
    lowered = text.lower()
    present = {word for word in ruleset.keywords if word in lowered}
    for rule in ruleset.rules:
        if not rule.keywords & present:
            continue
        for match in rule.pattern.finditer(text):
            group = _secret_group(rule, match)
            secret = match[group]
            start, end = match.span(group)
            if _is_secret(rule, secret, start, text) and not _allowed(
                rule, match, secret, text, ruleset
            ):
                yield start, end, rule.id


def redact(text: str) -> tuple[str, list[Finding]]:
    """``text`` with each secret replaced by ``[REDACTED:<rule>]``, and what was found.

    A newline is never added or removed, so the lines of the result are the lines of ``text``: a
    secret that spans lines keeps its newlines after the marker, and a private key keeps its BEGIN
    and END lines. Spans that overlap are redacted as one, so no part of a secret is left behind,
    under the rule of the one that starts first (the longer, if they start together). Nothing here
    is logged or printed.
    """
    spans = sorted(_spans(text, _ruleset()), key=lambda span: (span[0], -span[1]))
    merged: list[tuple[int, int, str]] = []
    for start, end, rule in spans:
        if merged and start < merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]), merged[-1][2])
        else:
            merged.append((start, end, rule))
    pieces: list[str] = []
    findings: list[Finding] = []
    cursor = line = 0  # the line, counted from 0, that the text up to the cursor ends on
    for start, end, rule in merged:
        inside = text.count("\n", start, end)
        line += text.count("\n", cursor, start)
        pieces.append(text[cursor:start])
        pieces.append(f"[REDACTED:{rule}]" + "\n" * inside)
        findings.append(Finding(rule, line + 1))
        line += inside
        cursor = end
    pieces.append(text[cursor:])
    return "".join(pieces), findings
