"""A user-scope hook config an earlier release wrote, with no write receipt in this
``APM_HOME``, on a harness this home no longer targets.

PROMISE: P-INV-I4 -- when this run gives a reason (the prior lockfile listed the
harness, or the executables gate withholds the package), ``apm install -g`` removes
the entry the locked package provably installs there, and only that entry.
PROMISE: P-INV-I7 -- every other entry of this home's stays byte-exact and is named
once per run; another home's or an unknown package's entry stays silently; a home
with no lockfile removes nothing and names each entry once.
PROMISE: P-INV-I2 -- a second run changes no bytes.
CELL: OP=install,deny SCOPE=user SRC=git PRIM=hook TGT=claude(dropped)->codex
DEPLOYED=earlier-release-no-receipt LOCK={lists-target,omits-target,no-targets,missing,
unreadable,0.12.0}
"""

from __future__ import annotations

import dataclasses
import json
import shutil

import pytest

from tests.lifecycle import driver, law_a
from tests.lifecycle.world import World, use_policy
from tests.lifecycle.world.services import ORG

pytestmark = [pytest.mark.e2e, pytest.mark.promise("P-INV-I4", "P-INV-I7", "P-INV-I2")]

_LEAF = "p-hooknr"
_PACKAGE = f"{ORG}/{_LEAF}"
_INLINE = f"echo {_LEAF}"
_SCRIPT = f".claude/hooks/{_LEAF}/scripts/hello.sh"
_EDITED = "echo edited-by-user"
_USER_HOOK = {"matcher": "Edit", "hooks": [{"type": "command", "command": "echo mine"}]}
_SETTINGS = "~/.claude/settings.json"
_NO_RECORD = (
    "APM has no record of which APM install wrote it, so APM left it in place, "
    "and it may still run. If no APM install on this machine still needs it, "
    f"remove it from {_SETTINGS}."
)
_NO_MATCH = "does not match what"
_UNPROVEN = "no readable apm.lock.yaml proves which of them this installation wrote"
# v1.0.0 removes every APM-marked entry on a dropped harness with no lock or receipt
# check (lockfile.py:955 -> _hook_dropped_targets.py:56 -> _clean_apm_entries_from_json).
_V100_REMOVES_ALL = True
# A 0.12.0 user lockfile, as C3's real 0.12.0 install wrote it (files/wh/lock012.txt):
# lockfile_version 1, no manifest_targets.
_LOCK_012 = """lockfile_version: '1'
generated_at: '2026-12-23T12:38:51.874565+00:00'
apm_version: 0.12.0
dependencies:
- repo_url: {repo_url}
  host: {host}
  resolved_commit: {commit}
  resolved_ref: v1.0.0
  package_type: apm_package
  deployed_files:{files}
  content_hash: {content_hash}
"""


def _publish(world: World, kind: str) -> None:
    src = world.root / f"src-{_LEAF}"
    (src / ".apm" / "hooks").mkdir(parents=True)
    command = _INLINE
    if kind == "script":
        (src / "scripts").mkdir()
        (src / "scripts" / "hello.sh").write_text("#!/bin/sh\necho hello\n", encoding="ascii")
        (src / "scripts" / "hello.sh").chmod(0o755)
        command = "${CLAUDE_PLUGIN_ROOT}/scripts/hello.sh"
    hook = {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}]}
    (src / ".apm" / "hooks" / "session.json").write_text(
        json.dumps({"hooks": hook}), encoding="ascii"
    )
    (src / "apm.yml").write_text(f"name: {_LEAF}\nversion: 1.0.0\n", encoding="ascii")
    world.services.publish(_PACKAGE, src)


def _targets(world: World, targets: str, extra: str = "", ref: str | None = "v1.0.0") -> None:
    manifest = world.apm_home / "apm.yml"
    deps = f"dependencies:\n  apm:\n    - {_PACKAGE}#{ref}\n" if ref else ""
    manifest.write_text(
        f"name: user\nversion: 1.0.0\ntargets: [{targets}]\n{deps}{extra}", encoding="ascii"
    )


def _said(result) -> str:
    return f"rc={result.returncode}\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"


def _out(result) -> str:
    return " ".join((result.stdout + "\n" + result.stderr).split())


def _named(command: str, package: str = _LEAF, marked: bool = True) -> str:
    how = "marked" if marked else "recorded"
    return (
        f"Kept a hook entry in {_SETTINGS} {how} for {package} "
        f"(PreToolUse, matcher Bash: {command}): {_NO_RECORD}"
    )


def _entry(command: str, marker: str | None = _LEAF) -> dict:
    entry: dict = {"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}
    if marker is not None:
        entry["_apm_source"] = marker
    return entry


def _settings(world: World):
    return world.home / ".claude" / "settings.json"


def _commands(world: World) -> list[str]:
    path = _settings(world)
    data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    return [
        hook["command"]
        for entries in (data.get("hooks") or {}).values()
        for entry in entries
        for hook in entry.get("hooks", [])
    ]


def _state(world: World) -> tuple:
    """Bytes and mtime of the dropped config and its sidecar (absent: None)."""
    out = []
    for path in (_settings(world), world.home / ".claude" / "apm-hooks.json"):
        out.append((path.read_bytes(), path.stat().st_mtime_ns) if path.exists() else None)
    return tuple(out)


def _deploy(world: World, kind: str) -> str:
    """Install the package for Claude under this home; return the 0.12.0 command."""
    use_policy(world, "allow")
    _publish(world, kind)
    world.apm_home.mkdir(parents=True, exist_ok=True)
    _targets(world, "claude")
    installed = driver.run(world, ("install",), scope="user")
    assert installed.returncode == 0, _said(installed)
    return _SCRIPT if kind == "script" else _INLINE


def _earlier_release(world: World, entries: list[dict], lock: str = "keep") -> None:
    """Leave ~/.claude as an earlier release wrote it, with no receipt in this home:
    the user's setting and hook, then *entries* (inline-marked), no sidecar. *lock*:
    ``keep`` (lists claude), ``omit`` (lists codex only), ``no-targets``, ``empty``,
    ``012`` (a 0.12.0 lockfile), ``missing`` or ``unreadable``."""
    shutil.rmtree(world.apm_home / "deployment-receipts" / "config-files", ignore_errors=True)
    claude = world.home / ".claude"
    (claude / "apm-hooks.json").unlink(missing_ok=True)
    settings = {"theme": "dark", "hooks": {"PreToolUse": [_USER_HOOK, *entries]}}
    _settings(world).write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    path = world.apm_home / "apm.lock.yaml"
    text = path.read_text(encoding="utf-8")
    if lock == "omit":
        path.write_text(text.replace("- claude\n", "- codex\n", 1), encoding="utf-8")
    elif lock in ("no-targets", "empty"):
        new = "manifest_targets: []\n" if lock == "empty" else ""
        path.write_text(text.replace("manifest_targets:\n- claude\n", new, 1), encoding="utf-8")
    elif lock == "012":
        path.write_text(_lock_012(world, text), encoding="utf-8")
    elif lock == "missing":
        path.unlink()
    elif lock == "unreadable":
        path.write_text("dependencies: [\n", encoding="utf-8")


def _lock_012(world: World, text: str) -> str:
    import yaml

    from apm_cli.utils.content_hash import compute_package_hash

    dep = yaml.safe_load(text)["dependencies"][0]
    files = "".join(f"\n  - {f}" for f in dep.get("deployed_files") or []) or " []"
    return _LOCK_012.format(
        repo_url=dep["repo_url"],
        host=dep["host"],
        commit=dep["resolved_commit"],
        files=files,
        # A version-1 row records the legacy hash stream.
        content_hash=compute_package_hash(
            world.apm_home / "apm_modules" / ORG / _LEAF, framed=False
        ),
    )


def _install(world: World):
    result = driver.run(world, ("install",), scope="user")
    assert result.returncode == 0, _said(result)
    return result


# K1 and its opposite; gate (a) opened by a missing, empty or 0.12.0 targets list.
@pytest.mark.parametrize("lock", ["keep", "no-targets", "empty", "012"])
def test_a_dropped_harness_loses_the_proven_entry_and_names_the_rest(
    lifecycle_world: World, lock: str
) -> None:
    world = lifecycle_world
    command = _deploy(world, "inline")
    _earlier_release(world, [_entry(command), _entry(_EDITED)], lock=lock)
    _targets(world, "codex")

    first = _install(world)

    out = _out(first)
    assert _commands(world) == ["echo mine", _EDITED], _said(first)
    assert out.count(_EDITED) == 1, _said(first)
    assert _NO_MATCH in out, _said(first)
    assert out.count("Kept a hook entry in") == 1, _said(first)
    assert json.loads(_settings(world).read_text(encoding="utf-8"))["theme"] == "dark"
    assert _V100_REMOVES_ALL
    assert not (world.home / ".claude" / "apm-hooks.json").exists()
    state = _state(world)
    again = _install(world)
    assert _state(world) == state, _said(again)
    assert command not in _commands(world)


def test_a_lock_that_omits_the_harness_touches_nothing(lifecycle_world: World) -> None:
    world = lifecycle_world
    command = _deploy(world, "inline")
    others = [_entry("echo local", "_local"), _entry("echo long", _PACKAGE)]
    _earlier_release(world, [_entry(command), _entry(_EDITED), *others], lock="omit")
    _targets(world, "codex")
    before = _state(world)

    result = _install(world)

    assert _state(world) == before, _said(result)
    assert _settings(world).exists(), _said(result)
    assert "Kept a hook entry in" not in _out(result), _said(result)
    assert _UNPROVEN not in _out(result), _said(result)


# N4 / K3 / N5: the real 0.12.0 shapes, inline and script, an edited twin, a rerun.
@pytest.mark.parametrize("kind", ["inline", "script"])
def test_a_0_12_0_entry_is_removed_and_its_edited_twin_is_kept(
    lifecycle_world: World, kind: str
) -> None:
    world = lifecycle_world
    command = _deploy(world, kind)
    _earlier_release(world, [_entry(command), _entry(_EDITED)], lock="012")
    _targets(world, "codex")

    first = _install(world)

    assert _commands(world) == ["echo mine", _EDITED], _said(first)
    assert _settings(world).exists(), _said(first)
    assert _out(first).count("Kept a hook entry in") == 1, _said(first)
    assert _NO_MATCH in _out(first), _said(first)
    settled = _state(world)
    second = _install(world)
    assert _state(world) == settled, _said(second)
    assert _commands(world) == ["echo mine", _EDITED], _said(second)


# K23 under the 13:45 rule: a home with no lockfile removes nothing and names each once.
def test_with_no_lockfile_every_entry_is_kept_and_named_once(lifecycle_world: World) -> None:
    world = lifecycle_world
    command = _deploy(world, "inline")
    _earlier_release(world, [_entry(command), _entry(_EDITED)], lock="missing")
    _targets(world, "codex")
    before = _state(world)

    first = _install(world)

    out = _out(first)
    assert _state(world) == before, _said(first)
    assert out.count(_named(command)) == 1, _said(first)
    assert out.count(_named(_EDITED)) == 1, _said(first)
    assert out.count("Kept a hook entry in") == 2, _said(first)
    assert _V100_REMOVES_ALL
    assert (world.apm_home / "apm.lock.yaml").is_file()
    second = _install(world)
    assert "Kept a hook entry in" not in _out(second), _said(second)
    assert _state(world) == before, _said(second)


def test_with_no_lockfile_a_denied_package_is_named_once(lifecycle_world: World) -> None:
    world = lifecycle_world
    command = _deploy(world, "inline")
    denied = driver.run(world, ("deny", _PACKAGE), scope="user")
    assert denied.returncode == 0, _said(denied)
    _earlier_release(world, [_entry(command)], lock="missing")
    _targets(world, "codex")
    before = _state(world)

    result = _install(world)

    assert _state(world) == before, _said(result)
    assert _out(result).count(_named(command)) == 1, _said(result)
    assert _out(result).count("Kept a hook entry in") == 1, _said(result)


def test_an_unreadable_lockfile_names_the_file_once(lifecycle_world: World) -> None:
    world = lifecycle_world
    command = _deploy(world, "inline")
    _earlier_release(world, [_entry(command)], lock="unreadable")
    _targets(world, "codex")
    before = _state(world)

    result = driver.run(world, ("install",), scope="user")

    assert _state(world) == before, _said(result)
    assert _settings(world).exists(), _said(result)
    assert _out(result).count(_UNPROVEN) <= 1, _said(result)
    assert "Kept a hook entry in" not in _out(result), _said(result)


# K27: the Cursor deny + install row from a 0.12.0 start, Claude dropped.
def test_a_denied_0_12_0_package_leaves_at_most_one_copy(lifecycle_world: World) -> None:
    world = lifecycle_world
    command = _deploy(world, "script")
    denied = driver.run(world, ("deny", _PACKAGE), scope="user")
    assert denied.returncode == 0, _said(denied)
    _earlier_release(world, [_entry(command)], lock="012")
    cursor = world.home / ".cursor"
    cursor.mkdir(exist_ok=True)
    cursor_entry = {"type": "command", "command": command, "matcher": "Shell"}
    (cursor / "hooks.json").write_text(
        json.dumps({"hooks": {"preToolUse": [{**cursor_entry, "_apm_source": _LEAF}]}}),
        encoding="utf-8",
    )
    _targets(world, "cursor")

    copies = []
    for _ in range(3):
        result = _install(world)
        claude = _commands(world).count(command)
        on_cursor = (cursor / "hooks.json").read_text(encoding="utf-8").count(command)
        copies.append((claude, on_cursor))
        assert claude + on_cursor <= 1, (copies, _said(result))

    assert [claude for claude, _ in copies] == [0, 0, 0], copies


# c7 / N6: deny at -g fills the withheld memo; the lock omits Claude, so only gate (c) opens.
def test_deny_alone_opens_the_withheld_package(lifecycle_world: World) -> None:
    world = lifecycle_world
    command = _deploy(world, "inline")
    _earlier_release(world, [_entry(command), _entry(_EDITED)], lock="omit")
    _targets(world, "codex")
    denied = driver.run(world, ("deny", _PACKAGE), scope="user")
    assert denied.returncode == 0, _said(denied)

    result = _install(world)

    assert _commands(world) == ["echo mine", _EDITED], _said(result)
    assert "Traceback" not in result.stderr, _said(result)
    assert _out(result).count("Kept a hook entry in") == 1, _said(result)


def _home_b(world: World, deps: str) -> World:
    home_b = world.home / ".apm-b"
    home_b.mkdir()
    manifest = f"name: b\nversion: 1.0.0\ntargets: [codex]\n{deps}"
    (home_b / "apm.yml").write_text(manifest, encoding="ascii")
    return dataclasses.replace(world, apm_home=home_b, env={**world.env, "APM_HOME": str(home_b)})


# Two homes on one HOME: home B's first install (no lockfile yet) names A's entry once.
def test_a_second_home_names_the_first_homes_entry_once(lifecycle_world: World) -> None:
    world = lifecycle_world
    command = _deploy(world, "inline")
    _earlier_release(world, [_entry(command)], lock="keep")
    world_b = _home_b(world, f"dependencies:\n  apm:\n    - {_PACKAGE}#v1.0.0\n")
    before = _settings(world).read_bytes()

    first = driver.run(world_b, ("install",), scope="user")

    assert first.returncode == 0, _said(first)
    assert _out(first).count(_named(command)) == 1, _said(first)
    assert _out(first).count("Kept a hook entry in") == 1, _said(first)
    assert _settings(world).read_bytes() == before
    assert (world_b.apm_home / "apm.lock.yaml").is_file()
    second = driver.run(world_b, ("install",), scope="user")
    assert second.returncode == 0, _said(second)
    assert "Kept a hook entry in" not in _out(second), _said(second)
    assert _settings(world).read_bytes() == before


# Edge (a), accepted: a home that deploys nothing writes no lockfile, so it names again.
def test_a_home_that_deploys_nothing_names_on_each_run(lifecycle_world: World) -> None:
    world = lifecycle_world
    command = _deploy(world, "inline")
    _earlier_release(world, [_entry(command)], lock="keep")
    world_b = _home_b(world, "")
    before = _state(world)

    for _ in range(2):
        result = driver.run(world_b, ("install",), scope="user")
        assert result.returncode == 0, _said(result)
        assert _out(result).count(_named(command)) == 1, _said(result)
        assert _out(result).count("Kept a hook entry in") == 1, _said(result)
        assert _state(world) == before, _said(result)
        assert not (world_b.apm_home / "apm.lock.yaml").exists()


def _hooks(world: World) -> list[dict]:
    return json.loads(_settings(world).read_text(encoding="utf-8"))["hooks"]["PreToolUse"]


# L1 gate (b), K11, K14, K20, K21: one file holding one entry of each kind.
def test_one_file_names_each_kept_entry_exactly_once(lifecycle_world: World) -> None:
    world = lifecycle_world
    command = _deploy(world, "inline")
    kinds = {
        "proven": _entry(command),
        "edited": _entry(_EDITED),
        "long": _entry("echo long", _PACKAGE),
        "local": _entry("echo local", "_local"),
        "unknown": _entry("echo other", "acme/other"),
        "unknown-short": _entry("echo short", "other"),
        "root": _entry("echo root", "user"),
        "unmarked": _entry("echo plain", None),
    }
    _earlier_release(world, list(kinds.values()), lock="keep")
    _targets(world, "codex")

    result = _install(world)

    assert _settings(world).exists(), _said(result)
    out = _out(result)
    kept = [entry for name, entry in kinds.items() if name != "proven"]
    assert _hooks(world) == [_USER_HOOK, *kept], _said(result)
    removed = {command}
    v100 = {e["hooks"][0]["command"] for e in kinds.values() if "_apm_source" in e}
    print(f"removed={sorted(removed)} v1.0.0 removes={sorted(v100)}")
    assert removed <= v100
    assert out.count(_NO_MATCH) == 1 and out.count(_EDITED) == 1, _said(result)
    assert out.count(_named("echo long", _PACKAGE)) == 1, _said(result)
    assert out.count(_named("echo local", "local content")) == 1, _said(result)
    assert out.count(_named("echo root", "user")) == 1, _said(result)
    for silent in ("echo other", "echo short", "echo plain", command):
        assert f"matcher Bash: {silent})" not in out, (silent, _said(result))
    assert out.count("Kept a hook entry in") == 4, _said(result)


def _withdraw(world: World, how: str) -> None:
    """Drop the dependency from the manifest; *how* also breaks its installed copy."""
    folder = world.apm_home / "apm_modules" / ORG / _LEAF
    if how == "folder-gone":
        shutil.rmtree(folder)
    elif how == "render-broken":
        (folder / ".apm" / "hooks" / "session.json").write_text("{ broken", encoding="utf-8")
    _targets(world, "codex", ref=None)


# K13: an old version with the hook, the new version without it, the harness dropped.
def test_an_entry_the_new_version_no_longer_installs_is_kept_and_named(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    command = _deploy(world, "inline")
    world.services.publish_revision(
        _PACKAGE, {".apm/hooks/session.json": '{"hooks": {}}'}, tag="v2.0.0"
    )
    _earlier_release(world, [_entry(command)], lock="keep")
    _targets(world, "codex", ref="v2.0.0")
    before = _state(world)

    first = _install(world)

    out = _out(first)
    assert _settings(world).exists(), _said(first)
    print(f"ours: kept 1, named 1; v1.0.0 removes={_V100_REMOVES_ALL}")
    assert _state(world) == before, _said(first)
    assert out.count(_named(command)) == 1, _said(first)
    assert out.count("Kept a hook entry in") == 1, _said(first)
    assert _NO_MATCH not in out and "could not read" not in out, _said(first)
    second = _install(world)
    # STOP1 A: a rerun that integrates names it once more; the up-to-date no-op says nothing.
    again = 0 if "install state already up to date" in _out(second) else 1
    assert _out(second).count(_named(command)) == again, _said(second)
    assert _out(second).count("Kept a hook entry in") == again, _said(second)
    assert _state(world) == before, _said(second)


# K22: a withdrawn package's unedited entry is proven; an unreadable copy is named.
@pytest.mark.parametrize("how", ["withdrawn", "folder-gone", "render-broken"])
def test_a_withdrawn_package_on_a_dropped_harness(lifecycle_world: World, how: str) -> None:
    world = lifecycle_world
    command = _deploy(world, "inline")
    _earlier_release(world, [_entry(command), _entry(_EDITED)], lock="keep")
    _withdraw(world, how)

    result = _install(world)

    assert _settings(world).exists(), _said(result)
    out = _out(result)
    assert out.count(_EDITED) == 1, _said(result)
    assert out.count("Kept a hook entry in") == (1 if how == "withdrawn" else 2), _said(result)
    if how == "withdrawn":
        assert _commands(world) == ["echo mine", _EDITED], _said(result)
        assert _NO_MATCH in out, _said(result)
        # Run 1 left a receipt, so later runs take the shared clean (#7497), which
        # rewrites the sidecar with equal bytes (hook_integrator.py write_hook_sidecar,
        # pre-existing, listed for 1.0.2). Later runs compare bytes, not mtimes.
        settled = [None if s is None else s[0] for s in _state(world)]
        for rerun in (_install(world), _install(world)):
            said = _out(rerun)
            assert [None if s is None else s[0] for s in _state(world)] == settled, _said(rerun)
            assert said.count("Kept APM's hooks of p-hooknr in") == 1, _said(rerun)
            assert said.count("Kept a hook entry in") == 0, _said(rerun)
            assert _commands(world) == ["echo mine", _EDITED], _said(rerun)
    else:
        assert _commands(world) == ["echo mine", command, _EDITED], _said(result)
        assert out.count("could not read") == 2, _said(result)


# F1' condition: a receipt from an earlier run, rewritten by this run, still takes the
# shared clean, so the withdrawn package's unedited entry goes as it did before.
def test_an_earlier_runs_receipt_keeps_the_shared_clean(lifecycle_world: World) -> None:
    world = lifecycle_world
    command = _deploy(world, "inline")
    receipts = world.apm_home / "deployment-receipts" / "config-files"
    assert any(receipts.rglob("*")), "the first install writes a receipt"
    _withdraw(world, "withdrawn")

    result = _install(world)

    assert command not in _commands(world), _said(result)
    assert "Kept a hook entry in" not in _out(result), _said(result)


# K16: one removed and one kept, a rerun, then a deny; with one home and with two.
@pytest.mark.parametrize("homes", [1, 2])
def test_a_removal_a_rerun_and_a_deny(lifecycle_world: World, homes: int) -> None:
    world = lifecycle_world
    command = _deploy(world, "inline")
    _earlier_release(world, [_entry(command), _entry(_EDITED)], lock="keep")
    _targets(world, "codex")

    first = _install(world)

    assert _commands(world) == ["echo mine", _EDITED], _said(first)
    assert _out(first).count("Kept a hook entry in") == 1, _said(first)
    settled = _state(world)
    rerun = _install(world)
    # STOP1 A (accepted for 1.0.1): the lock still lists claude, so the rerun names
    # the kept entry again, once, and changes nothing.
    assert _out(rerun).count(_EDITED) == 1, _said(rerun)
    assert _out(rerun).count("Kept a hook entry in") == 1, _said(rerun)
    assert _state(world) == settled, _said(rerun)
    if homes == 2:
        world_b = _home_b(world, f"dependencies:\n  apm:\n    - {_PACKAGE}#v1.0.0\n")
        for count in (1, 0):
            b_run = driver.run(world_b, ("install",), scope="user")
            assert b_run.returncode == 0, _said(b_run)
            assert _out(b_run).count(_named(_EDITED)) == count, _said(b_run)
            assert _out(b_run).count("Kept a hook entry in") == count, _said(b_run)
            assert _state(world) == settled, _said(b_run)
    denied = driver.run(world, ("deny", _PACKAGE), scope="user")
    assert denied.returncode == 0, _said(denied)
    after = _install(world)
    assert _out(after).count(_EDITED) == 1, _said(after)
    assert _out(after).count("Kept a hook entry in") == 1, _said(after)
    assert _commands(world) == ["echo mine", _EDITED], _said(after)


# K8: entries recorded only in the sidecar; the removed one loses only its own record.
def test_a_removal_drops_only_its_own_sidecar_record(lifecycle_world: World) -> None:
    world = lifecycle_world
    command = _deploy(world, "inline")
    _earlier_release(world, [_entry(command, None), _entry(_EDITED, None)], lock="keep")
    sidecar = world.home / ".claude" / "apm-hooks.json"
    records = [_entry(command), _entry(_EDITED), _entry("echo gone", "acme/other")]
    sidecar.write_text(json.dumps({"PreToolUse": records}, indent=2) + "\n", encoding="utf-8")
    _targets(world, "codex")

    result = _install(world)

    assert _commands(world) == ["echo mine", _EDITED], _said(result)
    assert json.loads(sidecar.read_text(encoding="utf-8")) == {"PreToolUse": records[1:]}
    assert _out(result).count(_EDITED) == 1, _said(result)
    assert _out(result).count("Kept a hook entry in") == 1, _said(result)


# K9: a dry run names nothing and removes nothing.
def test_a_dry_run_changes_nothing(lifecycle_world: World) -> None:
    world = lifecycle_world
    command = _deploy(world, "inline")
    _earlier_release(world, [_entry(command), _entry(_EDITED)], lock="keep")
    _targets(world, "codex")
    before = _state(world)

    result = driver.run(world, ("install", "--dry-run"), scope="user")

    assert result.returncode == 0, _said(result)
    assert _state(world) == before, _said(result)
    assert "Kept a hook entry in" not in _out(result), _said(result)


# K24: the dropped config is a link. As the shared clean does (#5541), the link is
# followed and its target rewritten in place, never deleted. Law A counts a link
# target outside the harness folder as the user's file, so it is off for this cell.
def test_a_linked_config_is_not_rewritten(
    lifecycle_world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = lifecycle_world
    command = _deploy(world, "inline")
    _earlier_release(world, [_entry(command), _entry(_EDITED)], lock="keep")
    real = world.home / "real-settings.json"
    _settings(world).rename(real)
    _settings(world).symlink_to(real)
    _targets(world, "codex")
    before = json.loads(real.read_text(encoding="utf-8"))
    expected = {**before, "hooks": {"PreToolUse": [_USER_HOOK, _entry(_EDITED)]}}
    # No MCP config or personal receipt that A2-A9 would judge on the exempted run.
    assert not [p for p in law_a._MCP_HOME if (world.home / p).exists()]
    assert not (world.project / ".git" / "apm" / "harness-overlay.json").exists()

    # #5541: a user-scope link is followed and its target rewritten in place. Law A
    # cannot follow a link from a merged config to an off-root target, so it is off
    # for this one run; the asserts below carry what A1 would judge.
    with monkeypatch.context() as scoped:
        scoped.setenv(law_a.ENV, "0")
        result = driver.run(world, ("install",), scope="user")

    assert result.returncode == 0, _said(result)
    assert _settings(world).is_symlink(), _said(result)
    assert _settings(world).resolve() == real.resolve(), _said(result)
    assert json.loads(real.read_text(encoding="utf-8")) == expected, _said(result)
    assert _out(result).count(_EDITED) == 1, _said(result)
    settled = real.read_bytes()
    second = driver.run(world, ("install",), scope="user")
    assert second.returncode == 0, _said(second)
    assert real.read_bytes() == settled, _said(second)
    assert _settings(world).is_symlink(), _said(second)
    assert _settings(world).resolve() == real.resolve(), _said(second)


# K26: an unreadable dropped config is left as is and named once.
def test_an_unreadable_config_is_left_as_is(lifecycle_world: World) -> None:
    world = lifecycle_world
    _deploy(world, "inline")
    _earlier_release(world, [], lock="keep")
    _settings(world).write_text("{ not json", encoding="utf-8")
    _targets(world, "codex")

    result = driver.run(world, ("install",), scope="user")

    assert result.returncode == 0, _said(result)
    assert _settings(world).read_text(encoding="utf-8") == "{ not json"
    # The parse refusal is the one line (#5596); no second unreadable line follows it.
    assert _out(result).count("Refusing to change ~/.claude/settings.json") == 1, _said(result)
    assert "delete or fix the file manually" not in _out(result), _said(result)
    assert "Kept a hook entry in" not in _out(result), _said(result)
