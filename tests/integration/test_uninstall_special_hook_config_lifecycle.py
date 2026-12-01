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

import json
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


def _lock_cleans(root: Path, target: str) -> bool:
    """Whether uninstall's cleanup selects *target*, read from the world before the command.

    Cleanup cleans a target the lockfile records a file deployment for; with no
    file rows recorded it cleans every target. The preflight checks only those.
    """
    data = yaml.safe_load((root / "apm.lock.yaml").read_text(encoding="utf-8")) or {}
    rows = [
        row
        for row in data.get("deployments") or ()
        if isinstance(row, dict) and row.get("runtime") is None
    ]
    return not rows or any(row.get("target") == target for row in rows)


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
    cleans = _lock_cleans(world.project, target)
    before = _state(world)

    result = world.apm("uninstall", "./vendor/p", cwd=world.project, expect=None)

    output = result.stdout + result.stderr
    assert stat.S_ISFIFO(config.lstat().st_mode)
    if not cleans:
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
    cleans = _lock_cleans(home, target)
    before = _state(world)

    result = world.apm("uninstall", "./vendor/p", cwd=home, expect=None)

    output = result.stdout + result.stderr
    assert stat.S_ISFIFO(config.lstat().st_mode)
    if not cleans:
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


def test_an_unreadable_other_scope_lock_never_blocks_a_target_uninstall_does_not_clean(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A Copilot-only uninstall in a HOME project never touches the shared Claude config,
    so the user scope's unreadable lockfile does not block it (R139): exit 0, the package's
    lock row and Copilot files are removed, and the other scope's config entry and its
    unreadable lock are left byte-for-byte."""
    world = _world(tmp_path, apm_binary_path)
    home = world.isolated.home
    _hook_package(home / "vendor" / "p")
    _manifest(home / "apm.yml", "./vendor/p", "copilot")
    world.apm("install", cwd=home)
    lock = yaml.safe_load((home / "apm.lock.yaml").read_text(encoding="utf-8"))
    recorded = {
        path for row in lock.get("dependencies") or () for path in row.get("deployed_files") or ()
    } | {
        row["value"]
        for row in lock.get("deployments") or ()
        if isinstance(row, dict) and row.get("runtime") is None and row.get("target") == "copilot"
    }
    deployed = [home / path for path in sorted(recorded)]
    assert deployed and all(os.path.lexists(path) for path in deployed), lock
    shared = home / ".claude" / "settings.json"
    shared.parent.mkdir(parents=True, exist_ok=True)
    other_entry = {
        "hooks": {
            "PreToolUse": [
                {
                    "matcher": "Bash",
                    "hooks": [{"type": "command", "command": "bash ~/.claude/hooks/u/run.sh"}],
                    "_apm_source": "u",
                }
            ]
        }
    }
    shared.write_text(json.dumps(other_entry, indent=2) + "\n", encoding="utf-8")
    shared_bytes = shared.read_bytes()
    other_lock = world.isolated.config_root / "apm.lock.yaml"
    other_lock.write_text("version: [broken\n", encoding="utf-8")

    result = world.apm("uninstall", "./vendor/p", cwd=home, expect=None)

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert "another install scope shares" not in output, output
    manifest = yaml.safe_load((home / "apm.yml").read_text(encoding="utf-8"))
    assert not (manifest.get("dependencies") or {}).get("apm"), manifest
    lock_path = home / "apm.lock.yaml"
    # The last package gone: the lockfile is removed, or kept with no dependency rows.
    after = yaml.safe_load(lock_path.read_text(encoding="utf-8")) if lock_path.exists() else {}
    assert not (after or {}).get("dependencies"), after
    assert not any(os.path.lexists(path) for path in deployed), output
    assert shared.read_bytes() == shared_bytes
    assert other_lock.read_text(encoding="utf-8") == "version: [broken\n"


def test_an_unreadable_user_lock_keeps_only_shared_files_and_names_them_once(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """I7 (QL): a HOME project uninstall with an unreadable user-scope lock keeps only the
    files the user scope could have deployed (.claude/), names them in ONE kept line with
    the repair step, and cleans the rest (.github/): exit 0. Executing the printed hint
    (move the lock aside, run 'apm install -g', delete the named files) rebuilds the user
    lock, and the next command is silent and leaves nothing behind (Step 9)."""
    world = _world(tmp_path, apm_binary_path)
    home = world.isolated.home
    package = home / "vendor" / "p"
    write_text = {
        "apm.yml": "name: p\nversion: 1.0.0\n",
        ".apm/instructions/keep.instructions.md": '---\napplyTo: "**"\n---\nKeep.\n',
    }
    for rel, text in write_text.items():
        (package / rel).parent.mkdir(parents=True, exist_ok=True)
        (package / rel).write_text(text, encoding="utf-8")
    (home / "apm.yml").write_text(
        yaml.safe_dump(
            {
                "name": "proj",
                "version": "1.0.0",
                "targets": ["claude", "copilot"],
                "dependencies": {"apm": ["./vendor/p"]},
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    world.apm("install", cwd=home)
    lock = yaml.safe_load((home / "apm.lock.yaml").read_text(encoding="utf-8"))
    recorded = {
        path for row in lock.get("dependencies") or () for path in row.get("deployed_files") or ()
    }
    shared = sorted(path for path in recorded if path.startswith(".claude/"))
    project_only = sorted(path for path in recorded if path.startswith(".github/"))
    assert shared and project_only, recorded
    user_manifest = world.isolated.config_root / "apm.yml"
    user_manifest.write_text("name: u\nversion: 1.0.0\ndependencies:\n  apm: []\n", "utf-8")
    user_lock = world.isolated.config_root / "apm.lock.yaml"
    user_lock.write_text("version: [broken\n", encoding="utf-8")

    result = world.apm("uninstall", "./vendor/p", cwd=home, expect=None)

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 0, text
    assert text.count("the other install scope may still use") == 1, text
    assert all(path in text for path in shared), text
    assert "apm install -g" in text, text
    assert all((home / path).exists() for path in shared), "a shared file was deleted"
    assert not any((home / path).exists() for path in project_only), "a .github file was kept"

    # Step 9: execute the printed hint, in order.
    user_lock.rename(user_lock.with_name("apm.lock.yaml.aside"))
    rebuilt = world.apm("install", "-g", cwd=home, expect=None)
    rebuilt_text = " ".join((rebuilt.stdout + rebuilt.stderr).split())
    assert rebuilt.returncode == 0, rebuilt_text
    # The repaired user scope declares nothing, so it records nothing: no lockfile to misread.
    assert not user_lock.exists(), rebuilt_text
    assert "may still use" not in rebuilt_text, rebuilt_text
    # No lockfile records them any more, so APM never deletes them: the hint's last step does.
    assert all((home / path).exists() for path in shared), rebuilt_text
    for path in shared:
        (home / path).unlink()

    after = world.apm("install", cwd=home, expect=None)

    after_text = " ".join((after.stdout + after.stderr).split())
    assert after.returncode == 0, after_text
    assert "[!]" not in after_text and "[x]" not in after_text, after_text
    assert not any((home / path).exists() for path in recorded), after_text


def test_a_fifo_config_is_the_one_refusal_named_over_an_unmanaged_lock_path(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """AUD (R188): a FIFO merged hook config AND a lock row naming a path APM does not
    manage. The non-regular config refusal runs first (R1: named once by the one preflight
    owner), so exactly one [x] prints, the unmanaged-path refusal never prints, and nothing
    changes."""
    target = "claude"  # its cleanup reads the merged config (the cells above cover every target)
    world = _world(tmp_path, apm_binary_path)
    _hook_package(world.project / "vendor" / "p")
    _manifest(world.project / "apm.yml", "./vendor/p", target)
    config = _deploy_then_fifo(world, world.project, target)
    lock_path = world.project / "apm.lock.yaml"
    lock = yaml.safe_load(lock_path.read_text(encoding="utf-8"))
    row = next(dep for dep in lock["dependencies"] if dep.get("deployed_files"))
    row["deployed_files"].append("docs/not-managed-by-apm.md")
    lock_path.write_text(yaml.safe_dump(lock, sort_keys=False), encoding="utf-8")
    before = _state(world)

    result = world.apm("uninstall", "./vendor/p", cwd=world.project, expect=None)

    output = result.stdout + result.stderr
    errors = [line for line in output.splitlines() if line.lstrip().startswith("[x]")]
    assert result.returncode == 1, output
    assert len(errors) == 1 and _REFUSED in errors[0], output
    assert _named_once(result, config), output  # R1: the one owner names it, with its reason
    assert "records paths APM does not manage" not in output, output
    assert stat.S_ISFIFO(config.lstat().st_mode)
    assert _state(world) == before, "uninstall changed state before refusing"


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
