"""A user-scope link into a package's own files is refused, as documented (#7259).

``docs/.../reference/cli/install.md`` ("Dotfiles-managed links (-g)"): a link you own
at a harness root must point outside APM's and any package's files, or it is refused
and named, with the fix. A packed bundle's folder (its root ``plugin.json``) is a
package: ``apm install -g <bundle>`` with ``~/.copilot/hooks`` linked into it is
refused before anything is written. Files an older install placed there through the
link are named by ``apm uninstall -g``, with a way out that works.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from tests.integration._install_audit_replay_kit import (
    NO_POLICY,
    ReplayWorld,
    hooks_package,
    tree_digest,
    write,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.e2e,
    pytest.mark.promise("P-INV-I5", "P-INV-I7", "P-LAW-ownership.preserve_unowned"),
]


def _packed_hooks_bundle(world: ReplayWorld, tmp_path: Path) -> Path:
    source = world.sources / "hooked"
    hooks_package(source, "hooked")
    write(
        source / "apm.yml",
        "name: hooked\nversion: 1.0.0\ndescription: d\nlicense: MIT\ndependencies:\n  apm: []\n",
    )
    world.apm("install", NO_POLICY, "--target", "copilot", cwd=source)
    world.apm("pack", "-o", str(tmp_path / "dist"), cwd=source)
    (bundle,) = sorted((tmp_path / "dist").iterdir())
    assert (bundle / "plugin.json").is_file()
    return bundle


def _user_world(tmp_path: Path, apm_binary_path: Path) -> tuple[ReplayWorld, Path, Path]:
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    bundle = _packed_hooks_bundle(world, tmp_path)
    home = Path(world.env["HOME"])
    write(home / ".apm/apm.yml", "name: me\nversion: 1.0.0\ntargets: [copilot]\n")
    (home / ".copilot").mkdir(parents=True, exist_ok=True)
    return world, bundle, home


def _user_state(home: Path) -> dict[str, bytes]:
    return {
        f"{root}/{rel}": data
        for root in (".apm", ".copilot")
        for rel, data in tree_digest(home / root).items()
        if rel.split("/")[0] not in ("logs", "cache", "deployment-receipts")
    }


@pytest.mark.parametrize("into", ["bundle-root", "inside-bundle"])
def test_a_link_into_a_packed_bundle_is_refused_before_anything_is_written(
    tmp_path: Path, apm_binary_path: Path, into: str
) -> None:
    world, bundle, home = _user_world(tmp_path, apm_binary_path)
    target = bundle if into == "bundle-root" else bundle / "linked-hooks"
    target.mkdir(exist_ok=True)
    (home / ".copilot/hooks").symlink_to(target)
    bundle_before, user_before = tree_digest(bundle), _user_state(home)

    lock = home / ".apm/apm.lock.yaml"
    lock_before = lock.read_bytes() if lock.exists() else None

    refused = world.apm("install", "-g", str(bundle), expect=1)

    # Nothing written or removed, the lock included, before the message is read.
    assert tree_digest(bundle) == bundle_before
    assert _user_state(home) == user_before
    assert (lock.read_bytes() if lock.exists() else None) == lock_before
    output = " ".join((refused.stdout + refused.stderr).split())
    assert str(home / ".copilot/hooks") in output, output
    assert f"It resolves into the APM package at {bundle.resolve() / 'plugin.json'}" in output, (
        output
    )
    assert "at a directory without an plugin.json, or install at project scope" in output, output
    assert tree_digest(bundle) == bundle_before
    assert _user_state(home) == user_before


@pytest.mark.parametrize("where", ["outside-home", "under-home"])
def test_a_link_into_a_folder_that_is_no_package_is_written_through_as_before(
    tmp_path: Path, apm_binary_path: Path, where: str
) -> None:
    """Controls: a link to a folder holding no apm.yml or plugin.json is followed as on main."""
    world, bundle, home = _user_world(tmp_path, apm_binary_path)
    folder = (tmp_path / "dotfiles-hooks") if where == "outside-home" else (home / "dotfiles/hooks")
    folder.mkdir(parents=True)
    (home / ".copilot/hooks").symlink_to(folder)
    bundle_before = tree_digest(bundle)

    world.apm("install", "-g", str(bundle))

    assert (folder / "hooked-hooks.json").is_file()
    assert (home / ".copilot/hooks").is_symlink()
    assert tree_digest(bundle) == bundle_before
    world.apm("uninstall", "-g", str(bundle))
    assert not (folder / "hooked-hooks.json").exists()
    assert (home / ".copilot/hooks").is_symlink()
    assert "hooked" not in (home / ".apm/apm.lock.yaml").read_text()


def test_files_an_older_install_placed_in_a_bundle_are_named_with_a_way_out_that_works(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Upgrade: 1.0.0 wrote through ~/.copilot/hooks -> the bundle root. Reproduced with
    this build: install through a plain folder, move what it placed into the bundle,
    then link the folder to the bundle, as 1.0.0 left it."""
    world, bundle, home = _user_world(tmp_path, apm_binary_path)
    pristine = tree_digest(bundle)
    hooks = home / ".copilot/hooks"
    world.apm("install", "-g", str(bundle))
    placed = sorted(p.relative_to(hooks).as_posix() for p in hooks.rglob("*") if p.is_file())
    assert placed, "the install placed no hook files"
    for rel in placed:
        (bundle / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(hooks / rel, bundle / rel)
    shutil.rmtree(hooks)
    hooks.symlink_to(bundle)
    with_placed = tree_digest(bundle)
    lock = home / ".apm/apm.lock.yaml"
    lock_before = lock.read_bytes()

    refused = world.apm("uninstall", "-g", str(bundle), expect=1)

    # Nothing removed and the lock unchanged, before the message is read.
    assert tree_digest(bundle) == with_placed
    assert lock.read_bytes() == lock_before
    output = " ".join((refused.stdout + refused.stderr).split())
    real = bundle.resolve()
    for rel in placed:
        assert str(real / rel) in output, output
    # Never the bundle's own files: its hooks.json is not APM's to delete.
    assert str(real / "hooks.json") not in output, output
    assert ".copilot/hooks/hooks.json" not in output, output
    assert f"replace {hooks} with a regular directory" in output, output
    assert "then run 'apm uninstall -g <installed-name>'" in output, output
    assert "Local bundle 'hooked'" in output, output
    assert tree_digest(bundle) == with_placed
    # The printed way out: delete the named files, replace the link, run uninstall again.
    for rel in placed:
        (real / rel).unlink()
    # Files gone but the link kept: still refused, now only the link to replace, and
    # never the bundle's own hooks.json as a hook config to repair.
    again = world.apm("uninstall", "-g", "hooked", expect=1)
    assert lock.read_bytes() == lock_before
    again_output = " ".join((again.stdout + again.stderr).split())
    assert f"Replace {hooks} with a regular directory" in again_output, again_output
    assert "hooks.json" not in again_output.replace("hooked-hooks.json", ""), again_output
    assert tree_digest(bundle) == pristine
    hooks.unlink()
    hooks.mkdir()
    world.apm("uninstall", "-g", "hooked")
    assert tree_digest(bundle) == pristine
    assert not (home / ".copilot/hooks/hooked-hooks.json").exists()
