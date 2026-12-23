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
ruling 11:20 on #7261).

CELL: OP=uninstall SRC=local-bundle SELECT=path GATE=parked|keyed|keyless
RECORD=rc|legacy POLICY=allow TGT=copilot.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from apm_cli.bundle.local_bundle import detect_local_bundle
from apm_cli.security.executables import local_bundle_approval_key
from tests.lifecycle import driver
from tests.lifecycle.world import use_policy

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.promise("P-INV-I7"),
    pytest.mark.skipif(os.name == "nt", reason="the twin bundles ship a POSIX hook script"),
]

_SLOT = "nb-inst"
_RECORD = Path("apm_modules") / ".local-bundle-pending.json"
_HOOKS = Path(".github") / "hooks"
_NO_HOOKS = (
    f"Local bundle '{_SLOT}' has no hooks deployed. 'apm uninstall' removes a "
    "local bundle's deployed hooks only; no changes were made."
)
_REMOVED = f"Removed hooks from local bundle '{_SLOT}'"


def _twin(world, label: str) -> Path:
    """Pack a hook-shipping bundle named nb-inst whose content is *label*'s own."""
    source = world.root / f"src-{label}"
    hooks = source / ".apm" / "hooks"
    (source / ".apm" / "skills" / "s1").mkdir(parents=True)
    (hooks / "scripts").mkdir(parents=True)
    manifest = {
        "name": _SLOT,
        "version": "1.0.0",
        "description": "nb",
        "license": "MIT",
        "targets": ["copilot"],
        "dependencies": {"apm": []},
    }
    (source / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    (source / ".apm" / "skills" / "s1" / "SKILL.md").write_text(
        f"---\nname: s1\ndescription: a skill\n---\nbody {label}\n", encoding="ascii"
    )
    hook = {"command": "./scripts/x.sh", "type": "command"}
    rules = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [hook]}]}}
    (hooks / "hooks.json").write_text(json.dumps(rules), encoding="ascii")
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
    return source / "dist" / f"{_SLOT}-1.0.0"


def _key(bundle: Path) -> str:
    info = detect_local_bundle(bundle)
    version = str(info.plugin_json.get("version") or "")
    return local_bundle_approval_key(info.package_id, version, info.source_dir, info.lockfile)


def _consumer(world, gate: str, *bundles: Path) -> None:
    """The project's apm.yml for *gate*: parked (nothing approved), keyed (every
    bundle's content key approved) or keyless (no executables policy)."""
    use_policy(world, "allow")
    manifest: dict = {"name": "consumer", "version": "1.0.0", "targets": ["copilot"]}
    if gate == "parked":
        manifest["executables"] = {"allow": {}}
    elif gate == "keyed":
        manifest["executables"] = {"allow": {_key(b): {"hooks": True} for b in bundles}}
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")


def _typed(world, bundle: Path) -> str:
    """*bundle* as a user types it from the project: a relative path."""
    return os.path.relpath(bundle, world.project)


def _run(world, *args: str):
    result = driver.run(world, list(args))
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


def _strip_sources(world, *, drop_keyless: bool) -> None:
    """Rewrite the record as an older APM wrote it: no source path; a keyless
    install left no entry at all."""
    path = world.project / _RECORD
    data = json.loads(path.read_text(encoding="utf-8"))
    bundles = {}
    for slug, entry in data["bundles"].items():
        kept = {k: v for k, v in entry.items() if k not in ("source", "source_typed")}
        if kept or not drop_keyless:
            bundles[slug] = kept
    if bundles:
        path.write_text(json.dumps({"bundles": bundles}, indent=2) + "\n", encoding="utf-8")
    else:
        path.unlink()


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
    assert (
        f"'{typed_a}' is no longer installed: local bundle '{_SLOT}' now holds the bundle "
        f"installed from {typed_b}; no changes were made. Run 'apm uninstall {typed_b}' "
        "to uninstall that bundle instead." in said
    ), said
    assert _state(world) == before  # B's hooks, scripts, lock rows and record (I4, I5, I7)
    _assert_lock_matches_disk(world)
    # The printed hint, executed: it uninstalls B exactly as main does.
    hinted, hinted_said = _run(world, "uninstall", typed_b)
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


@pytest.mark.parametrize(
    ("gate", "reason"),
    [
        ("keyed", f"is no longer installed: local bundle '{_SLOT}' now holds a different bundle"),
        (
            "keyless",
            f"cannot be matched to local bundle '{_SLOT}': its install recorded neither its "
            "source nor its content",
        ),
    ],
)
def test_an_older_record_refuses_a_replaced_path_by_the_installed_name(
    lifecycle_world, gate, reason
):
    """A record with no source path: a different content key, or nothing to compare,
    refuses and names the installed bundle; the name hint then uninstalls it."""
    world = lifecycle_world
    typed_a, _typed_b = _replaced(world, gate)
    _strip_sources(world, drop_keyless=True)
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
    """A bundle installed with no executables policy records no key, yet its entry
    keeps ``source`` (the resolved path) and ``source_typed`` (as typed) for uninstall;
    ``apm approve --list`` reads the same with or without that entry."""
    world = lifecycle_world
    a = _twin(world, "a")
    _consumer(world, "keyless", a)
    typed_a = _typed(world, a)
    installed, said = _run(world, "install", typed_a)
    assert installed.returncode == 0, said

    entry = json.loads((world.project / _RECORD).read_text(encoding="utf-8"))["bundles"][_SLOT]
    assert "approval_key" not in entry, entry
    assert (entry["source"], entry["source_typed"]) == (os.path.realpath(a), typed_a), entry
    listed, listed_said = _run(world, "approve", "--list")
    assert listed.returncode == 0, listed_said
    _strip_sources(world, drop_keyless=True)
    unlisted, unlisted_said = _run(world, "approve", "--list")
    assert (unlisted.returncode, unlisted_said) == (0, listed_said)
