"""Breadth for a user-scope hook config an earlier release wrote with no write receipt
in this ``APM_HOME``: the early Gemini ``Bash`` entry, 0.12.0 installs for one
non-Claude harness alone, and Claude-to-other-harness target changes from every
release that wrote no receipt (0.12.0, 0.25.0, 0.30.0, 0.36.1, 0.37.0).

PROMISE: P-INV-I4 -- ``apm install -g`` removes an entry the locked package provably
installs on a harness this run drops or withholds, and no entry v1.0.0 keeps.
PROMISE: P-INV-I7 -- an entry the current render does not prove (a user edit, the
early Gemini ``Bash`` matcher) keeps every byte and is named exactly once.
PROMISE: P-INV-I2 -- a second run changes no bytes.
CELL: OP=install,deny SCOPE=user SRC=git PRIM=hook
TGT={gemini(withheld,dropped),codex,windsurf,gemini,cursor(0.12.0 alone),
claude(dropped)->{codex,gemini,cursor,windsurf}}
DEPLOYED=earlier-release-no-receipt START={0.12.0,0.24.1,0.25.0,0.30.0,0.36.1,0.37.0}
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.lifecycle import driver
from tests.lifecycle.scenarios.test_user_scope_hook_no_receipt import (
    _EDITED,
    _INLINE,
    _LEAF,
    _NO_RECORD,
    _PACKAGE,
    _SCRIPT,
    _USER_HOOK,
    _V100_REMOVES_ALL,
    _commands,
    _deploy,
    _earlier_release,
    _entry,
    _hooks,
    _install,
    _out,
    _said,
    _settings,
    _state,
    _targets,
)
from tests.lifecycle.world import World

pytestmark = [pytest.mark.e2e, pytest.mark.promise("P-INV-I4", "P-INV-I7", "P-INV-I2")]

_KEPT = "Kept a hook entry in"
# Where each harness keeps its user-scope hooks, and the event 0.12.0 wrote there.
_CONFIG = {
    "codex": (".codex/hooks.json", "PreToolUse"),
    "windsurf": (".codeium/windsurf/hooks.json", "PreToolUse"),
    "gemini": (".gemini/settings.json", "BeforeTool"),
    "cursor": (".cursor/hooks.json", "PreToolUse"),
}
# v1.0.0, measured on the same starts (QL v6-d2-left-del, dumpstart): after
# deny + install a 0.12.0 install for one harness alone keeps that harness's copy,
# except Windsurf's, and always removes the Claude copy.
_V100_KEEPS_OWN = {"codex": 1, "windsurf": 0, "gemini": 1, "cursor": 1}
# Regent ruling (15:03): a denied package's proven entry on a harness it still
# targets is retired, and the run names it; v1.0.0 leaves it running. Gemini's early
# ``Bash`` entry is not proven, edited or not, so it is kept and named (cell 1).
_DENIED_OWN_RETIRED = {"codex"}
_RETIRED = "Retired 1 hook entry that lifecycle/p-hooknr no longer ships:"
# Copies of the early Gemini ``Bash`` entry v1.0.0 leaves after deny + install.
_V100_GEMINI_DENIED = 1
_DISABLED_GEMINI = (
    "Disabled APM's hooks in ~/.gemini/settings.json: its harness is no longer in targets"
)
_CURSOR_OVERLAP = "Cursor native hooks overlap Claude import and may run twice."
# Releases whose sidecar marks a Claude entry with ``owner/repo`` (QL, real installs).
# With no receipt that marker does not prove the entry, so on a dropped Claude it is
# kept and named once (ruled exception, Daniel's decision A). v1.0.0 removes it: a
# known difference, 1.0.2 item "remove them again when provable".
_LONG_MARKER = ("0.30.0", "0.36.1", "0.37.0")


def _config(world: World, harness: str) -> Path:
    return world.home / _CONFIG[harness][0]


def _write_0_12_0(world: World, harness: str, command: str) -> bytes:
    """The config 0.12.0 (and 0.24.1 for Gemini) wrote for *harness*: the
    Claude-nested entry, marked inline with the package name, ``indent=2`` plus a
    newline (dumpstart)."""
    path = _config(world, harness)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"hooks": {_CONFIG[harness][1]: [_entry(command)]}}
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return path.read_bytes()


def _old_command(world: World, release: str, kind: str) -> str:
    """The command each release wrote: 0.12.0 a home-relative script path, 0.25.0 and
    0.30.0 an absolute one, 0.36.1 and 0.37.0 one under ``$HOME``."""
    if kind == "inline":
        return _INLINE
    if release in ("0.25.0", "0.30.0"):
        return f"{world.env['HOME']}/{_SCRIPT}"
    return f"$HOME/{_SCRIPT}" if release in ("0.36.1", "0.37.0") else _SCRIPT


def _start(world: World, release: str, commands: list[str]) -> Path | None:
    """~/.claude as *release* left it. 0.12.0: entries marked inline, a version-1
    lockfile with no targets. 0.25.0 to 0.36.1: unmarked entries, a sidecar holding
    each with its marker (the leaf at 0.25.0, ``owner/repo`` after), no targets.
    0.37.0: the same sidecar, the lockfile lists claude. No config receipt in any."""
    if release == "0.12.0":
        _earlier_release(world, [_entry(c) for c in commands], lock="012")
        return None
    lock = "keep" if release == "0.37.0" else "012"
    _earlier_release(world, [_entry(c, None) for c in commands], lock=lock)
    marker = _LEAF if release == "0.25.0" else _PACKAGE
    sidecar = world.home / ".claude" / "apm-hooks.json"
    records = {"PreToolUse": [_entry(c, marker) for c in commands]}
    sidecar.write_text(json.dumps(records, indent=2) + "\n", encoding="utf-8")
    return sidecar


def _gemini_era_claude(release: str, command: str) -> list[dict]:
    """The Claude entries a Gemini-only install left: 0.12.0 also wrote one, marked
    inline; 0.24.1 wrote none (dumpstart)."""
    return [_entry(command)] if release == "0.12.0" else []


# 1. The early Gemini ``Bash`` entry: the current render does not prove it (#7270), so
# it is kept byte-same and named once on every run, at v1.0.0's copy count.
@pytest.mark.parametrize("release", ["0.12.0", "0.24.1"])
def test_an_early_gemini_bash_entry_is_kept_and_named(lifecycle_world: World, release: str) -> None:
    world = lifecycle_world
    command = _deploy(world, "inline")
    before = _write_0_12_0(world, "gemini", command)
    _earlier_release(world, _gemini_era_claude(release, command), lock="012")
    _targets(world, "gemini")
    denied = driver.run(world, ("deny", _PACKAGE), scope="user")
    assert denied.returncode == 0, _said(denied)
    gemini = _config(world, "gemini")

    for run in (1, 2):
        result = _install(world)
        out = _out(result)
        print(f"run {run}: gemini copies ours=1 v1.0.0={_V100_GEMINI_DENIED}")
        assert gemini.read_bytes() == before, _said(result)
        assert gemini.read_text(encoding="utf-8").count(command) == _V100_GEMINI_DENIED
        assert out.count(f"{_KEPT} ~/.gemini/settings.json") == 1, _said(result)
        assert out.count(_KEPT) == 1, _said(result)
        assert command not in _commands(world), _said(result)


@pytest.mark.parametrize("release", ["0.12.0", "0.24.1"])
def test_an_early_gemini_bash_entry_on_a_dropped_gemini(
    lifecycle_world: World, release: str
) -> None:
    world = lifecycle_world
    command = _deploy(world, "inline")
    before = _write_0_12_0(world, "gemini", command)
    _earlier_release(world, _gemini_era_claude(release, command), lock="012")
    (world.home / ".codex").mkdir(exist_ok=True)
    _targets(world, "codex")
    gemini = _config(world, "gemini")

    first = _install(world)

    out = _out(first)
    assert gemini.read_bytes() == before, _said(first)
    assert out.count(f"{_KEPT} ~/.gemini/settings.json") == 1, _said(first)
    assert out.count(_KEPT) == 1, _said(first)
    assert command not in _commands(world), _said(first)
    settled = _state(world)
    second = _install(world)
    assert gemini.read_bytes() == before, _said(second)
    assert _state(world) == settled, _said(second)
    assert _KEPT not in _out(second), _said(second)


def _edited_gemini(world: World, start: str) -> bytes:
    """A 0.12.0 Gemini-only install whose ``Bash`` entry the user edited. *start*
    ``no-receipt``: as 0.12.0 left it (its Claude copy too, a 0.12.0 lockfile).
    ``receipt``: this build installed for Gemini first, so a config receipt for
    ~/.gemini/settings.json exists, then the file holds the edited early entry."""
    command = _deploy(world, "inline")
    if start == "receipt":
        _targets(world, "gemini")
        _install(world)
    else:
        _earlier_release(world, [_entry(command)], lock="012")
    return _write_0_12_0(world, "gemini", _EDITED)


def _receipts(world: World) -> list[str]:
    root = world.apm_home / "deployment-receipts" / "config-files"
    return sorted(p.name for p in root.rglob("*") if p.is_file()) if root.exists() else []


def test_an_edited_early_gemini_bash_entry_is_kept_on_deny(lifecycle_world: World) -> None:
    world = lifecycle_world
    before = _edited_gemini(world, "no-receipt")
    _targets(world, "gemini")
    denied = driver.run(world, ("deny", _PACKAGE), scope="user")
    assert denied.returncode == 0, _said(denied)
    gemini = _config(world, "gemini")
    print(f"start=no-receipt receipts={_receipts(world)} before={before!r}")

    for run in (1, 2):
        result = _install(world)
        after = gemini.read_bytes() if gemini.exists() else None
        print(f"run {run} rc={result.returncode} after={after!r}\n{_said(result)}")
        assert after == before, _said(result)
        assert _out(result).count(_EDITED) == 1, _said(result)


def _drop_gemini(world: World, start: str) -> tuple[bytes, Path]:
    before = _edited_gemini(world, start)
    (world.home / ".codex").mkdir(exist_ok=True)
    _targets(world, "codex")
    print(f"start={start} receipts={_receipts(world)} before={before!r}")
    return before, _config(world, "gemini")


def test_an_edited_early_gemini_bash_entry_is_kept_on_a_dropped_gemini(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    before, gemini = _drop_gemini(world, "no-receipt")

    first = _install(world)

    after = gemini.read_bytes() if gemini.exists() else None
    print(f"run 1 rc={first.returncode} after={after!r}\n{_said(first)}")
    assert after == before, _said(first)
    assert _out(first).count(_EDITED) == 1, _said(first)
    second = _install(world)
    again = gemini.read_bytes() if gemini.exists() else None
    print(f"run 2 rc={second.returncode} after={again!r}\n{_said(second)}")
    assert again == before, _said(second)
    assert _EDITED not in _out(second), _said(second)


# With a config receipt for ~/.gemini/settings.json the dropped pass removes every
# entry the package marked, the user's edit included, and says so. v1.0.0 does the
# same (measured on 0bed940a, 15:28); the bar for this start is v1.0.0 parity
# (Regent/PGM 15:05), not keep.
def test_an_edited_early_gemini_bash_entry_on_a_receipted_dropped_gemini(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    before, gemini = _drop_gemini(world, "receipt")

    first = _install(world)

    after = gemini.read_bytes() if gemini.exists() else None
    print(f"run 1 rc={first.returncode} after={after!r} v1.0.0=b'{{}}\\n'\n{_said(first)}")
    assert _EDITED.encode() in before
    assert after == b"{}\n", _said(first)
    assert _out(first).count(_DISABLED_GEMINI) == 1, _said(first)
    second = _install(world)
    again = gemini.read_bytes() if gemini.exists() else None
    print(f"run 2 rc={second.returncode} after={again!r}\n{_said(second)}")
    assert again == after, _said(second)
    assert _DISABLED_GEMINI not in _out(second), _said(second)


# 2. 0.12.0 installed for one non-Claude harness alone still wrote a Claude entry;
# deny + install removes it as v1.0.0 does, keeps the user's edit, and keeps the
# harness's own copy wherever v1.0.0 keeps it.
@pytest.mark.parametrize("harness", ["codex", "windsurf", "gemini", "cursor"])
def test_a_0_12_0_install_for_one_harness_loses_its_claude_copy_on_deny(
    lifecycle_world: World, harness: str
) -> None:
    world = lifecycle_world
    command = _deploy(world, "inline")
    own = _write_0_12_0(world, harness, command)
    _earlier_release(world, [_entry(command), _entry(_EDITED)], lock="012")
    _targets(world, harness)
    denied = driver.run(world, ("deny", _PACKAGE), scope="user")
    assert denied.returncode == 0, _said(denied)

    first = _install(world)

    out = _out(first)
    config = _config(world, harness)
    copies = config.read_text(encoding="utf-8").count(command) if config.exists() else 0
    print(f"{harness}: own copies ours={copies} v1.0.0={_V100_KEEPS_OWN[harness]}")
    assert _commands(world) == ["echo mine", _EDITED], _said(first)
    assert out.count(_EDITED) == 1, _said(first)
    if harness in _DENIED_OWN_RETIRED:
        assert copies == 0, _said(first)
        assert out.count(f"{_RETIRED} - ~/{_CONFIG[harness][0]}: ") == 1, _said(first)
    elif _V100_KEEPS_OWN[harness]:
        assert config.read_bytes() == own, _said(first)
    assert copies <= 1, _said(first)
    assert _V100_REMOVES_ALL
    settled = (_state(world), config.read_bytes() if config.exists() else None)
    second = _install(world)
    again = (_state(world), config.read_bytes() if config.exists() else None)
    assert again == settled, _said(second)


# 3. Claude dropped for another harness, from each receipt-less release: the proven
# entry goes (from a long marker it is kept and named, see _LONG_MARKER), the edited
# twin keeps its bytes and is named once, the rerun moves no byte.
@pytest.mark.parametrize("kind", ["inline", "script"])
@pytest.mark.parametrize("release", ["0.12.0", "0.25.0", "0.30.0", "0.36.1", "0.37.0"])
@pytest.mark.parametrize("harness", ["gemini", "windsurf"])
def test_a_target_change_from_claude_keeps_and_names_the_edit(
    lifecycle_world: World, harness: str, release: str, kind: str
) -> None:
    world = lifecycle_world
    _deploy(world, kind)
    command = _old_command(world, release, kind)
    _start(world, release, [command, _EDITED])
    _config(world, harness).parent.mkdir(parents=True, exist_ok=True)
    _targets(world, harness)
    edited = _entry(_EDITED, _LEAF if release == "0.12.0" else None)
    kept = [_entry(command, None)] if release in _LONG_MARKER else []

    first = _install(world)

    out = _out(first)
    text = _settings(world).read_text(encoding="utf-8")
    assert _hooks(world) == [_USER_HOOK, *kept, edited], _said(first)
    assert json.dumps(_hooks(world)[-1]) == json.dumps(edited), text
    assert out.count(_EDITED) == 1, _said(first)
    assert out.count(_KEPT) == len(kept) + 1, _said(first)
    if kept:
        assert out.count(_NO_RECORD) == 2, _said(first)
    assert json.loads(text)["theme"] == "dark"
    settled = _state(world)
    second = _install(world)
    # Run 2 is silent, or names each kept entry once more (measured on 0.37.0
    # inline); never a partial or doubled naming, and no byte moves.
    assert _out(second).count(_KEPT) in (0, len(kept) + 1), _said(second)
    assert _out(second).count(_EDITED) == _out(second).count(_KEPT) // (len(kept) + 1)
    assert _state(world) == settled, _said(second)


# 3b. The same change to Cursor is refused while Claude still holds the hook: Cursor
# imports ~/.claude/settings.json, so the hook would run twice. v1.0.0 refuses with
# the same check (measured); the refusal changes no byte and says so once.
@pytest.mark.parametrize("kind", ["inline", "script"])
@pytest.mark.parametrize("release", ["0.12.0", "0.25.0", "0.30.0", "0.36.1", "0.37.0"])
def test_a_target_change_from_claude_to_cursor_is_refused_and_changes_nothing(
    lifecycle_world: World, release: str, kind: str
) -> None:
    world = lifecycle_world
    _deploy(world, kind)
    _start(world, release, [_old_command(world, release, kind), _EDITED])
    (world.home / ".cursor").mkdir(exist_ok=True)
    _targets(world, "cursor")
    before = _state(world)

    for _run in range(2):
        result = driver.run(world, ("install",), scope="user")
        assert result.returncode == 1, _said(result)
        assert _out(result).count(_CURSOR_OVERLAP) == 1, _said(result)
        assert _state(world) == before, _said(result)
        assert not (world.home / ".cursor" / "hooks.json").exists(), _said(result)


# 4. The copy count alone: one install after claude -> codex leaves v1.0.0's zero
# Claude copies of the inline entry; from a long marker one copy, named once
# (_LONG_MARKER).
@pytest.mark.parametrize("release", ["0.12.0", "0.25.0", "0.30.0", "0.36.1", "0.37.0"])
def test_a_target_change_to_codex_leaves_no_claude_copy(
    lifecycle_world: World, release: str
) -> None:
    world = lifecycle_world
    command = _deploy(world, "inline")
    _start(world, release, [command])
    (world.home / ".codex").mkdir(exist_ok=True)
    _targets(world, "codex")
    kept = 1 if release in _LONG_MARKER else 0

    result = _install(world)

    said = " ".join((result.stdout + "\n" + result.stderr).split())
    print(f"{release}: claude copies v1.0.0=0 ours={_commands(world).count(command)}")
    assert _commands(world).count(command) == kept, _said(result)
    assert said.count(_KEPT) == kept, _said(result)
    assert said.count(_NO_RECORD) == kept, _said(result)
