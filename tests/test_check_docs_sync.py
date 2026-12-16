"""tools/check_docs_sync.py: a change to a documented area moves its doc."""

from pathlib import Path

import pytest

from tests._git import commit, git
from tools import check_docs_sync as docs_sync


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A repository whose ``main`` holds a package and its README, on a feature branch."""
    git(tmp_path, "init", "-q", "-b", "main")
    commit(tmp_path, {"README.md": "v1\n", "src/karazhan/_cli.py": "v1\n"}, "Start")
    git(tmp_path, "checkout", "-q", "-b", "feature")
    return tmp_path


def run(repo: Path, *arguments: str) -> int:
    return docs_sync.main(arguments, repo)


def test_a_code_change_without_its_doc_fails(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    commit(repo, {"src/karazhan/_cli.py": "v2\n"}, "Change the command")

    assert run(repo) == 1
    assert "src/karazhan/: changed by" in capsys.readouterr().out


def test_a_code_change_with_its_doc_passes(repo: Path) -> None:
    commit(repo, {"src/karazhan/_cli.py": "v2\n"}, "Change the command")
    commit(repo, {"README.md": "v2\n"}, "Document it")

    assert run(repo) == 0


def test_skip_docs_on_its_own_line_exempts_a_commit(repo: Path) -> None:
    commit(
        repo, {"src/karazhan/_cli.py": "v2\n"}, "Refactor\n\nNothing a user sees.\n[skip-docs]\n"
    )

    assert run(repo) == 0


def test_skip_docs_inside_a_sentence_does_not(repo: Path) -> None:
    commit(repo, {"src/karazhan/_cli.py": "v2\n"}, "Refactor\n\nNo [skip-docs] here.\n")

    assert run(repo) == 1


def test_an_undocumented_area_needs_nothing(repo: Path) -> None:
    commit(repo, {"tools/helper.py": "x\n"}, "Add a tool")

    assert run(repo, "--base", "main") == 0


def test_a_missing_base_passes_unless_required(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(repo, "--base", "nowhere") == 0
    assert "no base found among nowhere" in capsys.readouterr().out
    assert run(repo, "--base", "nowhere", "--require-base") == 1


def test_a_file_with_a_non_ascii_name_counts(repo: Path) -> None:
    commit(repo, {"src/karazhan/_café.py": "x\n"}, "Add a module")

    assert run(repo) == 1


def test_a_base_with_no_common_ancestor_passes_unless_required(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    git(repo, "checkout", "-q", "--orphan", "unrelated")
    commit(repo, {"src/karazhan/_cli.py": "v2\n"}, "Start again")

    assert run(repo, "--base", "main") == 0
    assert "no common ancestor with main" in capsys.readouterr().out
    assert run(repo, "--base", "main", "--require-base") == 1
