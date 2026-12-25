"""Which deployed hook scripts a kept merged entry keeps claimed (R94d, R171b).

PROMISE: P-LAW-ownership.preserve_unowned -- a script stays deployed while a
kept hook entry still runs it, and only then (owner:
integration/hook_merge_keeps.py kept_script_claims).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from apm_cli.core.invocation_memo import invocation_scope
from apm_cli.integration.hook_merge_keeps import kept_script_claims, retained_records
from apm_cli.integration.targets import KNOWN_TARGETS, posix_shell_words

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-ownership.preserve_unowned")]


def test_a_per_file_hook_target_keeps_nothing(tmp_path: Path) -> None:
    """Copilot hooks are one file per package, not merged: there is no entry to keep."""
    script = ".github/hooks/scripts/p/a.sh"
    (tmp_path / script).parent.mkdir(parents=True)
    (tmp_path / script).write_text("exit 0\n", encoding="utf-8")

    held = kept_script_claims(tmp_path, KNOWN_TARGETS["copilot"], "p", {"p"}, {script})

    assert held.target_paths == []


def test_an_unreadable_merged_config_keeps_every_claimed_script(tmp_path: Path) -> None:
    """R171b: a malformed config may still run any of the package's scripts."""
    target = KNOWN_TARGETS["claude"]
    scripts = [f"{target.root_dir}/hooks/p/scripts/{name}.sh" for name in ("a", "b")]
    for script in scripts:
        (tmp_path / script).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / script).write_text("exit 0\n", encoding="utf-8")
    (tmp_path / target.root_dir / "settings.json").write_text("{not json", encoding="utf-8")

    held = kept_script_claims(tmp_path, target, "p", {"p"}, set(scripts))

    assert sorted(held.target_paths) == sorted(tmp_path / script for script in scripts)


@pytest.mark.parametrize(
    "command",
    [
        "bash .claude/hooks/p/scripts/p.sh",
        '"C:\\proj\\.claude\\hooks\\p\\scripts\\p.sh"',  # a Windows spelling (#5708 review)
    ],
    ids=["posix", "windows"],
)
def test_a_former_twin_holds_the_script_it_runs_in_any_spelling(
    tmp_path: Path, command: str
) -> None:
    """R189c: uninstall keeps an unclaimed user entry running a removed script, names it
    once and holds that script, whatever separators the command spells it with."""
    import json

    from apm_cli.integration.hook_merge_keeps import name_former_twins

    config = tmp_path / ".claude" / "settings.json"
    config.parent.mkdir(parents=True)
    twin = {"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}
    config.write_text(json.dumps({"hooks": {"PreToolUse": [twin]}}), encoding="utf-8")
    script = ".claude/hooks/p/scripts/p.sh"
    named: list[str] = []

    held = name_former_twins(tmp_path, [KNOWN_TARGETS["claude"]], {script}, named.append)

    assert held == {script}
    assert len(named) == 1 and "a script of the removed package" in named[0], named


@pytest.mark.parametrize(
    ("owners", "kept"),
    [
        (("test/apkg", "test/hookpkg"), ["test/apkg", "test/hookpkg"]),
        (("one/hookpkg", "two/hookpkg"), ["one/hookpkg"]),
    ],
    ids=["distinct-leaves", "shared-leaf"],
)
def test_identical_moved_copies_keep_one_record_per_leaf(owners: tuple, kept: list) -> None:
    """Both packages' identical copies moved: each owner keeps its record (#7744).

    Owners are told apart by leaf, as a legacy alias spells one: two packages
    sharing a leaf stay one owner, as before.
    """
    entry = {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo x"}]}
    hooks = {"PreToolUse": [], "SessionStart": [dict(entry), dict(entry)]}
    sidecar = {"PreToolUse": [{**entry, "_apm_source": owner} for owner in owners]}

    with invocation_scope():
        retained = retained_records(hooks, sidecar)

    assert [r["_apm_source"] for r in retained.get("PreToolUse", [])] == kept


_CONTINUATION_SCRIPT = ".claude/hooks/p/scripts/start.sh"


def _held_by_user_command(monkeypatch: pytest.MonkeyPatch, home: Path, command: str):
    monkeypatch.setenv("HOME", str(home))
    target = KNOWN_TARGETS["claude"].for_scope(user_scope=True)
    script = home / _CONTINUATION_SCRIPT
    script.parent.mkdir(parents=True)
    script.write_text("echo ran\n", encoding="utf-8")
    edited = {"hooks": [{"type": "command", "command": command}]}
    (home / ".claude" / "settings.json").write_text(
        json.dumps({"hooks": {"SessionStart": [edited]}}), encoding="utf-8"
    )
    return kept_script_claims(home, target, "p", {"p"}, {_CONTINUATION_SCRIPT}), script


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell line continuations (#7926)")
@pytest.mark.parametrize(
    "command_template",
    [
        '"$HOME"/.claude/hooks/p/scripts/st\\\nart.sh --edited',
        '"{home}/.claude/hooks/p/scripts/st\\\nart.sh" --edited',
        '"$HOME"/.claude/hooks/p/scripts/st\\\nart.sh # user\'s hook',
    ],
    ids=["unquoted-continuation", "double-quoted-continuation", "continuation-with-comment"],
)
def test_a_line_continuation_inside_a_script_path_still_claims_the_script(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command_template: str
) -> None:
    """Outside single quotes a backslash-newline joins the two halves of a script path,
    so a kept hook edited with a line continuation still claims its script (#7926)."""
    home = tmp_path / "John Doe"
    command = command_template.format(home=home)

    held, script = _held_by_user_command(monkeypatch, home, command)

    assert held.target_paths == [script]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell line continuations (#7926)")
def test_a_single_quoted_backslash_newline_is_not_a_line_continuation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control: inside single quotes, backslash-newline is literal and keeps today's reading."""
    home = tmp_path / "John Doe"
    command = f"'{home}/.claude/hooks/p/scripts/st\\\nart.sh' --edited"

    held, _script = _held_by_user_command(monkeypatch, home, command)

    assert posix_shell_words(command) == f"{home}/.claude/hooks/p/scripts/st\\\nart.sh --edited"
    assert held.target_paths == []
