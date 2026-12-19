"""`apm uninstall` reads apm.yml's target declaration as install does (#7111).

PROMISE: P-INV-I7 -- nothing is skipped silently: an uninstall under the deprecated
singular ``target: agents`` (still admitted, OpenAPM 4.2.1) retires the package's MCP
server as install resolved it (copilot), and an uninstall whose MCP cleanup fails
exits non-zero without "Uninstall complete"
(source: https://github.com/microsoft/apm/issues/7111).
CELL: OP=uninstall SRC=local-path PRIM=mcp SCOPE=project TGT=copilot
DEPLOYED=unedited MANIFEST=target-singular.
OWNER: src/apm_cli/models/manifest_targets.py (ManifestTargetDeclaration.restriction,
the declaration's alias rule) and src/apm_cli/commands/uninstall/cli.py
(_report_uninstall_outcome, the outcome).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from apm_cli.deps.lockfile import LockFile
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I7"),
]

_ROOT_SERVER = {"name": "my-server", "registry": False, "transport": "stdio", "command": "npx"}
_PKG_SERVER = {"name": "pkg-server", "registry": False, "transport": "stdio", "command": "node"}


class _World:
    def __init__(self, tmp_path: Path, apm: Path, target_fields: dict) -> None:
        self.isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
        self.project = self.isolated.work_root / "consumer"
        self.project.mkdir()
        self.manifest = self.project / "apm.yml"
        dump_yaml(
            {
                "name": "consumer",
                "version": "1.0.0",
                **target_fields,
                "dependencies": {"mcp": [_ROOT_SERVER]},
            },
            self.manifest,
        )
        self.runner = ApmLifecycleRunner((str(apm),))
        self.package = LocalPackageFactory(self.isolated.work_root / "packages").create(
            "pkgmcp", mcp_dependencies=(_PKG_SERVER,)
        )

    def run(self, *args: str) -> CommandResult:
        return self.runner.run(
            args,
            cwd=self.project,
            env=self.isolated.subprocess_env(),
            scenario_id="uninstall-target-declaration",
        )

    def servers(self) -> list[str]:
        data = json.loads((self.project / ".mcp.json").read_text(encoding="utf-8"))
        return sorted(data.get("mcpServers", {}))

    def locked_servers(self) -> list[str]:
        lock = LockFile.read(self.project / "apm.lock.yaml")
        assert lock is not None
        return sorted(lock.mcp_servers or ())

    def lock_text(self) -> str:
        return (self.project / "apm.lock.yaml").read_text(encoding="utf-8")


def _output(result: CommandResult) -> str:
    return " ".join((result.stdout + result.stderr).split())


def _ok(result: CommandResult) -> None:
    assert result.returncode == 0, f"{result.command!r}\n{result.stdout}\n{result.stderr}"


@pytest.mark.parametrize(
    "target_fields",
    [
        {"target": "agents"},
        {"target": ["agents"]},
        {"target": "copilot,agents"},
        {"targets": ["copilot"]},
    ],
    ids=["scalar", "list", "csv", "control-targets-copilot"],
)
def test_uninstall_under_target_agents_retires_the_package_mcp_server(
    tmp_path: Path, apm_binary_path: Path, target_fields: dict
) -> None:
    world = _World(tmp_path, apm_binary_path, target_fields)
    _ok(world.run("install"))
    _ok(world.run("install", str(world.package.root)))
    assert world.servers() == ["my-server", "pkg-server"]

    result = world.run("uninstall", str(world.package.root))

    output = _output(result)
    assert result.returncode == 0, output
    assert "[x]" not in output, output
    assert "Unknown target" not in output, output
    assert output.count("Uninstall complete") == 1, output
    assert world.servers() == ["my-server"]
    assert world.locked_servers() == ["my-server"]
    # Every lock MCP field and the deployments ledger forget it, not only mcp_servers.
    assert "pkg-server" not in world.lock_text(), world.lock_text()

    # Converged: the next install and the frozen check have nothing to do.
    before = (world.project / ".mcp.json").read_bytes()
    _ok(world.run("install"))
    assert (world.project / ".mcp.json").read_bytes() == before
    _ok(world.run("install", "--frozen"))


def test_an_uninstall_whose_mcp_cleanup_fails_exits_non_zero(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _World(tmp_path, apm_binary_path, {"targets": ["copilot"]})
    _ok(world.run("install"))
    _ok(world.run("install", str(world.package.root)))
    assert world.servers() == ["my-server", "pkg-server"]
    # A target install refuses: MCP cleanup cannot resolve where the server lives.
    manifest = load_yaml(world.manifest)
    assert manifest is not None and manifest.pop("targets") == ["copilot"]
    dump_yaml({"target": "intellij", **manifest}, world.manifest)

    result = world.run("uninstall", str(world.package.root))

    output = _output(result)
    assert result.returncode == 1, output
    assert output.count("[x] Uninstall incomplete") == 1, output
    assert "MCP cleanup failed" in output, output
    assert "Uninstall complete" not in output, output
    assert world.servers() == ["my-server", "pkg-server"]  # kept, and said so
    assert world.locked_servers() == ["my-server", "pkg-server"]  # lock ownership retained
    refused = world.run("install")
    assert refused.returncode != 0, _output(refused)  # install refuses the same manifest
    assert "Unknown target 'intellij'" in _output(refused), _output(refused)
