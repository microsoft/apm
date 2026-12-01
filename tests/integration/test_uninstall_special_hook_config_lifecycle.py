"""Uninstall refuses a non-regular merged hook config before any change (R81/R101, R93).

PROMISE: P-LAW-filesystem.regular_files_only -- a FIFO (or socket, device)
at a merged hook config is never read or waited on; uninstall names it in its
preflight, within bounded time.
PROMISE: P-LAW-transaction.failed_command_preserves_state -- the refusal comes
before any removal: apm.yml, the lockfile, apm_modules, deployment receipts
and every deployed file are byte-identical afterwards (GEN row ax-453e1853e9:
uninstall -g removed the packages first, then failed hook cleanup unnamed).
CELL: OP=uninstall SCOPE=user PRIM=hook(merged) FTYPE=fifo TGT=_USER_TARGETS
CELL: OP=uninstall SCOPE={project,home-root} PRIM=hook(merged) FTYPE=fifo
      TGT=_MERGE_HOOK_TARGETS
"""

from __future__ import annotations

import os
import re
import stat
import sys
from pathlib import Path

import pytest
import yaml

from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS
from tests.integration.test_hook_config_special_file_lifecycle import (
    _USER_TARGETS,
    _config_rel,
    _full_state,
    _hook_package,
    _manifest,
    _world,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.skipif(sys.platform == "win32", reason="needs mkfifo"),
    pytest.mark.promise(
        "P-LAW-filesystem.regular_files_only",
        "P-LAW-transaction.failed_command_preserves_state",
        "P-INV-I7",
        "P-INV-I8",
    ),
]

# R1 (QL, R126 rebind): one preflight owner (refuse_refused_hook_cleanup) names the config
# with its reason in its one refusal block.
_REFUSAL = ": it is not a regular file"
_REFUSED = "Uninstall refused before any change."


def _state(world) -> dict[str, dict]:
    roots = {
        "project": world.project,
        "home": world.isolated.home,
        "apm-home": world.isolated.config_root,
    }
    return {label: _full_state(root) for label, root in roots.items() if root.exists()}


def _named_once(result, config: Path) -> bool:
    """The config named once, with its reason, in the one block; one refusal line."""
    text = " ".join((result.stdout + result.stderr).split())
    line = re.findall(r"Preserved managed hook path: (\S+): it is not a regular file", text)
    return len(line) == 1 and line[0].endswith(config.name) and text.count(_REFUSED) == 1


def _cleans(result, target: str) -> bool:
    """Whether this uninstall's cleanup selects *target*; the preflight checks only those.

    Cleanup skips a target the lockfile records no deployment for and says so.
    """
    return f"Not deployed to {target}:" not in " ".join((result.stdout + result.stderr).split())


def _deploy_then_fifo(world, root: Path, target: str, *args: str) -> Path:
    """Install the hook package under *root*, then turn its merged config into a FIFO."""
    config = root / _config_rel(target)
    config.parent.mkdir(parents=True, exist_ok=True)
    world.apm("install", *args, cwd=root)
    assert "p.sh" in config.read_text(encoding="utf-8"), "the hook did not deploy"
    config.unlink()
    os.mkfifo(config)
    return config


@pytest.mark.parametrize("target", _USER_TARGETS)
def test_user_uninstall_refuses_a_fifo_merged_hook_config_before_any_change(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    world = _world(tmp_path, apm_binary_path)
    home = world.isolated.home
    package = world.isolated.package_root / "p"
    _hook_package(package)
    _manifest(world.isolated.config_root / "apm.yml", str(package), target)
    config = home / _config_rel(target, user=True)
    config.parent.mkdir(parents=True, exist_ok=True)
    world.apm("install", "-g", cwd=home)
    if os.path.lexists(config):
        config.unlink()
    os.mkfifo(config)
    before = _state(world)

    result = world.apm("uninstall", str(package), "-g", cwd=home, expect=None)

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert _named_once(result, config), output
    assert stat.S_ISFIFO(config.lstat().st_mode)
    assert _state(world) == before, "uninstall changed state before refusing"


@pytest.mark.parametrize("target", sorted(_MERGE_HOOK_TARGETS))
def test_project_uninstall_refuses_a_fifo_merged_hook_config_before_any_change(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    world = _world(tmp_path, apm_binary_path)
    _hook_package(world.project / "vendor" / "p")
    _manifest(world.project / "apm.yml", "./vendor/p", target)
    config = _deploy_then_fifo(world, world.project, target)
    before = _state(world)

    result = world.apm("uninstall", "./vendor/p", cwd=world.project, expect=None)

    output = result.stdout + result.stderr
    assert stat.S_ISFIFO(config.lstat().st_mode)
    if not _cleans(result, target):
        # Cleanup never reads this config, so nothing refuses (only cleaned targets).
        assert result.returncode == 0, output
        assert _REFUSAL not in output, output
        return
    assert result.returncode == 1, output
    assert _named_once(result, config), output
    assert _state(world) == before, "uninstall changed state before refusing"


@pytest.mark.parametrize("target", sorted(_MERGE_HOOK_TARGETS))
def test_home_rooted_project_uninstall_refuses_a_fifo_merged_hook_config(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """A project rooted at HOME (not -g) is refused the same way, before any change."""
    world = _world(tmp_path, apm_binary_path)
    home = world.isolated.home
    _hook_package(home / "vendor" / "p")
    _manifest(home / "apm.yml", "./vendor/p", target)
    config = _deploy_then_fifo(world, home, target)
    before = _state(world)

    result = world.apm("uninstall", "./vendor/p", cwd=home, expect=None)

    output = result.stdout + result.stderr
    assert stat.S_ISFIFO(config.lstat().st_mode)
    if not _cleans(result, target):
        # Cleanup never reads this config, so nothing refuses (only cleaned targets).
        assert result.returncode == 0, output
        assert _REFUSAL not in output, output
        return
    assert result.returncode == 1, output
    assert _named_once(result, config), output
    assert _state(world) == before, "uninstall changed state before refusing"


def test_uninstall_ignores_a_fifo_config_of_a_target_it_does_not_clean(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The preflight checks only the targets cleanup touches: in a copilot-only project an
    unrelated FIFO at .claude/settings.json never blocks uninstall, and is left alone."""
    world = _world(tmp_path, apm_binary_path)
    _hook_package(world.project / "vendor" / "p")
    _manifest(world.project / "apm.yml", "./vendor/p", "copilot")
    world.apm("install", cwd=world.project)
    unrelated = world.project / ".claude" / "settings.json"
    unrelated.parent.mkdir(parents=True, exist_ok=True)
    os.mkfifo(unrelated)

    result = world.apm("uninstall", "./vendor/p", cwd=world.project, expect=None)

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert _REFUSAL not in output, output
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    assert not (manifest.get("dependencies") or {}).get("apm"), manifest
    assert stat.S_ISFIFO(unrelated.lstat().st_mode)


def _q_package(root: Path) -> None:
    """A second hook package (q) beside p, so a sidecar can record q and not p."""
    _hook_package(root)
    (root / "apm.yml").write_text("name: q\nversion: 1.0.0\n", encoding="utf-8")


@pytest.mark.parametrize("scope", ["project", "user"])
def test_uninstall_refuses_a_fifo_config_whose_sidecar_names_only_another_package(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    """R1 residual (QL/LC2): a FIFO merged config whose sidecar records q, not p.

    The one preflight owner judges every config whose sidecar records an owner, so
    'apm uninstall p' still names it once with its reason, refuses (rc 1), never
    opens the FIFO (bounded runner, no hang) and leaves every byte as it was.
    """
    world = _world(tmp_path, apm_binary_path)
    user = scope == "user"
    root = world.isolated.home if user else world.project
    packages = world.isolated.package_root if user else world.project / "vendor"
    manifest = (world.isolated.config_root if user else world.project) / "apm.yml"
    flags = ("-g",) if user else ()
    p, q = packages / "p", packages / "q"
    _hook_package(p)
    _q_package(q)
    spec = (str(p), str(q)) if user else ("./vendor/p", "./vendor/q")
    _manifest(manifest, spec[1], "claude")
    config = root / _config_rel("claude", user=user)
    config.parent.mkdir(parents=True, exist_ok=True)
    world.apm("install", *flags, cwd=root)
    sidecar = config.with_name("apm-hooks.json")
    q_only = sidecar.read_bytes()
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"]["apm"] = list(spec)
    data["executables"]["allow"][spec[0]] = {"hooks": True}
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    world.apm("install", *flags, cwd=root)
    sidecar.write_bytes(q_only)  # the record names q only
    config.unlink()
    os.mkfifo(config)
    before = _state(world)

    result = world.apm("uninstall", spec[0], *flags, cwd=root, expect=None)

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert _named_once(result, config), output
    assert stat.S_ISFIFO(config.lstat().st_mode)
    assert _state(world) == before, "uninstall changed state before refusing"
