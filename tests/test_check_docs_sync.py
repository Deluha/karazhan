"""tools/check_docs_sync.py: a change to a documented area moves its doc."""

import os
import subprocess
from pathlib import Path

import pytest

from tools import check_docs_sync as docs_sync

GIT_ENV = {
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
}


def git(root: Path, *args: str) -> None:
    subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=root,
        env={**os.environ, **GIT_ENV},
        check=True,
        capture_output=True,
    )


def commit(root: Path, files: dict[str, str], message: str) -> None:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", message)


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
