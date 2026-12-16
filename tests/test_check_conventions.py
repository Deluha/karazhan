"""tools/check_conventions.py: the hard rules no lint rule covers."""

from pathlib import Path, PurePosixPath

import pytest

from tools import check_conventions as conventions


def problems(name: str) -> list[str]:
    return conventions.problems_of(PurePosixPath(name))


@pytest.mark.parametrize(
    "name",
    [
        "src/karazhan/__init__.py",
        "src/karazhan/_cli.py",
        "src/karazhan/py.typed",
        "tests/test_cli.py",
        "tests/conftest.py",
        "tools/check_conventions.py",
        "README.md",
        "AGENTS.md",
        ".claude/skills/karazhan-development/SKILL.md",
        ".github/pull_request_template.md",
    ],
)
def test_a_compliant_file_passes(name: str) -> None:
    assert problems(name) == []


def test_an_engine_module_must_be_private() -> None:
    assert problems("src/karazhan/store.py") == [
        "src/karazhan/store.py: public-module: engine modules are private (_*.py) behind the facade"
        " karazhan/__init__.py (hard rule 8)"
    ]


@pytest.mark.parametrize("name", ["tools/test_helper.py", "tools/store_test.py", "conftest.py"])
def test_a_test_outside_tests_is_reported(name: str) -> None:
    assert problems(name) == [f"{name}: test-location: tests live in tests/ only (hard rule 4)"]


@pytest.mark.parametrize("name", ["NOTES.md", "docs/PLAN.md", "tests/README.md"])
def test_markdown_beyond_the_permanent_docs_is_reported(name: str) -> None:
    assert problems(name) == [
        f"{name}: markdown: no markdown beyond the permanent docs and the guidance machinery"
        " (hard rule 4)"
    ]


@pytest.mark.skipif(
    not (conventions.ROOT / ".git").exists(), reason="needs a git checkout, not an sdist"
)
def test_the_repository_itself_passes(capsys: pytest.CaptureFixture[str]) -> None:
    assert conventions.main() == 0
    assert capsys.readouterr().out == ""


def test_given_paths_are_checked_and_paths_outside_the_root_ignored(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "repo"
    (root / "src" / "karazhan").mkdir(parents=True)
    module = root / "src" / "karazhan" / "store.py"
    module.touch()

    assert conventions.main([str(module), str(tmp_path / "NOTES.md")], root) == 1
    assert capsys.readouterr().out.startswith("src/karazhan/store.py: public-module")
    assert conventions.main([str(tmp_path / "NOTES.md")], root) == 0


def test_a_module_inside_a_private_subpackage_is_private() -> None:
    assert problems("src/karazhan/_store/migrations.py") == []
    assert problems("src/karazhan/store/__init__.py")[0].startswith(
        "src/karazhan/store/__init__.py: public"
    )
    assert problems("src/karazhan/api/search.py")[0].startswith(
        "src/karazhan/api/search.py: public"
    )
