"""An install dry run creates nothing, not even an empty target folder (#7492).

PROMISE: P-INV-I5 -- ``apm install --dry-run`` writes nothing: with an MCP server
declared in apm.yml, the whole project and HOME (every file and every directory,
empty ones included) are identical before and after the dry run, at project and
at user scope, for every MCP-writing target family (source: the #7492 record).
CELL: OP=install DRYRUN SRC=apm.yml PRIM=mcp(stdio) SCOPE={project, user}
      TGT={windsurf, cursor, codex, claude, copilot, opencode, gemini}; controls:
      no MCP server (dry run), and the real install still writes the config.
OWNER: install/dry_run_plan.ProspectiveInstallPlan.with_mcp_target_runtimes (the
       preview resolves MCP runtimes read-only, ``materialize=False``).

Red on main 6f0a7b47: the dry run leaves an empty ``.windsurf/`` (``.cursor/``,
``.codex/``, ``.claude/`` ...) at the project root.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
import yaml

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I5"),
]

# The MCP-writing target families: each has its own project config root.
_TARGETS = ("claude", "codex", "copilot", "cursor", "gemini", "opencode", "windsurf")
_SERVER = {"name": "srv", "registry": False, "transport": "stdio", "command": "node"}
# Policy on for every cell: a block-mode org policy whose one rule matches nothing here.
_POLICY = (
    "name: org\nversion: '1.0'\nenforcement: block\n"
    "dependencies:\n  deny:\n    - contoso/forbidden\n"
)


def _evidence(result: CommandResult) -> str:
    return (
        f"command={result.command!r}\nexit={result.returncode}\n"
        f"stdout={result.stdout!r}\nstderr={result.stderr!r}"
    )


class _World:
    def __init__(self, tmp_path: Path, binary: Path, target: str, *, user: bool, mcp: bool):
        isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
        self.home = isolated.home
        self.project = isolated.work_root / "project"
        self.project.mkdir()
        self.env = isolated.subprocess_env()
        policy = isolated.work_root / "org-policy.yml"
        policy.write_text(_POLICY, encoding="ascii")
        self.env["APM_POLICY_SOURCE"] = str(policy)
        self.runner = ApmLifecycleRunner((str(binary),), timeout_seconds=180)
        root = isolated.config_root if user else self.project
        root.mkdir(parents=True, exist_ok=True)
        data = {"name": "p", "version": "1.0.0", "targets": [target]}
        data["dependencies"] = {"mcp": [_SERVER] if mcp else []}
        (root / "apm.yml").write_text(yaml.safe_dump(data), encoding="utf-8")
        self.args = ("install", "-g") if user else ("install",)
        self.roots = (self.project, self.home)
        # The CLI's once-a-day update-check stamp, fresh: a machine that checked today.
        stamp = self.home / ".cache" / "apm" / "last_version_check"
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.touch()
        if user:
            # -g reads the configured policy source, never APM_POLICY_SOURCE.
            configured = self.runner.run(
                ("config", "set", "policy-source", str(policy)), cwd=self.project, env=self.env
            )
            assert configured.returncode == 0, _evidence(configured)

    def run(self, *extra: str) -> CommandResult:
        return self.runner.run((*self.args, *extra), cwd=self.project, env=self.env)

    def snapshot(self) -> dict[str, bytes | None]:
        """Every path under the project and HOME: a file's bytes, a directory as None."""
        found: dict[str, bytes | None] = {}
        for index, root in enumerate(self.roots):
            for path in sorted(root.rglob("*")):
                key = f"{index}:{path.relative_to(root).as_posix()}"
                found[key] = path.read_bytes() if path.is_file() else None
        return found


@pytest.mark.parametrize("user", [False, True], ids=["project", "user"])
@pytest.mark.parametrize("target", _TARGETS)
def test_a_dry_run_with_an_mcp_server_creates_no_path(
    tmp_path: Path, apm_binary_path: Path, target: str, user: bool
) -> None:
    world = _World(tmp_path, apm_binary_path, target, user=user, mcp=True)
    before = world.snapshot()

    result = world.run("--target", target, "--dry-run")

    assert result.returncode == 0, _evidence(result)
    output = result.stdout + result.stderr
    assert output.isascii(), _evidence(result)
    assert "enforcement=block" in output, _evidence(result)
    assert "srv" in output, _evidence(result)
    after = world.snapshot()
    assert sorted(set(after) - set(before)) == [], _evidence(result)
    assert after == before, _evidence(result)
    assert not (world.project / f".{target}").exists() or f"0:.{target}" in before


@pytest.mark.parametrize("target", ["claude", "windsurf"])
def test_a_dry_run_without_an_mcp_server_creates_no_path(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """Control: the same project without an MCP server (nothing to preview)."""
    world = _World(tmp_path, apm_binary_path, target, user=False, mcp=False)
    before = world.snapshot()

    result = world.run("--target", target, "--dry-run")

    assert result.returncode == 0, _evidence(result)
    assert world.snapshot() == before, _evidence(result)


@pytest.mark.parametrize("target", ["claude", "windsurf"])
def test_the_real_install_still_writes_the_mcp_config(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """Control: only the preview changed; the real install configures the server."""
    world = _World(tmp_path, apm_binary_path, target, user=False, mcp=True)

    result = world.run("--target", target)

    assert result.returncode == 0, _evidence(result)
    lock = yaml.safe_load((world.project / "apm.lock.yaml").read_text(encoding="utf-8"))
    assert "srv" in (lock.get("mcp_servers") or []), _evidence(result)
