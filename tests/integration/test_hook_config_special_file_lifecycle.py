"""Install never blocks on a merged hook config that is not a regular file (#5561).

PROMISE: P-LAW-filesystem.regular_files_only -- APM never blocks on or reads
a non-regular hook config (FIFO, socket, device), directly or through a
user-scope link; install refuses it within bounded time, names the path,
exits non-zero and leaves the path as it was (source: #5561 apm-scope:v1
record).
CELL: OP=install PRIM=hook(merged) SCOPE={project,home-root,user} TGT=_MERGE_HOOK_TARGETS
FTYPE={fifo,dir,link->fifo,link->/dev/stdin,link->/dev/null,link->missing,regular}
"""

from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path
from typing import NamedTuple

import pytest

from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS
from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.utils.yaml_io import dump_yaml
from tests.integration._install_audit_replay_kit import ReplayWorld, write
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.skipif(sys.platform == "win32", reason="needs mkfifo and unprivileged symlinks"),
    pytest.mark.promise("P-LAW-filesystem.regular_files_only", "P-INV-I7", "P-INV-I8"),
]

# Well under the runner default: a blocked read fails the cell instead of the job.
_BOUNDED_SECONDS = 60


def _world(tmp_path: Path, apm_binary_path: Path) -> ReplayWorld:
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    world.runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=_BOUNDED_SECONDS)
    return world


def _hook_package(root: Path) -> None:
    write(root / "apm.yml", "name: p\nversion: 1.0.0\n")
    hooks = {
        "PreToolUse": [
            # Match-all, so per-file Copilot hooks deploy it too (#6061).
            {"matcher": "*", "hooks": [{"type": "command", "command": "bash ./scripts/p.sh"}]}
        ]
    }
    write(root / ".apm" / "hooks" / "p.json", json.dumps({"hooks": hooks}))
    write(root / ".apm" / "hooks" / "scripts" / "p.sh", "#!/bin/bash\nexit 0\n")


def _manifest(path: Path, package: str, target: str) -> None:
    dump_yaml(
        {
            "name": "proj",
            "version": "1.0.0",
            "targets": [target],
            "dependencies": {"apm": [package]},
            "executables": {"allow": {package: {"hooks": True}}},
        },
        path,
    )


def _tree(root: Path) -> dict[str, tuple[str, object]]:
    """Every path below *root* by lstat: file bytes, link text, or the special type.

    The full-state oracle: apm.yml, the lockfile, the deployed tree and the
    refused config itself. A FIFO is recorded by type and never opened.
    """
    state: dict[str, tuple[str, object]] = {}
    for directory, dirnames, filenames in os.walk(root):
        for name in sorted([*dirnames, *filenames]):
            path = Path(directory) / name
            mode = path.lstat().st_mode
            rel = path.relative_to(root).as_posix()
            if stat.S_ISLNK(mode):
                state[rel] = ("link", os.readlink(path))
            elif stat.S_ISREG(mode):
                state[rel] = ("file", path.read_bytes())
            else:
                state[rel] = ("dir" if stat.S_ISDIR(mode) else "special", stat.S_IFMT(mode))
    return state


_HINT = "Replace it with a regular file or remove it, then run the same 'apm install' command again"


def _refused(result, shown: str) -> None:
    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, text
    refusal = f"Refusing to merge hooks into a config that is not a regular file: {shown}."
    assert text.count(refusal) == 1 and _HINT in text, text


_USER_TARGETS = [
    name
    for name in sorted(_MERGE_HOOK_TARGETS)
    if KNOWN_TARGETS[name].user_supported
    and "hooks" not in KNOWN_TARGETS[name].unsupported_user_primitives
]


def _config_rel(target: str, *, user: bool = False) -> str:
    profile = KNOWN_TARGETS[target]
    root_dir = (profile.user_root_dir or profile.root_dir) if user else profile.root_dir
    return f"{root_dir}/{_MERGE_HOOK_TARGETS[target].config_filename}"


# Per-run runtime artifacts a refused command may create; never durable state.
_RUNTIME = (".apm-local", ".apm-lifecycle.lock")


def _full_state(root: Path) -> dict[str, tuple[str, object]]:
    """The whole durable tree under *root*: apm.yml, lockfile, deployed files, config.

    Every path is recorded by lstat (a FIFO by type, a link by its text), so
    the refused config is compared too without opening it. Only the per-run
    lock files and the empty ``apm_modules`` directory a run creates are left
    out; anything written inside it still shows.
    """
    return {
        rel: value
        for rel, value in _tree(root).items()
        if not any(part in _RUNTIME for part in rel.split("/"))
        and not (rel.endswith("apm_modules") and value[0] == "dir")
    }


def _make_special(config: Path, kind: str) -> None:
    config.unlink()
    if kind == "fifo":
        os.mkfifo(config)
    else:
        config.mkdir()


@pytest.mark.parametrize("kind", ["fifo", "dir"])
@pytest.mark.parametrize("target", sorted(_MERGE_HOOK_TARGETS))
def test_install_refuses_a_special_hook_config(
    tmp_path: Path, apm_binary_path: Path, target: str, kind: str
) -> None:
    """A project hook config that is a FIFO or a directory is refused by name; never blocks."""
    world = _world(tmp_path, apm_binary_path)
    _hook_package(world.project / "vendor" / "p")
    _manifest(world.project / "apm.yml", "./vendor/p", target)
    rel = _config_rel(target)
    config = world.project / rel
    config.parent.mkdir(parents=True, exist_ok=True)
    world.apm("install")
    assert "p.sh" in config.read_text(encoding="utf-8"), "the hook did not deploy"
    _make_special(config, kind)
    before = _full_state(world.project)

    result = world.apm("install", expect=None)

    _refused(result, rel)
    assert _full_state(world.project) == before
    # The printed hint: remove the file, then run apm install.
    config.unlink() if kind == "fifo" else config.rmdir()
    world.apm("install")
    assert "p.sh" in config.read_text(encoding="utf-8")


@pytest.mark.parametrize("target", sorted(_MERGE_HOOK_TARGETS))
def test_home_rooted_project_install_refuses_a_fifo_hook_config(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """A project rooted at HOME (not -g) refuses a FIFO hook config the same way."""
    world = _world(tmp_path, apm_binary_path)
    home = world.isolated.home
    _hook_package(home / "vendor" / "p")
    _manifest(home / "apm.yml", "./vendor/p", target)
    rel = _config_rel(target)
    config = home / rel
    config.parent.mkdir(parents=True, exist_ok=True)
    world.apm("install", cwd=home)
    assert "p.sh" in config.read_text(encoding="utf-8"), "the hook did not deploy"
    _make_special(config, "fifo")
    before = _full_state(home)

    result = world.apm("install", cwd=home, expect=None)

    _refused(result, rel)
    assert _full_state(home) == before


def test_install_merges_into_a_regular_hook_config(tmp_path: Path, apm_binary_path: Path) -> None:
    """Control: the same project with a regular settings file merges the hook."""
    world = _world(tmp_path, apm_binary_path)
    _hook_package(world.project / "vendor" / "p")
    _manifest(world.project / "apm.yml", "./vendor/p", "claude")
    settings = world.project / ".claude" / "settings.json"
    write(settings, "{}\n")

    world.apm("install")

    assert "p.sh" in settings.read_text(encoding="utf-8")


class _FirstInstall(NamedTuple):
    world: ReplayWorld
    command: list[str]
    cwd: Path
    spec: str
    manifest: Path
    config: Path
    named: str  # the install the step names


def _first_install(tmp_path: Path, apm_binary_path: Path, scope: str) -> _FirstInstall:
    """A first ``apm install <package>`` of a hook package at *scope*: project, -g or --root."""
    world = _world(tmp_path, apm_binary_path)
    user = scope == "user"
    package = (world.isolated.package_root if user else world.project / "vendor") / "p"
    _hook_package(package)
    manifest = (world.isolated.config_root if user else world.project) / "apm.yml"
    write(manifest, "name: proj\nversion: 1.0.0\ntargets: [claude]\n")
    spec = "./vendor/p" if scope == "project" else str(package)
    command, deploy, named = ["install", spec, "--target", "claude"], world.project, "apm install"
    if user:
        command, deploy, named = [*command, "-g"], world.isolated.home, "apm install -g"
    elif scope == "root":
        deploy = world.isolated.work_root / "deploy"
        command, named = (
            ["install", "--root", str(deploy), *command[1:]],
            f"{named} --root {deploy}",
        )
    config = deploy / ".claude" / "settings.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    cwd = world.isolated.home if user else world.project
    return _FirstInstall(world, command, cwd, spec, manifest, config, named)


_SCOPES = ["project", "user", "root"]


@pytest.mark.parametrize("scope", _SCOPES)
def test_a_refused_first_install_names_the_same_command_and_it_installs(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    """#8001: the refused install restores apm.yml without the package, so a plain
    'apm install' would not install it; the step is the same command, -g or --root kept."""
    first = _first_install(tmp_path, apm_binary_path, scope)
    os.mkfifo(first.config)

    result = first.world.apm(*first.command, cwd=first.cwd, expect=None)

    text = " ".join((result.stdout + result.stderr).split())
    shown = "~/.claude/settings.json" if scope == "user" else ".claude/settings.json"
    assert result.returncode == 1 and text.isascii(), text
    assert (
        f"Refusing to merge hooks into a config that is not a regular file: {shown}. Replace "
        f"it with a regular file or remove it, then run the same '{first.named}' command again "
        "to merge the package's hooks into it."
    ) in text, text
    assert first.spec not in first.manifest.read_text(encoding="utf-8")
    assert stat.S_ISFIFO(first.config.lstat().st_mode)
    first.config.unlink()  # the printed step: remove it, then run the same command again
    rerun = first.world.apm(*first.command, cwd=first.cwd)
    assert "p.sh" in first.config.read_text(encoding="utf-8"), rerun.stdout
    assert first.spec in first.manifest.read_text(encoding="utf-8")


@pytest.mark.parametrize("scope", _SCOPES)
def test_a_first_install_into_a_regular_hook_config_installs(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    """#8001 control: the same first install with a regular config installs, as before."""
    first = _first_install(tmp_path, apm_binary_path, scope)
    write(first.config, "{}\n")

    result = first.world.apm(*first.command, cwd=first.cwd)

    assert (result.stdout + result.stderr).isascii()
    assert "p.sh" in first.config.read_text(encoding="utf-8")
    assert first.spec in first.manifest.read_text(encoding="utf-8")


_USER_CELLS = [
    *((target, "fifo") for target in _USER_TARGETS),
    ("claude", "stdin"),
    ("claude", "devnull"),
    ("claude", "dangling"),
    ("claude", "loop"),
]


@pytest.mark.parametrize(("target", "special"), _USER_CELLS)
def test_user_scope_install_refuses_a_link_to_a_special_file(
    tmp_path: Path, apm_binary_path: Path, target: str, special: str
) -> None:
    """-g follows the user's link, but a link to a special or missing file is refused, never
    read and never replaced."""
    world = _world(tmp_path, apm_binary_path)
    home = world.isolated.home
    package = world.isolated.package_root / "p"
    _hook_package(package)
    _manifest(world.isolated.config_root / "apm.yml", str(package), target)
    rel = _config_rel(target, user=True)
    config = home / rel
    config.parent.mkdir(parents=True, exist_ok=True)
    pointer = {
        "fifo": tmp_path / "pipe",
        "stdin": Path("/dev/stdin"),
        "devnull": Path("/dev/null"),
        "dangling": tmp_path / "missing.json",
        "loop": config,
    }[special]
    if special == "fifo":
        os.mkfifo(pointer)
    os.symlink(pointer, config)
    before = _full_state(home)

    result = world.apm("install", "-g", cwd=home, expect=None)

    # Whichever reader meets the link first refuses it by name: the -g link
    # policy (#5578) or, for Cursor, its preflight reader (#5561).
    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, text
    if special == "loop":
        # R126 rebind: #5648's path-component owner meets the loop first and names it once.
        loop = (
            f"[x] Refusing deployment through a symlinked path component: {rel} -> {pointer}. "
            "It is a "
            "symlink loop: point it at a real directory or file, or remove it, then retry."
        )
        assert text.count(loop) == 1, text
        assert "Refusing to merge hooks" not in text, text
    elif (target, special) == ("cursor", "fifo"):
        # R126 rebind: B3's Cursor preflight read (3b8a7954) meets the link first; the -g
        # link owner (path_security._foreign_link_refusal) names it once, before any write.
        refusal = (
            f"Refusing to write through the link {config} -> {pointer}: -g writes through "
            "only links you own whose target and directory are yours. Replace the link, "
            "then retry."
        )
        assert text.count(refusal) == 1, text
        assert text.count("Refusing to write through the link") == 1, text
        assert "Refusing to merge hooks" not in text, text
    else:
        assert "Refusing to merge hooks" in text and config.name in text, text
        assert "not a regular file" in text, text
        # The full path as the user spells it, and where the link points (R81, #5587).
        assert f"~/{rel} -> {pointer}" in text, text
    assert _full_state(home) == before
    assert os.readlink(config) == str(pointer)
    assert special != "fifo" or stat.S_ISFIFO(pointer.lstat().st_mode)
    assert special != "dangling" or not pointer.exists()


def _packed_bundle(tmp_path: Path, apm_binary_path: Path):
    """A packed plugin bundle shipping one Claude hook, its world and approval key."""
    from apm_cli.bundle.local_bundle import detect_local_bundle
    from apm_cli.security.executables import local_bundle_approval_key
    from tests.integration._marketplace_pack_kit import MarketplacePackWorld

    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    world.runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=_BOUNDED_SECONDS)
    producer = world.isolated.work_root / "hookpkg"
    write(
        producer / "apm.yml",
        "name: hookpkg\nversion: 1.0.0\ndescription: h\nlicense: MIT\ntargets: [claude]\n"
        "dependencies:\n  apm: []\n",
    )
    hooks = {
        "PreToolUse": [
            {"matcher": "Bash", "hooks": [{"type": "command", "command": "./scripts/x.sh"}]}
        ]
    }
    write(producer / ".apm" / "hooks" / "hooks.json", json.dumps({"hooks": hooks}))
    write(producer / ".apm" / "hooks" / "scripts" / "x.sh", "#!/bin/sh\necho x\n").chmod(0o755)
    (producer / ".claude").mkdir()
    world.apm(producer, "install", "--no-policy")
    world.apm(producer, "pack", "-o", str(tmp_path / "out"))
    bundle = tmp_path / "out" / "hookpkg-1.0.0"
    info = detect_local_bundle(bundle)
    key = local_bundle_approval_key(
        info.package_id, str(info.plugin_json.get("version") or ""), info.source_dir, info.lockfile
    )
    return world, bundle, key


@pytest.mark.parametrize("provenance", ["none", "created"])
@pytest.mark.parametrize("scope", ["project", "user", "home_root"])
def test_bundle_install_refuses_a_hook_config_linked_to_a_fifo(
    tmp_path: Path, apm_binary_path: Path, scope: str, provenance: str
) -> None:
    """A bundle install whose hook config is a link to a FIFO never blocks: refused, unchanged.

    *provenance* "created" first lets the bundle install create the config
    (APM's record of it exists); "none" starts from the user's link.
    """
    world, bundle, key = _packed_bundle(tmp_path, apm_binary_path)
    home = world.isolated.home
    if scope == "project":
        base = world.consumer("bundle-consumer", targets=("claude",))
    else:
        base = home
        (home / ".claude").mkdir(exist_ok=True)
    manifest_dir = home / ".apm" if scope == "user" else base
    dump_yaml(
        {
            "name": "consumer",
            "version": "0.1.0",
            "targets": ["claude"],
            "executables": {"allow": {key: {"hooks": True}}},
        },
        manifest_dir / "apm.yml",
    )
    flags = ("-g",) if scope == "user" else ()
    cwd = world.isolated.work_root if scope == "user" else base
    config = base / ".claude" / "settings.json"
    if provenance == "created":
        world.apm(cwd, "install", *flags, str(bundle), "--no-policy")
        assert "x.sh" in config.read_text(encoding="utf-8"), "the bundle hook did not deploy"
        config.unlink()
    os.mkfifo(tmp_path / "pipe")
    os.symlink(tmp_path / "pipe", config)
    before = _full_state(base)

    result = world.apm(cwd, "install", *flags, str(bundle), "--no-policy", expect=None)

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, text
    assert "Refusing to merge hooks" in text and "settings.json" in text, text
    assert _full_state(base) == before
    assert stat.S_ISFIFO((tmp_path / "pipe").lstat().st_mode)
