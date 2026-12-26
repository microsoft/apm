"""Antigravity custom agent lifecycle through the packaged CLI (#2990).

Project scope deploys to ``.agents/agents/<name>.md`` and user scope to
``~/.gemini/config/agents/<name>.md``. Each scenario runs real ``apm``
commands against a local git package and checks the files on disk and the
lockfile: install, reinstall, restore of a deleted file, update to a new
revision, an agent that becomes invalid, and uninstall. User-authored agents
and Antigravity's own settings and MCP config must be left as they were.

Antigravity CLI 1.6.2 references:
  https://antigravity.google/docs/subagents
  https://antigravity.google/docs/customization-discovery
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml

from apm_cli.deps.lockfile import LockFile
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_git_repository import LocalGitRepositoryFactory
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_e2e_mode,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I1", "P-LAW-idempotency.byte_stable", "req-tg-009"),
]

_SCENARIO_TIMEOUT_SECONDS = 300.0
_REMOTE_PREFIX = "https://gitlab.example.invalid/apm-lifecycle"

_WORKER_V1 = (
    "---\n"
    "name: build-worker\n"
    "description: Runs the LaTeX build in an isolated context\n"
    "tools:\n- run_command\n- read_file\n- send_message\n"
    "model: flash\n"
    "color: blue\n"
    "---\n\n"
    "Run the build script and report only the result.\nv1-marker\n"
)
_WORKER_V2 = _WORKER_V1.replace("v1-marker", "v2-marker")
# Same agent, now declaring a Claude tool name that Antigravity does not document.
_WORKER_INVALID = _WORKER_V1.replace("- read_file\n", "- Read\n").replace("v1-marker", "v3")
# A Claude-style agent in the same package: never deployed to Antigravity.
_FOREIGN = "---\nname: reviewer\ndescription: Claude reviewer\ntools: [Read, Grep]\n---\nReview.\n"
_USER_AGENT = "---\nname: mine\ndescription: Written by hand\n---\nMine.\n"
# Antigravity's own state next to the agents: MCP config and CLI settings.
_MCP_CONFIG = '{"mcpServers": {}}\n'
_SETTINGS = '{"trustedWorkspaces": []}\n'


@dataclass
class _World:
    isolated: IsolatedApmEnvironment
    env: dict[str, str]
    runner: ApmLifecycleRunner
    repositories: LocalGitRepositoryFactory
    repo: object
    remote: str
    sha: str
    pkg_name: str

    def apm(self, *args: str, scenario: str, cwd: Path) -> CommandResult:
        result = self.runner.run(args, scenario_id=scenario, cwd=cwd, env=self.env)
        assert result.returncode == 0, (
            f"{scenario} failed\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        )
        return result

    def apm_fails(self, *args: str, scenario: str, cwd: Path) -> CommandResult:
        result = self.runner.run(args, scenario_id=scenario, cwd=cwd, env=self.env)
        assert result.returncode != 0, (
            f"{scenario} unexpectedly succeeded\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        )
        return result

    def commit_worker(self, content: str, message: str) -> str:
        (self.repo.worktree / ".apm" / "agents" / "build-worker.agent.md").write_text(
            content, encoding="utf-8"
        )
        return self.repositories.commit(self.repo, message=message).sha

    def dependency(self, sha: str) -> dict[str, str]:
        return {"git": self.remote, "type": "gitlab", "ref": sha, "alias": self.pkg_name}


def _world(
    tmp_path: Path,
    apm_binary_path: Path,
    pkg_name: str,
    agents: tuple[tuple[str, str], ...] = (("build-worker", _WORKER_V1), ("reviewer", _FOREIGN)),
) -> _World:
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    sources = LocalPackageFactory(isolated.package_root)
    source = sources.create(pkg_name, targets=("antigravity",))
    for name, content in agents:
        sources.add_agent(source, name, content)
    repositories = LocalGitRepositoryFactory(isolated.repository_root, env=env)
    repo = repositories.create(pkg_name, source_tree=source.root)
    sha = repositories.commit(repo, message="antigravity agent v1").sha
    remote = f"{_REMOTE_PREFIX}/{pkg_name}.git"
    repositories.install_url_rewrite(repo, remote)
    runner = ApmLifecycleRunner(
        (str(apm_binary_path),), scenario_timeout_seconds=_SCENARIO_TIMEOUT_SECONDS
    )
    return _World(isolated, env, runner, repositories, repo, remote, sha, pkg_name)


def _frontmatter(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---\n"), text
    return yaml.safe_load(text.split("---\n", 2)[1])


def _agent_records(lock_path: Path, marker: str) -> list[str]:
    lock = LockFile.read(lock_path)
    if lock is None:
        return []
    # Ledger keys are "<target>|<qualifier>|<scope>|<path>".
    return sorted(str(key) for key in lock.deployment_ledger.records if marker in str(key))


def _tree(root: Path) -> dict[str, bytes]:
    """Every file under *root* with its bytes, keyed by POSIX relative path."""
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _assert_only_agent_added(before: dict[str, bytes], root: Path, added: str) -> None:
    after = _tree(root)
    assert set(after) - set(before) == {added}
    assert {k: v for k, v in after.items() if k != added} == before


def _seed(agents: Path, state: dict[Path, str]) -> Path:
    agents.mkdir(parents=True)
    user_agent = agents / "mine.md"
    user_agent.write_text(_USER_AGENT, encoding="utf-8")
    for path, content in state.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return user_agent


def _set_ref(manifest_path: Path, alias: str, sha: str) -> None:
    manifest = load_yaml(manifest_path)
    for dep in manifest["dependencies"]["apm"]:
        if isinstance(dep, dict) and dep.get("alias") == alias:
            dep["ref"] = sha
    dump_yaml(manifest, manifest_path)


def _assert_worker_v(deployed: Path, marker: str) -> None:
    assert _frontmatter(deployed) == {
        "name": "build-worker",
        "description": "Runs the LaTeX build in an isolated context",
        "tools": ["run_command", "read_file", "send_message"],
        "model": "flash",
    }
    assert deployed.read_text(encoding="utf-8").endswith(
        f"Run the build script and report only the result.\n{marker}\n"
    )


@pytest.mark.lifecycle_smoke
def test_antigravity_agent_project_lifecycle(tmp_path: Path, apm_binary_path: Path) -> None:
    world = _world(tmp_path, apm_binary_path, "fixture-antigravity-agent-project")
    project = LocalPackageFactory(world.isolated.work_root).create(
        "consumer-antigravity-agent",
        dependencies=(world.dependency(world.sha),),
        targets=("antigravity",),
    )
    root = project.root
    mcp_config = root / ".agents" / "mcp_config.json"
    user_agent = _seed(root / ".agents" / "agents", {mcp_config: _MCP_CONFIG})
    deployed = root / ".agents" / "agents" / "build-worker.md"
    lock_path = root / "apm.lock.yaml"
    install = ("install", "--no-policy", "--parallel-downloads", "0")
    marker = ".agents/agents/"

    # Install: only the Antigravity-valid agent is written, with the written
    # keys only, and nothing else under .agents changes.
    before = _tree(root / ".agents")
    result = world.apm(*install, scenario="install", cwd=root)
    _assert_only_agent_added(before, root / ".agents", "agents/build-worker.md")
    _assert_worker_v(deployed, "v1-marker")
    assert not (root / ".agents" / "agents" / "reviewer.md").exists()
    output = result.stdout + result.stderr
    assert "Antigravity agent reviewer.agent.md" in output
    assert "'Grep', 'Read'" in output
    assert _agent_records(lock_path, marker) == [
        "antigravity||project|.agents/agents/build-worker.md"
    ]
    first_bytes = deployed.read_bytes()

    world.apm(*install, scenario="reinstall", cwd=root)
    assert deployed.read_bytes() == first_bytes

    deployed.unlink()
    world.apm(*install, scenario="restore", cwd=root)
    assert deployed.read_bytes() == first_bytes

    v2_sha = world.commit_worker(_WORKER_V2, "v2")
    _set_ref(project.manifest_path, world.pkg_name, v2_sha)
    world.apm(*install, scenario="update", cwd=root)
    _assert_worker_v(deployed, "v2-marker")

    # A failed install (the ref does not exist) leaves the deployed agent and
    # the lockfile exactly as they were.
    v2_bytes = deployed.read_bytes()
    lock_bytes = lock_path.read_bytes()
    _set_ref(project.manifest_path, world.pkg_name, "0" * 40)
    failed = world.apm_fails(*install, scenario="failed-update", cwd=root)
    assert "No install transaction changes were committed" in failed.stdout + failed.stderr
    assert deployed.read_bytes() == v2_bytes
    assert lock_path.read_bytes() == lock_bytes

    # The agent turns invalid: the install succeeds with a warning and APM
    # removes its stale earlier copy and ledger record.
    _set_ref(project.manifest_path, world.pkg_name, world.commit_worker(_WORKER_INVALID, "v3"))
    result = world.apm(*install, scenario="invalid-update", cwd=root)
    assert "Antigravity agent build-worker.agent.md" in result.stdout + result.stderr
    assert not deployed.exists()
    assert _agent_records(lock_path, marker) == []

    _set_ref(project.manifest_path, world.pkg_name, v2_sha)
    world.apm(*install, scenario="recover", cwd=root)
    _assert_worker_v(deployed, "v2-marker")

    world.apm("uninstall", world.remote, scenario="uninstall", cwd=root)
    assert not deployed.exists()
    assert _agent_records(lock_path, marker) == []
    assert user_agent.read_text(encoding="utf-8") == _USER_AGENT
    assert mcp_config.read_text(encoding="utf-8") == _MCP_CONFIG


def test_antigravity_agent_user_scope_lifecycle(tmp_path: Path, apm_binary_path: Path) -> None:
    world = _world(tmp_path, apm_binary_path, "fixture-antigravity-agent-user")
    home = world.isolated.home
    mcp_config = home / ".gemini" / "config" / "mcp_config.json"
    settings = home / ".gemini" / "antigravity-cli" / "settings.json"
    user_agent = _seed(
        home / ".gemini" / "config" / "agents", {mcp_config: _MCP_CONFIG, settings: _SETTINGS}
    )
    apm_home = Path(world.env["APM_HOME"])
    apm_home.mkdir(parents=True, exist_ok=True)
    manifest_path = apm_home / "apm.yml"
    dump_yaml(
        {
            "name": "user",
            "version": "1.0.0",
            "targets": ["antigravity"],
            "dependencies": {"apm": [world.dependency(world.sha)]},
        },
        manifest_path,
    )
    deployed = home / ".gemini" / "config" / "agents" / "build-worker.md"
    lock_path = apm_home / "apm.lock.yaml"
    install = ("install", "-g", "--no-policy", "--parallel-downloads", "0")
    marker = ".gemini/config/agents/"

    before = _tree(home / ".gemini")
    world.apm(*install, scenario="user-install", cwd=home)
    _assert_only_agent_added(before, home / ".gemini", "config/agents/build-worker.md")
    _assert_worker_v(deployed, "v1-marker")
    # Gemini CLI and Antigravity user agent dirs are separate (#2990 scope).
    assert not (home / ".gemini" / "agents").exists()
    assert _agent_records(lock_path, marker) == [
        "antigravity||user|.gemini/config/agents/build-worker.md"
    ]
    first_bytes = deployed.read_bytes()

    world.apm(*install, scenario="user-reinstall", cwd=home)
    assert deployed.read_bytes() == first_bytes

    deployed.unlink()
    world.apm(*install, scenario="user-restore", cwd=home)
    assert deployed.read_bytes() == first_bytes

    _set_ref(manifest_path, world.pkg_name, world.commit_worker(_WORKER_V2, "v2"))
    world.apm(*install, scenario="user-update", cwd=home)
    _assert_worker_v(deployed, "v2-marker")

    world.apm("uninstall", "-g", world.remote, scenario="user-uninstall", cwd=home)
    assert not deployed.exists()
    assert _agent_records(lock_path, marker) == []
    assert user_agent.read_text(encoding="utf-8") == _USER_AGENT
    assert mcp_config.read_text(encoding="utf-8") == _MCP_CONFIG
    assert settings.read_text(encoding="utf-8") == _SETTINGS


def test_antigravity_all_invalid_agents_leave_agents_dir_untouched(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A package whose only agent Antigravity cannot load writes no agent file."""
    world = _world(
        tmp_path,
        apm_binary_path,
        "fixture-antigravity-agent-invalid",
        agents=(("reviewer", _FOREIGN),),
    )
    project = LocalPackageFactory(world.isolated.work_root).create(
        "consumer-antigravity-invalid",
        dependencies=(world.dependency(world.sha),),
        targets=("antigravity",),
    )
    root = project.root

    result = world.apm(
        "install", "--no-policy", "--parallel-downloads", "0", scenario="install", cwd=root
    )

    assert "Antigravity agent reviewer.agent.md" in result.stdout + result.stderr
    assert not (root / ".agents" / "agents").exists()
    assert _agent_records(root / "apm.lock.yaml", ".agents/agents/") == []
