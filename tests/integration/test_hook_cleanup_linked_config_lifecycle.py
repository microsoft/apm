"""Hook cleanup never reads or writes through a linked merged hook config (#5181, #5541).

PROMISE: P-LAW-ownership.preserve_unowned -- cleanup never replaces a user's
link or changes its target (the target bytes and the link itself are the
decisive state; #5181 ledger row).
PROMISE: P-INV-I5 -- each command writes only its declared write set: cleanup
applies the same link policy as merge, so a project config path that is a link
is kept, named and reported as incomplete cleanup, and the link's target is
unchanged (source: #5181 scope record; #5541 cleanup link policy).
CELL: OP=uninstall SRC=local PRIM=hook(merged) SCOPE=project TGT=claude
      CONFIG=link-to-outside-file
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.durable_tree import durable_tree
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.lifecycle_state import LifecycleStateSnapshot
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise(
        "P-INV-I5",
        "P-INV-I7",
        "P-LAW-ownership.preserve_unowned",
        "P-LAW-links.scope_policy",
    ),
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
]

_INSTALL = ("install", "--parallel-downloads", "0")
_USER_ENTRY = {"matcher": "Edit", "hooks": [{"type": "command", "command": "echo user"}]}


def _describe(result: CommandResult) -> str:
    return f"exit={result.returncode}\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"


def _commands(config: Path) -> list[str]:
    data = json.loads(config.read_text(encoding="utf-8"))
    return [
        hook["command"]
        for entries in data.get("hooks", {}).values()
        for entry in entries
        for hook in entry.get("hooks", [])
    ]


def test_uninstall_keeps_a_linked_hook_config_and_leaves_its_target_unchanged(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Uninstall keeps the linked config, reports incomplete cleanup and exits 1."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env=dict(os.environ))
    environment = isolated.subprocess_env()
    sources = LocalPackageFactory(isolated.package_root)
    package = sources.create("hooked", targets=("claude",))
    sources.add_hook(
        package,
        "gate",
        {
            "hooks": {
                "PreToolUse": [
                    {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo pkg"}]}
                ]
            }
        },
    )
    consumer = LocalPackageFactory(isolated.work_root).create(
        "consumer", dependencies=({"path": str(package.root)},), targets=("claude",)
    )
    runner = ApmLifecycleRunner((str(apm_binary_path),))
    installed = runner.run(_INSTALL, scenario_id="install", cwd=consumer.root, env=environment)
    assert installed.returncode == 0, _describe(installed)

    config = consumer.root / ".claude" / "settings.json"
    assert "echo pkg" in _commands(config), config.read_text(encoding="utf-8")
    outside = isolated.root / "outside" / "settings.json"
    outside.parent.mkdir()
    data = json.loads(config.read_text(encoding="utf-8"))
    data["hooks"].setdefault("PostToolUse", []).append(_USER_ENTRY)
    outside.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    config.unlink()
    config.symlink_to(outside)
    outside_before = outside.read_bytes()
    state_before = LifecycleStateSnapshot.capture(consumer.root, targets=("claude",))
    tree_before = durable_tree(consumer.root, exclude=("apm_modules", ".git"))

    removed = runner.run(
        ("uninstall", str(package.root)),
        scenario_id="uninstall",
        cwd=consumer.root,
        env=environment,
    )

    assert config.is_symlink(), _describe(removed)
    assert outside.read_bytes() == outside_before
    # #5593 / P-LAW-transaction (amended): the refused uninstall keeps apm.yml,
    # the lock and every deployed file exactly as they were.
    state_after = LifecycleStateSnapshot.capture(consumer.root, targets=("claude",))
    assert state_after.manifest_bytes == state_before.manifest_bytes, _describe(removed)
    assert state_after.lockfile_bytes == state_before.lockfile_bytes, _describe(removed)
    assert durable_tree(consumer.root, exclude=("apm_modules", ".git")) == tree_before, _describe(
        removed
    )
    assert removed.returncode == 1, _describe(removed)
    text = " ".join(removed.stdout.split())
    assert "Preserved managed hook path:" in text and ".claude/settings.json" in text, text
    assert "managed hook cleanup is incomplete" in text, text
    # uninstall.md: the package is removed from apm.yml even though cleanup is incomplete.
    assert str(package.root) not in (consumer.root / "apm.yml").read_text(encoding="utf-8")
    for stream in (removed.stdout, removed.stderr):
        assert stream.isascii(), _describe(removed)

    # The documented remedy (uninstall.md): the declaration is already gone, so
    # replace the link with a regular file, re-declare the package with
    # `apm install <package>`, then uninstall it again. Only the user's own
    # entry survives.
    config.unlink()
    config.write_bytes(outside_before)
    redeclared = runner.run(
        ("install", str(package.root), "--parallel-downloads", "0"),
        scenario_id="redeclare",
        cwd=consumer.root,
        env=environment,
    )
    assert redeclared.returncode == 0, _describe(redeclared)
    assert _commands(config).count("echo pkg") == 1, config.read_text(encoding="utf-8")
    repaired = runner.run(
        ("uninstall", str(package.root)), scenario_id="repair", cwd=consumer.root, env=environment
    )
    assert repaired.returncode == 0, _describe(repaired)
    commands = _commands(config)
    assert "echo pkg" not in commands, config.read_text(encoding="utf-8")
    assert "echo user" in commands, config.read_text(encoding="utf-8")
    assert not config.is_symlink()
    assert outside.read_bytes() == outside_before
