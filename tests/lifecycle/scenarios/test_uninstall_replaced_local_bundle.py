"""``apm uninstall <path>`` of a local bundle another bundle replaced (#7243, #7261).

PROMISE: P-INV-I7 -- when bundle B, packed under the same name, replaced bundle A,
``apm uninstall <A>`` exits 1 and changes nothing, and says that the slot now
holds the bundle "installed from <B as typed at install>" with the command to
uninstall it; ``apm uninstall <B>`` behaves as on main (source: #7243 scope record
7884631909).
PROMISE: P-INV-I4 / I5 -- that uninstall never removes B's hooks, scripts or lock
rows, whether the hooks were installed with an approved content key or with none
(source: #7261 scope record 7884654541).
PROMISE: P-INV-I7 -- a record an older APM wrote (no source path) still decides:
a content key that differs refuses with the installed-name remedy, and with
nothing to compare the path is refused too, never resolved by name (source: QL
ruling 11:20 on #7261). A missing or unreadable keyless source refuses the same way.
PROMISE: P-INV-I5 -- a keyless install keeps its source only in the deployment
root's ``.apm-local/`` (HOME's under -g), never in ``apm_modules/``, and uninstall
drops it; the file goes once it is empty (source: QL ruling 11:30 on #7277).

CELL: OP=uninstall SRC=local-bundle SELECT=path GATE=parked|keyed|keyless
RECORD=rc|legacy POLICY=allow TGT=copilot.
"""

from __future__ import annotations

import dataclasses
import json
import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from apm_cli.bundle.local_bundle import detect_local_bundle
from apm_cli.security.executables import local_bundle_approval_key
from tests.lifecycle import driver
from tests.lifecycle.known import KnownFailure
from tests.lifecycle.world import use_policy
from tests.lifecycle.world.scopes import apm_home_outside_home

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.promise("P-INV-I7"),
    pytest.mark.skipif(os.name == "nt", reason="the twin bundles ship a POSIX hook script"),
]

_SLOT = "nb-inst"
_RECORD = Path("apm_modules") / ".local-bundle-pending.json"
_SOURCES = Path(".apm-local") / "local-bundle-sources.json"
_HOOKS = Path(".github") / "hooks"
_NO_HOOKS = (
    f"Local bundle '{_SLOT}' has no hooks deployed. 'apm uninstall' removes a "
    "local bundle's deployed hooks only; no changes were made."
)
_REMOVED = f"Removed hooks from local bundle '{_SLOT}'"


def _kept(root: Path) -> dict:
    """The one metadata workspace's kept sources under *root* (#7277: namespaced)."""
    spaces = json.loads((root / _SOURCES).read_text(encoding="utf-8"))["workspaces"]
    assert len(spaces) == 1, spaces
    return next(iter(spaces.values()))


def _name_step(source: str, scope: str = "project") -> str:
    """The one step a refusal for a replaced path prints: the installed name (#7277)."""
    command = "apm uninstall -g" if scope == "user" else "apm uninstall"
    return (
        f"Run '{command} {_SLOT}' to uninstall the bundle installed as '{_SLOT}' "
        f"(from {source}) instead."
    )


def _twin(
    world,
    label: str,
    *,
    target: str = "copilot",
    inline: bool = False,
    at: str | None = None,
    name: str = _SLOT,
    mcp: bool = False,
) -> Path:
    """Pack a hook-shipping bundle named *name* (nb-inst) whose content is *label*'s own.

    *inline* ships only hooks whose command is inline: no script, skill or other file.
    *at* repacks the bundle of that label in place: same path, *label*'s content.
    *mcp* ships one MCP server and a skill instead, and no hooks.
    """
    source = world.root / f"src-{at or label}"
    shutil.rmtree(source, ignore_errors=True)
    hooks = source / ".apm" / "hooks"
    (source if mcp else hooks).mkdir(parents=True)
    manifest = {
        "name": name,
        "version": "1.0.0",
        "description": "nb",
        "license": "MIT",
        "targets": [target],
        "dependencies": {"apm": []},
    }
    (source / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    if mcp:
        server = {"type": "stdio", "command": "npx", "args": ["y"]}
        (source / ".mcp.json").write_text(
            json.dumps({"mcpServers": {"nb-server": server}}), encoding="ascii"
        )
    else:
        hook = {"command": f"echo {label}" if inline else "./scripts/x.sh", "type": "command"}
        rules = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [hook]}]}}
        (hooks / "hooks.json").write_text(json.dumps(rules), encoding="ascii")
    if mcp:
        (source / ".apm" / "skills" / "s1").mkdir(parents=True)
        (source / ".apm" / "skills" / "s1" / "SKILL.md").write_text(
            f"---\nname: s1\ndescription: a skill\n---\nbody {label}\n", encoding="ascii"
        )
    elif not inline:
        (source / ".apm" / "skills" / "s1").mkdir(parents=True)
        (source / ".apm" / "skills" / "s1" / "SKILL.md").write_text(
            f"---\nname: s1\ndescription: a skill\n---\nbody {label}\n", encoding="ascii"
        )
        (hooks / "scripts").mkdir()
        script = hooks / "scripts" / "x.sh"
        script.write_text(f"#!/bin/sh\necho {label}\n", encoding="ascii")
        script.chmod(0o755)
    scratch = world.root / f"pack-home-{label}"
    env = {**world.env, "HOME": str(scratch), "USERPROFILE": str(scratch)}
    env.update(APM_HOME=str(scratch / ".apm"), APM_CACHE_DIR=str(scratch / "cache"))
    command = driver.driver_command("engine")
    for args in (("install", "--no-policy"), ("pack", "-o", "dist")):
        done = subprocess.run(
            [*command, *args],
            cwd=source,
            env=driver.driver_env(env, "engine"),
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
        assert done.returncode == 0, done.stdout + done.stderr
    shutil.rmtree(scratch, ignore_errors=True)
    return source / "dist" / f"{name}-1.0.0"


def _key(bundle: Path) -> str:
    info = detect_local_bundle(bundle)
    version = str(info.plugin_json.get("version") or "")
    return local_bundle_approval_key(info.package_id, version, info.source_dir, info.lockfile)


def _consumer(
    world, gate: str, *bundles: Path, scope: str = "project", target: str = "copilot"
) -> None:
    """*scope*'s apm.yml for *gate*: parked (nothing approved), keyed (every
    bundle's content key approved) or keyless (no executables policy). Under -g the
    gate is the user manifest's."""
    use_policy(world, "allow")
    manifest: dict = {"name": "consumer", "version": "1.0.0", "targets": [target]}
    if gate == "parked":
        manifest["executables"] = {"allow": {}}
    elif gate == "keyed":
        manifest["executables"] = {"allow": {_key(b): {"hooks": True} for b in bundles}}
    root = world.apm_home if scope == "user" else world.project
    (root / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")


def _typed(world, bundle: Path, scope: str = "project") -> str:
    """*bundle* as a user types it where *scope*'s commands run: a relative path."""
    return os.path.relpath(bundle, driver.command_cwd(world, scope))


def _run(world, *args: str, scope: str = "project", **faults):
    result = driver.run(world, list(args), scope=scope, **faults)
    return result, " ".join((result.stdout + result.stderr).split())


def _state(world) -> dict[str, bytes]:
    """Every byte uninstall could touch: the project and both homes."""
    found: dict[str, bytes] = {}
    for label, root in (("project", world.project), ("home", world.home)):
        for path in sorted(root.rglob("*")):
            if path.is_file() and not path.is_symlink() and ".git" not in path.parts:
                found[f"{label}:{path.relative_to(root).as_posix()}"] = path.read_bytes()
    return found


def _assert_lock_matches_disk(world) -> None:
    """I1: every file the lock records as a local deployment is on disk with its hash."""
    from apm_cli.utils.content_hash import compute_file_hash

    lock = yaml.safe_load((world.project / "apm.lock.yaml").read_text(encoding="utf-8"))
    for rel, digest in (lock.get("local_deployed_file_hashes") or {}).items():
        assert compute_file_hash(world.project / rel) == digest, rel


def _replaced(world, gate: str) -> tuple[str, str]:
    """Install A, then twin B into the same slot; return (A, B) as typed."""
    a, b = _twin(world, "a"), _twin(world, "b")
    _consumer(world, gate, a, b)
    typed_a, typed_b = _typed(world, a), _typed(world, b)
    for typed in (typed_a, typed_b):
        result, said = _run(world, "install", typed)
        assert result.returncode == 0, said
    return typed_a, typed_b


def _strip_sources(world, *, drop_keyless: bool, sources: str = "missing") -> None:
    """Rewrite the record as an older APM wrote it: no source path; a keyless
    install left no entry at all. The keyless sources file goes *missing* or is
    left *corrupt*."""
    path = world.project / _RECORD
    data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {"bundles": {}}
    bundles = {}
    for slug, entry in data["bundles"].items():
        kept = {k: v for k, v in entry.items() if k not in ("source", "source_typed")}
        if kept or not drop_keyless:
            bundles[slug] = kept
    if bundles:
        path.write_text(json.dumps({"bundles": bundles}, indent=2) + "\n", encoding="utf-8")
    else:
        path.unlink(missing_ok=True)
    kept_sources = world.project / _SOURCES
    if sources == "corrupt" and kept_sources.is_file():
        kept_sources.write_text("{not json\n", encoding="utf-8")
    else:
        kept_sources.unlink(missing_ok=True)


@pytest.mark.parametrize("gate", ["parked", "keyed", "keyless"])
def test_uninstall_of_a_replaced_path_names_the_bundle_installed_from_its_path(
    lifecycle_world, gate
):
    world = lifecycle_world
    typed_a, typed_b = _replaced(world, gate)
    hooks_present = gate != "parked"
    assert (world.project / _HOOKS).is_dir() == hooks_present
    before = _state(world)

    refused, said = _run(world, "uninstall", typed_a)

    assert refused.returncode == 1, said
    source_b = os.path.realpath(world.project / typed_b)
    assert (
        f"'{typed_a}' is no longer installed: local bundle '{_SLOT}' now holds the bundle "
        f"installed from {typed_b}; no changes were made. {_name_step(source_b)}" in said
    ), said
    assert _state(world) == before  # B's hooks, scripts, lock rows and record (I4, I5, I7)
    _assert_lock_matches_disk(world)
    # The printed step, run as printed: it uninstalls B by its installed name, as main
    # does; a parked B has no hooks to remove and says so, changing nothing.
    hinted, hinted_said = _run(world, *shlex.split(_printed_step(said))[1:])
    if hooks_present:
        assert hinted.returncode == 0 and _REMOVED in hinted_said, hinted_said
        assert not (world.project / _HOOKS).exists()
    else:
        assert hinted.returncode == 1 and _NO_HOOKS in hinted_said, hinted_said
        assert _state(world) == before
    _assert_lock_matches_disk(world)


@pytest.mark.parametrize("record", ["rc", "legacy"])
def test_uninstall_of_the_installed_path_removes_its_hooks(lifecycle_world, record):
    """Control: the slot's own path, with this release's record or an older one
    whose content key matches, removes the hooks as main does."""
    world = lifecycle_world
    a = _twin(world, "a")
    _consumer(world, "keyed", a)
    typed_a = _typed(world, a)
    _run(world, "install", typed_a)
    if record == "legacy":
        _strip_sources(world, drop_keyless=True)

    removed, said = _run(world, "uninstall", typed_a)

    assert removed.returncode == 0 and _REMOVED in said, said
    assert not (world.project / _HOOKS).exists()
    _assert_lock_matches_disk(world)


def test_uninstall_by_name_is_unchanged(lifecycle_world):
    """Control: naming the slot uninstalls the bundle it holds, as on main."""
    world = lifecycle_world
    _replaced(world, "keyed")

    removed, said = _run(world, "uninstall", _SLOT)

    assert removed.returncode == 0 and _REMOVED in said, said
    assert not (world.project / _HOOKS).exists()
    _assert_lock_matches_disk(world)


_UNMATCHED = (
    f"cannot be matched to local bundle '{_SLOT}': its install recorded neither its "
    "source nor its content"
)


@pytest.mark.parametrize(
    ("gate", "sources", "reason"),
    [
        (
            "keyed",
            "missing",
            f"is no longer installed: local bundle '{_SLOT}' now holds a different bundle",
        ),
        ("keyless", "missing", _UNMATCHED),
        ("keyless", "corrupt", _UNMATCHED),
    ],
)
def test_an_older_record_refuses_a_replaced_path_by_the_installed_name(
    lifecycle_world, gate, sources, reason
):
    """A record with no source path: a different content key, or nothing to compare
    (the keyless sources file missing or unreadable), refuses and names the installed
    bundle, never guessing; the name hint then uninstalls the bundle the slot holds."""
    world = lifecycle_world
    typed_a, _typed_b = _replaced(world, gate)
    _strip_sources(world, drop_keyless=True, sources=sources)
    before = _state(world)

    refused, said = _run(world, "uninstall", typed_a)

    assert refused.returncode == 1, said
    assert (
        f"'{typed_a}' {reason}; no changes were made. Run 'apm uninstall {_SLOT}' to "
        f"uninstall the bundle installed as '{_SLOT}' instead." in said
    ), said
    assert _state(world) == before
    _assert_lock_matches_disk(world)
    # The printed hint, executed.
    removed, removed_said = _run(world, "uninstall", _SLOT)
    assert removed.returncode == 0 and _REMOVED in removed_said, removed_said
    assert not (world.project / _HOOKS).exists()
    _assert_lock_matches_disk(world)


def test_a_deny_by_path_of_an_older_record_still_matches_by_content_key(lifecycle_world):
    """A record with no source path (as 1.0.0 wrote it) still takes deny's content-key
    match: ``apm deny <B>`` exits 0 naming B's key and the next install retires B's
    hooks, while ``apm uninstall <A>`` keeps refusing through the key fallback."""
    world = lifecycle_world
    typed_a, typed_b = _replaced(world, "keyed")
    _strip_sources(world, drop_keyless=True)
    assert list((world.project / _HOOKS).rglob("*.json")), "B's hooks must be deployed"
    before = _state(world)

    refused, said = _run(world, "uninstall", typed_a)
    assert refused.returncode == 1 and "now holds a different bundle" in said, said
    assert _state(world) == before

    denied, denied_said = _run(world, "deny", typed_b)

    assert denied.returncode == 0, denied_said
    key_b = _key(world.project / typed_b)
    assert f"Denied {key_b}" in denied_said, denied_said
    retired, retired_said = _run(world, "install")
    assert retired.returncode == 0, retired_said
    assert not list((world.project / _HOOKS).rglob("*.json")), retired_said
    _assert_lock_matches_disk(world)


def test_a_keyless_install_records_its_source_and_leaves_the_approve_listing_alone(
    lifecycle_world,
):
    """A bundle installed with no executables policy records no key and writes no
    ``apm_modules/`` (#7294); its ``source`` (the resolved path) and ``source_typed``
    (as typed) go to the project's self-ignored ``.apm-local/`` for uninstall;
    ``apm approve --list`` reads the same with or without that entry."""
    world = lifecycle_world
    a = _twin(world, "a")
    _consumer(world, "keyless", a)
    typed_a = _typed(world, a)
    installed, said = _run(world, "install", typed_a)
    assert installed.returncode == 0, said

    assert not (world.project / "apm_modules").exists()
    assert (world.project / ".apm-local" / ".gitignore").read_bytes() == b"*\n"
    entry = _kept(world.project)[_SLOT]
    assert entry == {"source": os.path.realpath(a), "source_typed": typed_a}, entry
    listed, listed_said = _run(world, "approve", "--list")
    assert listed.returncode == 0, listed_said
    _strip_sources(world, drop_keyless=True)
    unlisted, unlisted_said = _run(world, "approve", "--list")
    assert (unlisted.returncode, unlisted_said) == (0, listed_said)


@pytest.mark.parametrize("scope", ["project", "user"])
def test_uninstall_drops_the_keyless_source_and_the_empty_file(lifecycle_world, scope):
    """Uninstalling a keyless bundle by its path removes its hooks and its kept
    source; the sources file goes once empty. Under -g both live in HOME's
    ``.apm-local/``; the project gets none."""
    world = lifecycle_world
    a = _twin(world, "a")
    _consumer(world, "keyless", a, scope=scope)
    typed_a = _typed(world, a, scope)
    root = world.home if scope == "user" else world.project
    installed, said = _run(world, "install", typed_a, scope=scope)
    assert installed.returncode == 0, said
    assert (root / _SOURCES).is_file(), said + " LISTING " + " ".join(sorted(_listing(root)))
    entry = _kept(root)[_SLOT]
    assert entry == {"source": os.path.realpath(a), "source_typed": typed_a}, entry
    if scope == "user":
        assert not (world.project / _SOURCES).exists()

    removed, removed_said = _run(world, "uninstall", typed_a, scope=scope)

    assert removed.returncode == 0 and _REMOVED in removed_said, removed_said
    assert not (root / _SOURCES).exists()
    assert (root / ".apm-local" / ".gitignore").read_bytes() == b"*\n"


@pytest.mark.parametrize("scope", ["project", "user"])
def test_a_hook_only_keyless_bundle_uninstalls_by_the_path_just_installed(lifecycle_world, scope):
    """A keyless bundle that ships only inline hooks merged into the claude settings
    deploys no file of its own, yet keeps its source: uninstalling the path just
    installed removes its hooks (as on main) and drops the source."""
    world = lifecycle_world
    a = _twin(world, "a", target="claude", inline=True)
    _consumer(world, "keyless", a, scope=scope, target="claude")
    typed_a = _typed(world, a, scope)
    root = world.home if scope == "user" else world.project
    installed, said = _run(world, "install", typed_a, scope=scope)
    assert installed.returncode == 0, said
    settings = root / ".claude" / "settings.json"
    assert "echo a" in settings.read_text(encoding="utf-8"), said
    assert (root / _SOURCES).is_file(), said + " LISTING " + " ".join(sorted(_listing(root)))

    removed, removed_said = _run(world, "uninstall", typed_a, scope=scope)

    assert removed.returncode == 0 and _REMOVED in removed_said, removed_said
    # APM created the file and the hooks were its only content, so it goes with them (as on main).
    assert not settings.exists(), removed_said
    assert not (root / _SOURCES).exists()
    assert (root / ".apm-local" / ".gitignore").read_bytes() == b"*\n"


def _listing(root: Path) -> list[str]:
    """Every file under *root*, relative: the failure message of a missing write."""
    return [p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()]


def _hook_files(root: Path) -> list[str]:
    """The slot's deployed hook files under *root*, as sorted relative paths."""
    found = (p for p in root.rglob(f"{_SLOT}*.json") if "hooks" in p.parent.parts)
    return sorted(p.relative_to(root).as_posix() for p in found)


def test_a_relative_path_from_another_directory_prints_a_step_that_works_there(
    lifecycle_world,
):
    """Under -g a bundle path is typed from wherever the user stands. B, typed from
    one directory, replaced A; ``apm uninstall -g <A>`` from a deeper directory
    refuses, and the step it prints names B by a path that works there: run as
    printed, it removes B's hooks and keeps A's source file."""
    world = lifecycle_world
    a, b = _twin(world, "a"), _twin(world, "b")
    _consumer(world, "keyless", a, b, scope="user")
    typed_b = _typed(world, b, "user")
    for bundle in (a, b):
        installed, said = _run(world, "install", _typed(world, bundle, "user"), scope="user")
        assert installed.returncode == 0, said
    assert _hook_files(world.home), said + " LISTING " + " ".join(sorted(_listing(world.home)))
    deeper = dataclasses.replace(world, user_cwd=world.user_cwd / "notes" / "today")
    deeper.user_cwd.mkdir(parents=True)
    assert not (deeper.user_cwd / typed_b).exists()
    typed_a = _typed(deeper, a, "user")
    before = _state(world)

    refused, said = _run(deeper, "uninstall", typed_a, scope="user")

    step = f"apm uninstall -g {_SLOT}"
    assert refused.returncode == 1, said
    assert (
        f"'{typed_a}' is no longer installed: local bundle '{_SLOT}' now holds the bundle "
        f"installed from {typed_b}; no changes were made. "
        f"{_name_step(os.path.realpath(b), 'user')}" in said
    ), said
    assert _state(world) == before
    # The printed step, run as printed from the same directory.
    hinted, hinted_said = _run(deeper, *shlex.split(step)[1:], scope="user")
    assert hinted.returncode == 0 and _REMOVED in hinted_said, hinted_said
    assert not _hook_files(world.home)
    assert a.is_dir() and b.is_dir()


def test_a_typed_path_that_now_names_another_bundle_prints_the_installed_source(
    lifecycle_world,
):
    """B was installed through a path that now names A. ``apm uninstall`` of that
    path refuses, and the step it prints names the source B was installed from, not
    the path as typed (which would refuse again): run as printed, it removes B's
    hooks and keeps the lock consistent."""
    world = lifecycle_world
    a, b = _twin(world, "a"), _twin(world, "b")
    _consumer(world, "keyed", a, b)
    current = world.root / "current"
    os.symlink(b, current)
    typed_current = _typed(world, current)
    for typed in (_typed(world, a), typed_current):
        installed, said = _run(world, "install", typed)
        assert installed.returncode == 0, said
    current.unlink()
    os.symlink(a, current)
    before = _state(world)

    refused, said = _run(world, "uninstall", typed_current)

    step = f"apm uninstall {_SLOT}"
    assert refused.returncode == 1, said
    assert (
        f"'{typed_current}' is no longer installed: local bundle '{_SLOT}' now holds the "
        f"bundle installed from {typed_current}; no changes were made. "
        f"{_name_step(os.path.realpath(b))}" in said
    ), said
    assert _state(world) == before
    # The printed step, run as printed.
    hinted, hinted_said = _run(world, *shlex.split(step)[1:])
    assert hinted.returncode == 0 and _REMOVED in hinted_said, hinted_said
    assert not (world.project / _HOOKS).exists()
    _assert_lock_matches_disk(world)


@pytest.mark.parametrize("gate", ["keyed", "keyless"])
def test_a_replaced_path_whose_installed_source_is_gone_names_it_in_the_name_step(
    lifecycle_world, gate
):
    """B's source is gone, so no path can name it: the refusal prints the installed
    name step and says it removes the bundle installed from B's source (kept in the
    record, or in ``.apm-local/`` when keyless). Run as printed, it removes B's hooks."""
    world = lifecycle_world
    typed_a, typed_b = _replaced(world, gate)
    source_b = os.path.realpath(world.project / typed_b)
    shutil.rmtree(source_b)
    before = _state(world)

    refused, said = _run(world, "uninstall", typed_a)

    assert refused.returncode == 1, said
    assert (
        f"'{typed_a}' is no longer installed: local bundle '{_SLOT}' now holds the bundle "
        f"installed from {typed_b}; no changes were made. Run 'apm uninstall {_SLOT}' to "
        f"uninstall the bundle installed as '{_SLOT}' (from {source_b}) instead." in said
    ), said
    assert _state(world) == before
    # The printed step, run as printed: it removes B, the bundle it names.
    removed, removed_said = _run(world, "uninstall", _SLOT)
    assert removed.returncode == 0 and _REMOVED in removed_said, removed_said
    assert not (world.project / _HOOKS).exists()
    _assert_lock_matches_disk(world)


def _approve(world, bundle: Path, scope: str = "project") -> None:
    """Add *bundle*'s content key to *scope*'s executables allow list."""
    root = world.apm_home if scope == "user" else world.project
    manifest = yaml.safe_load((root / "apm.yml").read_text(encoding="utf-8"))
    manifest["executables"]["allow"][_key(bundle)] = {"hooks": True}
    (root / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")


def _slot_files(root: Path, slug: str) -> dict[str, bytes]:
    """Slot *slug*'s deployed hook files under *root*, with their bytes."""
    found = (p for p in root.rglob(f"{slug}*.json") if "hooks" in p.parent.parts)
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in found}


@pytest.mark.parametrize(
    ("gate", "scope"), [("keyed", "project"), ("keyless", "project"), ("keyless", "user")]
)
def test_an_aliased_bundle_repacked_in_place_uninstalls_by_its_path(lifecycle_world, gate, scope):
    """A was installed as 'al' and B as nb-inst; A is then repacked in place, so its
    content no longer matches. ``apm uninstall <A>`` selects the slot recorded as
    installed from that path and removes al's hooks; B's stay byte for byte."""
    world = lifecycle_world
    a, b = _twin(world, "a"), _twin(world, "b")
    _consumer(world, gate, a, b, scope=scope)
    root = world.home if scope == "user" else world.project
    typed_a = _typed(world, a, scope)
    for args in (("install", typed_a, "--as", "al"), ("install", _typed(world, b, scope))):
        installed, said = _run(world, *args, scope=scope)
        assert installed.returncode == 0, said
    kept = _slot_files(root, _SLOT)
    assert kept and _slot_files(root, "al"), " ".join(sorted(_listing(root)))
    assert _twin(world, "a2", at="a") == a

    removed, said = _run(world, "uninstall", typed_a, scope=scope)

    assert removed.returncode == 0 and "Removed hooks from local bundle 'al'" in said, said
    assert not _slot_files(root, "al"), said
    assert _slot_files(root, _SLOT) == kept, said


@pytest.mark.parametrize("gate", ["keyed", "keyless"])
def test_a_replacing_source_that_now_holds_another_installed_bundle_prints_the_name_step(
    lifecycle_world, gate
):
    """B replaced A; B's source path then got bundle C, installed as 'cc'. The
    refusal for A must not print B's path (it now selects C): it prints the
    installed-name step, which, run as printed, removes B and keeps C."""
    world = lifecycle_world
    typed_a, typed_b = _replaced(world, gate)
    source_b = os.path.realpath(world.project / typed_b)
    c = _twin(world, "c", at="b")
    if gate == "keyed":
        _approve(world, c)
    installed, said = _run(world, "install", typed_b, "--as", "cc")
    assert installed.returncode == 0, said
    kept = _slot_files(world.project, "cc")
    assert kept and _slot_files(world.project, _SLOT), said
    before = _state(world)

    refused, said = _run(world, "uninstall", typed_a)

    assert refused.returncode == 1, said
    assert (
        f"'{typed_a}' is no longer installed: local bundle '{_SLOT}' now holds the bundle "
        f"installed from {typed_b}; no changes were made. Run 'apm uninstall {_SLOT}' to "
        f"uninstall the bundle installed as '{_SLOT}' (from {source_b}) instead." in said
    ), said
    assert _state(world) == before
    # The printed step, run as printed: it removes B, never C.
    removed, removed_said = _run(world, "uninstall", _SLOT)
    assert removed.returncode == 0 and _REMOVED in removed_said, removed_said
    assert not _slot_files(world.project, _SLOT)
    assert _slot_files(world.project, "cc") == kept
    _assert_lock_matches_disk(world)


def test_a_source_typed_with_a_leading_dash_prints_a_step_that_runs(lifecycle_world):
    """B was installed from a path typed '-b'. The refusal for A prints the installed
    name, never that option-like path: run as printed, it removes B's hooks."""
    world = lifecycle_world
    a, b = _twin(world, "a"), _twin(world, "b")
    _consumer(world, "keyed", a, b)
    shutil.copytree(b, world.project / "-b")
    typed_a = _typed(world, a)
    for args in (("install", typed_a), ("install", "--", "-b")):
        installed, said = _run(world, *args)
        assert installed.returncode == 0, said
    before = _state(world)

    refused, said = _run(world, "uninstall", typed_a)

    assert refused.returncode == 1, said
    assert (
        f"'{typed_a}' is no longer installed: local bundle '{_SLOT}' now holds the bundle "
        "installed from -b; no changes were made. "
        f"{_name_step(os.path.realpath(world.project / '-b'))}" in said
    ), said
    assert _state(world) == before
    # The printed step, run as printed: the name, never the option-like path.
    hinted, hinted_said = _run(world, *shlex.split(_printed_step(said))[1:])
    assert hinted.returncode == 0 and _REMOVED in hinted_said, hinted_said
    assert not (world.project / _HOOKS).exists()
    _assert_lock_matches_disk(world)


# The kept-source record cannot be replaced or removed; every other file can.
_SOURCES_WRITE_FAULT = (
    "import errno, os\n"
    "_unlink, _replace = os.unlink, os.replace\n"
    "def _hit(name):\n"
    "    return str(name).endswith('local-bundle-sources.json')\n"
    "def unlink(path, *args, **kwargs):\n"
    "    if _hit(path):\n"
    "        raise PermissionError(errno.EACCES, 'Permission denied', str(path))\n"
    "    return _unlink(path, *args, **kwargs)\n"
    "def replace(src, dst, *args, **kwargs):\n"
    "    if _hit(dst):\n"
    "        raise PermissionError(errno.EACCES, 'Permission denied', str(dst))\n"
    "    return _replace(src, dst, *args, **kwargs)\n"
    "os.unlink = os.remove = unlink\n"
    "os.replace = replace\n"
)


def _printed_step(said: str) -> str:
    """The one 'apm uninstall ...' step the output prints, as printed."""
    steps = [part.split("'", 1)[0] for part in said.split("run '")[1:]]
    steps += [part.split("'", 1)[0] for part in said.split("Run '")[1:]]
    assert len(steps) == 1 and steps[0].startswith("apm uninstall "), said
    return steps[0]


@pytest.mark.parametrize("fault", ["write", "rules"])
@pytest.mark.parametrize("scope", ["project", "user"])
def test_a_kept_source_that_cannot_be_dropped_stops_the_uninstall_and_the_retry_finishes(
    lifecycle_world, scope, fault
):
    """Uninstall of a keyless bundle cannot update its kept source: the file cannot
    be replaced (*write*), or its folder's ignore file holds rules APM did not write
    (*rules*). It exits 1 before removing anything and names that file where the
    user finds it (home-relative under -g); once fixed, the same command removes
    the hooks and drops only that bundle's source."""
    world = lifecycle_world
    a = _twin(world, "a")
    other = _twin(world, "o", inline=True, name="nb-other")
    _consumer(world, "keyless", a, other, scope=scope)
    typed_a = _typed(world, a, scope)
    root = world.home if scope == "user" else world.project
    for typed in (typed_a, _typed(world, other, scope)):
        installed, said = _run(world, "install", typed, scope=scope)
        assert installed.returncode == 0, said
    assert _slot_files(root, _SLOT), " ".join(sorted(_listing(root)))
    ignore = root / ".apm-local" / ".gitignore"
    faults: dict = {"preload": _SOURCES_WRITE_FAULT, "fault": True} if fault == "write" else {}
    if fault == "rules":
        ignore.write_text("*\n!notes.txt\n", encoding="utf-8")
    before = _state(world)

    failed, said = _run(world, "uninstall", typed_a, scope=scope, **faults)

    shown = f"~/{_SOURCES.as_posix()}" if scope == "user" else _SOURCES.as_posix()
    assert failed.returncode == 1, said
    assert (
        f"Local bundle hooks were not removed: {shown} could not be updated" in said
        and f"Fix that, then run '{'apm uninstall -g' if scope == 'user' else 'apm uninstall'} {_SLOT}' again."
        in said
    ), said
    assert _REMOVED not in said, said
    assert _state(world) == before, said
    if fault == "rules":
        ignore.write_text("*\n", encoding="utf-8")
    retried, retried_said = _run(world, "uninstall", typed_a, scope=scope)
    assert retried.returncode == 0 and _REMOVED in retried_said, retried_said
    assert not _slot_files(root, _SLOT), retried_said
    kept = _kept(root)
    assert set(kept) == {"nb-other"}, kept
    if scope == "project":
        _assert_lock_matches_disk(world)


@pytest.mark.parametrize("scope", ["project", "user"])
def test_the_last_kept_source_under_edited_ignore_rules_stops_the_uninstall(lifecycle_world, scope):
    """The one keyless bundle's uninstall would empty the kept-source record while its
    folder's ignore file holds rules APM did not write. It refuses as with two bundles:
    exit 1, nothing changed, and once the rules are APM's again the same command
    removes the hooks and the record (#7277 review)."""
    world = lifecycle_world
    a = _twin(world, "a")
    _consumer(world, "keyless", a, scope=scope)
    typed_a = _typed(world, a, scope)
    root = world.home if scope == "user" else world.project
    installed, said = _run(world, "install", typed_a, scope=scope)
    assert installed.returncode == 0, said
    assert set(_kept(root)) == {_SLOT}
    ignore = root / ".apm-local" / ".gitignore"
    ignore.write_text("*\n!notes.txt\n", encoding="utf-8")
    before = _state(world)

    failed, said = _run(world, "uninstall", typed_a, scope=scope)

    shown = f"~/{_SOURCES.as_posix()}" if scope == "user" else _SOURCES.as_posix()
    assert failed.returncode == 1, said
    assert f"Local bundle hooks were not removed: {shown} could not be updated" in said, said
    assert _REMOVED not in said, said
    assert _state(world) == before, said
    ignore.write_text("*\n", encoding="utf-8")
    retried, retried_said = _run(world, "uninstall", typed_a, scope=scope)
    assert retried.returncode == 0 and _REMOVED in retried_said, retried_said
    assert not _slot_files(root, _SLOT), retried_said
    assert not (root / _SOURCES).exists(), retried_said


def test_a_keyless_bundle_with_no_hooks_keeps_its_source_and_is_refused(lifecycle_world):
    """A keyless bundle that ships an MCP server and no hooks keeps its source, yet
    has no hooks to remove: by name and by path the uninstall exits 1 and changes
    nothing (as on main), and its source stays."""
    world = lifecycle_world
    m = _twin(world, "m", target="claude", mcp=True)
    _consumer(world, "keyless", m, target="claude")
    typed_m = _typed(world, m)
    installed, said = _run(world, "install", typed_m)
    assert installed.returncode == 0, said
    assert _SLOT in _kept(world.project)
    before = _state(world)

    by_name, name_said = _run(world, "uninstall", _SLOT)
    by_path, path_said = _run(world, "uninstall", typed_m)

    assert by_name.returncode == 1 and _REMOVED not in name_said, name_said
    # The local-bundle line (#7534): no hooks carry that name, so no step is printed.
    assert (
        f"{_SLOT} is not an APM dependency, and no local bundle with hooks has that name"
        in name_said
    ), name_said
    assert "apm uninstall" not in name_said, name_said
    assert "not installed" not in name_said, name_said  # a deployed bundle (#7534)
    assert "Run '" not in name_said, name_said  # no hooks, so no step
    assert by_path.returncode == 1 and _NO_HOOKS in path_said, path_said
    assert _state(world) == before


# The step renderer reads the platform as Windows; every other module is unchanged.
_WINDOWS_SHELL = (
    "import os, types\n"
    "import apm_cli.install.manifest_journal as journal\n"
    "class _Windows(types.ModuleType):\n"
    "    name = 'nt'\n"
    "    def __getattr__(self, attr):\n"
    "        return getattr(os, attr)\n"
    "journal.os = _Windows('os')\n"
)


def test_a_replacing_path_is_quoted_for_the_shell_that_runs_the_step(lifecycle_world):
    """B was installed from a path with a space. Under a Windows shell the refusal for A
    prints the installed name, which needs no quoting; run as printed, it removes B's
    hooks."""
    world = lifecycle_world
    a, b = _twin(world, "a"), _twin(world, "b")
    _consumer(world, "keyed", a, b)
    shutil.copytree(b, world.project / "b dir")
    typed_a = _typed(world, a)
    for args in (("install", typed_a), ("install", "b dir")):
        installed, said = _run(world, *args)
        assert installed.returncode == 0, said
    before = _state(world)

    refused, said = _run(world, "uninstall", typed_a, preload=_WINDOWS_SHELL)

    assert refused.returncode == 1, said
    assert _printed_step(said) == f"apm uninstall {_SLOT}", said
    assert _state(world) == before
    hinted, hinted_said = _run(world, *shlex.split(_printed_step(said))[1:])
    assert hinted.returncode == 0 and _REMOVED in hinted_said, hinted_said
    assert not _slot_files(world.project, _SLOT), hinted_said
    _assert_lock_matches_disk(world)


def _hook_only(world, scope: str = "project") -> tuple[str, Path, Path]:
    """A keyless bundle shipping only inline claude hooks; (typed, root, settings)."""
    a = _twin(world, "a", target="claude", inline=True)
    _consumer(world, "keyless", a, scope=scope, target="claude")
    root = world.home if scope == "user" else world.project
    return _typed(world, a, scope), root, root / ".claude" / "settings.json"


# Project scope only: ~/.apm-local also holds the deployment-root lock every command
# takes, so main already refuses any command when it is not a regular folder.
def test_a_hook_only_install_succeeds_when_local_state_cannot_keep_its_source(
    lifecycle_world,
):
    """Keeping a keyless source is best-effort (as on main, which keeps none): with a
    plain file where APM's local state folder goes, the install deploys the hooks,
    exits 0, leaves the file untouched and says once, with the by-name step, that a
    path uninstall cannot select the bundle; a path uninstall prints that same step,
    and the step, run as printed, removes the hooks (#7860 tracks the old-path case)."""
    world = lifecycle_world
    typed_a, root, settings = _hook_only(world)
    state = root / ".apm-local"
    state.write_text("user notes\n", encoding="utf-8")

    installed, said = _run(world, "install", typed_a)

    assert installed.returncode == 0, said
    assert "echo a" in settings.read_text(encoding="utf-8"), said
    assert state.read_text(encoding="utf-8") == "user notes\n", said
    named = (
        f"Could not record where local bundle '{_SLOT}' came from in .apm-local, so "
        "uninstalling it by its path will not work; uninstall it by name."
    )
    assert said.count(named) == 1, said
    step = _printed_step(said)
    assert step == f"apm uninstall {_SLOT}", said
    before = _state(world)
    refused, refused_said = _run(world, "uninstall", typed_a)
    assert refused.returncode == 1, refused_said
    assert _printed_step(refused_said) == step, refused_said
    assert _state(world) == before, refused_said
    removed, removed_said = _run(world, *shlex.split(step)[1:])
    assert removed.returncode == 0 and _REMOVED in removed_said, removed_said
    # APM created the file and the hooks were its only content, so it goes with them.
    assert not settings.exists(), removed_said
    assert state.read_text(encoding="utf-8") == "user notes\n", removed_said


# Project scope only, for the same deployment-root lock reason as the cell above.
def test_local_state_kept_outside_the_root_selects_nothing_and_by_name_uninstall_works(
    lifecycle_world,
):
    """After a keyless install, the local state folder is replaced by one that
    resolves to another folder holding a source record: a path uninstall selects
    nothing from it and prints the by-name step; the by-name uninstall, run as
    printed, removes the hooks and exits 0 (as on main), leaving that record alone."""
    world = lifecycle_world
    typed_a, root, settings = _hook_only(world)
    installed, said = _run(world, "install", typed_a)
    assert installed.returncode == 0, said
    state = root / ".apm-local"
    assert (root / _SOURCES).is_file(), said
    elsewhere = world.root / "state-elsewhere"
    state.rename(elsewhere)
    state.symlink_to(elsewhere, target_is_directory=True)
    record = (elsewhere / _SOURCES.name).read_bytes()
    before = _state(world)

    refused, refused_said = _run(world, "uninstall", typed_a)

    assert refused.returncode == 1, refused_said
    step = _printed_step(refused_said)
    assert step == f"apm uninstall {_SLOT}", refused_said
    assert _state(world) == before, refused_said
    removed, removed_said = _run(world, *shlex.split(step)[1:])
    assert removed.returncode == 0 and _REMOVED in removed_said, removed_said
    # APM created the file and the hooks were its only content, so it goes with them.
    assert not settings.exists(), removed_said
    assert (elsewhere / _SOURCES.name).read_bytes() == record, removed_said


def test_a_keyed_reinstall_over_a_keyless_slot_succeeds_when_local_state_is_read_only(
    lifecycle_world,
):
    """A keyless install keeps its source; the user then makes the local state folder
    read-only. Re-installing the same bundle under an approved content key replaces
    the keyless entry and exits 0 (as on main, which keeps no source): forgetting the
    old kept source is best-effort on install, and the keyed entry's source wins."""
    world = lifecycle_world
    a = _twin(world, "a")
    _consumer(world, "keyless", a)
    typed_a = _typed(world, a)
    installed, said = _run(world, "install", typed_a)
    assert installed.returncode == 0, said
    state = world.project / ".apm-local"
    assert (world.project / _SOURCES).is_file(), said
    _consumer(world, "keyed", a)
    state.chmod(0o500)
    try:
        rekeyed, rekeyed_said = _run(world, "install", typed_a)
    finally:
        state.chmod(0o700)

    assert rekeyed.returncode == 0, rekeyed_said
    assert _slot_files(world.project, _SLOT), rekeyed_said
    removed, removed_said = _run(world, "uninstall", typed_a)
    assert removed.returncode == 0 and _REMOVED in removed_said, removed_said
    assert not _slot_files(world.project, _SLOT), removed_said


def test_a_user_settings_file_keeps_its_own_keys_when_a_hook_only_bundle_uninstalls(
    lifecycle_world,
):
    """Control for the hook-only cell: a settings.json the user wrote before the
    install keeps its own keys after uninstall; only the bundle's hooks go."""
    world = lifecycle_world
    a = _twin(world, "a", target="claude", inline=True)
    _consumer(world, "keyless", a, target="claude")
    typed_a = _typed(world, a)
    settings = world.project / ".claude" / "settings.json"
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(json.dumps({"theme": "dark"}), encoding="utf-8")
    installed, said = _run(world, "install", typed_a)
    assert installed.returncode == 0, said
    assert "echo a" in settings.read_text(encoding="utf-8"), said

    removed, removed_said = _run(world, "uninstall", typed_a)

    assert removed.returncode == 0 and _REMOVED in removed_said, removed_said
    kept = json.loads(settings.read_text(encoding="utf-8"))
    assert kept.get("theme") == "dark", removed_said
    assert "echo a" not in settings.read_text(encoding="utf-8"), removed_said


def _follow(world, said: str):
    """Do what the output says, as printed: move each folder it names aside first,
    then run its one 'apm uninstall ...' step."""
    moves = re.search(r"[Rr]ename or move (\./[^ ,]+(?:, \./[^ ,]+)*), then", said)
    for spelled in moves.group(1).split(", ") if moves else ():
        folder = spelled[2:]
        if os.path.lexists(world.project / folder):
            shutil.move(str(world.project / folder), str(world.root / f"moved-{folder}"))
    return _run(world, *shlex.split(_printed_step(said))[1:])


@pytest.mark.parametrize("gate", ["keyed", "keyless"])
def test_the_printed_step_never_removes_a_bundle_a_same_named_folder_holds(lifecycle_world, gate):
    """B replaced A and B's source is gone, so the refusal for A names the slot. A folder
    ./nb-inst holds bundle C, installed as 'cc': a bare 'apm uninstall nb-inst' would
    select that path, not the name. Doing what the refusal says removes B, never C."""
    world = lifecycle_world
    typed_a, typed_b = _replaced(world, gate)
    shutil.rmtree(os.path.realpath(world.project / typed_b))
    c = _twin(world, "c")
    shutil.copytree(c, world.project / _SLOT)
    if gate == "keyed":
        _approve(world, world.project / _SLOT)
    installed, said = _run(world, "install", f"./{_SLOT}", "--as", "cc")
    assert installed.returncode == 0, said
    kept = _slot_files(world.project, "cc")
    assert kept and _slot_files(world.project, _SLOT), said
    before = _state(world)

    refused, said = _run(world, "uninstall", typed_a)

    assert refused.returncode == 1, said
    assert _state(world) == before
    done, done_said = _follow(world, said)
    assert _slot_files(world.project, "cc") == kept, done_said
    assert done.returncode == 0 and _REMOVED in done_said, done_said
    assert not _slot_files(world.project, _SLOT), done_said


def test_the_printed_step_never_names_a_declared_dependency(lifecycle_world):
    """B's source path is also declared in apm.yml: 'apm uninstall <that path>' would
    select the manifest entry, not the bundle. The refusal for A prints a step that
    removes B and leaves the declared dependency in apm.yml."""
    world = lifecycle_world
    typed_a, typed_b = _replaced(world, "keyed")
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"] = {"apm": [typed_b]}
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    declared = manifest.read_bytes()
    before = _state(world)

    refused, said = _run(world, "uninstall", typed_a)

    assert refused.returncode == 1, said
    assert _state(world) == before
    done, done_said = _follow(world, said)
    assert manifest.read_bytes() == declared, done_said
    assert done.returncode == 0 and _REMOVED in done_said, done_said
    assert not _slot_files(world.project, _SLOT), done_said


# The slot's hook files under .github/hooks cannot be removed; every other file can.
_HOOK_REMOVAL_FAULT = _SOURCES_WRITE_FAULT.replace(
    "return str(name).endswith('local-bundle-sources.json')",
    "return '/hooks/' + 'nb-inst' in str(name).replace(os.sep, '/')",
)
assert _HOOK_REMOVAL_FAULT != _SOURCES_WRITE_FAULT


def test_a_failed_hook_removal_keeps_the_source_so_the_path_retry_finishes(lifecycle_world):
    """A keyless bundle's uninstall drops its kept source, then cannot remove its hook
    file. It exits 1 and keeps that source, so once the fault is gone the same command
    by path finds the bundle and removes its hooks."""
    world = lifecycle_world
    a = _twin(world, "a")
    _consumer(world, "keyless", a)
    typed_a = _typed(world, a)
    installed, said = _run(world, "install", typed_a)
    assert installed.returncode == 0, said
    assert _slot_files(world.project, _SLOT), said

    failed, said = _run(world, "uninstall", typed_a, preload=_HOOK_REMOVAL_FAULT, fault=True)

    assert failed.returncode == 1, said
    sources = _kept(world.project)
    assert _SLOT in sources, said
    retried, retried_said = _run(world, "uninstall", typed_a)
    assert retried.returncode == 0 and _REMOVED in retried_said, retried_said
    assert not _slot_files(world.project, _SLOT), retried_said
    _assert_lock_matches_disk(world)


# The lockfile commit at the end of the command fails; every other file can be written.
_LOCK_COMMIT_FAULT = _SOURCES_WRITE_FAULT.replace(
    "return str(name).endswith('local-bundle-sources.json')",
    "return str(name).endswith('apm.lock.yaml')",
)
assert _LOCK_COMMIT_FAULT != _SOURCES_WRITE_FAULT


def _entries(world, slug: str) -> tuple[str, str | None]:
    """*slug*'s kept-source entry and pending-record entry, as canonical JSON."""
    record = world.project / _RECORD
    bundles = json.loads(record.read_text(encoding="utf-8"))["bundles"] if record.is_file() else {}
    entry = bundles.get(slug)
    return json.dumps(_kept(world.project)[slug], sort_keys=True), (
        None if entry is None else json.dumps(entry, sort_keys=True)
    )


def test_a_failed_lockfile_commit_keeps_every_kept_source_and_the_retry_finishes(
    lifecycle_world,
):
    """Two keyless bundles uninstall by path in one command and a third stays. The hooks
    go, then the lockfile commit fails: exit 1, no traceback, no removal claimed, both
    sources kept and the third bundle's entries unchanged. The same command by path then
    finishes and the lock matches disk (#7277 review)."""
    world = lifecycle_world
    a = _twin(world, "a")
    other = _twin(world, "o", inline=True, name="nb-other")
    third = _twin(world, "t", inline=True, name="nb-third")
    _consumer(world, "keyless", a, other, third)
    typed = (_typed(world, a), _typed(world, other))
    for path in (*typed, _typed(world, third)):
        installed, said = _run(world, "install", path)
        assert installed.returncode == 0, said
    assert set(_kept(world.project)) == {_SLOT, "nb-other", "nb-third"}
    third_before = (_entries(world, "nb-third"), _slot_files(world.project, "nb-third"))

    failed, said = _run(world, "uninstall", *typed, preload=_LOCK_COMMIT_FAULT, fault=True)

    assert failed.returncode == 1, said
    assert "Could not generate apm.lock.yaml" in said and "Traceback" not in said, said
    assert "Removed hooks from local bundle" not in said, said
    assert set(_kept(world.project)) == {_SLOT, "nb-other", "nb-third"}, said
    assert (_entries(world, "nb-third"), _slot_files(world.project, "nb-third")) == third_before
    retried, retried_said = _run(world, "uninstall", *typed)
    assert retried.returncode == 0, retried_said
    assert _REMOVED in retried_said, retried_said
    assert "Removed hooks from local bundle 'nb-other'" in retried_said, retried_said
    assert set(_kept(world.project)) == {"nb-third"}, retried_said
    assert (_entries(world, "nb-third"), _slot_files(world.project, "nb-third")) == third_before
    _assert_lock_matches_disk(world)


# The lockfile commit fails; after it, so does the kept-source record's restore.
_COMMIT_THEN_RESTORE_FAULT = _LOCK_COMMIT_FAULT.replace(
    "def _hit(name):\n    return str(name).endswith('apm.lock.yaml')\n",
    "_lock_failed = []\n"
    "def _hit(name):\n"
    "    if str(name).endswith('apm.lock.yaml'):\n"
    "        _lock_failed.append(name)\n"
    "        return True\n"
    "    return bool(_lock_failed) and str(name).endswith('local-bundle-sources.json')\n",
)
assert _COMMIT_THEN_RESTORE_FAULT != _LOCK_COMMIT_FAULT


@pytest.mark.parametrize("inline", [True, False], ids=["hook-only", "scripts"])
def test_a_failed_restore_after_a_failed_commit_names_the_sources_file_and_the_name_step(
    lifecycle_world, inline
):
    """As above, and restoring the forgotten sources fails too. The command exits 1 with
    no traceback and no removal claimed, names the kept-source file it could not update
    and prints the name step the unchanged lockfile still selects; the third bundle's
    entries are unchanged. Running that step as printed finishes, the lock matches disk
    and the audit passes (#7277 review)."""
    world = lifecycle_world
    a = _twin(world, "a")
    other = _twin(world, "o", inline=inline, name="nb-other")
    third = _twin(world, "t", inline=True, name="nb-third")
    _consumer(world, "keyless", a, other, third)
    typed = (_typed(world, a), _typed(world, other))
    for path in (*typed, _typed(world, third)):
        installed, said = _run(world, "install", path)
        assert installed.returncode == 0, said
    third_before = (_entries(world, "nb-third"), _slot_files(world.project, "nb-third"))

    failed, said = _run(world, "uninstall", *typed, preload=_COMMIT_THEN_RESTORE_FAULT, fault=True)

    assert failed.returncode == 1, said
    assert "Could not generate apm.lock.yaml" in said and "Traceback" not in said, said
    assert "Removed hooks from local bundle" not in said, said
    assert ".apm-local/local-bundle-sources.json could not be updated either" in said, said
    assert (_entries(world, "nb-third"), _slot_files(world.project, "nb-third")) == third_before
    step = _printed_step(said)
    assert step == f"apm uninstall {_SLOT} nb-other", said
    done, done_said = _run(world, *shlex.split(step)[1:])
    assert done.returncode == 0, done_said
    assert _REMOVED in done_said, done_said
    assert "Removed hooks from local bundle 'nb-other'" in done_said, done_said
    assert set(_kept(world.project)) == {"nb-third"}, done_said
    assert (_entries(world, "nb-third"), _slot_files(world.project, "nb-third")) == third_before
    _assert_lock_matches_disk(world)
    audited, audit_said = _run(world, "audit", "--ci")
    assert audited.returncode == 0, audit_said


def _declare_named_dependency(world) -> tuple[Path, dict[str, bytes]]:
    """Declare and install local package 'nb-inst' (the slot's name) beside the bundles;
    return apm.yml and the dependency's installed files, with their bytes."""
    dep = world.root / "deps" / _SLOT
    (dep / ".apm" / "skills" / "d1").mkdir(parents=True)
    (dep / "apm.yml").write_text(f"name: {_SLOT}\nversion: 1.0.0\n", encoding="ascii")
    (dep / ".apm" / "skills" / "d1" / "SKILL.md").write_text(
        "---\nname: d1\ndescription: dep skill\n---\nbody dep\n", encoding="ascii"
    )
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"] = {"apm": [os.path.relpath(dep, world.project)]}
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    installed, said = _run(world, "install")
    assert installed.returncode == 0, said
    copy = world.project / "apm_modules" / "_local" / _SLOT
    files = {p.relative_to(copy).as_posix(): p.read_bytes() for p in copy.rglob("*") if p.is_file()}
    assert files, said
    return manifest, files


@pytest.mark.parametrize("source", ["gone", "kept", "unparsed"])
def test_a_dependency_named_like_the_slot_is_never_removed_by_the_printed_text(
    lifecycle_world, source
):
    """apm.yml declares local package 'nb-inst' (the slot's bare name), its source kept
    or gone; or an entry whose literal text is 'nb-inst' that does not parse. The
    refusal for the replaced path A prints the installed-name step where uninstall's
    own name rule selects the slot, and none otherwise. Doing what it says removes only
    B's hooks; apm.yml, the dependency's lock entry and its files stay byte for byte."""
    world = lifecycle_world
    typed_a, typed_b = _replaced(world, "keyed")
    if source != "kept":
        shutil.rmtree(os.path.realpath(world.project / typed_b))
    if source == "unparsed":
        manifest = world.project / "apm.yml"
        data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
        data["dependencies"] = {"apm": [_SLOT]}
        manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    else:
        manifest, files = _declare_named_dependency(world)
        entry = _lock_entry(world, f"_local/{_SLOT}")
    declared = manifest.read_bytes()
    before = _state(world)

    refused, said = _run(world, "uninstall", typed_a)

    assert refused.returncode == 1, said
    assert _state(world) == before
    if source == "unparsed":
        assert "run '" not in said and "Run '" not in said, said
        # Uninstall by the bare name selects neither that entry nor the bundle.
        by_name, by_name_said = _run(world, "uninstall", _SLOT)
        assert by_name.returncode == 1, by_name_said
        # The local-bundle line (#7534), with no step that could select either one.
        assert f"{_SLOT} is not an APM dependency." in by_name_said, by_name_said
        assert "apm uninstall" not in by_name_said, by_name_said
        assert "not installed" not in by_name_said, by_name_said  # a deployed bundle (#7534)
        assert "run '" not in by_name_said and "Run '" not in by_name_said, by_name_said
        assert _state(world) == before, by_name_said
        return
    done, done_said = _follow(world, said)
    assert done.returncode == 0 and _REMOVED in done_said, done_said
    assert not _slot_files(world.project, _SLOT), done_said
    copy = world.project / "apm_modules" / "_local" / _SLOT
    assert manifest.read_bytes() == declared, done_said
    assert _lock_entry(world, f"_local/{_SLOT}") == entry, done_said
    assert {
        p.relative_to(copy).as_posix(): p.read_bytes() for p in copy.rglob("*") if p.is_file()
    } == files, done_said


def _lock_entry(world, key: str):
    """The lockfile's dependency entry for *key* (``_local/<name>``), as read."""
    lock = yaml.safe_load((world.project / "apm.lock.yaml").read_text(encoding="utf-8"))
    deps = lock.get("dependencies") or []
    found = [d for d in deps if isinstance(d, dict) and key in json.dumps(d)]
    assert found, sorted(lock)
    return found


def test_a_slot_installed_from_a_lock_key_spelling_never_removes_that_dependency(
    lifecycle_world,
):
    """Copilot on #7277: B was installed from a folder typed '_local/dep', and the lock
    maps that same token to the declared local dependency 'dep'. The refusal for A
    prints the installed-name step, never that path: run as printed, it removes only
    B's hooks; apm.yml, the dependency's lock entry and its files stay byte for byte."""
    world = lifecycle_world
    a, b = _twin(world, "a"), _twin(world, "b")
    _consumer(world, "keyed", a, b)
    dep = world.root / "deps" / "dep"
    (dep / ".apm" / "skills" / "d1").mkdir(parents=True)
    (dep / "apm.yml").write_text("name: dep\nversion: 1.0.0\n", encoding="ascii")
    (dep / ".apm" / "skills" / "d1" / "SKILL.md").write_text(
        "---\nname: d1\ndescription: dep skill\n---\nbody dep\n", encoding="ascii"
    )
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"] = {"apm": [os.path.relpath(dep, world.project)]}
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    shutil.copytree(b, world.project / "_local" / "dep")
    typed_a = _typed(world, a)
    for args in (("install",), ("install", typed_a), ("install", "_local/dep")):
        installed, said = _run(world, *args)
        assert installed.returncode == 0, said
    copy = world.project / "apm_modules" / "_local" / "dep"
    files = {p.relative_to(copy).as_posix(): p.read_bytes() for p in copy.rglob("*") if p.is_file()}
    assert files and _slot_files(world.project, _SLOT)
    declared, entry = manifest.read_bytes(), _lock_entry(world, "_local/dep")
    before = _state(world)

    refused, said = _run(world, "uninstall", typed_a)

    assert refused.returncode == 1, said
    assert _state(world) == before
    done, done_said = _follow(world, said)
    assert manifest.read_bytes() == declared, done_said
    assert _lock_entry(world, "_local/dep") == entry, done_said
    assert {
        p.relative_to(copy).as_posix(): p.read_bytes() for p in copy.rglob("*") if p.is_file()
    } == files, done_said
    assert done.returncode == 0 and _REMOVED in done_said, done_said
    assert not _slot_files(world.project, _SLOT), done_said


def _two_workspaces(world, shape: str):
    """Two metadata workspaces sharing one HOME (#7277): a project rooted at HOME and
    -g, or two APM_HOME stores. Returns ((world, scope), (world, scope))."""
    if shape == "home-project":
        # APM_HOME outside HOME: the project's .apm/ at HOME is then its own folder.
        at_home = dataclasses.replace(apm_home_outside_home(world), project=world.home)
        return (at_home, "project"), (at_home, "user")
    other = world.home / ".apm-b"
    other.mkdir()
    store_b = dataclasses.replace(world, apm_home=other, env={**world.env, "APM_HOME": str(other)})
    return (world, "user"), (store_b, "user")


def _workspace_sources(world) -> list[dict]:
    """Every namespace's kept sources in HOME's local state, sorted by source."""
    spaces = json.loads((world.home / _SOURCES).read_text(encoding="utf-8"))["workspaces"]
    return sorted(spaces.values(), key=lambda entries: json.dumps(entries, sort_keys=True))


def _tree(root: Path) -> dict[str, bytes]:
    """*root*'s files, less the config-file receipts: APM_HOME keeps those for every
    scope, so the first workspace's own receipt goes with its hooks."""
    return {
        rel: p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
        and not p.is_symlink()
        and not (rel := p.relative_to(root).as_posix()).startswith("deployment-receipts/")
    }


@pytest.mark.parametrize("shape", ["home-project", "two-apm-homes"])
def test_a_path_uninstall_selects_only_its_own_workspace_on_a_shared_home(lifecycle_world, shape):
    """Two workspaces on one HOME each install a keyless bundle named nb-inst from
    their own source (the second ships an MCP server, no hooks). Each keeps its
    source in its own namespace, so uninstalling the first by its path removes its
    hooks and leaves the second's record and metadata byte for byte; the second's
    path still selects the second bundle."""
    first, second = _two_workspaces(lifecycle_world, shape)
    a = _twin(first[0], "a")
    b = _twin(second[0], "b", target="claude", mcp=True)
    _consumer(*first[:1], "keyless", a, scope=first[1])
    _consumer(*second[:1], "keyless", b, scope=second[1], target="claude")
    typed_a, typed_b = _typed(*first[:1], a, first[1]), _typed(*second[:1], b, second[1])
    for (world, scope), typed in ((first, typed_a), (second, typed_b)):
        installed, said = _run(world, "install", typed, scope=scope)
        assert installed.returncode == 0, said
    home = first[0].home
    assert _slot_files(home, _SLOT), " ".join(sorted(_listing(home)))
    store_b = second[0].apm_home
    kept_b = _tree(store_b)

    removed, said = _run(first[0], "uninstall", typed_a, scope=first[1])

    assert removed.returncode == 0 and _REMOVED in said, said
    assert not _slot_files(home, _SLOT), said
    entry_b = {"source": os.path.realpath(b), "source_typed": typed_b}
    assert _workspace_sources(first[0]) == [{_SLOT: entry_b}], said
    assert _tree(store_b) == kept_b, said
    selected, said = _run(second[0], "uninstall", typed_b, scope=second[1])
    assert selected.returncode == 1 and _NO_HOOKS in said, said
    assert _workspace_sources(first[0]) == [{_SLOT: entry_b}], said


_SHARED_ROOT_HOOKS = KnownFailure(
    tracking="#7932",
    reason="uninstall by name also removes the same-named bundle hooks of another "
    "workspace that deploys to the same folder",
    match="the other workspace's hooks changed",
)


@pytest.mark.parametrize(
    "shape",
    [
        pytest.param("home-project", marks=_SHARED_ROOT_HOOKS.mark()),
        pytest.param("two-apm-homes", marks=_SHARED_ROOT_HOOKS.mark()),
    ],
)
def test_uninstall_by_name_keeps_another_workspaces_same_named_hooks(lifecycle_world, shape):
    """Two workspaces deploying to one HOME each install a bundle named nb-inst with
    hooks. Uninstalling it by name in the first workspace removes only that
    workspace's hooks; the other workspace's hook config stays byte for byte."""
    first, second = _two_workspaces(lifecycle_world, shape)
    a = _twin(first[0], "a")
    b = _twin(second[0], "b", target="claude", inline=True)
    _consumer(*first[:1], "keyless", a, scope=first[1])
    _consumer(*second[:1], "keyless", b, scope=second[1], target="claude")
    for (world, scope), bundle in ((first, a), (second, b)):
        installed, said = _run(world, "install", _typed(world, bundle, scope), scope=scope)
        assert installed.returncode == 0, said
    settings = first[0].home / ".claude" / "settings.json"
    before = settings.read_bytes()
    assert b"echo b" in before

    removed, said = _run(first[0], "uninstall", _SLOT, scope=first[1])

    assert removed.returncode == 0 and _REMOVED in said, said
    assert not _slot_files(first[0].home, _SLOT), said
    after = settings.read_bytes() if settings.exists() else None
    assert after == before, f"the other workspace's hooks changed: {said}"


# Project scope only, for the deployment-root lock reason above.
def test_the_unkept_source_step_moves_a_same_named_bundle_folder_aside_first(lifecycle_world):
    """A keyless bundle installed from ./nb-inst cannot keep its source (a plain file
    holds the local state's place). A bare 'apm uninstall nb-inst' would select that
    folder as a path, so the install says to move it first; doing what it says
    removes this slot's hooks and keeps another bundle's."""
    world = lifecycle_world
    state = world.project / ".apm-local"
    state.write_text("user notes\n", encoding="utf-8")
    c = _twin(world, "c", target="claude", inline=True)
    _consumer(world, "keyless", c, target="claude")
    installed, said = _run(world, "install", _typed(world, c), "--as", "cc")
    assert installed.returncode == 0, said
    settings = world.project / ".claude" / "settings.json"
    shutil.copytree(_twin(world, "a", target="claude", inline=True), world.project / _SLOT)

    installed, said = _run(world, "install", f"./{_SLOT}")

    assert installed.returncode == 0, said
    assert "echo a" in settings.read_text(encoding="utf-8"), said
    assert f"Rename or move ./{_SLOT}, then run 'apm uninstall {_SLOT}'" in said, said
    done, done_said = _follow(world, said)
    assert done.returncode == 0 and _REMOVED in done_said, done_said
    hooks = settings.read_text(encoding="utf-8")
    assert "echo a" not in hooks and "echo c" in hooks, done_said
    assert state.read_text(encoding="utf-8") == "user notes\n", done_said


def test_a_keyless_replace_that_cannot_update_the_kept_source_installs_nothing(lifecycle_world):
    """A keyless install kept A's source; the local state then holds another rule, so
    the record cannot be updated. Replacing the slot with B would leave A's source
    naming B's hooks, so the install refuses before writing anything; A's path
    uninstall then still selects A."""
    world = lifecycle_world
    a, b = _twin(world, "a"), _twin(world, "b")
    _consumer(world, "keyless", a, b)
    typed_a, typed_b = _typed(world, a), _typed(world, b)
    installed, said = _run(world, "install", typed_a)
    assert installed.returncode == 0, said
    ignore = world.project / ".apm-local" / ".gitignore"
    ignore.write_text("*\n!notes.md\n", encoding="utf-8")
    hooks_a = _slot_files(world.project, _SLOT)
    before = _state(world)

    refused, said = _run(world, "install", typed_b)

    assert refused.returncode == 1, said
    assert ".apm-local/local-bundle-sources.json cannot be updated" in said, said
    assert "no changes were made" in said, said
    assert _state(world) == before, said
    ignore.write_text("*\n", encoding="utf-8")
    removed, said = _run(world, "uninstall", typed_a)
    assert removed.returncode == 0 and _REMOVED in said, said
    assert hooks_a and not _slot_files(world.project, _SLOT), said


def _record(world) -> dict:
    """The pending record's bundles (keyed installs)."""
    return json.loads((world.project / _RECORD).read_text(encoding="utf-8"))["bundles"]


def _shadowed_slot(world, gate: str = "keyed") -> str:
    """Slot nb-inst installed from A's path; a folder ./nb-inst holds bundle C, installed
    as 'cc'. Returns A as typed."""
    a, c = _twin(world, "a"), _twin(world, "c")
    _consumer(world, gate, a, c)
    typed_a = _typed(world, a)
    installed, said = _run(world, "install", typed_a)
    assert installed.returncode == 0, said
    shutil.copytree(c, world.project / _SLOT)
    installed, said = _run(world, "install", f"./{_SLOT}", "--as", "cc")
    assert installed.returncode == 0, said
    assert _slot_files(world.project, _SLOT) and _slot_files(world.project, "cc"), said
    return typed_a


# The second write of the pending record (the one after the hooks are gone) fails.
_RECORD_DROP_FAULT = (
    "import errno, os\n"
    "_replace, _seen = os.replace, [0]\n"
    "def replace(src, dst, *args, **kwargs):\n"
    "    if str(dst).endswith('.local-bundle-pending.json'):\n"
    "        _seen[0] += 1\n"
    "        if _seen[0] == 2:\n"
    "            raise PermissionError(errno.EACCES, 'Permission denied', str(dst))\n"
    "    return _replace(src, dst, *args, **kwargs)\n"
    "os.replace = replace\n"
)


def test_a_record_finish_step_never_selects_a_same_named_folder(lifecycle_world):
    """The hooks of slot nb-inst are gone but its record cannot be updated, and a folder
    ./nb-inst holds another installed bundle. Doing what the output says finishes the
    record of nb-inst only; cc keeps its hooks and its record."""
    world = lifecycle_world
    typed_a = _shadowed_slot(world)
    kept = _slot_files(world.project, "cc")

    failed, said = _run(world, "uninstall", typed_a, preload=_RECORD_DROP_FAULT, fault=True)

    assert failed.returncode == 1, said
    assert not _slot_files(world.project, _SLOT), said
    assert f"rename or move ./{_SLOT}, then run 'apm uninstall {_SLOT}' again." in said, said
    entry_c = _record(world)["cc"]
    done, done_said = _follow(world, said)
    assert done.returncode == 0, done_said
    assert _SLOT not in _record(world), done_said
    assert _record(world)["cc"] == entry_c, done_said
    assert _slot_files(world.project, "cc") == kept, done_said


def test_an_unproven_hook_step_never_selects_a_same_named_folder(lifecycle_world):
    """Slot nb-inst's hook file was edited, so uninstall refuses and changes nothing;
    a folder ./nb-inst holds another installed bundle, so the bare name is no step.
    Restoring the file and running the same command again removes nb-inst's hooks
    only."""
    world = lifecycle_world
    typed_a = _shadowed_slot(world)
    kept = _slot_files(world.project, "cc")
    (rel, original), *_ = sorted(_slot_files(world.project, _SLOT).items())
    (world.project / rel).write_bytes(original + b"\n")
    before = _state(world)

    refused, said = _run(world, "uninstall", typed_a)

    assert refused.returncode == 1, said
    assert _state(world) == before, said
    assert "named above, then run the same command again." in said, said
    assert f"apm uninstall {_SLOT}'" not in said, said
    (world.project / rel).write_bytes(original)
    done, done_said = _run(world, "uninstall", typed_a)
    assert done.returncode == 0 and _REMOVED in done_said, done_said
    assert not _slot_files(world.project, _SLOT), done_said
    assert _slot_files(world.project, "cc") == kept, done_said


# The record write that notes nb-two as retiring fails; any other write goes through.
_SECOND_MARK_FAULT = (
    "import errno, json, os\n"
    "_replace = os.replace\n"
    "def replace(src, dst, *args, **kwargs):\n"
    "    if str(dst).endswith('.local-bundle-pending.json'):\n"
    "        with open(src, encoding='utf-8') as handle:\n"
    "            entry = json.load(handle)['bundles'].get('nb-two', {})\n"
    "        if 'retiring' in entry:\n"
    "            raise PermissionError(errno.EACCES, 'Permission denied', str(dst))\n"
    "    return _replace(src, dst, *args, **kwargs)\n"
    "os.replace = replace\n"
)


def test_a_failed_retiring_note_leaves_the_record_byte_for_byte(lifecycle_world):
    """Two keyed bundles uninstall together; the record cannot take the second one's
    retiring note. The uninstall exits 1 before removing anything, and the record,
    with every other file, stays byte for byte."""
    world = lifecycle_world
    a, b = _twin(world, "a"), _twin(world, "two", name="nb-two")
    _consumer(world, "keyed", a, b)
    for bundle in (a, b):
        installed, said = _run(world, "install", _typed(world, bundle))
        assert installed.returncode == 0, said
    record = (world.project / _RECORD).read_bytes()
    before = _state(world)

    failed, said = _run(world, "uninstall", _SLOT, "nb-two", preload=_SECOND_MARK_FAULT, fault=True)

    assert failed.returncode == 1 and "no hooks were removed" in said, said
    assert (world.project / _RECORD).read_bytes() == record, said
    assert _state(world) == before, said


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a FIFO")
def test_a_pending_record_that_is_not_a_file_refuses_without_waiting(lifecycle_world):
    """The pending record is a FIFO nothing writes to. Uninstall never waits on it: it
    exits 1 promptly, names the record and changes nothing."""
    world = lifecycle_world
    a = _twin(world, "a")
    _consumer(world, "keyed", a)
    installed, said = _run(world, "install", _typed(world, a))
    assert installed.returncode == 0, said
    record = world.project / _RECORD
    record.unlink()
    os.mkfifo(record)
    before = _state(world)

    refused, said = _run(world, "uninstall", _SLOT)

    assert refused.returncode == 1, said
    assert f"{_RECORD.as_posix()} (not a regular file)" in said, said
    assert "no changes were made" in said, said
    assert _state(world) == before, said


# The first sources write (forgetting) goes through; the second (restoring) and every
# pending record write fail.
_RESTORE_FAULT = (
    "import errno, os\n"
    "_replace, _seen = os.replace, [0]\n"
    "def replace(src, dst, *args, **kwargs):\n"
    "    name = str(dst)\n"
    "    if name.endswith('local-bundle-sources.json'):\n"
    "        _seen[0] += 1\n"
    "        if _seen[0] > 1:\n"
    "            raise PermissionError(errno.EACCES, 'Permission denied', name)\n"
    "    if name.endswith('.local-bundle-pending.json'):\n"
    "        raise PermissionError(errno.EACCES, 'Permission denied', name)\n"
    "    return _replace(src, dst, *args, **kwargs)\n"
    "os.replace = replace\n"
)


def test_a_failed_restore_prints_a_name_step_that_selects_only_those_bundles(lifecycle_world):
    """A keyed bundle (nb-p, by name) and a keyless one (nb-inst, by path) uninstall
    together: the keyless source is forgotten, the record cannot be updated, and restoring the source
    fails too, so the same path no longer selects nb-inst. A folder ./nb-inst holds a
    third bundle. Doing what the output says removes nb-p and nb-inst only."""
    world = lifecycle_world
    p = _twin(world, "p", name="nb-p")
    _consumer(world, "keyed", p)
    typed_p = _typed(world, p)
    installed, said = _run(world, "install", typed_p)
    assert installed.returncode == 0, said
    k, c = _twin(world, "k"), _twin(world, "c")
    manifest = world.project / "apm.yml"
    keyed = manifest.read_bytes()
    _consumer(world, "keyless", k, c)
    typed_k = _typed(world, k)
    for args in ((typed_k,), (str(c), "--as", "cc")):
        installed, said = _run(world, "install", *args)
        assert installed.returncode == 0, said
    shutil.copytree(c, world.project / _SLOT)
    manifest.write_bytes(keyed)
    kept = _slot_files(world.project, "cc")
    assert kept and _slot_files(world.project, "nb-p") and _slot_files(world.project, _SLOT)

    failed, said = _run(world, "uninstall", "nb-p", typed_k, preload=_RESTORE_FAULT, fault=True)

    assert failed.returncode == 1 and "no hooks were removed" in said, said
    assert f"rename or move ./{_SLOT}, then run 'apm uninstall nb-p {_SLOT}' again." in said
    done, done_said = _follow(world, said)
    assert done.returncode == 0, done_said
    assert not _slot_files(world.project, "nb-p") and not _slot_files(world.project, _SLOT)
    assert _slot_files(world.project, "cc") == kept, done_said


@pytest.mark.parametrize("gate", ["keyed", "keyless"])
def test_a_name_that_is_also_a_bundle_folder_of_another_slot_is_refused(lifecycle_world, gate):
    """Slot nb-inst is installed, and ./nb-inst holds another bundle installed as 'cc':
    'apm uninstall nb-inst' could mean either, so it exits 1 naming both and changes
    nothing. Doing what it says removes slot nb-inst only."""
    world = lifecycle_world
    _shadowed_slot(world, gate)
    kept = _slot_files(world.project, "cc")
    before = _state(world)

    refused, said = _run(world, "uninstall", _SLOT)

    assert refused.returncode == 1, said
    assert f"'{_SLOT}' names both the bundle at ./{_SLOT}, installed as 'cc'" in said, said
    assert _state(world) == before, said
    done, done_said = _follow(world, said)
    assert done.returncode == 0 and _REMOVED in done_said, done_said
    assert not _slot_files(world.project, _SLOT), done_said
    assert _slot_files(world.project, "cc") == kept, done_said


@pytest.mark.parametrize(("scope", "slot"), [("project", "-g"), ("user", "-g"), ("user", "--help")])
def test_a_name_step_for_an_option_like_slot_runs_as_printed(lifecycle_world, scope, slot):
    """A bundle installed with --as=-g (or --help) beside nb-other; its hook file was
    edited, so 'apm uninstall -- <slot>' refuses and names the step. The step ends the
    options with '--' after any -g: once the file is restored, running it as printed
    removes that slot's hooks only and the other scope keeps every byte (#7277 review)."""
    world = lifecycle_world
    a = _twin(world, "a")
    other = _twin(world, "o", inline=True, name="nb-other")
    _consumer(world, "keyless", a, other, scope=scope)
    root = world.home if scope == "user" else world.project
    for args in ((_typed(world, a, scope), f"--as={slot}"), (_typed(world, other, scope),)):
        installed, said = _run(world, "install", *args, scope=scope)
        assert installed.returncode == 0, said
    kept = _slot_files(root, "nb-other")
    (rel, original), *_ = sorted(_slot_files(root, slot).items())
    (root / rel).write_bytes(original + b"\n")
    before = _state(world)

    # The driver adds no -g once an argument is '-g': this command names its own scope.
    scoped = "apm uninstall -g" if scope == "user" else "apm uninstall"
    refused, said = _run(world, *shlex.split(scoped)[1:], "--", slot, scope=scope)

    assert refused.returncode == 1, said
    assert _state(world) == before, said
    step = _printed_step(said)
    assert step == f"{scoped} -- {slot}", said
    (root / rel).write_bytes(original)
    # The other scope's files; deployment receipts are keyed by deploy root, not scope.
    label = "project:" if scope == "user" else "home:"
    receipts = "home:.apm/deployment-receipts/"

    def outside() -> dict[str, bytes]:
        return {
            k: v
            for k, v in _state(world).items()
            if k.startswith(label) and not k.startswith(receipts)
        }

    other_scope = outside()
    done, done_said = _run(world, *shlex.split(step)[1:], scope=scope)
    assert done.returncode == 0, done_said
    assert f"Removed hooks from local bundle '{slot}'" in done_said, done_said
    assert not _slot_files(root, slot), done_said
    assert _slot_files(root, "nb-other") == kept, done_said
    assert outside() == other_scope, done_said


# The lockfile writability check fails while the second bundle's hooks retire.
_SECOND_RETIREMENT_FAULT = (
    "import errno, sys\n"
    "import apm_cli.deps.lockfile as lockfile\n"
    "_check = lockfile.ensure_lockfile_writable\n"
    "def _retiring(frame):\n"
    "    while frame is not None:\n"
    "        if frame.f_code.co_name == 'retire_bundle_hooks':\n"
    "            return frame.f_locals.get('slug')\n"
    "        frame = frame.f_back\n"
    "    return None\n"
    "def ensure_lockfile_writable(path):\n"
    "    if _retiring(sys._getframe(1)) == 'nb-other':\n"
    "        raise PermissionError(errno.EACCES, 'Permission denied', str(path))\n"
    "    return _check(path)\n"
    "lockfile.ensure_lockfile_writable = ensure_lockfile_writable\n"
)


def test_a_failed_retirement_keeps_the_unretired_source_and_the_printed_step_finishes(
    lifecycle_world,
):
    """Two keyless bundles uninstall by path in one command; the first one's hooks go,
    then the lockfile cannot be written as the second one's retire. Exit 1, no
    traceback, no removal claimed; the second one is untouched and its kept source
    kept again, the lock matches disk, and the step the output prints, run as
    printed, removes it; the audit then passes (#7277 review 5052892879)."""
    world = lifecycle_world
    a = _twin(world, "a")
    other = _twin(world, "o", name="nb-other")
    _consumer(world, "keyless", a, other)
    typed = (_typed(world, a), _typed(world, other))
    for path in typed:
        installed, said = _run(world, "install", path)
        assert installed.returncode == 0, said
    kept = _kept(world.project)
    assert set(kept) == {_SLOT, "nb-other"}, kept
    hooks_other = _slot_files(world.project, "nb-other")

    failed, said = _run(world, "uninstall", *typed, preload=_SECOND_RETIREMENT_FAULT, fault=True)

    assert failed.returncode == 1, said
    assert "Local bundle hooks were not all removed" in said and "Traceback" not in said, said
    assert "Removed hooks from local bundle" not in said, said
    # nb-inst is gone, its lockfile rows included; nb-other is as it was.
    assert not _slot_files(world.project, _SLOT), said
    assert _slot_files(world.project, "nb-other") == hooks_other, said
    _assert_lock_matches_disk(world)
    assert _kept(world.project) == {"nb-other": kept["nb-other"]}, said
    step = _printed_step(said)
    assert step == "apm uninstall nb-other", said
    done, done_said = _run(world, *shlex.split(step)[1:])
    assert done.returncode == 0, done_said
    assert "Removed hooks from local bundle 'nb-other'" in done_said, done_said
    assert not _slot_files(world.project, _SLOT) and not _slot_files(world.project, "nb-other")
    assert not (world.project / _SOURCES).exists(), done_said
    _assert_lock_matches_disk(world)
    audited, audit_said = _run(world, "audit", "--ci")
    assert audited.returncode == 0, audit_said


def test_an_identical_reinstall_writes_no_kept_source_and_never_warns(lifecycle_world):
    """A keyless bundle is installed again from the same path, as typed before, while
    the kept-source record cannot be written. Its entry already says exactly that, so
    nothing is written: exit 0, no unkept-source warning, the record unchanged, and the
    path uninstall still removes the hooks (#7277 review 5052892902)."""
    world = lifecycle_world
    a = _twin(world, "a")
    _consumer(world, "keyless", a)
    typed_a = _typed(world, a)
    installed, said = _run(world, "install", typed_a)
    assert installed.returncode == 0, said
    sources = (world.project / _SOURCES).read_bytes()

    again, said = _run(world, "install", typed_a, preload=_SOURCES_WRITE_FAULT, fault=True)

    assert again.returncode == 0, said
    assert "Could not record where local bundle" not in said, said
    assert (world.project / _SOURCES).read_bytes() == sources, said
    removed, removed_said = _run(world, "uninstall", typed_a)
    assert removed.returncode == 0 and _REMOVED in removed_said, removed_said
    assert not _slot_files(world.project, _SLOT), removed_said


def test_a_reinstall_typed_another_way_still_warns_when_its_source_cannot_be_kept(
    lifecycle_world,
):
    """Control: the same bundle typed as an absolute path changes the entry (its typed
    source), so the record must be written; when it cannot be, the install says so
    once with the by-name step, as before (#7277 review 5052892902 control)."""
    world = lifecycle_world
    a = _twin(world, "a")
    _consumer(world, "keyless", a)
    installed, said = _run(world, "install", _typed(world, a))
    assert installed.returncode == 0, said

    again, said = _run(world, "install", str(a), preload=_SOURCES_WRITE_FAULT, fault=True)

    assert again.returncode == 0, said
    named = f"Could not record where local bundle '{_SLOT}' came from in .apm-local"
    assert said.count(named) == 1, said


# Every file the local bundle's deploy writes is said on stderr.
_DEPLOY_WRITE_TRACE = (
    "import os as _os, sys as _sys\n"
    "_traced = _os.replace\n"
    "def _in_deploy(frame):\n"
    "    while frame is not None:\n"
    "        if frame.f_code.co_name == 'integrate_local_bundle':\n"
    "            return True\n"
    "        frame = frame.f_back\n"
    "    return False\n"
    "def _tracing(src, dst, *args, **kwargs):\n"
    "    if _in_deploy(_sys._getframe(1)):\n"
    "        _sys.stderr.write('DEPLOY-WRITE %s\\n' % (dst,))\n"
    "    return _traced(src, dst, *args, **kwargs)\n"
    "_os.replace = _tracing\n"
)


def test_a_keyless_replace_whose_kept_source_cannot_be_forgotten_installs_nothing(
    lifecycle_world,
):
    """Keyless B replaces A in A's slot, and A's kept source cannot be forgotten. The
    source record is written ahead of B's hooks, so the install refuses with nothing
    changed: exit 1, A's hooks byte-identical, B not deployed, and the path uninstall
    of A removes only A (#7277 review 5052970666)."""
    world = lifecycle_world
    a, b = _twin(world, "a"), _twin(world, "b")
    other = _twin(world, "o", inline=True, name="nb-other")
    _consumer(world, "keyless", a, b, other)
    typed_a, typed_b = _typed(world, a), _typed(world, b)
    for path in (typed_a, _typed(world, other)):
        installed, said = _run(world, "install", path)
        assert installed.returncode == 0, said
    hooks_a, hooks_other = _slot_files(world.project, _SLOT), _slot_files(world.project, "nb-other")
    before = _state(world)

    refused, said = _run(
        world, "install", typed_b, preload=_SOURCES_WRITE_FAULT + _DEPLOY_WRITE_TRACE, fault=True
    )

    assert refused.returncode == 1, said
    assert ".apm-local/local-bundle-sources.json cannot be updated" in said, said
    assert "no changes were made" in said, said
    # Written ahead: B's deploy never wrote a byte, not even one put back later.
    assert "DEPLOY-WRITE" not in said, said
    assert _state(world) == before, said
    removed, removed_said = _run(world, "uninstall", typed_a)
    assert removed.returncode == 0 and _REMOVED in removed_said, removed_said
    assert hooks_a and not _slot_files(world.project, _SLOT), removed_said
    assert _slot_files(world.project, "nb-other") == hooks_other, removed_said
    _assert_lock_matches_disk(world)


# The local bundle's deploy writes one file, then the second write fails.
_SECOND_DEPLOY_WRITE_FAULT = (
    "import errno, os, sys\n"
    "_replace, _seen = os.replace, [0]\n"
    "def _deploying(frame):\n"
    "    while frame is not None:\n"
    "        if frame.f_code.co_name == 'integrate_local_bundle':\n"
    "            return True\n"
    "        frame = frame.f_back\n"
    "    return False\n"
    "def replace(src, dst, *args, **kwargs):\n"
    "    if _deploying(sys._getframe(1)):\n"
    "        _seen[0] += 1\n"
    "        if _seen[0] == 2:\n"
    "            raise PermissionError(errno.EACCES, 'Permission denied', str(dst))\n"
    "    return _replace(src, dst, *args, **kwargs)\n"
    "os.replace = replace\n"
)


@pytest.mark.parametrize("scope", ["project", "user"])
def test_a_keyless_replace_whose_deploy_fails_keeps_the_replaced_source(lifecycle_world, scope):
    """Keyless B replaces A, the kept source of A is forgotten ahead, and B's deploy
    then fails: the deploy journal puts A's files back and the forget with them, so
    every byte is as before, and the path uninstall of A removes only A (#7277 review
    5052970666)."""
    world = lifecycle_world
    root = world.home if scope == "user" else world.project
    a, b = _twin(world, "a"), _twin(world, "b")
    other = _twin(world, "o", inline=True, name="nb-other")
    _consumer(world, "keyless", a, b, other, scope=scope)
    typed_a, typed_b = _typed(world, a, scope), _typed(world, b, scope)
    for path in (typed_a, _typed(world, other, scope)):
        installed, said = _run(world, "install", path, scope=scope)
        assert installed.returncode == 0, said
    hooks_other = _slot_files(root, "nb-other")
    assert _SLOT in _kept(root), said
    before = _state(world)

    failed, said = _run(
        world, "install", typed_b, scope=scope, preload=_SECOND_DEPLOY_WRITE_FAULT, fault=True
    )

    assert failed.returncode == 1 and "Permission denied" in said, said
    assert _state(world) == before, said
    removed, removed_said = _run(world, "uninstall", typed_a, scope=scope)
    assert removed.returncode == 0 and _REMOVED in removed_said, removed_said
    assert not _slot_files(root, _SLOT), removed_said
    assert _slot_files(root, "nb-other") == hooks_other, removed_said


# The install's lockfile cannot be written once its bundle deployed.
_AFTER_DEPLOY_FAULT = (
    "import errno, sys\n"
    "import apm_cli.deps.lockfile as lockfile\n"
    "_check = lockfile.ensure_lockfile_writable\n"
    "def _deployed(frame):\n"
    "    while frame is not None:\n"
    "        if frame.f_code.co_name == 'install_local_bundle':\n"
    "            return 'result' in frame.f_locals\n"
    "        frame = frame.f_back\n"
    "    return False\n"
    "def ensure_lockfile_writable(path):\n"
    "    if _deployed(sys._getframe(1)):\n"
    "        raise PermissionError(errno.EACCES, 'Permission denied', str(path))\n"
    "    return _check(path)\n"
    "lockfile.ensure_lockfile_writable = ensure_lockfile_writable\n"
)


def test_a_keyless_replace_put_back_after_deploy_keeps_the_replaced_source(lifecycle_world):
    """Keyless B replaces A and deploys, then its lockfile cannot be written: the
    install puts A's files back, so A's kept source, forgotten ahead, is kept again,
    and the path uninstall of A removes only A (#7277 review 5052970666)."""
    world = lifecycle_world
    a, b = _twin(world, "a"), _twin(world, "b")
    other = _twin(world, "o", inline=True, name="nb-other")
    _consumer(world, "keyless", a, b, other)
    typed_a, typed_b = _typed(world, a), _typed(world, b)
    for path in (typed_a, _typed(world, other)):
        installed, said = _run(world, "install", path)
        assert installed.returncode == 0, said
    hooks_other = _slot_files(world.project, "nb-other")
    before = _state(world)

    failed, said = _run(world, "install", typed_b, preload=_AFTER_DEPLOY_FAULT, fault=True)

    assert failed.returncode == 1, said
    assert "Deployed files restored to their previous state" in said, said
    assert _state(world) == before, said
    removed, removed_said = _run(world, "uninstall", typed_a)
    assert removed.returncode == 0 and _REMOVED in removed_said, removed_said
    assert not _slot_files(world.project, _SLOT), removed_said
    assert _slot_files(world.project, "nb-other") == hooks_other, removed_said


# The kept-sources write that would record B's source fails; any other write lands.
_KEEP_B_WRITE_FAULT = (
    "import errno, os\n"
    "_replace = os.replace\n"
    "def replace(src, dst, *args, **kwargs):\n"
    "    if str(dst).endswith('local-bundle-sources.json'):\n"
    "        with open(src, encoding='utf-8') as fh:\n"
    "            if 'src-b' in fh.read():\n"
    "                raise PermissionError(errno.EACCES, 'Permission denied', str(dst))\n"
    "    return _replace(src, dst, *args, **kwargs)\n"
    "os.replace = replace\n"
)


def test_a_keyless_replace_whose_source_keep_fails_never_lets_the_old_path_select_it(
    lifecycle_world,
):
    """#7860: keyless B replaces A; A's kept source is forgotten ahead of the deploy,
    and B's own source then cannot be kept. B installs and says so once. The path
    uninstall of A exits 1, names why and prints the name step, with B in place; that
    step, run as printed, removes B's hooks only, A's bundle and the other bundle
    untouched (#7277 review 5052970666)."""
    world = lifecycle_world
    a, b = _twin(world, "a"), _twin(world, "b")
    other = _twin(world, "o", inline=True, name="nb-other")
    _consumer(world, "keyless", a, b, other)
    typed_a, typed_b = _typed(world, a), _typed(world, b)
    for path in (typed_a, _typed(world, other)):
        installed, said = _run(world, "install", path)
        assert installed.returncode == 0, said
    hooks_other = _slot_files(world.project, "nb-other")
    bundle_a = _tree(a)

    replaced, said = _run(world, "install", typed_b, preload=_KEEP_B_WRITE_FAULT, fault=True)

    assert replaced.returncode == 0, said
    unkept = f"Could not record where local bundle '{_SLOT}' came from in .apm-local"
    assert said.count(unkept) == 1, said
    assert _SLOT not in _kept(world.project), said
    hooks_b = _slot_files(world.project, _SLOT)
    before = _state(world)
    refused, refused_said = _run(world, "uninstall", typed_a)
    assert refused.returncode == 1, refused_said
    assert _state(world) == before and _slot_files(world.project, _SLOT) == hooks_b
    step = _printed_step(refused_said)
    assert step == f"apm uninstall {_SLOT}", refused_said
    removed, removed_said = _run(world, *shlex.split(step)[1:])
    assert removed.returncode == 0 and _REMOVED in removed_said, removed_said
    assert not _slot_files(world.project, _SLOT), removed_said
    assert _slot_files(world.project, "nb-other") == hooks_other, removed_said
    assert _tree(a) == bundle_a, removed_said
    _assert_lock_matches_disk(world)


# As nb-inst's hooks start to retire (after every preflight), its deployed script is
# edited, so that retirement is held back; then nb-other's retirement fails.
_HELD_THEN_FAILED_RETIREMENT_FAULT = _SECOND_RETIREMENT_FAULT + (
    "from pathlib import Path\n"
    "import apm_cli.install.local_bundle_hook_trust as trust\n"
    "_retire = trust.retire_bundle_hooks\n"
    "def retire_bundle_hooks(root, targets, slug, **kwargs):\n"
    "    if slug == 'nb-inst':\n"
    "        for script in Path(root).rglob('x.sh'):\n"
    "            if 'nb-inst' in script.as_posix() and '.github' in script.parts:\n"
    "                script.write_text(script.read_text() + 'echo edited\\n')\n"
    "    return _retire(root, targets, slug, **kwargs)\n"
    "trust.retire_bundle_hooks = retire_bundle_hooks\n"
)


def test_a_held_retirement_before_a_failed_one_keeps_its_source_and_record(lifecycle_world):
    """Two keyless bundles uninstall by path in one command. The first one's script is
    edited after preflight, so its retirement is held and its hooks stay; then the
    second one's retirement fails. Exit 1: the held bundle keeps its hooks, its kept
    source and its record entry, so its path still selects it."""
    world = lifecycle_world
    a = _twin(world, "a")
    other = _twin(world, "o", name="nb-other")
    _consumer(world, "keyless", a, other)
    typed = (_typed(world, a), _typed(world, other))
    for path in typed:
        installed, said = _run(world, "install", path)
        assert installed.returncode == 0, said
    kept = _kept(world.project)
    record = _entries(world, _SLOT)
    hooks_a = _slot_files(world.project, _SLOT)

    failed, said = _run(
        world, "uninstall", *typed, preload=_HELD_THEN_FAILED_RETIREMENT_FAULT, fault=True
    )

    assert failed.returncode == 1 and "Traceback" not in said, said
    assert "Removed hooks from local bundle" not in said, said
    assert _slot_files(world.project, _SLOT) == hooks_a, said
    assert _kept(world.project).get(_SLOT) == kept[_SLOT], said
    assert _entries(world, _SLOT) == record, said
    # The path still selects the held bundle; its retry names the edited script.
    retried, retried_said = _run(world, "uninstall", typed[0])
    assert retried.returncode == 1 and "cannot be matched" not in retried_said, retried_said
    step = f"then run 'apm uninstall {_SLOT}' to remove the packages"
    assert retried_said.count(step) == 1, retried_said
    # Follow that step: restore the script, then uninstall by the printed name.
    for script in world.project.rglob("x.sh"):
        text = script.read_text()
        if text.endswith("echo edited\n"):
            script.write_text(text[: -len("echo edited\n")])
    done, done_said = _run(world, "uninstall", _SLOT)
    assert done.returncode == 0 and _REMOVED in done_said, done_said
    assert not _slot_files(world.project, _SLOT), done_said
    assert _SLOT not in _kept(world.project), done_said
    _assert_lock_matches_disk(world)


# Every read and every write of the kept-source file fails.
_SOURCES_UNREADABLE_FAULT = _SOURCES_WRITE_FAULT + (
    "import apm_cli.utils.path_security as path_security\n"
    "_read = path_security.read_regular_file\n"
    "def read_regular_file(path, *args, **kwargs):\n"
    "    if _hit(path):\n"
    "        raise PermissionError(errno.EACCES, 'Permission denied', str(path))\n"
    "    return _read(path, *args, **kwargs)\n"
    "path_security.read_regular_file = read_regular_file\n"
)


# The kept-source file turns unreadable once the forget starts, after every preflight.
_SOURCES_UNREADABLE_AT_FORGET_FAULT = (
    "import errno\n"
    "import apm_cli.utils.path_security as path_security\n"
    "import apm_cli.install.local_bundle_pending as pending\n"
    "_read, _late = path_security.read_regular_file, []\n"
    "def read_regular_file(path, *args, **kwargs):\n"
    "    if _late and str(path).endswith('local-bundle-sources.json'):\n"
    "        raise PermissionError(errno.EACCES, 'Permission denied', str(path))\n"
    "    return _read(path, *args, **kwargs)\n"
    "path_security.read_regular_file = read_regular_file\n"
    "_forget = pending.BundleRecordStage.forget_replaced_source\n"
    "def forget_replaced_source(self, *args, **kwargs):\n"
    "    _late.append(True)\n"
    "    return _forget(self, *args, **kwargs)\n"
    "pending.BundleRecordStage.forget_replaced_source = forget_replaced_source\n"
)


# The folder holding the kept-source file cannot be searched: even its status fails.
_SOURCES_FOLDER_UNREADABLE_FAULT = _SOURCES_UNREADABLE_FAULT + (
    "_lstat = os.lstat\n"
    "def lstat(path, *args, **kwargs):\n"
    "    if _hit(path):\n"
    "        raise PermissionError(errno.EACCES, 'Permission denied', str(path))\n"
    "    return _lstat(path, *args, **kwargs)\n"
    "os.lstat = lstat\n"
)


@pytest.mark.parametrize(
    "fault",
    [
        _SOURCES_UNREADABLE_FAULT,
        _SOURCES_UNREADABLE_AT_FORGET_FAULT,
        _SOURCES_FOLDER_UNREADABLE_FAULT,
    ],
    ids=["at-preflight", "at-forget", "folder"],
)
def test_a_keyless_replace_over_an_unreadable_source_record_never_lets_the_old_path_select_it(
    lifecycle_world, fault
):
    """Keyless A is installed and its source kept. Keyless B, packed under the same
    name, would replace it while the kept-source file can be neither read nor written:
    read as empty, A's source would outlive B's install and, once access returns, the
    path uninstall of A would remove B's hooks. B's install exits 1 naming that file,
    with nothing changed; once access returns, A's path removes A (#7860)."""
    world = lifecycle_world
    a, b = _twin(world, "a"), _twin(world, "b")
    _consumer(world, "keyless", a, b)
    typed_a, typed_b = _typed(world, a), _typed(world, b)
    installed, said = _run(world, "install", typed_a)
    assert installed.returncode == 0, said
    assert _SLOT in _kept(world.project), said
    before = _state(world)

    refused, said = _run(world, "install", typed_b, preload=fault, fault=True)

    assert refused.returncode == 1 and "Traceback" not in said, said
    unread = (
        f"Local bundle '{_SLOT}' was not installed: .apm-local/local-bundle-sources.json "
        "cannot be read (Permission denied)"
    )
    assert said.count(unread) == 1 and "no changes were made" in said, said
    assert _state(world) == before, said
    removed, removed_said = _run(world, "uninstall", typed_a)
    assert removed.returncode == 0 and _REMOVED in removed_said, removed_said
    assert not _slot_files(world.project, _SLOT), removed_said
    assert not any(world.project.rglob("x.sh")), removed_said


def test_a_keyless_replace_while_apm_local_is_linked_refuses_and_keeps_the_old_source(
    lifecycle_world,
):
    """Project-scope only (same ~/.apm-local deployment-root lock reason as above).

    Keyless A is installed and its source kept in .apm-local/local-bundle-sources.json.
    .apm-local is moved aside and replaced with a symlink to the moved folder. Installing
    keyless B into A's slot must refuse before any deploy write (exit 1, naming the
    linked path), leaving A's hooks, the symlink, and the moved-aside record untouched.
    Once .apm-local is restored, uninstalling A's path removes A cleanly (#8050).
    The non-linked control is test_uninstall_of_a_replaced_path_names_the_bundle_installed_from_its_path.
    """
    world = lifecycle_world
    a, b = _twin(world, "a"), _twin(world, "b")
    _consumer(world, "keyless", a, b)
    typed_a, typed_b = _typed(world, a), _typed(world, b)
    installed, said = _run(world, "install", typed_a)
    assert installed.returncode == 0, said
    assert _SLOT in _kept(world.project), said

    state = world.project / ".apm-local"
    aside = world.root / "apm-local-aside"
    shutil.move(str(state), str(aside))
    state.symlink_to(aside, target_is_directory=True)
    before = _state(world)
    aside_before = {
        path.relative_to(aside).as_posix(): path.read_bytes()
        for path in sorted(aside.rglob("*"))
        if path.is_file() and not path.is_symlink()
    }

    refused, said = _run(world, "install", typed_b, preload=_DEPLOY_WRITE_TRACE, fault=True)

    assert refused.returncode == 1 and "Traceback" not in said, said
    assert (refused.stdout + refused.stderr).isascii(), said
    unread = (
        f"Local bundle '{_SLOT}' was not installed: .apm-local/local-bundle-sources.json "
        "cannot be read (linked path)"
    )
    assert said.count(unread) == 1 and "no changes were made" in said, said
    assert "DEPLOY-WRITE" not in said, said
    assert state.is_symlink() and os.readlink(state) == str(aside), said
    assert _state(world) == before, said
    aside_after = {
        path.relative_to(aside).as_posix(): path.read_bytes()
        for path in sorted(aside.rglob("*"))
        if path.is_file() and not path.is_symlink()
    }
    assert aside_after == aside_before, said

    state.unlink()
    shutil.move(str(aside), str(state))
    removed, removed_said = _run(world, "uninstall", typed_a)
    assert removed.returncode == 0 and _REMOVED in removed_said, removed_said
    assert not _slot_files(world.project, _SLOT), removed_said
    assert not any(world.project.rglob("x.sh")), removed_said
    _assert_lock_matches_disk(world)


# A retirement fails, then the lockfile the command staged cannot be written.
_RETIREMENT_THEN_COMMIT_FAULT = _SECOND_RETIREMENT_FAULT + _LOCK_COMMIT_FAULT


def test_a_failed_retirement_then_a_failed_lockfile_commit_keeps_the_removed_bundles_source(
    lifecycle_world,
):
    """Two keyless bundles uninstall by path; the first one's hooks go, the second one's
    retirement fails, and then apm.lock.yaml cannot be written. Exit 1, no traceback:
    the first one keeps its kept source, since its lockfile rows never left; once the lockfile can be written, the same command finishes both and
    the lock matches disk (#7277)."""
    world = lifecycle_world
    a = _twin(world, "a")
    other = _twin(world, "o", name="nb-other")
    _consumer(world, "keyless", a, other)
    typed = (_typed(world, a), _typed(world, other))
    for path in typed:
        installed, said = _run(world, "install", path)
        assert installed.returncode == 0, said
    kept = _kept(world.project)
    assert set(kept) == {_SLOT, "nb-other"}, kept

    failed, said = _run(
        world, "uninstall", *typed, preload=_RETIREMENT_THEN_COMMIT_FAULT, fault=True
    )

    assert failed.returncode == 1 and "Traceback" not in said, said
    assert "Removed hooks from local bundle" not in said, said
    assert not _slot_files(world.project, _SLOT), said
    assert _kept(world.project) == kept, said
    step = _printed_step(said)
    assert step == f"apm uninstall {_SLOT} nb-other", said
    done, done_said = _run(world, *shlex.split(step)[1:])
    assert done.returncode == 0 and "Traceback" not in done_said, done_said
    assert not _slot_files(world.project, _SLOT) and not _slot_files(world.project, "nb-other")
    assert not (world.project / _SOURCES).exists(), done_said
    _assert_lock_matches_disk(world)
    again, again_said = _run(world, "install", "--frozen")
    assert again.returncode == 0, again_said


def test_a_failed_retirement_never_prints_a_retry_that_selects_the_removed_bundle_again(
    lifecycle_world,
):
    """Two keyless bundles uninstall by path; nb-inst's hooks go, then nb-other's
    retirement fails, and the folder ./nb-other holds another installed bundle, so the
    name 'nb-other' does not select it. The same command would now refuse nb-inst's
    path, so it is not the step: the printed one, run as printed, removes nb-other
    alone and the lock matches disk (#7277 review)."""
    world = lifecycle_world
    a = _twin(world, "a")
    other = _twin(world, "o", name="nb-other")
    c = _twin(world, "c", name="nb-other")
    _consumer(world, "keyless", a, other)
    typed = (_typed(world, a), _typed(world, other))
    for path in typed:
        installed, said = _run(world, "install", path)
        assert installed.returncode == 0, said
    shutil.copytree(c, world.project / "nb-other")
    installed, said = _run(world, "install", "./nb-other", "--as", "cc")
    assert installed.returncode == 0, said
    hooks_cc = _slot_files(world.project, "cc")

    failed, said = _run(world, "uninstall", *typed, preload=_SECOND_RETIREMENT_FAULT, fault=True)

    assert failed.returncode == 1 and "Traceback" not in said, said
    assert not _slot_files(world.project, _SLOT), said
    assert "the same command again" not in said, said
    assert "rename or move ./nb-other, then run 'apm uninstall nb-other' again" in said, said
    shutil.move(world.project / "nb-other", world.project / "moved")
    done, done_said = _run(world, *shlex.split(_printed_step(said))[1:])
    assert done.returncode == 0, done_said
    assert "Removed hooks from local bundle 'nb-other'" in done_said, done_said
    assert not _slot_files(world.project, "nb-other"), done_said
    assert _slot_files(world.project, "cc") == hooks_cc, done_said
    _assert_lock_matches_disk(world)


def test_a_path_whose_content_now_names_another_slot_than_its_source_is_refused(
    lifecycle_world,
):
    """A was installed as 'al' and B as nb-inst; A is then repacked in place with B's
    exact content. Its content names nb-inst, its recorded source names 'al': the path
    uninstall refuses, naming both, with nothing changed; the name step, run for 'al',
    removes al alone (#7277 review)."""
    world = lifecycle_world
    a, b = _twin(world, "a"), _twin(world, "b")
    _consumer(world, "keyed", a, b)
    typed_a = _typed(world, a)
    for args in (("install", typed_a, "--as", "al"), ("install", _typed(world, b))):
        installed, said = _run(world, *args)
        assert installed.returncode == 0, said
    hooks_b = _slot_files(world.project, _SLOT)
    assert _twin(world, "b", at="a") == a and _key(a) == _key(b)
    before = _state(world)

    refused, said = _run(world, "uninstall", typed_a)

    assert refused.returncode == 1 and "Traceback" not in said, said
    assert f"matches 2 installed local bundles (al, {_SLOT}); no changes were made" in said
    assert _state(world) == before, said
    done, done_said = _run(world, "uninstall", "al")
    assert done.returncode == 0 and "Removed hooks from local bundle 'al'" in done_said
    assert not _slot_files(world.project, "al"), done_said
    assert _slot_files(world.project, _SLOT) == hooks_b, done_said
    _assert_lock_matches_disk(world)
