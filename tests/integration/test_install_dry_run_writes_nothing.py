"""``apm install --dry-run`` writes nothing, even with an MCP server (#7492).

PROMISE: P-OWN-prospective-dry-run-install-plan -- with an MCP server
declared, the dry-run preview resolved target runtimes through the
materializing resolver, creating an empty target config directory
(.windsurf/, .cursor/, .codex/, .claude/) at the project root. The preview
now resolves read-only, so a dry run leaves the whole project tree and HOME
byte-identical (empty directories included), at project scope and with -g.
A control without an MCP server stays identical too, and a real install
still creates its config.

CELL. OP {install --dry-run, install -g --dry-run, install} x TGT {windsurf,
cursor, codex, claude} SCOPE {project, user} PRIM=mcp(stdio) SRC=apm.yml.
HOME is the world's; cases run the installed CLI through the lifecycle
harness, following test_user_wide_mcp_notice_lifecycle.py, with policy
enforcement on (a block-mode policy file; ``apm config set policy-source``
for ``-g``) and ASCII output asserted on each run.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-OWN-prospective-dry-run-install-plan"),
]

_MANIFEST = """\
name: repro
version: 0.1.0
targets:
  - {target}
dependencies:
  mcp:
{mcp}"""

_POLICY = (
    "name: org\nversion: '1.0'\nenforcement: block\n"
    "dependencies:\n  deny:\n    - contoso/forbidden\n"
)

_MCP = """\
    - name: my-server
      registry: false
      transport: stdio
      command: ./bin/my-server
"""


def _evidence(result: CommandResult) -> str:
    return (
        f"command={result.command!r}\nexit={result.returncode}\n"
        f"stdout={result.stdout!r}\nstderr={result.stderr!r}"
    )


def _assert_ascii(result: CommandResult) -> None:
    output = " ".join((result.stdout + result.stderr).split())
    assert output.isascii(), _evidence(result)


def _snapshot(root: Path) -> dict[str, str]:
    """Every path under *root*: empty dirs explicit, files by content hash.

    Rewriting an existing file without changing the path set must show up
    too, so files are recorded by sha256 of their contents.
    """
    state: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if relative == ".cache" or relative.startswith(".cache/"):
            continue  # version-check cache, not install state
        if path.is_dir() and not path.is_symlink():
            state[relative] = "<dir>"
        elif path.is_file():
            state[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    return state


class _World:
    """An isolated HOME + work tree and a consumer project, per the template."""

    def __init__(self, tmp_path: Path, apm_binary_path: Path) -> None:
        isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
        self.work_root = isolated.work_root
        self.home = isolated.home
        self.env = isolated.subprocess_env()
        self.runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)
        self.policy = isolated.work_root / "org-policy.yml"
        self.policy.write_text(_POLICY, encoding="ascii")
        self.project = isolated.work_root / "project"
        self.project.mkdir()

    def manifest(self, root: Path, target: str, mcp: str = _MCP) -> None:
        (root / "apm.yml").write_text(_MANIFEST.format(target=target, mcp=mcp), encoding="utf-8")

    def snapshot(self) -> dict[str, str]:
        """Full project tree plus HOME (the law's two roots)."""
        return {
            **{f"work/{k}": v for k, v in _snapshot(self.work_root).items()},
            **{f"home/{k}": v for k, v in _snapshot(self.home).items()},
        }

    def run(self, *argv: str) -> CommandResult:
        return self.runner.run(argv, cwd=self.project, env=self.env)


@pytest.mark.parametrize("target", ["windsurf", "cursor", "codex", "claude"])
def test_dry_run_with_mcp_server_creates_no_target_directory(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """Red without the fix: the dry run leaves an empty target directory."""
    world = _World(tmp_path, apm_binary_path)
    world.manifest(world.project, target)
    before = world.snapshot()

    result = world.run("install", "--dry-run", "--policy", str(world.policy))

    assert result.returncode == 0, _evidence(result)
    _assert_ascii(result)
    assert world.snapshot() == before


def test_dry_run_without_mcp_server_creates_nothing(tmp_path: Path, apm_binary_path: Path) -> None:
    """Negative control: no MCP server declared, nothing is created."""
    world = _World(tmp_path, apm_binary_path)
    world.manifest(world.project, "cursor", mcp="    []\n")
    before = world.snapshot()

    result = world.run("install", "--dry-run", "--policy", str(world.policy))

    assert result.returncode == 0, _evidence(result)
    _assert_ascii(result)
    assert world.snapshot() == before


@pytest.mark.parametrize("target", ["windsurf", "cursor", "codex", "claude"])
def test_user_scope_dry_run_with_mcp_server_creates_nothing(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    world = _World(tmp_path, apm_binary_path)
    apm_home = world.home / ".apm"
    world.manifest(apm_home, target)
    configured = world.run("config", "set", "policy-source", str(world.policy))
    assert configured.returncode == 0, _evidence(configured)
    _assert_ascii(configured)
    before = world.snapshot()

    result = world.run("install", "-g", "--dry-run")

    assert result.returncode == 0, _evidence(result)
    _assert_ascii(result)
    assert world.snapshot() == before


def test_real_install_still_creates_its_config(tmp_path: Path, apm_binary_path: Path) -> None:
    """Negative control: the real install behaves as before."""
    world = _World(tmp_path, apm_binary_path)
    world.manifest(world.project, "cursor")

    result = world.run("install", "--policy", str(world.policy))

    assert result.returncode == 0, _evidence(result)
    _assert_ascii(result)
    assert (world.project / ".cursor" / "mcp.json").is_file()
