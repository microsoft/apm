"""A user-scope link into a package's own files is refused, as documented (#7259).

``docs/.../reference/cli/install.md`` ("Dotfiles-managed links (-g)"): a link you own
at a harness root must point outside APM's and any package's files, or it is refused
and named, with the fix. A packed bundle's folder (its root ``plugin.json``) is a
package: ``apm install -g <bundle>`` with ``~/.copilot/hooks`` linked into it is
refused before anything is written. Files an older install placed there through the
link are named by ``apm uninstall -g``, with a way out that works.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from apm_cli.native_plugins.scopes import plugin_harnesses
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


# At -g a packed bundle loads natively in the harnesses that load plugins (#7186): its hooks
# stay in the plugin copy, so nothing is written through their hooks folder.
_NATIVE_AT_USER_SCOPE = plugin_harnesses(agent_plugin=False, user_scope=True)
_HOOK_TARGETS = ("claude", "copilot")
_LOOSE = sorted(set(_HOOK_TARGETS) - _NATIVE_AT_USER_SCOPE)
_NATIVE = sorted(set(_HOOK_TARGETS) & _NATIVE_AT_USER_SCOPE)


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


def _user_world(
    tmp_path: Path, apm_binary_path: Path, target: str = "copilot"
) -> tuple[ReplayWorld, Path, Path]:
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    bundle = _packed_hooks_bundle(world, tmp_path)
    home = Path(world.env["HOME"])
    write(home / ".apm/apm.yml", f"name: me\nversion: 1.0.0\ntargets: [{target}]\n")
    (home / f".{target}").mkdir(parents=True, exist_ok=True)
    return world, bundle, home


def _folders(root: Path) -> list[str]:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_dir())


def _user_state(home: Path) -> dict[str, bytes]:
    return {
        f"{root}/{rel}": data
        for root in (".apm", ".copilot", ".claude")
        for rel, data in tree_digest(home / root).items()
        if rel.split("/")[0] not in ("logs", "cache", "deployment-receipts")
    }


@pytest.mark.parametrize("target", _LOOSE)
@pytest.mark.parametrize("into", ["bundle-root", "inside-bundle"])
def test_a_link_into_a_packed_bundle_is_refused_before_anything_is_written(
    tmp_path: Path, apm_binary_path: Path, into: str, target: str
) -> None:
    world, bundle, home = _user_world(tmp_path, apm_binary_path, target)
    pointed = bundle if into == "bundle-root" else bundle / "linked-hooks"
    pointed.mkdir(exist_ok=True)
    link = home / f".{target}/hooks"
    link.symlink_to(pointed)
    bundle_before, user_before = tree_digest(bundle), _user_state(home)
    folders_before = (_folders(bundle), _folders(home / ".apm"), _folders(home / f".{target}"))
    lock = home / ".apm/apm.lock.yaml"
    lock_before = lock.read_bytes() if lock.exists() else None

    refused = world.apm("install", "-g", str(bundle), expect=1)

    # Nothing written or removed, the lock included, before the message is read.
    assert tree_digest(bundle) == bundle_before
    assert _user_state(home) == user_before
    assert (lock.read_bytes() if lock.exists() else None) == lock_before
    assert link.is_symlink() and os.readlink(link) == str(pointed)
    assert (_folders(bundle), _folders(home / ".apm"), _folders(home / f".{target}")) == (
        folders_before
    )
    output = " ".join((refused.stdout + refused.stderr).split())
    # One message, from one owner, for every target (#7259).
    expected = (
        f"Refusing to write through the link {link} -> {pointed}. It resolves into the APM "
        f"package at {bundle.resolve() / 'plugin.json'}: point {link} at a directory without "
        "a plugin.json, or install at project scope (without -g)."
    )
    # One line: the same "[x] Refusing ..." on every target, never framed as a dependency error.
    assert output.count(f"[x] {expected}") == 1, output
    assert "symlinked path component" not in output, output
    assert "Error installing dependencies" not in output, output


@pytest.mark.parametrize("target", _NATIVE)
@pytest.mark.parametrize("into", ["bundle-root", "inside-bundle"])
def test_a_native_install_never_writes_through_a_hooks_link_into_the_bundle(
    tmp_path: Path, apm_binary_path: Path, into: str, target: str
) -> None:
    """The native twin: the hooks stay in the plugin copy, so the install succeeds and the
    bundle, the link and the folder it points at are left byte for byte."""
    world, bundle, home = _user_world(tmp_path, apm_binary_path, target)
    pointed = bundle if into == "bundle-root" else bundle / "linked-hooks"
    pointed.mkdir(exist_ok=True)
    link = home / f".{target}/hooks"
    link.symlink_to(pointed)
    bundle_before = tree_digest(bundle)
    folders_before = _folders(bundle)

    installed = world.apm("install", "-g", str(bundle), expect=0)

    said = " ".join((installed.stdout + installed.stderr).split())
    assert (home / ".agents/plugins/hooked/.claude-plugin/plugin.json").is_file(), said
    assert tree_digest(bundle) == bundle_before, said
    assert _folders(bundle) == folders_before, said
    assert link.is_symlink() and os.readlink(link) == str(pointed), said
    assert "Refusing to write through the link" not in said, said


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


def _placed_through_link(tmp_path: Path, apm_binary_path: Path):
    """1.0.0's end state, rebuilt with this build: install through a plain hooks folder,
    move what it placed into the bundle, then link the folder to the bundle root."""
    world, bundle, home = _user_world(tmp_path, apm_binary_path)
    pristine = (tree_digest(bundle), _folders(bundle))
    hooks = home / ".copilot/hooks"
    world.apm("install", "-g", str(bundle))
    placed = sorted(p.relative_to(hooks).as_posix() for p in hooks.rglob("*") if p.is_file())
    assert placed, "the install placed no hook files"
    for rel in placed:
        (bundle / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(hooks / rel, bundle / rel)
    shutil.rmtree(hooks)
    hooks.symlink_to(bundle)
    return world, bundle, home, hooks, placed, pristine


def test_files_an_older_install_placed_in_a_bundle_are_named_with_a_way_out_that_works(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Upgrade: 1.0.0 wrote through ~/.copilot/hooks -> the bundle root. Reproduced with
    this build: install through a plain folder, move what it placed into the bundle,
    then link the folder to the bundle, as 1.0.0 left it."""
    world, bundle, home, hooks, placed, pristine_both = _placed_through_link(
        tmp_path, apm_binary_path
    )
    pristine, pristine_folders = pristine_both
    with_placed = tree_digest(bundle)
    lock = home / ".apm/apm.lock.yaml"
    lock_before = lock.read_bytes()

    refused = world.apm("uninstall", "-g", str(bundle), expect=1)

    # Nothing removed and the lock unchanged, before the message is read.
    assert tree_digest(bundle) == with_placed
    assert lock.read_bytes() == lock_before
    assert hooks.is_symlink() and os.readlink(hooks) == str(bundle)
    output = " ".join((refused.stdout + refused.stderr).split())
    real = bundle.resolve()
    made = sorted(set(_folders(bundle)) - set(pristine_folders), key=lambda d: -d.count("/"))
    assert made, "the install made no folder inside the bundle"
    expected = (
        f"Local bundle 'hooked' placed files inside the package at {real / 'plugin.json'} "
        f"through the link {hooks}: {', '.join(str(real / rel) for rel in placed)}. Delete "
        f"those files, then the folders they leave empty: "
        f"{', '.join(str(real / d) for d in made)}. Replace {hooks} with a regular directory, "
        "then run 'apm uninstall -g hooked' to remove one installed local bundle's hooks. "
        "No APM writes were made."
    )
    assert output.count(expected) == 1, output
    # Never the bundle's own files or folders: its hooks.json is not APM's to delete.
    assert "hooks.json" not in output.replace("hooked-hooks.json", ""), output
    for folder in pristine_folders:
        assert f"{real / folder}," not in output and f"{real / folder}." not in output, output
    # The printed way out, step by step: the files, the folders, then the link.
    for rel in placed:
        (real / rel).unlink()
    for folder in made:
        (real / folder).rmdir()
    assert (tree_digest(bundle), _folders(bundle)) == (pristine, pristine_folders)
    # Files gone but the link kept: still refused, now only the link to replace, and
    # never the bundle's own hooks.json as a hook config to repair.
    again = world.apm("uninstall", "-g", "hooked", expect=1)
    assert lock.read_bytes() == lock_before
    again_output = " ".join((again.stdout + again.stderr).split())
    assert f"through the link {hooks}. Replace {hooks} with a regular directory" in again_output
    assert "hooks.json" not in again_output.replace("hooked-hooks.json", ""), again_output
    hooks.unlink()
    hooks.mkdir()
    world.apm("uninstall", "-g", "hooked")
    assert (tree_digest(bundle), _folders(bundle)) == (pristine, pristine_folders)
    assert not (home / ".copilot/hooks/hooked-hooks.json").exists()
    assert "hooked" not in lock.read_text()


def test_a_placed_file_swapped_for_a_link_never_names_the_bundles_own_file(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A placed script replaced by a link to the bundle's own original (same bytes) is
    not APM's file: the refusal never names the original, which stays."""
    world, bundle, _home, _hooks, placed, _pristine = _placed_through_link(
        tmp_path, apm_binary_path
    )
    real = bundle.resolve()
    (script,) = [rel for rel in placed if rel.endswith(".sh")]
    (original,) = [
        p for p in real.rglob(Path(script).name) if p.relative_to(real).as_posix() != script
    ]
    (real / script).unlink()
    (real / script).symlink_to(original)
    kept = original.read_bytes()

    refused = world.apm("uninstall", "-g", str(bundle), expect=1)

    output = " ".join((refused.stdout + refused.stderr).split())
    assert str(original) not in output, output
    assert original.read_bytes() == kept and not original.is_symlink()


def test_a_folder_holding_anything_else_is_never_offered_for_removal(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Only folders APM made that the named files leave EMPTY are offered: one that also
    holds another folder is not, so running the printed steps always succeeds."""
    world, bundle, _home, _hooks, placed, _pristine = _placed_through_link(
        tmp_path, apm_binary_path
    )
    real = bundle.resolve()
    (script,) = [rel for rel in placed if rel.endswith(".sh")]
    keep = real / Path(script).parent / "keep"
    keep.mkdir()

    refused = world.apm("uninstall", "-g", str(bundle), expect=1)

    output = " ".join((refused.stdout + refused.stderr).split())
    for folder in (keep, *keep.parents):
        if folder == real:
            break
        assert f"{folder}," not in output and f"{folder}." not in output, (folder, output)
    assert keep.is_dir()
