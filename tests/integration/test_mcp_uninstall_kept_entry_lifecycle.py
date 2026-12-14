"""`apm uninstall` that keeps a user-edited MCP entry prints one recovery step (#4864 R-U).

PROMISE: P-INV-I7 -- a failed command preserves state and names how to finish: the
uninstall keeps the edited entry and its lock claim, prints one instruction naming the
file and the entry, and following that instruction as printed converges in one pass
(source: https://github.com/microsoft/apm/issues/4864#issuecomment-7681729269, R-U).
CELL: OP=uninstall SRC=local-path PRIM=mcp SCOPE=project|user TGT=claude
DEPLOYED=user-edited.
OWNER: src/apm_cli/install/mcp/retirement.py (the kept-entry refusal remedy).
"""

from __future__ import annotations

import json
import os
import re
import shlex
from pathlib import Path

import pytest

from apm_cli.deps.lockfile import LockFile
from apm_cli.utils.yaml_io import dump_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I7"),
]

_HTTP = {"name": "notes", "registry": False, "transport": "http", "url": "http://127.0.0.1:8000/a"}


class _World:
    def __init__(self, tmp_path: Path, apm: Path, *, user_scope: bool) -> None:
        self.isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
        self.project = self.isolated.work_root / "consumer"
        self.project.mkdir()
        self.user_scope = user_scope
        self.root = self.isolated.config_root if user_scope else self.project
        manifest = {"name": "consumer", "version": "1.0.0", "targets": ["claude"]}
        dump_yaml({**manifest, "dependencies": {}}, self.root / "apm.yml")
        self.runner = ApmLifecycleRunner((str(apm),))
        self.config = (
            self.isolated.home / ".claude.json" if user_scope else self.project / ".mcp.json"
        )

    def run(self, *args: str, scoped: bool = True) -> CommandResult:
        flags = ("--global",) if scoped and self.user_scope else ()
        env = self.isolated.subprocess_env(overrides={"CLAUDE_CONFIG_DIR": ""})
        return self.runner.run(
            (*args, *flags), cwd=self.project, env=env, scenario_id="mcp-uninstall-kept"
        )

    def audit(self) -> CommandResult:
        env = self.isolated.subprocess_env(overrides={"CLAUDE_CONFIG_DIR": ""})
        return self.runner.run(
            ("audit", "--ci", "--no-policy"), cwd=self.root, env=env, scenario_id="audit"
        )

    def servers(self) -> dict:
        if not self.config.exists():
            return {}
        return json.loads(self.config.read_text(encoding="utf-8")).get("mcpServers", {})

    def write_servers(self, servers: dict) -> None:
        data = json.loads(self.config.read_text(encoding="utf-8"))
        data["mcpServers"] = servers
        self.config.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    def claims(self) -> dict:
        lock = LockFile.read(self.root / "apm.lock.yaml")
        assert lock is not None
        return dict(lock.mcp_target_servers or {})


def _ok(result: CommandResult) -> None:
    assert result.returncode == 0, f"{result.command!r}\n{result.stdout}\n{result.stderr}"


@pytest.mark.parametrize("user_scope", [False, True], ids=["project", "user"])
def test_uninstall_keeping_an_edited_entry_prints_one_step_that_converges(
    tmp_path: Path, apm_binary_path: Path, user_scope: bool
) -> None:
    world = _World(tmp_path, apm_binary_path, user_scope=user_scope)
    package = LocalPackageFactory(world.isolated.work_root / "packages").create(
        "notes-package", mcp_dependencies=(_HTTP,)
    )
    _ok(world.run("install", str(package.root), "--trust-transitive-mcp", "--no-policy"))
    edited = {**world.servers()["notes"], "url": "http://127.0.0.1:9/personal"}
    world.write_servers({**world.servers(), "notes": edited})
    before = world.config.read_bytes()

    result = world.run("uninstall", str(package.root))

    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, output
    assert world.config.read_bytes() == before  # the edited entry is kept
    assert world.claims() == {"claude": ["notes"]}  # and so is its lock claim
    assert "retry the same command" not in output, output
    steps = re.findall(r"then run '(apm install[^']*)'", output)
    assert len(steps) == 1, output  # exactly one recovery instruction
    assert world.config.name in output and "notes" in output, output

    # Follow the removal branch exactly as printed.
    world.write_servers({k: v for k, v in world.servers().items() if k != "notes"})
    _ok(world.run(*shlex.split(steps[0])[1:], scoped=False))

    assert "notes" not in world.servers()
    assert world.claims().get("claude", []) == []
    _ok(world.run("install", "--frozen"))
    _ok(world.audit())
