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
# document stale (``ROADMAP.md``, *Maiden of Virtue*).
RULESET: dict[str, object] = {"ruleset": "gitleaks-8.30.1", "karazhan": 1}
# The same identity as one string, which a document records as the version that redacted it.
REDACTION_VERSION = f"{RULESET['ruleset']}+{RULESET['karazhan']}"

PRIVATE_KEY = "private-key"
GENERIC_KEY = "generic-api-key"
# The rules of the vendored file that Karazhan drops: the private-key rule is replaced by the two
# below, and the path-only pkcs12 rule looks at file names, which a document's text is not.
DROPPED_RULES = ("pkcs12-file", PRIVATE_KEY)
IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*")
LINE_BREAK = re.compile(r"\r?\n")
# What a rule with no capture group takes in after its secret (``sentry-org-token`` ends in any
# character that is not base64): one closing character, which stays in the text.
DELIMITER = re.compile(r"(?:[`'\";,)\]}>\s]|\\[nr])\Z")
# What a key written in code or in a comment may carry on each of its lines: before the text, up to
# four of whitespace, ``#``, ``//``, ``--``, ``;``, ``>``, ``*`` or a quote; after it, a literal
# ``\n`` escape, a closing quote, ``+`` or ``,`` and whitespace. Possessive, so that each
# character belongs to one part and a line that does not fit fails in linear time.
_LINE_PREFIX = r"[ \t]*+(?:(?://|--|[#;>*\"'`])[ \t]*+){0,4}"
_LINE_SUFFIX = r"(?:[ \t]*+(?:(?:\\r)?\\n|[\"'`+,]))*+[ \t]*+"
_LINE_END = _LINE_SUFFIX + r"\r?\n"
# Each line of a key is an atomic group: one way to read it, so a failure is never retried line by
# line (exponential). A header value never holds ``-----``, so a line that opens another key ends
# the scan, and a run of such lines cannot make every BEGIN rescan the rest of the text.
_HEADER_LINE = r"(?>" + _LINE_PREFIX + r"[A-Za-z0-9-]+:(?:(?!-----)[^\r\n])*\r?\n)"


def _line(text: str) -> str:
    """One line of a key: ``text`` between a prefix and a suffix."""
    return r"(?>" + _LINE_PREFIX + text + _LINE_END + r")"


# Karazhan's strict replacement for gitleaks' ``private-key`` rule: a BEGIN line after any text,
# optional headers, base64 lines (the last one may be short, and a PGP armor ends with a checksum
# line) and the matching END line. Each line after BEGIN may carry the prefix and suffix above.
# ``body`` is what is replaced, the prefixes and suffixes of its lines with it, so the BEGIN and END
# lines stay. Code that only quotes the header strings has no full line of base64: no match.
PRIVATE_KEY_PATTERN = re.compile(
    r"-----BEGIN (?P<label>(?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?)-----"
    + _LINE_END
    + r"(?P<body>(?:"
    + _HEADER_LINE
    + "|"
    + _line("")
    + ")*"
    + _line(r"[A-Za-z0-9+/=]{16,}+")
    + "+"
    + _line(r"[A-Za-z0-9+/=]{1,15}+")
    + "?"
    + _line(r"=[A-Za-z0-9+/]{4}+")
    + "?)"
    + _LINE_PREFIX
    + r"-----END (?P=label)-----"
)
# The same key written on one line, its newlines as the two characters ``\n`` (a JSON service
# account's ``private_key``), and a ``/`` of its base64 perhaps as ``\/`` (PHP's ``json_encode``).
# Possessive where it is used: a run of it is followed by a character it cannot take, so it never
# gives any back.
_ESCAPED_BASE64 = r"(?:[A-Za-z0-9+/=]|\\/)"
PRIVATE_KEY_ESCAPED_PATTERN = re.compile(
    r"-----BEGIN (?P<label>(?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?)-----(?:\\r)?\\n"
    r"(?P<body>(?:" + _ESCAPED_BASE64 + r"{16,}+(?:\\r)?\\n)+"
    r"(?:" + _ESCAPED_BASE64 + r"{1,15}+(?:\\r)?\\n)?)"
    r"-----END (?P=label)-----"
)
# The settings of the vendored file that this module honours; any other fails the load.
CONFIG_KEYS = frozenset({"title", "minVersion", "allowlist", "rules"})
RULE_KEYS = frozenset(
    {"id", "description", "regex", "keywords", "entropy", "secretGroup", "path", "allowlists"}
)
ALLOWLIST_KEYS = frozenset(
    {"description", "regexes", "stopwords", "paths", "regexTarget", "condition"}
)
# How most of the keyword rules open: the flag, then a lazy run of up to 50 characters of ``[\w.-]``
# (up to 100 once ``_merge_runs`` has joined two of them), then a group.
LEADS = (
    ("(?i)", r"[\w.-]{0,50}?", 50),
    ("(?i:", r"[\w.-]{0,100}?", 100),
)  # (flag, run, reach)
# How the two curl rules open: the word, then the rest of its line and up to five lines after it
# (``.`` is every character but ``\n``, and a line break is one to two of ``\r`` and ``\n``). The
# ``\r`` that both ``.`` and a break take makes a run of them backtrack in time of a high power, so
# ``_split_lines`` writes the lead with a break of ``\n`` only, which finds the same matches with
# ``\n`` and ``\r\n`` line endings; with a lone ``\r`` after the ``curl`` line and two headers in
# reach it takes the first header's token where gitleaks takes the second. A start that fails then
# rules out every later start on its line (``_matches``).
LINE_SPAN = re.compile(r"\(\?:\.\*(\??)\|\.\*\1\(\?:\[\\r\\n\]\{1,2\}\.\*\1\)\{1,5\}\)")


def _line_span(lazy: str) -> str:
    """The lead that follows a word, from its end to a place up to five line breaks after it."""
    line = f"[^\\n]*{lazy}"
    return f"(?:{line}|{line}(?:\\n{{1,2}}{line}){{1,5}})"


LINE_LEAD = re.compile(
    r"\\b(\w+)\\b(?:" + "|".join(re.escape(_line_span(lazy)) for lazy in ("", "?")) + ")"
)
# Two lazy runs of one class, the second inside a scoped ``(?i:``, as five rules of gitleaks open.
ADJACENT_RUNS = re.compile(r"(\[(?:[^\]\\]|\\.)+\])\{0,(\d+)\}\?\(\?i:\1\{0,\2\}\?")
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
    """An allowlist: it lets a finding through when its criteria hold (all of them, or any one)."""

    target: str  # what its regexes are matched against: "secret", "match" or "line"
    regexes: tuple[re.Pattern[str], ...]
    stopwords: tuple[str, ...]
    paths: tuple[re.Pattern[str], ...]
    require_all: bool  # condition AND: every criterion must hold, else any one


@dataclass(frozen=True)
class _Anchor:
    """Where a rule can start: ``reach`` characters before a place its first group matches."""

    probe: re.Pattern[str]
    reach: int
    per_line: bool = False  # a start that fails rules out the starts after it on its line


@dataclass(frozen=True)
class _Rule:
    id: str
    pattern: re.Pattern[str]
    keywords: frozenset[str]
    entropy: float
    secret_group: int | str | None
    allowlists: tuple[_Allowlist, ...]
    path: re.Pattern[str] | None = None  # the rule runs only on a file whose path it matches
    anchors: tuple[_Anchor, ...] = ()  # where the rule can match, if that is known


@dataclass(frozen=True)
class _Ruleset:
    rules: tuple[_Rule, ...]
    keywords: frozenset[str]  # every rule's keywords, so a text is searched for each only once
    allowlists: tuple[_Allowlist, ...]  # the global ones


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


def _case_blind(char_class: str) -> bool:
    """Whether the class matches the same characters with and without ``(?i)``, as ASCII text.

    Under ``re.ASCII`` only the letters of ASCII fold, so the 128 characters decide it.
    """
    plain = re.compile(char_class, re.ASCII)
    folded = re.compile(char_class, re.ASCII | re.IGNORECASE)
    return all(bool(plain.match(chr(i))) == bool(folded.match(chr(i))) for i in range(128))


def _merge_runs(pattern: str) -> str:
    """``X{0,n}?(?i:X{0,n}?`` as ``(?i:X{0,2n}?``, for a class ``X`` that ``(?i)`` does not change.

    The match is the same: the runs hold no group, a match depends on where they end and not on how
    their characters are shared, and the lazy order tries the shortest total first either way. The
    two runs cost a backtracking search that is quadratic in their length at every start.
    """

    def merge(found: re.Match[str]) -> str:
        if not _case_blind(found[1]):
            return found[0]
        return f"(?i:{found[1]}{{0,{2 * int(found[2])}}}?"

    return ADJACENT_RUNS.sub(merge, pattern)


def _split_lines(pattern: str) -> str:
    """The line lead of the curl rules, greedy or lazy, as ``_line_span`` writes it.

    The same places are reached. A break that holds a ``\\r`` is the ``\\r`` read by ``.*`` and then
    a break of ``\\n`` (``\\r`` alone is no break, ``.*`` takes it), and a break of ``\\n\\n`` is
    one of the five in both. With ``\\n`` and ``\\r\\n`` line endings the places are tried in the
    same order, so the same matches are found; ``test_maiden.py`` compares them on generated text.
    With a lone ``\\r`` they are not: the original also takes it as a break, and its greedy count of
    breaks prefers the most, so with it after the ``curl`` line and two headers in reach the
    original (and gitleaks) redacts the second header's token and this lead the first's.
    """
    return LINE_SPAN.sub(lambda found: _line_span(found[1]), pattern)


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


def _check_keys(table: dict[str, Any], known: frozenset[str], where: str) -> None:
    """Fail on a setting of the ruleset that Karazhan does not honour, so a bump cannot skip it."""
    unknown = sorted(set(table) - known)
    if unknown:
        raise ValueError(
            f"the redaction ruleset has {', '.join(unknown)} in {where}, which is not read"
        )


def _allowlist(table: dict[str, Any], *, with_paths: bool = True) -> _Allowlist:
    _check_keys(table, ALLOWLIST_KEYS, "an allowlist")
    target = table.get("regexTarget", "secret")
    condition = table.get("condition", "OR")
    if target not in ("secret", "match", "line") or condition not in ("OR", "AND"):
        raise ValueError(
            f"the redaction ruleset has the allowlist target {target} or condition {condition}"
        )
    return _Allowlist(
        target=target,
        regexes=tuple(_compile(regex) for regex in table.get("regexes", [])),
        stopwords=tuple(word.lower() for word in table.get("stopwords", [])),
        paths=tuple(_compile(regex) for regex in table.get("paths", [])) if with_paths else (),
        require_all=condition == "AND",
    )


def _alternatives(pattern: str) -> list[str]:
    """The top-level alternatives of ``pattern``; a leading ``(?i)`` also covers the later ones."""
    flag = "(?i)" if pattern.startswith("(?i)") else ""
    parts: list[str] = []
    index = level = first = 0
    while index < len(pattern):
        char = pattern[index]
        if char == "\\":
            index += 1
        elif char == "[":
            index = _class_end(pattern, index) - 1
        elif char in "()":
            level += 1 if char == "(" else -1
        elif char == "|" and level == 0:
            parts.append(pattern[first:index])
            first = index + 1
        index += 1
    parts.append(pattern[first:])
    return [parts[0], *(flag + part for part in parts[1:])]


def _anchor(alternative: str) -> _Anchor | None:
    """Where an alternative that opens like most keyword rules of gitleaks can start, else ``None``.

    Those rules open with a lazy run of up to 100 characters of ``[\\w.-]`` and then a group
    (``(?:okta|OKTA)``). A match that starts at ``p`` therefore has the rest of the pattern, after
    the run, matching at some ``q`` with ``q - p`` at most the run, so the rule need only be tried
    at the starts near a place where that rest matches. The rest, not only its first group: where
    the group matches and the rest does not, every start behind it would fail after the same work.
    """
    for flag, run, reach in LEADS:
        if alternative.startswith(flag + run + "(?:"):
            rest = translate(flag + alternative[len(flag + run) :])
            return _Anchor(re.compile(rest, re.ASCII), reach)
    return None


def _anchors(pattern: str) -> tuple[_Anchor, ...]:
    """What limits the starts a rule is tried at, or none if no alternative of it can be limited.

    A match begins where one of the pattern's alternatives does, so the starts to try are those of
    every alternative: near where its rest matches for one that opens as ``_anchor`` knows, else
    where the alternative itself matches. They are the starts at which the rule over the whole text
    would match, so trying only them finds the same matches and spares trying every start of a
    long run of base64.
    """
    alternatives = _alternatives(pattern)
    if (lead := LINE_LEAD.match(pattern)) and len(alternatives) == 1:
        return (_Anchor(re.compile(rf"\b{lead[1]}\b", re.ASCII), 0, per_line=True),)
    found = [_anchor(alternative) for alternative in alternatives]
    if not any(found):
        return ()
    return tuple(
        anchor or _Anchor(_compile(alternative), 0)
        for anchor, alternative in zip(found, alternatives, strict=True)
    )


def _rule(table: dict[str, Any]) -> _Rule:
    _check_keys(table, RULE_KEYS, f"the rule {table['id']}")
    if "regex" not in table:
        raise ValueError(f"the redaction ruleset has the rule {table['id']} with no regex")
    regex = _split_lines(_merge_runs(table["regex"]))
    return _Rule(
        id=table["id"],
        pattern=_compile(regex),
        keywords=frozenset(word.lower() for word in table.get("keywords", [])),
        entropy=table.get("entropy", 0.0),
        secret_group=table.get("secretGroup"),
        allowlists=tuple(_allowlist(item) for item in table.get("allowlists", [])),
        path=_compile(table["path"]) if "path" in table else None,
        anchors=_anchors(regex),
    )


@functools.cache
def _ruleset() -> _Ruleset:
    """The rules, read from the vendored file on first use: never at import."""
    source = resources.files("karazhan") / "_redaction" / "gitleaks.toml"
    config = tomllib.loads(source.read_text(encoding="utf-8"))
    _check_keys(config, CONFIG_KEYS, "the file")
    kept = [table for table in config["rules"] if table["id"] not in DROPPED_RULES]
    keywords = frozenset({"-----begin"})
    overlay = [
        _Rule(PRIVATE_KEY, pattern, keywords, 0.0, "body", ())
        for pattern in (PRIVATE_KEY_PATTERN, PRIVATE_KEY_ESCAPED_PATTERN)
    ]
    rules = (*(_rule(table) for table in kept), *overlay)
    # The global allowlist's ``paths`` are not applied, unlike gitleaks, which skips the whole file
    # when one matches (``go.sum``, lockfiles, images, ``gitleaks.toml``): Karazhan reads what a
    # file holds, and redacting more than gitleaks would is the safe side.
    allowlists = (_allowlist(config["allowlist"], with_paths=False),)
    return _Ruleset(rules, frozenset(word for rule in rules for word in rule.keywords), allowlists)


def _entropy(text: str) -> float:
    """Shannon entropy of ``text`` in bits per character."""
    size = len(text)
    return -sum(n / size * math.log2(n / size) for n in Counter(text).values())


def _hits(probe: re.Pattern[str], text: str) -> Iterator[int]:
    """Every position at which ``probe`` matches, those inside another match too."""
    position = 0
    while hit := probe.search(text, position):
        yield hit.start()
        position = hit.start() + 1


def _starts(anchors: tuple[_Anchor, ...], text: str) -> Iterator[int]:
    """The starts a rule can match at, each once and in order."""
    ranges = sorted(
        (max(0, hit - anchor.reach), hit) for anchor in anchors for hit in _hits(anchor.probe, text)
    )
    tried = 0
    for low, high in ranges:
        yield from range(max(tried, low), high + 1)
        tried = max(tried, high + 1)


def _matches(rule: _Rule, text: str) -> Iterator[re.Match[str]]:
    """What ``rule.pattern.finditer(text)`` finds, without trying every start of a long text."""
    if not rule.anchors:
        yield from rule.pattern.finditer(text)
        return
    # After the word, such a rule reaches the same places from every later start on the line as from
    # the first, and what it needs there does not depend on the start: one failure settles the line.
    per_line = all(anchor.per_line for anchor in rule.anchors)
    cursor = 0
    for start in _starts(rule.anchors, text):
        if start < cursor:
            continue
        if match := rule.pattern.match(text, start):
            yield match
            cursor = max(match.end(), start + 1)
        elif per_line:
            line_end = text.find("\n", start)
            cursor = line_end if line_end >= 0 else len(text)


def _secret_group(rule: _Rule, match: re.Match[str]) -> int | str | None:
    """The group that holds the secret: the rule's own, else the first that took part, else all.

    A rule's own group that is empty or out of range finds nothing, as in gitleaks.
    """
    if rule.secret_group:
        try:
            return rule.secret_group if match[rule.secret_group] else None
        except IndexError:
            return None
    return next((i for i in range(1, rule.pattern.groups + 1) if match[i]), 0)


def _allowed(
    allowlist: _Allowlist, match: re.Match[str], secret: str, text: str, path: str
) -> bool:
    """Whether an allowlist lets this finding through."""
    if allowlist.target == "match":
        target = match[0]
    elif allowlist.target == "line":
        start = text.rfind("\n", 0, match.start()) + 1
        end = text.find("\n", match.end())
        target = text[start : end if end >= 0 else len(text)]
    else:
        target = secret
    lowered = secret.lower()
    checks = []
    if allowlist.regexes:
        checks.append(any(regex.search(target) for regex in allowlist.regexes))
    if allowlist.stopwords:
        checks.append(any(word in lowered for word in allowlist.stopwords))
    if allowlist.paths:
        checks.append(any(regex.search(path) for regex in allowlist.paths))
    return bool(checks) and (all(checks) if allowlist.require_all else any(checks))


def _is_name(secret: str, start: int, text: str) -> bool:
    """Karazhan's overlay: a code identifier on the right of an ``=`` is a name, not a value.

    ``token = self._token`` and ``Key = rfc3447.Key`` hold a name. After a ``:`` or ``=>``, or with
    neither a ``_`` nor a ``.`` in it, the value is judged like any other.
    """
    if not ("_" in secret or "." in secret) or not IDENTIFIER.fullmatch(secret):
        return False
    before = start
    while before and text[before - 1].isspace():
        before -= 1
    return before > 0 and text[before - 1] == "="


def _spans(text: str, ruleset: _Ruleset, path: str) -> Iterator[tuple[int, int, str]]:
    """The span of every secret in ``text`` with the id of the rule that found it."""
    lowered = text.lower()
    present = {word for word in ruleset.keywords if word in lowered}
    for rule in ruleset.rules:
        # A rule with no keyword always runs, one with a path only on a file whose path matches.
        if rule.keywords and not rule.keywords & present:
            continue
        if rule.path and not rule.path.search(path):
            continue
        for match in _matches(rule, text):
            group = _secret_group(rule, match)
            if group is None:
                continue
            secret = match[group]
            start, end = match.span(group)
            if rule.entropy and _entropy(secret) <= rule.entropy:
                continue
            if rule.id == GENERIC_KEY and _is_name(secret, start, text):
                continue
            # A whole key block is never a placeholder, whatever it spells (``null``, a stopword):
            # the allowlists are gitleaks' and do not apply to Karazhan's own private-key rules.
            if rule.id != PRIVATE_KEY and any(
                _allowed(allowlist, match, secret, text, path)
                for allowlist in (*ruleset.allowlists, *rule.allowlists)
            ):
                continue
            if group == 0 and (delimiter := DELIMITER.search(secret)):
                end -= len(delimiter[0])  # the match is the secret and its delimiter: keep that out
            yield start, end, rule.id


def redact(text: str, path: str = "") -> tuple[str, list[Finding]]:
    """``text`` with each secret replaced by ``[REDACTED:<rule>]``, and what was found.

    ``path`` is the document's path in its source, relative and with ``/``: a rule with a path
    condition runs only on a matching path, and an allowlist may hold for one. A newline is never
    added or removed, so the lines of the result are the lines of ``text``: a secret that spans
    lines keeps its line breaks after the marker, and a private key keeps its BEGIN and END lines.
    Spans that overlap are redacted as one, so no part of a secret is left behind, under the rule
    of the one that starts first (the longer if they start together, a specific rule before the
    generic one if they are the same). Nothing here is logged or printed.
    """
    spans = sorted(
        _spans(text, _ruleset(), path), key=lambda span: (span[0], -span[1], span[2] == GENERIC_KEY)
    )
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
        breaks = LINE_BREAK.findall(text, start, end)
        line += text.count("\n", cursor, start)
        pieces.append(text[cursor:start])
        pieces.append(f"[REDACTED:{rule}]" + "".join(breaks))
        findings.append(Finding(rule, line + 1))
        line += len(breaks)
        cursor = end
    pieces.append(text[cursor:])
    return "".join(pieces), findings
