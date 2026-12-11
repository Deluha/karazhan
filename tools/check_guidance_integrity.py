"""Check the guidance machinery: ``python tools/check_guidance_integrity.py``.

Rules, each named in its message (see the skill's ``checkers.md``):

- pointer: every local markdown link and ``@`` import in ``AGENTS.md``, ``CLAUDE.md`` and
  ``.claude/`` resolves, anchors included;
- budget: ``AGENTS.md`` and ``CLAUDE.md`` stay within 80 lines and 8 KiB each;
- routing: every reference of the development skill has exactly one row in ``SKILL.md``, and every
  route of ``evals/evals.json`` is one of those rows;
- pointer-only: path rules and command skills only point to a skill file and state their
  ask-first gate;
- tiers: an agent's model is a tier alias and matches the roles table of ``recipes.md``;
- hooks: every hook command in ``.claude/settings.json`` and the agents names a script that exists.

Prints one line per problem and exits 1 when there is any. The standard library only: frontmatter is
read as top-level ``key: value`` lines, and nested blocks are skipped.
"""

import json
import re
import sys
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

CONTRACT = ("AGENTS.md", "CLAUDE.md")
MAX_LINES = 80
MAX_BYTES = 8 * 1024
SKILL = ".claude/skills/karazhan-development"
ROLES = f"{SKILL}/recipes.md"
MODEL_ALIASES = frozenset({"opus", "sonnet", "haiku", "fable", "inherit"})
POINTER_ONLY_MAX_LINES = 6

_FENCE = re.compile(r"^\s*(```|~~~)")
_LINK = re.compile(r"(?<!!)\[[^\]]*\]\(([^)\s]+)\)")
_IMPORT = re.compile(r"^@(\S+)\s*$")
_HEADING = re.compile(r"^#{1,6}\s+(.+?)\s*#*\s*$")
_ASK_FIRST = re.compile(r"^\*{0,2}ask first", re.IGNORECASE)
_EXTERNAL = ("http://", "https://", "mailto:")
_HOOK_SCRIPT = re.compile(r"\$CLAUDE_PROJECT_DIR/([^\"'\s\\]+)")


def outside_fences(text: str) -> Iterator[tuple[int, str]]:
    """Each line number and line of markdown text that is not inside a fenced code block."""
    fenced = False
    for number, line in enumerate(text.splitlines(), start=1):
        if _FENCE.match(line):
            fenced = not fenced
        elif not fenced:
            yield number, line


def local_links(text: str, imports: bool = False) -> Iterator[tuple[int, str]]:
    """Each line number and target of a local link, and of an ``@`` import with ``imports``."""
    for number, line in outside_fences(text):
        if imports and (imported := _IMPORT.match(line)):
            yield number, imported.group(1)
        for match in _LINK.finditer(line):
            if not match.group(1).startswith(_EXTERNAL):
                yield number, match.group(1)


def slug(heading: str) -> str:
    """The anchor GitHub gives a heading."""
    text = re.sub(r"[^\w\- ]", "", heading.strip().lower())
    return text.replace(" ", "-")


def anchors(text: str) -> set[str]:
    return {slug(m.group(1)) for _, line in outside_fences(text) if (m := _HEADING.match(line))}


def split_frontmatter(text: str) -> tuple[dict[str, str], str]:
    """The top-level ``key: value`` pairs of a file's frontmatter, and the body after it."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---" or "---" not in lines[1:]:
        return {}, text
    end = lines.index("---", 1)
    fields: dict[str, str] = {}
    for line in lines[1:end]:
        if line[:1].isspace() or ":" not in line:
            continue
        key, _, value = line.partition(":")
        fields[key.strip()] = value.strip().strip("\"'")
    return fields, "\n".join(lines[end + 1 :])


def table_rows(text: str) -> Iterator[list[str]]:
    """The cells of each row of every markdown table outside fences, separator rows left out."""
    for _, line in outside_fences(text):
        row = line.strip()
        if row.startswith("|") and not set(row) <= set("|-: "):
            yield [cell.strip() for cell in row.strip("|").split("|")]


def guidance_files(root: Path) -> list[Path]:
    files = [root / name for name in CONTRACT if (root / name).is_file()]
    return files + sorted((root / ".claude").rglob("*.md"))


def check_pointers(root: Path) -> list[str]:
    problems = []
    for path in guidance_files(root):
        text = path.read_text(encoding="utf-8")
        for number, target in local_links(text, imports=path.name == "CLAUDE.md"):
            name, _, anchor = target.partition("#")
            resolved = (path.parent / name).resolve() if name else path
            where = f"{path.relative_to(root).as_posix()}:{number}"
            if not resolved.exists():
                problems.append(f"{where}: pointer: {target} does not exist")
            elif (
                anchor
                and resolved.suffix == ".md"
                and anchor not in anchors(resolved.read_text(encoding="utf-8"))
            ):
                problems.append(
                    f"{where}: pointer: no heading for #{anchor} in {name or 'this file'}"
                )
    return problems


def check_budget(root: Path) -> list[str]:
    problems = []
    for name in CONTRACT:
        path = root / name
        if not path.is_file():
            problems.append(f"{name}: budget: the contract file is missing")
            continue
        data = path.read_bytes()
        lines = len(data.decode("utf-8").splitlines())
        if lines > MAX_LINES:
            problems.append(f"{name}: budget: {lines} lines, more than {MAX_LINES}")
        if len(data) > MAX_BYTES:
            problems.append(f"{name}: budget: {len(data)} bytes, more than {MAX_BYTES}")
    return problems


def check_routing(root: Path) -> list[str]:
    skill = root / SKILL
    table = skill / "SKILL.md"
    if not table.is_file():
        return [f"{SKILL}/SKILL.md: routing: the skill's routing table is missing"]
    routes: list[str] = []
    for cells in table_rows(table.read_text(encoding="utf-8")):
        routes += [target.partition("#")[0] for _, target in local_links(cells[-1])]
    problems = []
    for reference in sorted(skill.rglob("*.md")):
        name = reference.relative_to(skill).as_posix()
        count = routes.count(name)
        if name != "SKILL.md" and count != 1:
            problems.append(f"{SKILL}/{name}: routing: {count} rows in SKILL.md route here, not 1")
    evals = skill / "evals" / "evals.json"
    if evals.is_file():
        for case in json.loads(evals.read_text(encoding="utf-8")).get("evals", []):
            if case.get("expected_route") not in routes:
                problems.append(
                    f"{SKILL}/evals/evals.json: routing: {case.get('id')} expects "
                    f"{case.get('expected_route')}, which no row of SKILL.md routes to"
                )
    return problems


def pointer_only_files(root: Path) -> list[Path]:
    rules = sorted((root / ".claude" / "rules").glob("*.md"))
    commands = sorted((root / ".claude" / "skills").glob("*/SKILL.md"))
    return rules + [path for path in commands if path.parent != root / SKILL]


def check_pointer_only(root: Path) -> list[str]:
    problems = []
    for path in pointer_only_files(root):
        name = path.relative_to(root).as_posix()
        _, body = split_frontmatter(path.read_text(encoding="utf-8"))
        lines = [line for _, line in outside_fences(body) if line.strip()]
        if len(lines) > POINTER_ONLY_MAX_LINES:
            problems.append(
                f"{name}: pointer-only: {len(lines)} lines, more than {POINTER_ONLY_MAX_LINES}"
            )
        targets = [target for _, target in local_links(body)]
        if not any(f"{SKILL}/" in (path.parent / t).resolve().as_posix() for t in targets):
            problems.append(f"{name}: pointer-only: names no file of the development skill")
        if not any(_ASK_FIRST.match(line.strip()) for line in lines):
            problems.append(f"{name}: pointer-only: states no ask-first gate")
    return problems


def roles_table(root: Path) -> dict[str, tuple[str, str, str]]:
    """Each agent's model tier, effort and tools, as the roles table of ``recipes.md`` says."""
    path = root / ROLES
    if not path.is_file():
        return {}
    roles = {}
    for cells in table_rows(path.read_text(encoding="utf-8")):
        if len(cells) >= 5 and cells[0].startswith("`"):
            roles[cells[0].strip("`")] = (cells[2].strip("`"), cells[3], cells[4])
    return roles


def check_tiers(root: Path) -> list[str]:
    roles = roles_table(root)
    problems = []
    seen = set()
    for path in sorted((root / ".claude" / "agents").glob("*.md")):
        name = path.relative_to(root).as_posix()
        fields, _ = split_frontmatter(path.read_text(encoding="utf-8"))
        agent = fields.get("name", "")
        seen.add(agent)
        found = (fields.get("model", ""), fields.get("effort", ""), fields.get("tools", ""))
        if found[0] not in MODEL_ALIASES:
            problems.append(f"{name}: tiers: model {found[0]!r} is not a tier alias")
        if roles.get(agent) != found:
            problems.append(
                f"{name}: tiers: model, effort and tools {found} differ from the roles table"
                f" of {ROLES} ({roles.get(agent)})"
            )
    for agent in sorted(set(roles) - seen):
        problems.append(f"{ROLES}: tiers: the roles table names {agent}, which has no agent file")
    return problems


def check_hooks(root: Path) -> list[str]:
    sources = [
        root / ".claude" / "settings.json",
        *sorted((root / ".claude" / "agents").glob("*.md")),
    ]
    problems = []
    for path in sources:
        if not path.is_file():
            continue
        for script in _HOOK_SCRIPT.findall(path.read_text(encoding="utf-8")):
            if not (root / script).is_file():
                name = path.relative_to(root).as_posix()
                problems.append(f"{name}: hooks: {script} does not exist")
    return problems


def check(root: Path = ROOT) -> list[str]:
    return [
        *check_pointers(root),
        *check_budget(root),
        *check_routing(root),
        *check_pointer_only(root),
        *check_tiers(root),
        *check_hooks(root),
    ]


def main(root: Path = ROOT) -> int:
    problems = check(root)
    for problem in problems:
        sys.stdout.write(problem + "\n")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
