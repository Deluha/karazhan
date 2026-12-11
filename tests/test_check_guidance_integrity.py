"""tools/check_guidance_integrity.py: pointers, budget, routing, pointer-only files and tiers."""

import json
from pathlib import Path

import pytest

from tools import check_guidance_integrity as integrity

SKILL = integrity.SKILL


def write(root: Path, name: str, text: str) -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    """A minimal guidance tree that passes every rule."""
    write(
        tmp_path,
        "AGENTS.md",
        "# Contract\n\nSee [the skill](.claude/skills/karazhan-development/SKILL.md).\n",
    )
    write(tmp_path, "CLAUDE.md", "@AGENTS.md\n\n## Claude only\n")
    write(
        tmp_path,
        f"{SKILL}/SKILL.md",
        "---\nname: karazhan-development\n---\n\n| Task | Read |\n|---|---|\n"
        "| Roles | [recipes.md](recipes.md) |\n"
        "| Guidance | [workflows/changing-guidance.md](workflows/changing-guidance.md) |\n",
    )
    write(
        tmp_path,
        f"{SKILL}/recipes.md",
        "# Recipes\n\n## The lessons loop\n\n| Agent | Role | Model tier | Effort | Tools |\n"
        "|---|---|---|---|---|\n| `reader` | Reads | `haiku` | low | Read, Grep |\n",
    )
    write(
        tmp_path,
        f"{SKILL}/workflows/changing-guidance.md",
        "See [loop](../recipes.md#the-lessons-loop).\n",
    )
    write(
        tmp_path,
        ".claude/agents/reader.md",
        "---\nname: reader\nmodel: haiku\neffort: low\ntools: Read, Grep\n---\nRead.\n",
    )
    write(
        tmp_path,
        ".claude/rules/guidance.md",
        "---\npaths: AGENTS.md\n---\n\nFollow [the workflow](../skills/karazhan-development/"
        "workflows/changing-guidance.md).\n\nAsk first: every file here is ask-first.\n",
    )
    write(
        tmp_path,
        f"{SKILL}/evals/evals.json",
        json.dumps({"evals": [{"id": "one", "expected_route": "recipes.md"}]}),
    )
    return tmp_path


def test_a_consistent_tree_passes(tree: Path) -> None:
    assert integrity.check(tree) == []


@pytest.mark.skipif(
    not (integrity.ROOT / ".claude").is_dir(), reason="the sdist carries no guidance files"
)
def test_the_repository_itself_passes() -> None:
    assert integrity.check() == []


def test_a_missing_file_or_anchor_is_reported(tree: Path) -> None:
    write(
        tree, f"{SKILL}/recipes.md", (tree / f"{SKILL}/recipes.md").read_text() + "[x](gone.md)\n"
    )
    write(
        tree,
        ".claude/agents/reader.md",
        (tree / ".claude/agents/reader.md").read_text() + "[y](#nowhere)\n",
    )

    problems = integrity.check_pointers(tree)

    assert any("gone.md does not exist" in p for p in problems)
    assert any("no heading for #nowhere" in p for p in problems)


def test_a_broken_import_is_reported_and_fenced_links_are_ignored(tree: Path) -> None:
    write(tree, "CLAUDE.md", "@MISSING.md\n\n```text\n[not a link](nope.md)\n```\n")

    assert integrity.check_pointers(tree) == ["CLAUDE.md:1: pointer: MISSING.md does not exist"]


def test_the_contract_budget(tree: Path) -> None:
    write(tree, "AGENTS.md", "line\n" * (integrity.MAX_LINES + 1))
    write(tree, "CLAUDE.md", "x" * (integrity.MAX_BYTES + 1))

    problems = integrity.check_budget(tree)

    assert problems == [
        f"AGENTS.md: budget: {integrity.MAX_LINES + 1} lines, more than {integrity.MAX_LINES}",
        f"CLAUDE.md: budget: {integrity.MAX_BYTES + 1} bytes, more than {integrity.MAX_BYTES}",
    ]
    (tree / "CLAUDE.md").unlink()
    assert "CLAUDE.md: budget: the contract file is missing" in integrity.check_budget(tree)


def test_each_reference_needs_exactly_one_routing_row(tree: Path) -> None:
    write(tree, f"{SKILL}/style.md", "# Style\n")
    skill = tree / f"{SKILL}/SKILL.md"
    skill.write_text(skill.read_text() + "| Again | [recipes.md](recipes.md) |\n")

    problems = integrity.check_routing(tree)

    assert f"{SKILL}/style.md: routing: 0 rows in SKILL.md route here, not 1" in problems
    assert f"{SKILL}/recipes.md: routing: 2 rows in SKILL.md route here, not 1" in problems


def test_an_eval_must_expect_a_routed_file(tree: Path) -> None:
    write(
        tree,
        f"{SKILL}/evals/evals.json",
        json.dumps({"evals": [{"id": "x", "expected_route": "gone.md"}]}),
    )

    assert integrity.check_routing(tree) == [
        f"{SKILL}/evals/evals.json: routing: x expects gone.md, which no row of SKILL.md routes to"
    ]
    (tree / f"{SKILL}/SKILL.md").unlink()
    assert integrity.check_routing(tree) == [
        f"{SKILL}/SKILL.md: routing: the skill's routing table is missing"
    ]


def test_a_rule_or_command_skill_stays_pointer_only(tree: Path) -> None:
    write(tree, ".claude/skills/verify/SKILL.md", "---\nname: verify\n---\n" + "Run it.\n" * 7)

    problems = integrity.check_pointer_only(tree)

    assert problems == [
        ".claude/skills/verify/SKILL.md: pointer-only: 7 lines, more than 6",
        ".claude/skills/verify/SKILL.md: pointer-only: names no file of the development skill",
        ".claude/skills/verify/SKILL.md: pointer-only: states no ask-first gate",
    ]


def test_an_agent_model_is_an_alias_that_matches_the_roles_table(tree: Path) -> None:
    write(
        tree,
        ".claude/agents/reader.md",
        "---\nname: reader\nmodel: claude-x-1-20250101\neffort: low\n---\n",
    )

    problems = integrity.check_tiers(tree)

    assert (
        problems[0]
        == ".claude/agents/reader.md: tiers: model 'claude-x-1-20250101' is not a tier alias"
    )
    assert "differ from the roles table" in problems[1]


def test_frontmatter_reads_top_level_keys_only() -> None:
    fields, body = integrity.split_frontmatter("---\nname: a\nhooks:\n  nested: b\n---\nbody")

    assert fields == {"name": "a", "hooks": ""}
    assert body == "body"
    assert integrity.split_frontmatter("no frontmatter") == ({}, "no frontmatter")


def test_slugs_follow_github() -> None:
    assert integrity.slug("The lessons loop") == "the-lessons-loop"
    assert integrity.slug("`/verify`: run the gates") == "verify-run-the-gates"


def test_main_prints_each_problem_and_fails(tree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert integrity.main(tree) == 0
    (tree / "AGENTS.md").unlink()

    assert integrity.main(tree) == 1
    assert "AGENTS.md: budget: the contract file is missing" in capsys.readouterr().out


def test_a_hook_must_name_a_script_that_exists(tree: Path) -> None:
    command = 'python3 \\"$CLAUDE_PROJECT_DIR/.claude/hooks/gone.py\\"'
    write(tree, ".claude/settings.json", '{"hooks": {"x": [{"command": "' + command + '"}]}}')
    write(tree, ".claude/hooks/here.sh", "")
    write(
        tree,
        ".claude/agents/reader.md",
        (tree / ".claude/agents/reader.md").read_text()
        + "command: $CLAUDE_PROJECT_DIR/.claude/hooks/here.sh\n",
    )

    assert integrity.check_hooks(tree) == [
        ".claude/settings.json: hooks: .claude/hooks/gone.py does not exist"
    ]


def test_the_roles_table_matches_the_agent_files_both_ways(tree: Path) -> None:
    write(
        tree,
        ".claude/agents/reader.md",
        "---\nname: reader\nmodel: haiku\neffort: low\ntools: Read\n---\n",
    )
    recipes = tree / f"{SKILL}/recipes.md"
    recipes.write_text(recipes.read_text() + "| `scribe` | Notes | `haiku` | low | Write |\n")

    problems = integrity.check_tiers(tree)

    assert "differ from the roles table" in problems[0]
    assert (
        problems[1]
        == f"{integrity.ROLES}: tiers: the roles table names scribe, which has no agent file"
    )


def test_an_at_sign_is_an_import_only_in_claude_md(tree: Path) -> None:
    write(tree, f"{SKILL}/style.md", "@pytest.fixture is a decorator.\n")

    assert integrity.check_pointers(tree) == []
