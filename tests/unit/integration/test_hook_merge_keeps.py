"""Which deployed hook scripts a kept merged entry keeps claimed (R94d, R171b).

PROMISE: P-LAW-ownership.preserve_unowned -- a script stays deployed while a
kept hook entry still runs it, and only then (owner:
integration/hook_merge_keeps.py kept_script_claims).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from apm_cli.core.invocation_memo import invocation_scope
from apm_cli.integration.hook_merge_keeps import kept_script_claims, retained_records
from apm_cli.integration.targets import KNOWN_TARGETS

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


@pytest.mark.skipif(os.name != "nt", reason="Git Bash runs the hook (#7689)")
@pytest.mark.parametrize(
    "edit",
    [" --verbose", " # user's hook", " 'unbalanced"],
    ids=["flag", "comment-with-apostrophe", "unbalanced-quote"],
)
@pytest.mark.parametrize(
    ("home_name", "quote"),
    [("me", ""), ("John Doe", ""), ("John Doe", '"'), ("O'Brien", "'")],
    ids=["plain", "space", "in-double-quotes", "in-single-quotes"],
)
def test_an_edited_git_bash_entry_on_windows_keeps_the_script_it_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, home_name: str, quote: str, edit: str
) -> None:
    """#7689: an entry spells its script ``C:/Users/John\\ Doe/...`` on Windows. Edited by the
    user, it keeps that script deployed, and only that one, once the package drops its hook."""
    home = tmp_path / home_name
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    target = KNOWN_TARGETS["claude"].for_scope(user_scope=True)
    scripts = [f".claude/hooks/p/scripts/{name}.sh" for name in ("runs", "spare")]
    for script in scripts:
        (home / script).parent.mkdir(parents=True, exist_ok=True)
        (home / script).write_text("exit 0\n", encoding="utf-8")
    word = target.user_hook_home_reference.anchor(home / scripts[0], "command", quote=quote)
    entry = {"hooks": [{"type": "command", "command": f"{quote}{word}{quote}{edit}"}]}
    (home / ".claude/settings.json").write_text(
        json.dumps({"hooks": {"SessionStart": [entry]}}), encoding="utf-8"
    )

    held = kept_script_claims(home, target, "p", {"p"}, set(scripts))

    assert held.target_paths == [home / scripts[0]]


@pytest.mark.parametrize(
    "command",
    [
        "bash .claude/hooks/p/scripts/p.sh",
        '"C:\\proj\\.claude\\hooks\\p\\scripts\\p.sh"',  # a Windows spelling (#5708 review)
        "bash .claude/hooks/p/scripts/p.sh 'unbalanced",  # no reading parses: as written
    ],
    ids=["posix", "windows", "unbalanced-quote"],
)
def test_a_former_twin_holds_the_script_it_runs_in_any_spelling(
    tmp_path: Path, command: str
) -> None:
    """R189c: uninstall keeps an unclaimed user entry running a removed script, names it
    once and holds that script, whatever separators the command spells it with."""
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


@pytest.mark.parametrize("name", ["a b.sh", "a&b.sh", "a(1).sh", "a!{1}.sh"])
def test_a_users_copy_holds_a_script_whose_name_the_shell_escapes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """#7689: APM spells ``a b.sh`` as ``a\\ b.sh`` where a shell runs the hook. A user's copy
    of that entry still runs the script, so uninstall keeps it; the package's other script goes."""
    from apm_cli.integration.hook_merge_keeps import name_former_twins

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    target = KNOWN_TARGETS["claude"].for_scope(user_scope=True)
    script, spare = (f".claude/hooks/p/scripts/{n}" for n in (name, "spare.sh"))
    word = target.user_hook_home_reference.anchor(tmp_path / script, "command", quote="")
    copy = {"hooks": [{"type": "command", "command": f"bash {word}"}]}
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude/settings.json").write_text(
        json.dumps({"hooks": {"SessionStart": [copy]}}), encoding="utf-8"
    )

    assert "\\" in word
    assert name_former_twins(tmp_path, [target], {script, spare}, None) == {script}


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
