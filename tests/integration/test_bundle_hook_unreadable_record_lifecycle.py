"""APMLifecycle: a bundle reinstall beside an unproven hook record runs one copy (#7320).

PROMISE: P-INV-I7 -- when the ``apm-hooks.json`` record beside a merged hook config is
unreadable (corrupt JSON), or missing while the config already holds entries without
APM's owner marker that run the bundle's deployed scripts, ``apm install`` of the
bundle's next version keeps those entries, as every unproven entry is kept, adds no
entry or script beside them, records none, and prints one ``[!]`` line naming the
config; removing the old entries and installing again converges, and a rerun changes
no bytes (source: record
https://github.com/microsoft/apm/issues/7320#issuecomment-7889873451).
CELL: OP=install SRC=local-bundle PRIM=hooks SCOPE=user (each merged hook target with
user-scope hooks, from KNOWN_TARGETS) and SCOPE=project (claude), record unreadable or
missing (twins). Controls: a readable record upgrades to one copy, and a first install
with no record and no earlier entry installs normally with no warning.
OWNER: integration/hook_merge_keeps.py ``withhold_beside_unproven_copy``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS
from apm_cli.integration.targets import KNOWN_TARGETS
from tests.integration._marketplace_pack_kit import MarketplacePackWorld, evidence, write
from tests.integration.test_local_bundle_hooks_lifecycle import (
    _allow,
    _hooked_package,
    _repack,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I7", "P-INV-I2"),
]

_WITHHELD = "were not added beside them"
# Targets whose own preflight reads the record strictly and refuses an unreadable one
# (integration/hook_cursor_preflight.py, run only for Cursor's native hooks).
_PREFLIGHT_READS_RECORD = frozenset({"cursor"})


def _user_merged_targets() -> list[str]:
    names = []
    for name in sorted(_MERGE_HOOK_TARGETS):
        profile = KNOWN_TARGETS[name].for_scope(user_scope=True)
        if profile is not None and profile.supports("hooks"):
            names.append(name)
    return names


def _scope_root(world: MarketplacePackWorld, user: bool) -> Path:
    return world.isolated.home if user else world.isolated.work_root / "consumer"


def _world(tmp_path: Path, apm_binary_path: Path, target: str, user: bool):
    """A packed v1 bundle and its v2 (a second matcher), both approved, *target* selected."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    producer = _hooked_package(world.isolated.work_root / "hookpkg", "hookpkg", "Bash", "hs")
    manifest = (producer / "apm.yml").read_text(encoding="utf-8")
    # The producer builds for *target* alone, before its first install: Cursor refuses
    # hooks beside a Claude import, and each extra merged target repeats its retire line.
    write(producer / "apm.yml", manifest.replace("[claude, copilot]", f"[{target}]"))
    hooks = producer / ".apm" / "hooks" / "hooks.json"
    v1, key1 = _repack(world, producer, tmp_path, "1.0.1", "#!/bin/sh\necho v1\n")
    write(hooks, hooks.read_text(encoding="utf-8").replace('"Bash"', '"Read"'))
    v2, key2 = _repack(world, producer, tmp_path, "2.0.0", "#!/bin/sh\necho v2\n")
    root = _scope_root(world, user)
    manifest_dir = root / ".apm" if user else root
    manifest_dir.mkdir(parents=True, exist_ok=True)
    write(manifest_dir / "apm.yml", f"name: consumer\nversion: 0.1.0\ntargets: [{target}]\n")
    _allow(manifest_dir, key1, key2)
    profile = KNOWN_TARGETS[target].for_scope(user_scope=user)
    (root / profile.root_dir).mkdir(parents=True, exist_ok=True)
    policy = write(
        world.isolated.root / "org-policy.yml",
        'name: org\nversion: "1.0"\nenforcement: block\ncompilation:\n  target:\n'
        f"    allow: [{target}]\n",
    )
    world.env["APM_POLICY_SOURCE"] = str(policy)
    config = root / profile.root_dir / _MERGE_HOOK_TARGETS[target].config_filename
    return world, root, config, v1, v2


def _install(world: MarketplacePackWorld, root: Path, bundle: Path, user: bool):
    args = ("install", "-g", str(bundle)) if user else ("install", str(bundle))
    return world.apm(root, *args, expect=None)


def _package_entries(config: Path) -> list[str]:
    """Each live hook entry in *config* that runs the bundle's script, as JSON text."""
    text = config.read_text(encoding="utf-8") if config.exists() else "{}"

    def walk(node: object, found: list[str]) -> None:
        if isinstance(node, dict):
            # A matcher group ({"hooks": [...]}) or a flat Cursor entry ({"command": ...}).
            entry = isinstance(node.get("hooks"), list) or isinstance(node.get("command"), str)
            if entry and "hookpkg" in json.dumps(node):
                found.append(json.dumps(node, sort_keys=True))
                return
            for value in node.values():
                walk(value, found)
        elif isinstance(node, list):
            for value in node:
                walk(value, found)

    found: list[str] = []
    walk(json.loads(text), found)
    return found


_CELLS = [*((name, True) for name in _user_merged_targets()), ("claude", False)]


def _scripts(config: Path) -> dict[str, bytes]:
    """The bundle's deployed hook script bytes under *config*'s root."""
    return {
        p.relative_to(config.parent).as_posix(): p.read_bytes()
        for p in sorted(config.parent.rglob("*.sh"))
        if "hookpkg" in p.as_posix()
    }


@pytest.mark.parametrize("record_state", ["unreadable", "missing"])
@pytest.mark.parametrize(
    ("target", "user"),
    _CELLS,
    ids=[f"{name}-{'user' if user else 'project'}" for name, user in _CELLS],
)
def test_an_unproven_record_keeps_one_copy_and_the_named_fix_converges(
    tmp_path: Path, apm_binary_path: Path, target: str, user: bool, record_state: str
) -> None:
    world, root, config, v1, v2 = _world(tmp_path, apm_binary_path, target, user)
    first = _install(world, root, v1, user)
    assert first.returncode == 0, evidence(first)
    assert len(_package_entries(config)) == 1, evidence(first)
    old, old_scripts = _package_entries(config), _scripts(config)
    assert old_scripts and all(b"echo v1" in data for data in old_scripts.values())
    record = config.parent / "apm-hooks.json"
    if record_state == "unreadable":
        record.write_text("{ not json", encoding="utf-8")
    else:
        record.unlink()

    upgraded = _install(world, root, v2, user)

    if record_state == "unreadable" and target in _PREFLIGHT_READS_RECORD:
        # This target's preflight refuses an unreadable record before any write (I7).
        # Its printed fix, remove the record and re-run, leads to the missing-record twin.
        assert upgraded.returncode == 1, evidence(upgraded)
        assert "Refusing to change" in upgraded.stderr, evidence(upgraded)
        assert "Fix or remove" in upgraded.stderr and record.name in upgraded.stderr
        assert _package_entries(config) == old and _scripts(config) == old_scripts
        assert record.read_text(encoding="utf-8") == "{ not json"
        record.unlink()
        record_state = "missing"
        upgraded = _install(world, root, v2, user)

    output = upgraded.stdout + upgraded.stderr
    assert upgraded.returncode == 0, evidence(upgraded)
    named = [line for line in output.splitlines() if _WITHHELD in line]
    assert len(named) == 1, evidence(upgraded)
    assert f"apm-hooks.json is {record_state}" in named[0], named
    assert config.name in named[0], named
    rerun = "apm install -g" if user else "apm install"
    assert f"run '{rerun}' again" in named[0], named
    assert _package_entries(config) == old, evidence(upgraded)  # one live copy, the kept one
    assert _scripts(config) == old_scripts, evidence(upgraded)  # no v2 script bytes either
    if record_state == "unreadable":  # nothing recorded for v2
        assert record.read_text(encoding="utf-8") == "{ not json"
    else:
        assert not record.exists()

    # The printed fix: remove the old entries, then install again.
    data = json.loads(config.read_text(encoding="utf-8"))
    _drop_package_entries(data)
    config.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    fixed = _install(world, root, v2, user)

    assert fixed.returncode == 0, evidence(fixed)
    assert _WITHHELD not in fixed.stdout + fixed.stderr, evidence(fixed)
    entries = _package_entries(config)
    assert len(entries) == 1 and entries != old, evidence(fixed)  # v2, exactly once
    assert all(b"echo v2" in data for data in _scripts(config).values()), evidence(fixed)
    assert "hookpkg" in record.read_text(encoding="utf-8"), evidence(fixed)  # record rewritten
    settled = (config.read_bytes(), record.read_bytes())
    again = _install(world, root, v2, user)
    assert again.returncode == 0, evidence(again)
    assert (config.read_bytes(), record.read_bytes()) == settled  # I2


def _drop_package_entries(node: object) -> None:
    if isinstance(node, dict):
        for key, value in list(node.items()):
            if isinstance(value, list):
                node[key] = [
                    item
                    for item in value
                    if not (isinstance(item, dict) and "hookpkg" in json.dumps(item))
                ]
            else:
                _drop_package_entries(value)
    elif isinstance(node, list):
        for value in node:
            _drop_package_entries(value)


def test_a_readable_record_upgrades_to_one_copy(tmp_path: Path, apm_binary_path: Path) -> None:
    """Control: a readable record retires v1 and installs v2 once, with no withheld line."""
    world, root, config, v1, v2 = _world(tmp_path, apm_binary_path, "gemini", True)
    assert _install(world, root, v1, True).returncode == 0
    old = _package_entries(config)

    upgraded = _install(world, root, v2, True)

    assert upgraded.returncode == 0, evidence(upgraded)
    assert _WITHHELD not in upgraded.stdout + upgraded.stderr, evidence(upgraded)
    entries = _package_entries(config)
    assert len(entries) == 1 and entries != old, evidence(upgraded)


def test_a_first_install_without_a_record_installs_normally(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control: no apm-hooks.json and no earlier entry of the package: a plain install."""
    world, root, config, _v1, v2 = _world(tmp_path, apm_binary_path, "gemini", True)
    assert not (config.parent / "apm-hooks.json").exists()

    installed = _install(world, root, v2, True)

    assert installed.returncode == 0, evidence(installed)
    assert _WITHHELD not in installed.stdout + installed.stderr, evidence(installed)
    assert len(_package_entries(config)) == 1, evidence(installed)
    assert "hookpkg" in (config.parent / "apm-hooks.json").read_text(encoding="utf-8")
