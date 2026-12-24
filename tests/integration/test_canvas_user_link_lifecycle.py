"""User-scope canvas extension updates when ``~/.copilot`` links elsewhere (#7589).

When ``~/.copilot`` is a symlink into another directory (for example a dotfiles
folder) and the experimental ``canvas`` feature is enabled, updating a package
that ships a canvas extension must recognise its own lockfile rows through the
link, deploy the new version, keep the link intact, converge with ``--frozen``
and ``apm audit --ci``, and leave unmanaged user-owned files untouched.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import load_yaml
from tests.integration._install_audit_replay_kit import ReplayWorld, write

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink"),
    pytest.mark.promise(
        "P-LAW-links.scope_policy",
        "P-LAW-ownership.preserve_unowned",
        "P-LAW-ownership.diagnostics_match_lock",
        "P-INV-I1",
        "P-INV-I2",
        "P-INV-I5",
        "P-INV-I6",
    ),
]

_POLICY = (
    "name: org\nversion: '1.0'\nenforcement: block\n"
    "dependencies:\n  deny: ['acme/never-installed']\n"
)


def _tree_state(root: Path) -> dict[str, tuple[str, bytes | str]]:
    """Snapshot regular files (bytes) and symlinks (target) below *root*."""
    state: dict[str, tuple[str, bytes | str]] = {}
    if not root.exists():
        return state
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        base = Path(dirpath)
        for name in list(dirnames):
            entry = base / name
            if entry.is_symlink():
                state[entry.relative_to(root).as_posix()] = ("symlink", os.readlink(entry))
                dirnames.remove(name)
        for name in filenames:
            entry = base / name
            rel = entry.relative_to(root).as_posix()
            if entry.is_symlink():
                state[rel] = ("symlink", os.readlink(entry))
            else:
                state[rel] = ("file", entry.read_bytes())
    return state


def _canvas_package(root: Path, note: str) -> Path:
    write(root / "apm.yml", "name: pkg\nversion: 1.0.0\n")
    write(root / ".apm" / "extensions" / "cv" / "extension.mjs", "export default 1;\n")
    write(root / ".apm" / "extensions" / "cv" / "assets" / "note.txt", note)
    return root


def _setup_world(
    tmp_path: Path, apm_binary_path: Path, *, linked: bool
) -> tuple[
    ReplayWorld,
    Path,
    Path | None,
    str | None,
]:
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    world.env.pop("COPILOT_HOME", None)
    home = world.isolated.home
    write(
        world.isolated.config_root / "apm.yml",
        "name: user\nversion: 1.0.0\ntargets: [copilot]\n",
    )
    dotfiles: Path | None = None
    pointer: str | None = None
    if linked:
        dotfiles = tmp_path / "dots" / "copilot"
        dotfiles.mkdir(parents=True)
        link = home / ".copilot"
        os.symlink(dotfiles, link, target_is_directory=True)
        pointer = os.readlink(link)

    enabled = world.apm("experimental", "enable", "canvas", cwd=home)
    assert (enabled.stdout + enabled.stderr).isascii(), enabled.stdout + enabled.stderr

    policy = write(tmp_path / "org-policy.yml", _POLICY)
    set_policy = world.apm("config", "set", "policy-source", str(policy), cwd=home)
    assert (set_policy.stdout + set_policy.stderr).isascii(), set_policy.stdout + set_policy.stderr
    return world, home, dotfiles, pointer


def _lock_values(world: ReplayWorld) -> set[str]:
    lock_data = load_yaml(world.isolated.config_root / "apm.lock.yaml") or {}
    return {
        entry.get("value", "")
        for entry in lock_data.get("deployments") or []
        if isinstance(entry, dict)
    }


@pytest.mark.parametrize("linked", [True, False], ids=["linked-copilot", "regular-copilot-control"])
def test_user_scope_canvas_update_with_linked_copilot(
    tmp_path: Path,
    apm_binary_path: Path,
    linked: bool,
) -> None:
    world, home, dotfiles, pointer = _setup_world(tmp_path, apm_binary_path, linked=linked)
    package = _canvas_package(tmp_path / "pkg", "v1\n")
    deploy_base = dotfiles if dotfiles is not None else home / ".copilot"
    deployed_note = deploy_base / "extensions" / "cv" / "assets" / "note.txt"
    deployed_entry = deploy_base / "extensions" / "cv" / "extension.mjs"
    link = home / ".copilot"

    first = world.apm("install", "-g", "--target", "copilot", str(package), cwd=home)
    first_out = first.stdout + first.stderr
    assert first_out.isascii(), first_out
    assert "enforcement=block" in first_out, first_out
    assert deployed_note.read_text(encoding="utf-8") == "v1\n", first_out
    assert deployed_entry.is_file(), first_out
    expected_rows = {
        ".copilot/extensions/cv/assets/note.txt",
        ".copilot/extensions/cv/extension.mjs",
    }
    assert expected_rows <= _lock_values(world), _lock_values(world)
    if linked:
        assert link.is_symlink() and os.readlink(link) == pointer

    write(package / ".apm" / "extensions" / "cv" / "assets" / "note.txt", "v2\n")
    updated = world.apm("install", "-g", "--target", "copilot", str(package), cwd=home)
    updated_out = updated.stdout + updated.stderr
    assert updated_out.isascii(), updated_out
    assert "not managed by APM" not in updated_out, updated_out
    assert "Cleaned" not in updated_out, updated_out
    assert deployed_note.read_text(encoding="utf-8") == "v2\n", updated_out
    assert deployed_entry.is_file(), updated_out
    assert expected_rows <= _lock_values(world), _lock_values(world)
    if linked:
        assert link.is_symlink() and os.readlink(link) == pointer

    frozen = world.apm("install", "-g", "--frozen", "--target", "copilot", cwd=home)
    frozen_out = frozen.stdout + frozen.stderr
    assert frozen_out.isascii(), frozen_out
    assert "not managed by APM" not in frozen_out, frozen_out
    assert deployed_note.read_text(encoding="utf-8") == "v2\n", frozen_out

    audited = world.apm("audit", "--ci", "--no-fail-fast", cwd=world.isolated.config_root)
    audit_out = audited.stdout + audited.stderr
    assert audit_out.isascii(), audit_out

    before_home = _tree_state(home)
    before_dots = _tree_state(dotfiles) if dotfiles is not None else None
    repeat = world.apm("install", "-g", "--target", "copilot", str(package), cwd=home)
    repeat_out = repeat.stdout + repeat.stderr
    assert repeat_out.isascii(), repeat_out
    assert _tree_state(home) == before_home
    if dotfiles is not None:
        assert _tree_state(dotfiles) == before_dots
        assert link.is_symlink() and os.readlink(link) == pointer


def test_user_scope_canvas_keeps_unmanaged_file_behind_linked_copilot(
    tmp_path: Path,
    apm_binary_path: Path,
) -> None:
    world, home, dotfiles, pointer = _setup_world(tmp_path, apm_binary_path, linked=True)
    assert dotfiles is not None
    package = _canvas_package(tmp_path / "pkg", "pkg\n")
    user_note = write(dotfiles / "extensions" / "cv" / "assets" / "note.txt", "user-owned\n")
    link = home / ".copilot"

    installed = world.apm("install", "-g", "--target", "copilot", str(package), cwd=home)
    out = installed.stdout + installed.stderr
    assert out.isascii(), out
    assert "not managed by APM" in out, out
    assert ".copilot/extensions/cv/assets/note.txt" in out, out
    assert str(dotfiles) not in out, out
    assert user_note.read_bytes() == b"user-owned\n"
    assert not (dotfiles / "extensions" / "cv" / "extension.mjs").exists()
    assert link.is_symlink() and os.readlink(link) == pointer
