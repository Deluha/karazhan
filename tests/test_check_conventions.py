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
        "THIRD_PARTY_NOTICES.md",
        "tests/evaluation/corpus/click/options.md",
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


@pytest.mark.parametrize(
    "name", ["NOTES.md", "docs/PLAN.md", "tests/README.md", "tests/evaluation/README.md"]
)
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


ENGINE_MODULE = "src/karazhan/_moroes.py"


@pytest.mark.parametrize(
    "source",
    [
        "import sys\nsys.stdout.write('x')\n",
        "import sys\nsys.stderr.write('x')\n",
        "from sys import stdout\n",
        "import sys\nstream = sys.stdout\n",
        "import sys as system\nsystem.stdout.write('x')\n",
        "import os, sys as s\ns.stderr.write('x')\n",
        "import sys\nsys.__stdout__.write('x')\n",
        "import sys\nsys.__stderr__.write('x')\n",
        "from sys import stderr as err\n",
    ],
)
def test_an_engine_module_that_touches_a_standard_stream_is_reported(source: str) -> None:
    [problem] = conventions.problems_of(PurePosixPath(ENGINE_MODULE), source)

    assert problem.startswith(f"{ENGINE_MODULE}:")
    assert "engine-output" in problem
    assert "hard rule 2" in problem


def test_the_problem_names_the_line() -> None:
    source = "import sys\n\n\ndef f() -> None:\n    sys.stdout.write('x')\n"

    [problem] = conventions.problems_of(PurePosixPath(ENGINE_MODULE), source)

    assert problem.startswith(f"{ENGINE_MODULE}:5: engine-output")


@pytest.mark.parametrize(
    ("name", "source"),
    [
        ("src/karazhan/_cli.py", "import sys\nsys.stdout.write('x')\n"),
        ("tools/sqlite_info.py", "import sys\nsys.stdout.write('x')\n"),
        ("tests/test_cli.py", "import sys\nsys.stdout.write('x')\n"),
        (ENGINE_MODULE, "import sys\nplatform = sys.platform\nstdout = 'a name, not a stream'\n"),
        (ENGINE_MODULE, '"""Never writes to sys.stdout."""\n'),
        (ENGINE_MODULE, "from sys import platform\n"),
        (ENGINE_MODULE, "def broken(:\n"),
    ],
)
def test_only_the_engine_is_held_to_the_stream_ban(name: str, source: str) -> None:
    assert conventions.problems_of(PurePosixPath(name), source) == []


def test_the_engine_files_of_a_checkout_are_read_for_the_stream_ban(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "repo"
    (root / "src" / "karazhan").mkdir(parents=True)
    (root / "src" / "karazhan" / "_store.py").write_text("import sys\nsys.stdout.write('x')\n")
    (root / "src" / "karazhan" / "_clean.py").write_text("x = 1\n")

    assert conventions.main([str(root / "src" / "karazhan" / "_clean.py")], root) == 0
    assert conventions.main([str(root / "src" / "karazhan" / "_store.py")], root) == 1
    assert "_store.py:2: engine-output" in capsys.readouterr().out


def test_a_path_that_does_not_exist_is_checked_by_its_name_only(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "repo"
    (root / "src" / "karazhan").mkdir(parents=True)

    assert conventions.main([str(root / "src" / "karazhan" / "_gone.py")], root) == 0
    assert conventions.main([str(root / "src" / "karazhan" / "gone.py")], root) == 1
    assert "gone.py: public-module" in capsys.readouterr().out


@pytest.mark.parametrize(
    "source",
    [
        'expected = f"{home.resolve()}/.karazhan"\n',
        'expected = f"in {root}/src"\n',
        "expected = f\"{tmp_path / 'a'}/b\"\n",
    ],
)
def test_a_test_that_joins_a_value_and_a_slash_is_reported(source: str) -> None:
    [problem] = conventions.problems_of(PurePosixPath("tests/test_x.py"), source)

    assert problem.startswith("tests/test_x.py:1: path-separator")
    assert "build the expected text from Path" in problem


@pytest.mark.parametrize(
    "source",
    [
        'expected = f"{SKILL}/style.md"\n',
        'expected = f"{PREFIX_2}/x"\n',
        'expected = f"{home} and {other}"\n',
        'expected = f"a/{name}"\n',
        'expected = f"{name}.md"\n',
        'expected = "no {braces}/here"\n',
        "def broken(:\n",
    ],
)
def test_a_constant_a_leading_slash_and_a_plain_string_are_not_reported(source: str) -> None:
    assert conventions.problems_of(PurePosixPath("tests/test_x.py"), source) == []


def test_the_slash_rule_is_for_tests_only() -> None:
    assert conventions.problems_of(PurePosixPath("tools/x.py"), 'f"{home}/x"\n') == []


@pytest.mark.parametrize(
    "source",
    [
        'if kind == "git":\n    pass\n',
        'if embedder == "hashing":\n    pass\n',
        'ok = self._config.reranker == "overlap"\n',
        'if "git" != self.kind:\n    pass\n',
        'ok = source.kind in ("git", "directory")\n',
        'ok = parser == "markdown"\n',
        'while parser in {"html", "other"}:\n    pass\n',
    ],
)
def test_an_engine_module_that_compares_a_registered_name_with_a_literal_is_reported(
    source: str,
) -> None:
    [problem] = conventions.problems_of(PurePosixPath(ENGINE_MODULE), source)

    assert problem.startswith(f"{ENGINE_MODULE}:")
    assert "registry" in problem
    assert "hard rule 1" in problem


@pytest.mark.parametrize(
    "source",
    [
        "ok = kind == AUTO\n",
        "ok = kind in SOURCES\n",
        "ok = _sources.SOURCES[kind].detect(root)\n",
        'ok = name == "git"\n',
        'ok = kind == name or label == "git"\n',
        "ok = kind in (first, second)\n",
        "ok = kind == 3\n",
        'ok = block.kind == "table"\n',
    ],
)
def test_a_lookup_and_a_comparison_of_another_name_are_not_reported(source: str) -> None:
    assert conventions.problems_of(PurePosixPath(ENGINE_MODULE), source) == []


def test_the_registry_rule_is_for_the_engine_only() -> None:
    source = 'ok = kind == "git"\n'

    assert conventions.problems_of(PurePosixPath("tests/test_x.py"), source) == []
    assert conventions.problems_of(PurePosixPath("tools/x.py"), source) == []
