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
import re
import shlex
import shutil
from pathlib import Path

import pytest

from apm_cli.bundle.local_bundle import detect_local_bundle
from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS
from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.security.executables import local_bundle_approval_key
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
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


def _world(tmp_path: Path, apm_binary_path: Path, target: str, user: bool, mixed: bool = False):
    """A packed v1 bundle and its v2 (a second matcher), both approved, *target* selected.

    *mixed*: v1 has two matcher groups, and v2 keeps one unchanged and changes the other.
    """
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    producer = _hooked_package(world.isolated.work_root / "hookpkg", "hookpkg", "Bash", "hs")
    manifest = (producer / "apm.yml").read_text(encoding="utf-8")
    # The producer builds for *target* alone, before its first install: Cursor refuses
    # hooks beside a Claude import, and each extra merged target repeats its retire line.
    write(producer / "apm.yml", manifest.replace("[claude, copilot]", f"[{target}]"))
    hooks = producer / ".apm" / "hooks" / "hooks.json"
    if mixed:
        document = json.loads(hooks.read_text(encoding="utf-8"))
        groups = document["hooks"]["PreToolUse"]
        groups.append({**groups[0], "matcher": "Grep"})
        write(hooks, json.dumps(document))
    v1, key1 = _repack(world, producer, tmp_path, "1.0.1", "#!/bin/sh\necho v1\n")
    changed = '"Grep"' if mixed else '"Bash"'
    write(hooks, hooks.read_text(encoding="utf-8").replace(changed, '"Read"'))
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


def _run_printed(world: MarketplacePackWorld, root: Path, line: str):
    """Run the command the [!] line prints, exactly as printed (hints-executed rule)."""
    match = re.search(r"run '(.+)' again", line)
    assert match, line
    argv = shlex.split(match.group(1))
    assert argv[0] == "apm", line
    return argv, world.apm(root, *argv[1:], expect=None)


def _install(world: MarketplacePackWorld, root: Path, bundle: Path, user: bool):
    args = ("install", "-g", str(bundle)) if user else ("install", str(bundle))
    return world.apm(root, *args, expect=None)


def _package_entries(config: Path, name: str = "hookpkg") -> list[str]:
    """Each live hook entry in *config* that runs the bundle's script, as JSON text."""
    text = config.read_text(encoding="utf-8") if config.exists() else "{}"

    def walk(node: object, found: list[str]) -> None:
        if isinstance(node, dict):
            # A matcher group ({"hooks": [...]}) or a flat Cursor entry ({"command": ...}).
            entry = isinstance(node.get("hooks"), list) or isinstance(node.get("command"), str)
            if entry and name in json.dumps(node):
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
    # A bare `apm install` never reinstalls a local bundle: the fix names its path.
    rerun = ["apm", "install", *(["-g"] if user else []), str(v2)]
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
    printed, fixed = _run_printed(world, root, named[0])

    assert printed == rerun, named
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


def _drop_package_entries(node: object, name: str = "hookpkg") -> None:
    if isinstance(node, dict):
        for key, value in list(node.items()):
            if isinstance(value, list):
                node[key] = [
                    item
                    for item in value
                    if not (isinstance(item, dict) and name in json.dumps(item))
                ]
            else:
                _drop_package_entries(value, name)
    elif isinstance(node, list):
        for value in node:
            _drop_package_entries(value, name)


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


@pytest.mark.parametrize("target", _user_merged_targets())
def test_a_mixed_upgrade_beside_an_unproven_record_loses_no_entry(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """v1 has two entries; v2 keeps one unchanged and changes the other. With the
    record missing, the withheld upgrade keeps BOTH v1 entries byte for byte: no twin
    is adopted, and so dropped, before the decision (#7320 review)."""
    world, root, config, v1, v2 = _world(tmp_path, apm_binary_path, target, True, mixed=True)
    first = _install(world, root, v1, True)
    assert first.returncode == 0, evidence(first)
    assert len(_package_entries(config)) == 2, evidence(first)
    before = config.read_bytes()
    record = config.parent / "apm-hooks.json"
    record.unlink()

    upgraded = _install(world, root, v2, True)

    output = upgraded.stdout + upgraded.stderr
    assert upgraded.returncode == 0, evidence(upgraded)
    named = [line for line in output.splitlines() if _WITHHELD in line]
    assert len(named) == 1, evidence(upgraded)
    assert config.read_bytes() == before, evidence(upgraded)  # every v1 entry, unchanged
    assert not record.exists()
    data = json.loads(config.read_text(encoding="utf-8"))
    _drop_package_entries(data)
    config.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    _printed, fixed = _run_printed(world, root, named[0])
    assert fixed.returncode == 0, evidence(fixed)
    assert len(_package_entries(config)) == 2, evidence(fixed)  # v2's two entries


_SCHEMA_STRICT = [n for n in _user_merged_targets() if _MERGE_HOOK_TARGETS[n].schema_strict]


@pytest.mark.parametrize("target", _SCHEMA_STRICT)
def test_a_withheld_upgrade_writes_no_owner_marker_into_the_native_config(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """A readable record of a SIBLING bundle only: the withheld upgrade leaves the
    record's bytes alone and puts no ``_apm_source`` marker in the schema-strict config
    (#7320 review)."""
    world, root, config, v1, v2 = _world(tmp_path, apm_binary_path, target, True)
    sibling = _hooked_package(world.isolated.work_root / "sibpkg", "sibpkg", "Grep", "ss")
    manifest = (sibling / "apm.yml").read_text(encoding="utf-8")
    write(sibling / "apm.yml", manifest.replace("[claude, copilot]", f"[{target}]"))
    policy = world.env.pop("APM_POLICY_SOURCE")  # the producer builds as _world's does
    world.apm(sibling, "install", "--no-policy")
    world.apm(sibling, "pack", "-o", str(tmp_path / "sib"))
    world.env["APM_POLICY_SOURCE"] = policy
    sib_bundle = tmp_path / "sib" / "sibpkg-1.0.0"
    info = detect_local_bundle(sib_bundle)
    sib_key = local_bundle_approval_key(
        info.package_id, str(info.plugin_json.get("version") or ""), info.source_dir, info.lockfile
    )
    consumer = root / ".apm" / "apm.yml"
    manifest_doc = load_yaml(consumer)
    manifest_doc["executables"]["allow"][sib_key] = {"hooks": True}
    dump_yaml(manifest_doc, consumer)
    record = config.parent / "apm-hooks.json"
    assert _install(world, root, sib_bundle, True).returncode == 0
    sibling_only = record.read_bytes()
    first = _install(world, root, v1, True)
    assert first.returncode == 0, evidence(first)
    record.write_bytes(sibling_only)  # readable, and records the sibling alone

    upgraded = _install(world, root, v2, True)

    output = upgraded.stdout + upgraded.stderr
    assert upgraded.returncode == 0, evidence(upgraded)
    assert len([line for line in output.splitlines() if _WITHHELD in line]) == 1, output
    assert "_apm_source" not in config.read_text(encoding="utf-8"), evidence(upgraded)
    assert record.read_bytes() == sibling_only, evidence(upgraded)
    assert "sibpkg" in config.read_text(encoding="utf-8")


def test_an_aliased_bundles_printed_fix_keeps_its_alias(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A bundle installed ``--as custom`` whose upgrade is withheld: the printed fix
    repeats ``--as custom``, so running it verbatim keeps the slug, its hook paths and
    ownership, with exactly one live copy, and a rerun changes no byte (#7324 review)."""
    world, root, config, v1, v2 = _world(tmp_path, apm_binary_path, "claude", False)
    alias = "custom"
    first = world.apm(root, "install", str(v1), "--as", alias, expect=None)
    assert first.returncode == 0, evidence(first)
    old = _package_entries(config, alias)
    assert len(old) == 1, evidence(first)
    record = config.parent / "apm-hooks.json"
    record.unlink()

    upgraded = world.apm(root, "install", str(v2), "--as", alias, expect=None)

    assert upgraded.returncode == 0, evidence(upgraded)
    named = [ln for ln in (upgraded.stdout + upgraded.stderr).splitlines() if _WITHHELD in ln]
    assert len(named) == 1, evidence(upgraded)
    assert _package_entries(config, alias) == old, evidence(upgraded)
    data = json.loads(config.read_text(encoding="utf-8"))
    _drop_package_entries(data, alias)
    config.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    printed, fixed = _run_printed(world, root, named[0])

    assert printed == ["apm", "install", str(v2), "--as", alias], named
    assert fixed.returncode == 0, evidence(fixed)
    entries = _package_entries(config, alias)
    assert len(entries) == 1 and entries != old, evidence(fixed)  # v2 under the alias, once
    assert len(_package_entries(config, "")) == 1, evidence(fixed)  # no default-slug copy
    assert alias in record.read_text(encoding="utf-8"), evidence(fixed)  # its ownership
    settled = (config.read_bytes(), record.read_bytes())
    again = world.apm(root, "install", str(v2), "--as", alias, expect=None)
    assert again.returncode == 0, evidence(again)
    assert (config.read_bytes(), record.read_bytes()) == settled  # I2


def _break(record: Path, state: str) -> None:
    if state == "unreadable":
        record.write_text("{ not json", encoding="utf-8")
    else:
        record.unlink()


@pytest.mark.parametrize("record_state", ["unreadable", "missing"])
def test_an_edited_script_with_an_unproven_record_keeps_one_live_hook(
    tmp_path: Path, apm_binary_path: Path, record_state: str
) -> None:
    """#7324 review: the user edited the bundle's one hook script and the record is
    gone. The edit takes the script out of what a reinstall may overwrite, yet the
    upgrade (changed hook arguments) is still withheld: duplicate detection reads every
    recorded claim, so exactly one live hook remains (at 08e5c2a3: two)."""
    world, root, config, v1, v2 = _world(tmp_path, apm_binary_path, "claude", False)
    assert _install(world, root, v1, False).returncode == 0
    old = _package_entries(config)
    assert len(old) == 1, old
    for path in _scripts(config):
        (config.parent / path).write_text("#!/bin/sh\necho edited\n", encoding="utf-8")
    _break(config.parent / "apm-hooks.json", record_state)

    upgraded = _install(world, root, v2, False)

    output = upgraded.stdout + upgraded.stderr
    assert upgraded.returncode == 0, evidence(upgraded)
    assert sum(_WITHHELD in line for line in output.splitlines()) == 1, evidence(upgraded)
    assert _package_entries(config) == old, evidence(upgraded)  # one live hook, the kept one


def _converges_from_print(world, cwd: Path, line: str, config: Path) -> list[str]:
    """Remove the old entries, run the printed fix verbatim; return its argv."""
    data = json.loads(config.read_text(encoding="utf-8"))
    _drop_package_entries(data)
    config.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    printed, fixed = _run_printed(world, cwd, line)
    assert fixed.returncode == 0, evidence(fixed)
    assert _WITHHELD not in fixed.stdout + fixed.stderr, evidence(fixed)
    assert len(_package_entries(config)) == 1, evidence(fixed)  # v2, exactly once
    assert all(b"echo v2" in data for data in _scripts(config).values()), evidence(fixed)
    return printed


def test_the_printed_fix_repeats_the_install_target(tmp_path: Path, apm_binary_path: Path) -> None:
    """#7324 review: '--target gemini' over a Claude manifest; the withheld upgrade's
    printed fix repeats '--target gemini', so run verbatim it converges in Gemini's
    config (at 08e5c2a3 it named no target: the repair selected Claude)."""
    world, root, config, v1, v2 = _world(tmp_path, apm_binary_path, "gemini", False)
    write(
        root / "apm.yml",
        (root / "apm.yml").read_text(encoding="utf-8").replace("[gemini]", "[claude]"),
    )
    (root / ".claude").mkdir(exist_ok=True)
    first = world.apm(root, "install", str(v1), "--target", "gemini", expect=None)
    assert first.returncode == 0, evidence(first)
    assert len(_package_entries(config)) == 1, evidence(first)
    _break(config.parent / "apm-hooks.json", "missing")
    upgraded = world.apm(root, "install", str(v2), "--target", "gemini", expect=None)
    named = [ln for ln in (upgraded.stdout + upgraded.stderr).splitlines() if _WITHHELD in ln]
    assert upgraded.returncode == 0 and len(named) == 1, evidence(upgraded)

    printed = _converges_from_print(world, root, named[0], config)

    assert printed == ["apm", "install", str(v2), "--target", "gemini"], printed


def test_the_printed_fix_repeats_the_install_root(tmp_path: Path, apm_binary_path: Path) -> None:
    """#7324 review: an install redirected with '--root'; the printed fix repeats
    '--root <dir>', so run verbatim it converges in that directory (at 08e5c2a3 it
    dropped '--root': the repair deployed into the current directory)."""
    world, root, _config, v1, v2 = _world(tmp_path, apm_binary_path, "claude", False)
    elsewhere = world.isolated.work_root / "elsewhere"
    (elsewhere / ".claude").mkdir(parents=True)
    config = elsewhere / ".claude" / _MERGE_HOOK_TARGETS["claude"].config_filename
    first = world.apm(root, "install", "--root", str(elsewhere), str(v1), expect=None)
    assert first.returncode == 0 and len(_package_entries(config)) == 1, evidence(first)
    _break(config.parent / "apm-hooks.json", "missing")
    upgraded = world.apm(root, "install", "--root", str(elsewhere), str(v2), expect=None)
    named = [ln for ln in (upgraded.stdout + upgraded.stderr).splitlines() if _WITHHELD in ln]
    assert upgraded.returncode == 0 and len(named) == 1, evidence(upgraded)

    printed = _converges_from_print(world, root, named[0], config)

    assert printed == ["apm", "install", str(v2), "--root", str(elsewhere.resolve())], printed
    assert not (root / ".claude" / "hooks").exists(), "the fix deployed into the wrong root"


def test_a_path_that_cannot_print_losslessly_asks_to_repeat_the_command(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7324 review: a bundle under an accented directory cannot be printed in ASCII
    without changing it, so the line asks the user to repeat the install they ran
    instead of printing a lossy path (at 08e5c2a3: '?' in the printed path)."""
    world, root, config, v1, v2 = _world(tmp_path, apm_binary_path, "claude", False)
    accented = tmp_path / "b\u00fcndle" / v2.name
    shutil.copytree(v2, accented)
    assert _install(world, root, v1, False).returncode == 0
    _break(config.parent / "apm-hooks.json", "missing")

    upgraded = _install(world, root, accented, False)

    output = upgraded.stdout + upgraded.stderr
    named = [ln for ln in output.splitlines() if _WITHHELD in ln]
    assert upgraded.returncode == 0 and len(named) == 1, evidence(upgraded)
    assert "then repeat the install command you ran." in named[0], named
    assert "run 'apm install" not in named[0] and "?" not in named[0], named
    assert output.isascii(), evidence(upgraded)


def _script_hashes(root: Path) -> dict[str, str]:
    """The lock's recorded hash of each of the bundle's hook scripts."""
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path

    lock = LockFile.read(get_lockfile_path(root))
    assert lock is not None
    return {k: v for k, v in lock.local_deployed_file_hashes.items() if k.endswith(".sh")}


def test_an_edited_script_survives_the_printed_fix_and_a_later_install(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7324 round 3: an edited claim counts for duplicate detection only. It is never a
    returned deployment, so its recorded hash is never replaced by the edit's: the edit
    survives the printed fix and a later install without --force, byte for byte, and
    the lock still records the original hash (at 56e2d484 the edit's hash was locked
    and a later install overwrote it)."""
    world, root, config, v1, v2 = _world(tmp_path, apm_binary_path, "claude", False)
    assert _install(world, root, v1, False).returncode == 0
    original = _script_hashes(root)
    assert original, "the bundle recorded no script"
    edited = b"#!/bin/sh\necho edited\n"
    scripts = [config.parent / path for path in _scripts(config)]
    for script in scripts:
        script.write_bytes(edited)
    _break(config.parent / "apm-hooks.json", "missing")
    upgraded = _install(world, root, v2, False)
    named = [ln for ln in (upgraded.stdout + upgraded.stderr).splitlines() if _WITHHELD in ln]
    assert upgraded.returncode == 0 and len(named) == 1, evidence(upgraded)
    assert _script_hashes(root) == original, evidence(upgraded)

    data = json.loads(config.read_text(encoding="utf-8"))
    _drop_package_entries(data)
    config.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    _printed, fixed = _run_printed(world, root, named[0])
    later = _install(world, root, v2, False)

    assert fixed.returncode == 0 and later.returncode == 0, evidence(later)
    assert all(script.read_bytes() == edited for script in scripts), evidence(later)
    assert _script_hashes(root) == original, evidence(later)


@pytest.mark.parametrize("record_state", ["missing", "unreadable"])
def test_an_unchanged_hook_beside_an_edited_script_stays_one_live_copy(
    tmp_path: Path, apm_binary_path: Path, record_state: str
) -> None:
    """#7324 round 3: reinstalling the same bundle after its one script was edited and
    its record lost. The unchanged entry is an exact twin, yet only an edited claim
    could adopt it, so it is withheld rather than doubled: exactly ONE live entry
    (at 56e2d484: two)."""
    world, root, config, v1, _v2 = _world(tmp_path, apm_binary_path, "claude", False)
    assert _install(world, root, v1, False).returncode == 0
    for path in _scripts(config):
        (config.parent / path).write_text("#!/bin/sh\necho edited\n", encoding="utf-8")
    _break(config.parent / "apm-hooks.json", record_state)

    again = _install(world, root, v1, False)

    assert again.returncode == 0, evidence(again)
    assert len(_package_entries(config)) == 1, evidence(again)
