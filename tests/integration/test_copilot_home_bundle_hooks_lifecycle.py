"""APMLifecycle: a user-scope bundle install honours an absolute COPILOT_HOME (#7229).

PROMISE: P-OWN-harness-user-root-resolution -- an absolute COPILOT_HOME, even
outside HOME, is Copilot's user root: ``apm install -g`` writes the bundle's
hook file, scripts and sidecar there, as it does for CLAUDE_CONFIG_DIR, and
``apm uninstall -g`` removes them (source: src/apm_cli/integration/user_root_paths.py,
.apm/architecture/owners/hooks-integrations.json claude-config-root-hook-containment).
PROMISE: P-LAW-links.scope_policy -- a relocated COPILOT_HOME gets the user-scope
link policy of the default ~/.copilot root, outcome for outcome.
PROMISE: P-LAW-transaction.failed_command_preserves_state -- a refused
``apm install -g`` changes no durable state in any root.
CELL: OP=install,uninstall SRC=local-bundle PRIM=hooks SCOPE=user TGT=copilot
ENV=COPILOT_HOME{absolute outside HOME, relative, unset}.
OWNER: integration/hook_bundle.py ``hook_containment_root`` (the containment root);
install/transaction.py ``_local_bundle_journal`` (a deploy that fails is put back).

Policy stays on. Every mutating step snapshots HOME, APM_HOME, COPILOT_HOME and
any outside directory (files, directories and links), then asserts the exact
change, ASCII output (I6) and no duplicate status lines (I9).
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from apm_cli.utils.content_hash import compute_file_hash
from apm_cli.utils.yaml_io import load_yaml
from tests.integration._marketplace_pack_kit import MarketplacePackWorld, evidence, output, write
from tests.integration.test_local_bundle_hooks_lifecycle import _allow, _packed_bundle

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.platform_sensitive,
    pytest.mark.promise(
        "P-OWN-harness-user-root-resolution",
        "P-LAW-links.scope_policy",
        "P-LAW-transaction.failed_command_preserves_state",
    ),
]

_HOOK_FILE = "hooks/hookpkg-hooks.json"
_SCRIPT = "hooks/scripts/hookpkg/hooks/scripts/x.sh"
_SIDECAR = "apm-hooks.json"
_REMOVED = "Removed hooks from local bundle 'hookpkg'"
_needs_links = pytest.mark.skipif(os.name == "nt", reason="needs POSIX links")


def _state(world: MarketplacePackWorld) -> dict[str, str]:
    """Every entry under the world root but caches and temp: files, dirs and links."""
    isolated = world.isolated
    skipped = {isolated.cache_root, isolated.temp_root, isolated.repository_root}
    state: dict[str, str] = {}
    for path in sorted(isolated.root.rglob("*")):
        if any(path == root or root in path.parents for root in skipped):
            continue
        rel = path.relative_to(isolated.root).as_posix()
        if path.is_symlink():
            state[rel] = "link:" + os.readlink(path)
        elif path.is_dir():
            state[rel] = "dir"
        elif path.is_file():
            state[rel] = compute_file_hash(path)
    return state


def _changed(before: dict[str, str], after: dict[str, str]) -> set[str]:
    return {p for p in before.keys() | after.keys() if before.get(p) != after.get(p)}


def _under(path: str, prefixes: tuple[str, ...]) -> bool:
    return f"{path}/".startswith(prefixes)


def _apm(world: MarketplacePackWorld, *args: str, expect: int):
    result = world.apm(world.isolated.work_root, *args, expect=expect)
    for stream in (result.stdout, result.stderr):
        assert stream.isascii(), evidence(result)
        lines = [line.strip() for line in stream.splitlines() if line.lstrip().startswith("[")]
        assert len(lines) == len(set(lines)), evidence(result)
    return result


def _user_world(tmp_path: Path, apm_binary_path: Path) -> tuple[MarketplacePackWorld, Path]:
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    _producer, bundle, key = _packed_bundle(world, tmp_path)
    home = world.isolated.home
    write(home / ".apm" / "apm.yml", "name: user\nversion: 0.1.0\ntargets: [copilot]\n")
    _allow(home / ".apm", key)
    return world, bundle


def _lock(world: MarketplacePackWorld) -> dict:
    return load_yaml(world.isolated.home / ".apm" / "apm.lock.yaml") or {}


def _rel(world: MarketplacePackWorld, path: Path) -> str:
    return path.relative_to(world.isolated.root).as_posix()


def test_user_bundle_hooks_install_and_uninstall_under_a_copilot_home_outside_home(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world, bundle = _user_world(tmp_path, apm_binary_path)
    profile = world.isolated.root / "copilot-profile"
    profile.mkdir()
    world.env["COPILOT_HOME"] = str(profile)
    before = _state(world)

    installed = _apm(world, "install", "-g", str(bundle), expect=0)

    assert "Installed 3 file(s) from local bundle" in output(installed), evidence(installed)
    after = _state(world)
    changed = _changed(before, after)
    p, home = _rel(world, profile), _rel(world, world.isolated.home)
    apm_state = (
        f"{home}/.apm/",
        f"{home}/.apm-local/",
        f"{_rel(world, world.isolated.config_root)}/",
    )
    assert {f"{p}/{_HOOK_FILE}", f"{p}/{_SCRIPT}", f"{p}/{_SIDECAR}"} <= changed, changed
    # I5: the hooks land under COPILOT_HOME only; HOME gets the skill and APM's own state.
    allowed = (f"{p}/", f"{home}/.agents/", *apm_state)
    assert all(_under(path, allowed) for path in changed), sorted(changed)
    assert not (world.isolated.home / ".copilot").exists()
    # The registered hook runs the deployed script from any directory.
    document = json.loads((profile / _HOOK_FILE).read_text(encoding="utf-8"))
    (entry,) = document["hooks"]["preToolUse"]
    ran = subprocess.run(
        ["sh", "-c", entry["command"]],
        cwd=world.isolated.work_root,
        env=world.env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert (ran.returncode, ran.stdout) == (0, "hookpkg\n"), ran.stderr
    # I1: every recorded bundle file is on disk with the recorded bytes.
    hashes = _lock(world)["local_deployed_file_hashes"]
    assert {str(profile / _HOOK_FILE), str(profile / _SCRIPT)} <= set(hashes), hashes
    for record, digest in hashes.items():
        path = Path(record) if Path(record).is_absolute() else world.isolated.home / record
        assert compute_file_hash(path) == digest, record

    # I2: the converged install changes no deployed byte.
    _apm(world, "install", "-g", str(bundle), expect=0)
    again = _state(world)
    assert not {c for c in _changed(after, again) if not _under(c, apm_state)}

    removed = _apm(world, "uninstall", "-g", "hookpkg", expect=0)

    assert _REMOVED in output(removed), evidence(removed)
    assert not (profile / _HOOK_FILE).exists() and not (profile / _SCRIPT).exists()
    claims = _lock(world).get("local_deployed_files") or []
    assert not [c for c in claims if c.startswith(str(profile))], claims
    # COPILOT_HOME is back as the user made it; HOME keeps the skill (uninstall removes
    # a bundle's hooks only), so only APM's own state changes there.
    left = _changed(again, _state(world))
    assert list(profile.iterdir()) == []
    assert all(_under(c, (f"{p}/", *apm_state)) for c in left), sorted(left)


def _linked_hooks_outcome(
    tmp_path: Path, apm_binary_path: Path, relocated: bool
) -> tuple[dict, Path]:
    """Install then uninstall with ``<copilot root>/hooks`` linking to a folder the user owns."""
    world, bundle = _user_world(tmp_path, apm_binary_path)
    if relocated:
        root = world.isolated.root / "copilot-profile"
        root.mkdir()
        world.env["COPILOT_HOME"] = str(root)
    else:
        root = world.isolated.home / ".copilot"
        root.mkdir()
    shared = world.isolated.root / "shared-hooks"
    shared.mkdir()
    os.symlink(shared, root / "hooks")

    installed = _apm(world, "install", "-g", str(bundle), expect=None)
    deployed = sorted(p.relative_to(shared).as_posix() for p in shared.rglob("*") if p.is_file())
    sidecar = (root / _SIDECAR).is_file()
    removed = _apm(world, "uninstall", "-g", "hookpkg", expect=None)
    return {
        "install": installed.returncode,
        "deployed": deployed,
        "sidecar": sidecar,
        "uninstall": (removed.returncode, _REMOVED in output(removed)),
        "kept_link": (root / "hooks").is_symlink(),
    }, shared


@_needs_links
def test_a_relocated_copilot_home_installs_like_the_default_root_for_the_same_layout(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    default, default_folder = _linked_hooks_outcome(
        tmp_path / "default", apm_binary_path, relocated=False
    )
    relocated, relocated_folder = _linked_hooks_outcome(
        tmp_path / "relocated", apm_binary_path, relocated=True
    )

    assert relocated == default
    assert default == {
        "install": 0,
        "deployed": ["hookpkg-hooks.json", "scripts/hookpkg/hooks/scripts/x.sh"],
        "sidecar": True,
        "uninstall": (0, True),
        "kept_link": True,
    }
    # Uninstall removed every file it wrote in the linked folder, in both roots.
    for folder in (default_folder, relocated_folder):
        assert not [p for p in folder.rglob("*") if p.is_file()], folder


@_needs_links
@pytest.mark.parametrize("relocated", [False, True], ids=["default-root", "copilot-home"])
def test_a_copilot_home_write_outside_its_root_is_refused(
    tmp_path: Path, apm_binary_path: Path, relocated: bool
) -> None:
    world, bundle = _user_world(tmp_path, apm_binary_path)
    home = world.isolated.home
    root = world.isolated.root / "copilot-profile" if relocated else home / ".copilot"
    root.mkdir()
    if relocated:
        world.env["COPILOT_HOME"] = str(root)
    (home / ".apm" / "hooks-folder").mkdir()
    os.symlink(home / ".apm" / "hooks-folder", root / "hooks")
    before = _state(world)

    refused = _apm(world, "install", "-g", str(bundle), expect=1)

    text = output(refused)
    assert f"{root / 'hooks'} -> {home / '.apm' / 'hooks-folder'}" in text, text
    assert "Replace the link, then retry." in text, text
    assert _state(world) == before
    # Nothing was installed, so uninstall selects nothing and changes nothing.
    nothing = _apm(world, "uninstall", "-g", "hookpkg", expect=1)
    assert "no changes were made" in output(nothing), evidence(nothing)
    assert _state(world) == before

    # The printed remedy: replace the link, then retry.
    (root / "hooks").unlink()
    (root / "hooks").mkdir()
    _apm(world, "install", "-g", str(bundle), expect=0)
    assert (root / _HOOK_FILE).is_file() and (root / _SCRIPT).is_file()
    assert not any((home / ".apm" / "hooks-folder").iterdir())


def test_a_relative_copilot_home_refuses_and_changes_nothing(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world, bundle = _user_world(tmp_path, apm_binary_path)
    world.env["COPILOT_HOME"] = "copilot-profile"
    before = _state(world)

    refused = _apm(world, "install", "-g", str(bundle), expect=1)

    text = output(refused)
    assert "COPILOT_HOME is set to a non-absolute path" in text, text
    assert "set one or unset it to use ~/.copilot" in text, text
    assert _state(world) == before
    assert not (world.isolated.work_root / "copilot-profile").exists()

    # The printed remedy: unset it to use ~/.copilot.
    del world.env["COPILOT_HOME"]
    _apm(world, "install", "-g", str(bundle), expect=0)
    copilot = world.isolated.home / ".copilot"
    assert (copilot / _HOOK_FILE).is_file() and (copilot / _SCRIPT).is_file()
