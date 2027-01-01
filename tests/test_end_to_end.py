"""The README's quick start and restore, run as they stand on the bundled corpus, and every
``karazhan`` line of its ``bash`` blocks held against the command line: a documented line that stops
working, or that names a command or an option that is not there, fails here, and so does a command
that is not documented.
"""

import itertools
import json
import re
import shlex
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import click
import pytest

from karazhan import Tower
from karazhan._cli import main
from karazhan._embedders import DEFAULT_MODEL
from karazhan._parsers import parser_for
from tests._git import write_files
from tests._pipes import INITIALIZE, TIMEOUT, send, serving
from tests._sets import BUNDLED, needs_bundled_set

README = Path(__file__).resolve().parent.parent / "README.md"
# The page that holds the answer to the quick start's search; its passage about passwords is on
# lines 12 to 18, which the README's "read" line cites.
ACCOUNTS = """\
# Accounts

Who may sign in, and what each person may do, is set on the users page of the admin
console. An account belongs to one person and is never shared.

## Invitations

An admin invites a person by email. The invitation holds a link that works for one day,
and it names the team the person joins.


## Passwords

To reset a password, an admin opens the users page, picks the person and chooses
"Reset a password". The person gets a link that works for one hour, and sets a new
password there. Nobody, an admin included, can see the old password: only its hash
is stored, and every reset is written to the audit log with the name of the admin who
asked for it.
"""


def bash_blocks(text: str) -> list[list[list[str]]]:
    """The fenced ``bash`` blocks of Markdown, each as the arguments of its lines."""
    return [
        [words for line in block.splitlines() if (words := shlex.split(line, comments=True))]
        for block in re.findall(r"^```bash\n(.*?)^```$", text, re.MULTILINE | re.DOTALL)
    ]


def documented() -> tuple[list[list[str]], list[list[str]], list[list[str]]]:
    """The README's quick start, its lines for searching by meaning and its list of all commands."""
    _, after = README.read_text(encoding="utf-8").split("\n## Quick start\n")
    quick, rest = after.split("\n### All commands\n")
    first, meaning = bash_blocks(quick)
    return first, meaning, bash_blocks(rest)[0]


# What stands for each placeholder of a synopsis; what NAME is depends on the command.
PLACEHOLDERS = {
    "DIR": ".",
    "FILE": "questions.jsonl",
    "MODE": "auto",
    "REPORT": "report.json",
    "SET": "my-set",
}
NAMES = {"eval": "scifact", "model": DEFAULT_MODEL}


def written_out(words: list[str]) -> list[list[str]]:
    """The lines that a synopsis stands for: every option in brackets given, each placeholder
    filled in, each side of ``a|b`` in turn; a redirection is left out.
    """
    if ">" in words:
        at = words.index(">")
        words = words[:at] + words[at + 2 :]
    words = [word.removeprefix("[").removesuffix("]") for word in words]
    values = PLACEHOLDERS | {"NAME": NAMES.get(words[1], "docs")}
    return [list(line) for line in itertools.product(*(values.get(w, w).split("|") for w in words))]


def karazhan_lines(text: str) -> list[list[str]]:
    """Every ``karazhan`` command in the ``bash`` blocks of Markdown, synopses written out."""
    found = []
    for words in itertools.chain.from_iterable(bash_blocks(text)):
        if words[0] == "claude":  # "claude mcp add NAME -- karazhan ...": what the client runs
            words = words[words.index("--") + 1 :]
        if words[0] == "karazhan":
            found += written_out(words)
    return found


def restore_steps() -> list[list[str]]:
    """The README's lines that restore an export."""
    _, after = README.read_text(encoding="utf-8").split("\n### Where a tower lives\n")
    [block] = bash_blocks(after.split("\n### ")[0])
    return block


def commands(group: click.Group, path: tuple[str, ...] = ()) -> Iterator[tuple[str, ...]]:
    """The names that lead to each command of ``group``, groups that run by themselves too."""
    for name, command in group.commands.items():
        if not isinstance(command, click.Group) or command.invoke_without_command:
            yield (*path, name)
        if isinstance(command, click.Group):
            yield from commands(command, (*path, name))


def named(line: list[str]) -> tuple[str, ...]:
    """The command a ``karazhan`` line names, once that command's own parser took the rest of the
    line; nothing is run. A line that is only an option of the group, as ``--version``, names none.
    """
    program, *rest = line
    assert program == "karazhan", line
    command: click.Command = main
    path: list[str] = []
    while isinstance(command, click.Group) and rest and rest[0] in command.commands:
        path.append(rest[0])
        command = command.commands[rest.pop(0)]
    alone = [option for parameter in main.params for option in parameter.opts]
    if command is main and len(rest) == 1 and rest[0] in alone:
        return ()
    with click.Context(command) as context:
        # A group hands back what it did not take; any other command raises for it.
        assert click.Command.parse_args(command, context, rest) == [], line
    assert tuple(path) in set(commands(main)), line
    return tuple(path)


def test_every_documented_line_names_a_command_and_options_that_exist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)  # a parser looks at the paths it is given
    first, meaning, every = documented()

    found = {named(line) for line in [*first, *every]}
    for line in meaning:
        if line[0] != "pip":
            named(line)

    assert found == {(), *commands(main)}  # () is "--version"
    # Every other block too: the synopses, the client's set-up and the restore.
    for line in karazhan_lines(README.read_text(encoding="utf-8")):
        named(line)


@pytest.mark.parametrize(
    "line",
    [
        "sarch words",
        "search",
        "search words --all",
        "serve --json",
        "eval bogus",
        "source",
        "--json",
        "--versio",
    ],
)
def test_a_line_that_would_not_run_is_not_taken(line: str) -> None:
    with pytest.raises((AssertionError, click.UsageError)):
        named(["karazhan", *line.split()])


def run(line: list[str], folder: Path) -> str:
    """Run a ``karazhan`` line in ``folder`` as a process of its own; return its standard output."""
    program, *arguments = line
    assert program == "karazhan", line
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-m", "karazhan", *arguments],
        cwd=folder,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=TIMEOUT,
    )
    assert done.returncode == 0, done.stderr
    assert "Traceback" not in done.stderr, done.stderr
    return done.stdout


def serve(line: list[str], folder: Path, query: str) -> str:
    """Drive the ``serve`` line as a client does; return the first citation its search gives."""
    program, *arguments = line
    assert program == "karazhan", line
    with serving(["-m", "karazhan", *arguments], cwd=folder) as process:
        assert process.stdin
        assert process.stdout
        assert process.stderr
        send(process.stdin, 1, "initialize", INITIALIZE)
        answers = [process.stdout.readline()]
        send(process.stdin, None, "notifications/initialized", {})
        send(process.stdin, 2, "tools/list", {})
        answers.append(process.stdout.readline())
        send(process.stdin, 3, "tools/call", {"name": "search", "arguments": {"query": query}})
        answers.append(process.stdout.readline())
        process.stdin.close()
        rest = process.stdout.read()
        errors = process.stderr.read().decode(errors="replace")
        code = process.wait(TIMEOUT)

    assert (code, rest) == (0, b""), errors
    assert "Traceback" not in errors, errors
    first, listed, found = [json.loads(answer) for answer in answers]
    assert first["result"]["serverInfo"]["name"] == "karazhan"
    assert "search" in [tool["name"] for tool in listed["result"]["tools"]]
    citation: str = found["result"]["structuredContent"]["results"][0]["citation"]
    return citation


@needs_bundled_set
@pytest.mark.parametrize("model", ["none", "hashing"])
def test_the_quick_start_runs_as_the_readme_has_it(
    model: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KARAZHAN_EMBEDDING_MODEL", model)
    monkeypatch.setenv("PYTHONUTF8", "1")  # so that a pipe on Windows carries the corpus's text
    library = tmp_path / "library"
    shutil.copytree(BUNDLED / "corpus", library / "docs")
    shutil.copyfile(BUNDLED / "questions.jsonl", library / "questions.jsonl")
    write_files(library / "docs", {"guides/accounts.md": ACCOUNTS})
    documents = sum(1 for path in (library / "docs").rglob("*") if parser_for(path.name))
    init, add, sync, search, read, evaluate, export, served = documented()[0]
    cited, query = read[-1], search[-1]

    run(init, library)
    assert (library / ".karazhan" / "tower.db").is_file()
    assert run(add, library).startswith("added source docs (directory) ")

    table = run(sync, library).splitlines()
    total = dict(zip(table[0].split(), table[2].split(), strict=False))  # a total has no revision
    assert total["source"] == "total"
    assert (int(total["added"]), int(total["skipped"])) == (documents, 0)
    assert any("with hashing" in line for line in table) == (model == "hashing")

    assert run(search, library).split()[0] == cited
    found = json.loads(run([*search, "--json"], library))
    assert found["mode"] == ("lexical" if model == "none" else "hybrid")
    assert found["results"][0]["citation"] == cited

    text = run(read, library)
    assert text.splitlines()[0] == cited
    assert "To reset a password, an admin opens the users page" in text

    [overall] = [row for row in run(evaluate, library).splitlines() if row.startswith("overall")]
    assert 0.5 < float(overall.split()[-1]) <= 1.0  # nDCG@10, the last column

    run(export, library)
    # Restored by the lines of the README; the folder is made and the export copied from here.
    made, *steps = restore_steps()
    assert made == ["mkdir", "restored", "&&", "cd", "restored"]
    restored = library / "restored"
    restored.mkdir()
    for line in steps:
        if line[0] == "cp":
            shutil.copyfile(restored / line[1], restored / line[2])
        else:
            run(line, restored)
    with Tower.open(restored) as tower:
        assert tower.status().documents == documents

    assert serve(served, library, query) == cited
