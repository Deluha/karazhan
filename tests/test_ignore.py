"""The ignore rules: gitignore syntax checked against git itself, and the built-in exclusions."""

import os
import subprocess
from pathlib import Path

import pytest

from karazhan._errors import KarazhanError
from karazhan._ignore import IgnoreFile, IgnoreRules, TreeMatcher
from tests._git import ENV, git


def build(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))


def tree_paths(root: Path) -> list[tuple[str, bool]]:
    """Every path below ``root`` but ``.git``, as POSIX text, with whether it is a directory."""
    found = []
    for directory, names, files in os.walk(root):
        names[:] = [name for name in names if name != ".git"]
        base = Path(directory).relative_to(root)
        found += [((base / name).as_posix(), True) for name in names]
        found += [((base / name).as_posix(), False) for name in files]
    return sorted(found)


def git_ignored(root: Path, paths: list[tuple[str, bool]]) -> set[str]:
    """What ``git check-ignore`` says is ignored, whether or not git tracks it."""
    git(root, "init", "-q")
    names = "".join(path + "\0" for path, _ in paths)
    completed = subprocess.run(
        ["git", "check-ignore", "--no-index", "--stdin", "-z"],  # noqa: S607
        cwd=root,
        env={**os.environ, **ENV},
        input=names.encode("utf-8"),
        capture_output=True,
        check=False,
    )
    assert completed.returncode in (0, 1), completed.stderr
    return {name.decode("utf-8") for name in completed.stdout.split(b"\0") if name}


def our_ignored(root: Path, paths: list[tuple[str, bool]]) -> set[str]:
    matcher = IgnoreRules().matcher(root, gitignore=True)
    return {path for path, is_directory in paths if matcher.excludes(path, is_directory)}


# Each case is a tree: file names and their text. Names avoid the built-in exclusions, which git
# does not know, and the ``.gitignore`` files are part of the tree.
CASES = {
    "globs": {
        ".gitignore": "*.log\n!keep.log\n?.dat\n[ab].c\n[!ab].d\n[a-c].e\n[[:digit:]].f\n",
        "a.log": "",
        "keep.log": "",
        "x/b.log": "",
        "x/keep.log": "",
        "1.dat": "",
        "12.dat": "",
        "a.c": "",
        "z.c": "",
        "a.d": "",
        "z.d": "",
        "b.e": "",
        "d.e": "",
        "7.f": "",
        "q.f": "",
    },
    "comments, blanks and escapes": {
        ".gitignore": (
            "# *.md\n\n\\#hash.txt\n\\!bang.txt\nspaced.txt   \nescaped\\ .txt\n!bang2.txt\n"
            "\\*star.txt\n"
        ),
        "a.md": "",
        "#hash.txt": "",
        "!bang.txt": "",
        "bang2.txt": "",
        "spaced.txt": "",
        "escaped .txt": "",
        "plain-star.txt": "",  # an unescaped "*star.txt" would match it
    },
    "windows line endings": {
        ".gitignore": "*.tmp\r\n!keep.tmp\r\nout/\r\n",
        "a.tmp": "",
        "keep.tmp": "",
        "out/x.txt": "",
    },
    "anchoring": {
        ".gitignore": "/root-only.txt\nfloating.txt\ndocs/*.tmp\n/top/mid.txt\nsub/deep/\n",
        "root-only.txt": "",
        "sub/root-only.txt": "",
        "floating.txt": "",
        "sub/floating.txt": "",
        "docs/a.tmp": "",
        "docs/sub/a.tmp": "",
        "sub/docs/a.tmp": "",
        "top/mid.txt": "",
        "sub/top/mid.txt": "",
        "sub/deep/x.txt": "",
        "deep/x.txt": "",
    },
    "double asterisks": {
        ".gitignore": (
            "**/deep.txt\na/**/b.txt\ntrail/**\n**/lead/*.x\n/rooted/**/*.y\nmid**dle.z\n"
        ),
        "deep.txt": "",
        "p/deep.txt": "",
        "p/q/deep.txt": "",
        "a/b.txt": "",
        "a/x/b.txt": "",
        "a/x/y/b.txt": "",
        "c/a/b.txt": "",
        "trail/f.txt": "",
        "trail/g/h.txt": "",
        "other/trail/f.txt": "",
        "lead/f.x": "",
        "n/lead/f.x": "",
        "n/lead/m/f.x": "",
        "rooted/f.y": "",
        "rooted/s/f.y": "",
        "s/rooted/f.y": "",
        "middle.z": "",
        "mid-and-dle.z": "",
    },
    "directories only": {
        ".gitignore": "temp/\n/cache/\nbuilds/*/\n",
        "temp": "a file called temp",
        "x/temp/f.txt": "",
        "cache/f.txt": "",
        "x/cache/f.txt": "",
        "builds/one/f.txt": "",
        "builds/two.txt": "",
    },
    "nested ignore files": {
        ".gitignore": "*.txt\n!keep.txt\n",
        "a.txt": "",
        "keep.txt": "",
        "sub/.gitignore": "!important.txt\n*.rst\nlocal/\n/only-here.md\nx/y.md\n",
        "sub/important.txt": "",
        "sub/other.txt": "",
        "sub/a.rst": "",
        "sub/deeper/a.rst": "",
        "sub/local/f.md": "",
        "sub/only-here.md": "",
        "sub/deeper/only-here.md": "",
        "sub/x/y.md": "",
        "sub/z/x/y.md": "",
        "outer.rst": "",
    },
    "a file in an excluded directory cannot be re-included": {
        ".gitignore": "out/\n!out/keep.txt\nlogs/*\n!logs/keep.txt\n!logs/sub/\nlogs/sub/*\n",
        "out/keep.txt": "",
        "out/other.txt": "",
        "logs/keep.txt": "",
        "logs/other.txt": "",
        "logs/sub/f.txt": "",
        "logs/sub/g/f.txt": "",
    },
    "a nested rule cannot re-include below an excluded directory": {
        ".gitignore": "skipped/\n",
        "skipped/.gitignore": "!kept.txt\n",
        "skipped/kept.txt": "",
        "sub/.gitignore": "!*.txt\n",
        "sub/a.txt": "",
    },
    "invalid patterns match nothing": {
        ".gitignore": "[ab\nback\\\n[[:nope:]]\nfine.txt\n",
        "[ab": "",
        "a": "",
        "back": "",
        "fine.txt": "",
    },
    "special characters in names": {
        ".gitignore": "*.py[co]\na+b.txt\n(paren).txt\ndot.name\n",
        "m.pyc": "",
        "m.pyo": "",
        "m.pyx": "",
        "a+b.txt": "",
        "aab.txt": "",
        "(paren).txt": "",
        "dotxname": "",
        "dot.name": "",
    },
}

if os.name != "nt":  # Windows forbids "*" in a file name; there the pattern only meets plain-star
    CASES["comments, blanks and escapes"]["*star.txt"] = ""


@pytest.mark.parametrize("name", list(CASES))
def test_the_matcher_agrees_with_git_check_ignore(tmp_path: Path, name: str) -> None:
    build(tmp_path, CASES[name])
    paths = tree_paths(tmp_path)

    assert our_ignored(tmp_path, paths) == git_ignored(tmp_path, paths)


def test_a_utf8_byte_order_mark_does_not_spoil_the_first_rule(tmp_path: Path) -> None:
    build(tmp_path, {".gitignore": "\ufeff*.log\n", "a.log": "", "a.txt": ""})
    matcher = IgnoreRules().matcher(tmp_path, gitignore=True)

    assert (matcher.excludes("a.log", False), matcher.excludes("a.txt", False)) == (True, False)


def test_a_rule_is_read_from_the_directory_it_sits_in(tmp_path: Path) -> None:
    file = IgnoreFile.parse("docs", "*.tmp\n/top.txt\n")

    assert file.verdict("docs/a.tmp", False) is True
    assert file.verdict("docs/sub/a.tmp", False) is True
    assert file.verdict("docs/top.txt", False) is True
    assert file.verdict("docs/sub/top.txt", False) is None
    assert file.verdict("docs/a.txt", False) is None


# The Curator's own files and the built-in exclusions.


def matcher_for(root: Path, files: dict[str, str], *, gitignore: bool = True) -> TreeMatcher:
    build(root, files)
    return IgnoreRules().matcher(root, gitignore=gitignore)


BUILTIN_DIRECTORIES = [
    ".git", ".hg", ".svn", ".karazhan", "node_modules", "bower_components", "vendor",
    "__pycache__", ".venv", "venv", ".tox", ".nox", ".mypy_cache", ".pytest_cache",
    ".ruff_cache", "build", "dist", "_build", "target", "site-packages", "pkg.egg-info",
    ".next", ".nuxt", "htmlcov", ".idea", ".vscode",
]  # fmt: skip
BUILTIN_FILES = [
    ".env", ".env.local", "server.pem", "tls.key", "a.p12", "a.pfx", "ca.crt", "ca.cer",
    "ca.der", "a.jks", "a.keystore", "vault.kdbx", "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519",
    ".netrc", ".pgpass",
]  # fmt: skip


@pytest.mark.parametrize("directory", BUILTIN_DIRECTORIES)
def test_a_built_in_directory_is_excluded_with_what_is_in_it(
    tmp_path: Path, directory: str
) -> None:
    inside = Path(directory, "a.md").as_posix()
    matcher = matcher_for(tmp_path, {inside: "# A\n", "sub/a.md": "# A\n"})

    assert matcher.excludes(directory, True)
    assert matcher.excludes(f"sub/{directory}", True)
    assert matcher.excludes(inside, False)
    assert not matcher.excludes("sub/a.md", False)
    assert not matcher.excludes(directory, False)  # a file of that name is only a file


@pytest.mark.parametrize("name", BUILTIN_FILES)
def test_a_built_in_file_is_excluded_at_any_depth(tmp_path: Path, name: str) -> None:
    matcher = matcher_for(tmp_path, {name: "x", f"sub/{name}": "x", "notes.md": "x"})

    assert matcher.excludes(name, False)
    assert matcher.excludes(f"sub/{name}", False)
    assert not matcher.excludes("notes.md", False)
    assert not matcher.excludes(name, True)  # a directory of that name is only a directory


@pytest.mark.parametrize(
    "name", [".ENV", ".Env.Local", "ID_RSA", "SERVER.PEM", "Tls.Key", "Vault.KDBX", ".NetRC"]
)
def test_a_built_in_file_is_excluded_whatever_its_case(tmp_path: Path, name: str) -> None:
    matcher = matcher_for(tmp_path, {name: "x", f"sub/{name}": "x"})

    assert matcher.excludes(name, False)
    assert matcher.excludes(f"sub/{name}", False)


@pytest.mark.parametrize(
    "directory", ["Node_Modules", "BUILD", "Build", ".GIT", "__PyCache__", "Pkg.Egg-Info", ".Venv"]
)
def test_a_built_in_directory_is_excluded_whatever_its_case(tmp_path: Path, directory: str) -> None:
    inside = Path(directory, "a.md").as_posix()
    matcher = matcher_for(tmp_path, {inside: "x"})

    assert matcher.excludes(directory, True)
    assert matcher.excludes(inside, False)
    assert not matcher.excludes(directory, False)


def test_a_rule_of_an_ignore_file_still_tells_cases_apart(tmp_path: Path) -> None:
    matcher = matcher_for(
        tmp_path,
        {".gitignore": "Drafts/\nNOTES.md\n", "Drafts/a.md": "", "drafts/a.md": ""},
    )

    assert matcher.excludes("Drafts", True)
    assert not matcher.excludes("drafts", True)
    assert matcher.excludes("NOTES.md", False)
    assert not matcher.excludes("notes.md", False)
    assert not IgnoreFile.parse("", "Build/\n").verdict("build", True)
    assert IgnoreFile.parse("", "Build/\n", ignore_case=True).verdict("build", True)


def test_a_directory_holding_pyvenv_cfg_is_a_virtual_environment(tmp_path: Path) -> None:
    matcher = matcher_for(
        tmp_path,
        {"tools/env/pyvenv.cfg": "home = /usr", "tools/env/lib/a.py": "", "tools/a.py": ""},
    )

    assert matcher.excludes("tools/env", True)
    assert matcher.excludes("tools/env/lib/a.py", False)
    assert not matcher.excludes("tools", True)
    assert not matcher.excludes("tools/a.py", False)


def test_nothing_re_includes_a_built_in_exclusion(tmp_path: Path) -> None:
    ignore = "!node_modules/\n!node_modules/a.md\n!.env\n!*.pem\n!build\n"
    matcher = matcher_for(
        tmp_path,
        {
            ".karazhanignore": ignore,
            ".gitignore": ignore,
            "node_modules/a.md": "",
            ".env": "",
            "k.pem": "",
            "build/a.md": "",
            "sub/.karazhanignore": ignore,
            "sub/.env": "",
        },
    )

    assert matcher.excludes("node_modules", True)
    assert matcher.excludes("node_modules/a.md", False)
    assert matcher.excludes(".env", False)
    assert matcher.excludes("k.pem", False)
    assert matcher.excludes("build/a.md", False)
    assert matcher.excludes("sub/.env", False)


def test_karazhanignore_applies_after_gitignore_and_may_undo_it(tmp_path: Path) -> None:
    matcher = matcher_for(
        tmp_path,
        {
            ".gitignore": "*.md\n",
            ".karazhanignore": "!readme.md\n*.rst\n",
            "readme.md": "",
            "other.md": "",
            "a.rst": "",
        },
    )

    assert not matcher.excludes("readme.md", False)
    assert matcher.excludes("other.md", False)
    assert matcher.excludes("a.rst", False)


def test_karazhanignore_is_read_at_every_level_and_the_deeper_one_wins(tmp_path: Path) -> None:
    matcher = matcher_for(
        tmp_path,
        {
            ".karazhanignore": "*.draft\ngenerated/\n",
            "sub/.karazhanignore": "!keep.draft\n/local.md\n",
            "a.draft": "",
            "sub/a.draft": "",
            "sub/keep.draft": "",
            "sub/local.md": "",
            "sub/deeper/local.md": "",
            "generated/a.md": "",
        },
    )

    assert matcher.excludes("a.draft", False)
    assert matcher.excludes("sub/a.draft", False)
    assert not matcher.excludes("sub/keep.draft", False)
    assert matcher.excludes("sub/local.md", False)
    assert not matcher.excludes("sub/deeper/local.md", False)
    assert matcher.excludes("generated/a.md", False)


def test_a_git_source_does_not_read_gitignore(tmp_path: Path) -> None:
    matcher = matcher_for(
        tmp_path,
        {".gitignore": "*.md\n", ".karazhanignore": "*.rst\n", "a.md": "", "a.rst": ""},
        gitignore=False,
    )

    assert not matcher.excludes("a.md", False)
    assert matcher.excludes("a.rst", False)


def test_ignore_files_inside_an_excluded_directory_are_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    matcher = matcher_for(
        tmp_path, {"node_modules/pkg/.gitignore": "!x\n", "node_modules/pkg/x": "", "a.md": ""}
    )
    read: list[str] = []
    original = matcher._read

    def spy(directory: str, name: str) -> IgnoreFile | None:
        read.append(directory)
        return original(directory, name)

    monkeypatch.setattr(matcher, "_read", spy)

    assert matcher.excludes("node_modules/pkg/x", False)
    assert not matcher.excludes("a.md", False)
    assert read == ["", ""]  # the root's two ignore files, and nothing below node_modules


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symbolic links")
def test_an_ignore_file_that_is_a_link_is_not_followed(tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("*.md\n")
    root = tmp_path / "root"
    root.mkdir()
    try:
        (root / ".gitignore").symlink_to(outside)
    except OSError:
        pytest.skip("this system cannot create symbolic links")
    (root / "a.md").write_text("# A\n")

    assert not IgnoreRules().matcher(root, gitignore=True).excludes("a.md", False)


@pytest.mark.skipif(os.name == "nt", reason="Windows has no read permission bit")
@pytest.mark.skipif(getattr(os, "geteuid", lambda: -1)() == 0, reason="root may read anything")
def test_an_ignore_file_that_cannot_be_read_is_one_clear_error(tmp_path: Path) -> None:
    matcher = matcher_for(tmp_path, {".karazhanignore": "*.md\n", "a.md": ""})
    (tmp_path / ".karazhanignore").chmod(0o000)

    with pytest.raises(KarazhanError, match=r"cannot read the ignore file .*\.karazhanignore: "):
        matcher.excludes("a.md", False)
