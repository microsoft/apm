"""The frozen restore tip prints --root as one literal shell word (RA-020, #6680).

A shell reads the printed word back as the same path: a double quote, $NAME or
{braces} in it neither breaks the command nor expands.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

pytestmark = [pytest.mark.component, pytest.mark.promise("P-LAW-outcome.status_matches_state")]


def _printed_restore(tip: str) -> str:
    """The command the frozen restore tip prints, exactly as printed, in the delimiter
    Remediation.option chooses for it (single quotes, double when it holds one)."""
    import re

    from apm_cli.core.remediation import delimiter

    match = re.search(r"then run (['\"])(.*)\1 to restore the locked content", tip)
    assert match is not None, tip
    assert match.group(1) == delimiter(match.group(2)), tip
    return match.group(2)


@pytest.mark.skipif(os.name == "nt", reason="runs the printed word through a POSIX shell")
@pytest.mark.parametrize(
    "root", ['/tmp/out"dir', "/tmp/$NAME", "/tmp/{profile}"], ids=["quote", "dollar", "braces"]
)
def test_a_root_path_prints_one_literal_word_that_runs_as_printed(tmp_path: Path, root: str):
    """A --root path is one literal shell word (shlex.quote), bound through a placeholder:
    a double quote, $NAME or {braces} neither breaks the command nor expands (RA-020)."""
    import subprocess

    from apm_cli.install.local_edits import frozen_deployed_tip

    tip = frozen_deployed_tip([object()], [], repair="Tip: repair.", root=Path(root))
    command = _printed_restore(tip)
    assert command.startswith("apm install --no-frozen --root "), tip
    word = command[len("apm install --no-frozen --root ") :]

    echoed = subprocess.run(
        ["bash", "-c", f"printf '%s' {word}"],
        cwd=tmp_path,
        env={"PATH": os.environ.get("PATH", ""), "NAME": "expanded"},
        capture_output=True,
        text=True,
        check=True,
    )

    assert echoed.stdout == root
    assert list(tmp_path.iterdir()) == []


_LITERAL_ROOTS = {
    "space": "/tmp/out dir",
    "dollar": "/tmp/$NAME",
    "backtick": "/tmp/a`b",
    "history": "/tmp/apm!missingevent",
    "single-quote": "/tmp/it's",
    "plain": "/tmp/plain",
}


def _echo(shell: list[str], word: str, cwd: Path, *, stdin: bool) -> str:
    import subprocess

    line = f"printf '%s' {word}"
    run = subprocess.run(
        [*shell] if stdin else [*shell, line],
        input=f"{line}\n" if stdin else None,
        cwd=cwd,
        env={"PATH": os.environ.get("PATH", ""), "HOME": str(cwd), "NAME": "expanded"},
        capture_output=True,
        text=True,
        check=False,
    )
    return run.stdout


@pytest.mark.skipif(os.name == "nt", reason="runs the printed word through a POSIX shell")
@pytest.mark.parametrize("root", list(_LITERAL_ROOTS.values()), ids=list(_LITERAL_ROOTS))
def test_a_root_word_round_trips_literally_and_never_nests(tmp_path: Path, root: str):
    """RA-048, #6713: the printed --root word is literal in bash (as a script and typed
    interactively, where '!' history-expands inside double quotes) and in sh: '$NAME', a
    backtick, '!', a space and a quote never expand; the tip's delimiter is the one owner's
    choice, double quotes only around text they cannot expand."""
    from apm_cli.install.local_edits import frozen_deployed_tip

    tip = frozen_deployed_tip([object()], [], repair="Tip: repair.", root=Path(root))
    from apm_cli.core.remediation import delimiter

    command = _printed_restore(tip)
    if delimiter(command) == '"':  # double only around text it cannot expand: no nesting
        assert '"' not in command and "$" not in command, tip
    word = command.removeprefix("apm install --no-frozen --root ")

    assert _echo(["bash", "-c"], word, tmp_path, stdin=False) == root
    assert _echo(["sh", "-c"], word, tmp_path, stdin=False) == root
    interactive = _echo(["bash", "--norc", "--noprofile", "-i"], word, tmp_path, stdin=True)
    assert interactive.startswith(root), interactive
    assert [p.name for p in tmp_path.iterdir() if p.name != ".bash_history"] == []


@pytest.mark.skipif(os.name == "nt", reason="runs the printed command through a POSIX shell")
@pytest.mark.parametrize(
    ("command", "outer"),
    [("apm install --root '/tmp/out dir'", '"'), ("apm install --no-frozen", "'")],
    ids=["quoted-word", "plain-control"],
)
def test_a_clause_delimits_its_command_through_the_one_owner(
    tmp_path: Path, command: str, outer: str
):
    """Remediation.clause renders the command through option's delimiter: a command
    holding a quoted --root word gets double quotes, a plain one single (control), and
    the printed command runs as printed, its word literal (#6713)."""
    import shlex
    import subprocess

    from apm_cli.core import remediation

    clause = remediation.RESTORE_EDITED.with_command(command).bind(subject="x").clause()
    assert f"run {outer}{command}{outer} to " in clause, clause
    printed = clause.split(f"run {outer}", 1)[1].rsplit(f"{outer} to ", 1)[0]
    argv = subprocess.run(
        ["bash", "-c", f"printf '%s\\n' {printed}"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()

    assert argv == shlex.split(command)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.skipif(os.name == "nt", reason="runs the printed command through a POSIX shell")
def test_a_command_holding_a_substitution_stays_single_delimited_and_runs_nothing(tmp_path: Path):
    """#6713: a printed command holding both a quoted word and $(...) keeps single quotes,
    and its text pasted into bash runs nothing the word spells (PWNED is never created)."""
    import subprocess

    from apm_cli.core import remediation

    command = "printf '%s' '.claude/skills/a/$(touch PWNED)'"
    clause = remediation.RESTORE_EDITED.with_command(command).bind(subject="x").clause()
    assert f"run '{command}' to " in clause, clause
    printed = clause.split("run '", 1)[1].rsplit("' to ", 1)[0]

    echoed = subprocess.run(
        ["bash", "-c", printed], cwd=tmp_path, capture_output=True, text=True, check=True
    )

    assert echoed.stdout == ".claude/skills/a/$(touch PWNED)"
    assert not (tmp_path / "PWNED").exists()
