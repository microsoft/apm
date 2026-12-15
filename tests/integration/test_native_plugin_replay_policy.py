"""A native plugin replay reports the managed-policy block the full run reports (#6376).

PROMISE: P-INV-I7 -- the replay prints the full run's lines; Claude Code's
managed policy (``strictKnownMarketplaces``, #6411) is read on every run, never
keyed by the replay (source: src/apm_cli/install/fast_output.py,
install/native_replay.py policy_warnings).
CELL: OP=install(repeat) SRC=git PRIM=plugin(native) SCOPE=project TGT=claude
POLICY=remote-only

In process: the managed-settings location table the owner imports
(``MANAGED_ROOTS``) points under tmp_path, so the system directory is never read.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner

from apm_cli.cli import cli
from apm_cli.native_plugins import claude_managed_policy
from tests.integration._install_audit_replay_kit import ReplayWorld, Shape, write

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-INV-I7"),
]

_HIT = "install fast path: no-op (desired state already deployed)"
_BLOCKED = "Claude Code will not load kit: its managed settings ("


def _plugin(root: Path, name: str) -> None:
    write(root / ".claude-plugin/plugin.json", json.dumps({"name": name, "version": "1.0.0"}))
    write(root / "skills/alpha/SKILL.md", "---\nname: alpha\ndescription: alpha\n---\nAlpha.\n")


def test_a_replay_reports_the_managed_policy_block_the_full_run_reports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = ReplayWorld.create(tmp_path, Path(sys.executable))  # its runner stays unused
    dep = world.publish("kit", _plugin)
    sha = world.git(world.repos["kit"].worktree, "rev-parse", "HEAD").strip()
    world.manifest(Shape(deps=[f"{dep}#{sha}"], uninstall="", targets=("claude",)))
    trusted = {"projects": {str(world.project.resolve()): {"hasTrustDialogAccepted": True}}}
    (world.isolated.home / ".claude.json").write_text(json.dumps(trusted), encoding="utf-8")
    managed = tmp_path / "managed"
    managed.mkdir()
    remote_only = [{"source": "git", "url": "https://git.example/m.git"}]
    (managed / "managed-settings.json").write_text(
        json.dumps({"strictKnownMarketplaces": remote_only}), encoding="utf-8"
    )
    roots = tuple((os_name, str(managed)) for os_name in ("macos", "linux", "windows"))
    monkeypatch.setattr(claude_managed_policy, "MANAGED_ROOTS", roots)
    for name, value in {**world.env, "NO_COLOR": "1"}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.chdir(world.project)

    def install(fast_path: str) -> tuple[str, list[str]]:
        monkeypatch.setenv("APM_INSTALL_FAST_PATH", fast_path)
        result = CliRunner().invoke(cli, ["install"], catch_exceptions=False)
        assert result.exit_code == 0, result.stdout + result.stderr
        lines = (result.stdout + result.stderr).splitlines()
        return result.stderr, [line for line in lines if _BLOCKED in line]

    _, cold = install("0")
    _, full = install("0")
    trace, replayed = install("trace")

    assert (world.project / ".agents/plugins/kit").is_dir()
    assert len(cold) == len(full) == 1, (cold, full)
    assert _HIT in trace, trace
    assert replayed == full
