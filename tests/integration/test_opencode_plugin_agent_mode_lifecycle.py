"""APMLifecycle: Claude-style plugin agents run as OpenCode subagents (#5845).

PROMISE: P-INV-I1 -- ``apm install --target opencode`` deploys a normalized
Claude-style plugin agent that declares no ``mode`` with ``mode: all``, so
OpenCode (which defaults a custom agent to ``primary``) can run it as a
subagent; an authored ``mode`` and every APM-package agent deploy unchanged,
and the rendered file converges and uninstalls like any managed file
(source: #5845 scope record; opencode.ai/docs/agents, Modes).
CELL: OP=install|uninstall SRC=local PRIM=agent SCOPE=project TGT=opencode
PKG=marketplace_plugin|apm_package MODE=absent|authored
owner: integration/opencode_frontmatter.py with_plugin_agent_mode
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.lifecycle_state import LifecycleStateSnapshot
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I1", "P-INV-I2", "P-INV-I7"),
]

_HELPER = "---\nname: helper\ndescription: Helper\n---\nHelp.\n"
_AUTHORED = "---\nname: lead\ndescription: Lead\nmode: primary\n---\nLead.\n"
_NATIVE = "---\nname: native\ndescription: Native\n---\nNative.\n"
_INSTALL = ("--target", "opencode", "--no-policy")


class _World:
    def __init__(self, root: Path, binary: Path) -> None:
        self.isolated = IsolatedApmEnvironment.create(root, base_env=dict(os.environ))
        self.project = self.isolated.work_root / "project"
        (self.project / ".opencode").mkdir(parents=True)
        (self.project / "apm.yml").write_text(
            "name: consumer\nversion: 1.0.0\ndependencies:\n  apm: []\n", encoding="utf-8"
        )
        self.plugin = self.isolated.work_root / "plugins" / "demo-plugin"
        _write(self.plugin / ".claude-plugin" / "plugin.json", json.dumps({"name": "demo-plugin"}))
        _write(self.plugin / "agents" / "helper.md", _HELPER)
        _write(self.plugin / "agents" / "lead.md", _AUTHORED)
        packages = LocalPackageFactory(self.isolated.work_root / "packages")
        self.package = packages.create("native-pkg", targets=("opencode",))
        self.native_source = packages.add_agent(self.package, "native", _NATIVE)
        self.runner = ApmLifecycleRunner((str(binary),), timeout_seconds=180)
        self.env = self.isolated.subprocess_env(overrides={"APM_NON_INTERACTIVE": "1"})

    def run(self, *args: str) -> CommandResult:
        result = self.runner.run(
            args, cwd=self.project, env=self.env, scenario_id=" ".join(args[:2])
        )
        text = result.stdout + result.stderr
        assert result.returncode == 0, f"{result.command}\n{text}"
        assert text.isascii(), text
        return result

    def agent(self, name: str) -> Path:
        return self.project / ".opencode" / "agents" / f"{name}.md"

    def snapshot(self) -> LifecycleStateSnapshot:
        return LifecycleStateSnapshot.capture(self.project, targets=("opencode",))


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def world(tmp_path: Path, apm_binary_path: Path) -> Iterator[_World]:
    yield _World(tmp_path / "world", apm_binary_path)


def test_plugin_agent_without_mode_deploys_as_mode_all(world: _World) -> None:
    """Only a plugin agent that declares no mode gains ``mode: all``."""
    world.run("install", str(world.plugin), str(world.package.root), *_INSTALL)

    assert world.agent("helper").read_text(encoding="utf-8") == (
        "---\nname: helper\ndescription: Helper\nmode: all\n---\nHelp.\n"
    )
    assert world.agent("lead").read_bytes() == _AUTHORED.encode()
    assert world.agent("native").read_bytes() == world.native_source.read_bytes()

    converged = world.snapshot()
    world.run("install", *_INSTALL)
    assert world.snapshot() == converged

    world.run("uninstall", str(world.plugin))
    assert not world.agent("helper").exists()
    assert not world.agent("lead").exists()
    assert world.agent("native").read_bytes() == world.native_source.read_bytes()
