"""Required real-CLI lifecycle state-machine contracts."""

from __future__ import annotations

import json
import os
import shutil
import zipfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from unittest.mock import patch
from urllib.parse import urlparse
from uuid import UUID

import pytest
import tomlkit

from apm_cli.agent_plugins import PLUGIN_SCHEMA_ID
from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
from apm_cli.core.deployment_state import DeploymentLedger
from apm_cli.core.remediation import DEPENDENCY_ALIAS_INVALID
from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.utils.content_hash import compute_file_hash, compute_package_hash
from apm_cli.utils.git_env import get_git_executable
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.artifact_snapshot import (
    ArtifactSnapshot,
    ArtifactSnapshotSet,
    assert_snapshot_changes_within,
    assert_snapshot_set_unchanged,
    assert_unchanged,
)
from tests.utils.empty_lock import is_empty_lock, is_empty_lock_text
from tests.utils.git_credential_shim import GitCredentialShimFactory
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.lifecycle_state import LifecycleStateRoot, LifecycleStateSnapshot
from tests.utils.local_git_repository import (
    GitCommit,
    LocalGitRepository,
    LocalGitRepositoryFactory,
)
from tests.utils.local_package import LocalPackage, LocalPackageFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.lifecycle_smoke,
    pytest.mark.requires_apm_binary,
    pytest.mark.requires_e2e_mode,
]

_OWNER = "apm-fixture-org"
_AUDIT_ARGS = ("audit", "--ci", "--no-policy", "--format", "json")
_AUDIT_ALL_ARGS = ("audit", "--ci", "--no-policy", "--no-fail-fast", "--format", "json")
_INSTALL_ARGS = ("install", "--no-policy", "--parallel-downloads", "0")
_PARALLEL_INSTALL_ARGS = ("install", "--no-policy", "--parallel-downloads", "2")
_LOCK_ARGS = ("lock", "--no-policy", "--parallel-downloads", "0")
_EXTERNAL_USER_ROOT_ENV = {
    "claude": "CLAUDE_CONFIG_DIR",
    "hermes": "HERMES_HOME",
}
_GLOBAL_AUDIT_RULES = frozenset(
    {
        "config-consistency",
        "content-integrity",
        "deployed-files-present",
        "deployment-ledger-owners",
        "drift",
        "exec-status-current",
        "hook-approval-pins",
        "includes-consent",
        "local-bundle-hooks",
        "lockfile-exists",
        "lockfile-mirror-consistent",
        "lockfile-targets-current",
        "native-mcp-ownership",
        "no-orphaned-packages",
        "ref-consistency",
        "skill-subset-consistency",
    }
)


@dataclass(frozen=True)
class _PublishedPackage:
    package: LocalPackage
    repository: LocalGitRepository
    commit: GitCommit
    remote_url: str
    dependency: dict[str, object]
    environment: dict[str, str]


@dataclass(frozen=True)
class _Scenario:
    isolated: IsolatedApmEnvironment
    environment: dict[str, str]
    sources: LocalPackageFactory
    consumers: LocalPackageFactory
    repositories: LocalGitRepositoryFactory
    runner: ApmLifecycleRunner


def _new_scenario(root: Path, apm_binary_path: Path) -> _Scenario:
    isolated = IsolatedApmEnvironment.create(root, base_env=dict(os.environ))
    environment = isolated.subprocess_env()
    return _Scenario(
        isolated=isolated,
        environment=environment,
        sources=LocalPackageFactory(isolated.package_root),
        consumers=LocalPackageFactory(isolated.work_root),
        repositories=LocalGitRepositoryFactory(
            isolated.repository_root,
            env=environment,
        ),
        runner=ApmLifecycleRunner(
            (str(apm_binary_path),),
            timeout_seconds=60,
            scenario_timeout_seconds=90,
        ),
    )


def _skill(name: str) -> str:
    return (
        f"---\nname: {name}\ndescription: Required lifecycle fixture skill {name}\n---\n# {name}\n"
    )


def _assert_skill_receipt(
    scenario: _Scenario,
    root: Path,
    *,
    scope: str,
    owner: str,
    expected: Mapping[str, Path],
    bound: bool,
    user_env: Mapping[str, str] | None = None,
) -> Path:
    """Check successful-write evidence and its expected committed-claim binding.

    *user_env* is the command's target-root environment, under which
    target-relative user-lockfile rows resolve.
    """
    receipts = list((scenario.isolated.config_root / "deployment-receipts").glob("*.json"))
    assert len(receipts) == 1
    receipt = receipts[0]
    assert receipt.is_file() and not receipt.is_symlink()
    data = json.loads(receipt.read_text(encoding="utf-8"))
    identity = root / ".apm-local/installation"
    assert identity.is_file() and not identity.is_symlink()
    assert UUID(hex=data["installation"]).hex == data["installation"]
    assert identity.read_bytes() == (data["installation"] + "\n").encode("ascii")
    assert (identity.parent / ".gitignore").read_bytes() == b"*\n"
    assert data["version"] == 1
    assert data["root"] == root.resolve().as_posix()
    assert data["root_identity"] == [root.stat().st_dev, root.stat().st_ino]
    assert data["scope"] == scope
    ledger = DeploymentLedgerCodec.from_rows(data["records"])
    assert set(data["destinations"]) == set(data["bindings"]) == set(ledger.records)
    # Other file primitives carry receipts too (#3701); check the skill members.
    skill_roots = {path.resolve().parent.parent for path in expected.values()}
    ledger = DeploymentLedger(
        {
            key: row
            for key, row in ledger.records.items()
            if Path(data["destinations"][key]).parent.parent in skill_roots
        }
    )
    assert len(ledger.records) == len(expected)
    assert {
        row.locator.target: Path(data["destinations"][key]) for key, row in ledger.records.items()
    } == {target: path.resolve() for target, path in expected.items()}
    lock_root = scenario.isolated.config_root if scope == "user" else root
    lock = LockFile.read(lock_root / "apm.lock.yaml")
    assert lock is not None
    if scope == "user":
        # Read the user lockfile as the CLI does, under the command's target roots.
        with patch.dict(os.environ, user_env or {}):
            DeploymentLedgerCodec.adopt_user_lockfile_rows(lock)
    claims = DeploymentLedgerCodec.from_lockfile(lock).records
    for key, row in ledger.records.items():
        path = expected[row.locator.target]
        assert row.locator.scope == scope
        assert row.content_hash == compute_file_hash(path)
        assert (row.owners, row.active_owner) == ((owner,), owner)
        value = path.as_posix() if scope == "user" else path.relative_to(root).as_posix()
        expected_claims = sorted(
            [claim.locator.key, list(claim.owners), claim.active_owner]
            for claim in claims.values()
            if claim.locator.value == value
        )
        if bound:
            assert expected_claims
        assert data["bindings"][key][0] == owner
        assert json.loads(data["bindings"][key][1]) == (expected_claims if bound else [])
    return receipt


def _revision_instruction(revision: str) -> str:
    return f"---\ndescription: Global lifecycle revision\n---\n# revision-{revision}\n"


def _publish_revision(scenario: _Scenario, source: _PublishedPackage, revision: str) -> GitCommit:
    """Publish in the Git worktree, not the original package authoring tree."""
    for skill_path in (source.repository.worktree / "skills").glob("*/SKILL.md"):
        skill_path.write_text(
            _skill(skill_path.parent.name) + f"\nrevision-{revision}\n", encoding="ascii"
        )
    instruction_path = (
        source.repository.worktree / ".apm" / "instructions" / "revision.instructions.md"
    )
    instruction_path.parent.mkdir(parents=True, exist_ok=True)
    instruction_path.write_text(_revision_instruction(revision), encoding="ascii")
    return scenario.repositories.commit(source.repository, message=f"publish revision {revision}")


def _instruction(name: str, apply_to: str = "**") -> str:
    """Fixture instruction; Claude loads ``**`` ones from AGENTS.md (#3939)."""
    return (
        "---\n"
        f"applyTo: '{apply_to}'\n"
        f"description: Required lifecycle fixture instruction {name}\n"
        "---\n"
        f"# {name}\n"
    )


def _agent(name: str) -> str:
    return f"---\ndescription: Required lifecycle fixture agent {name}\n---\n# {name}\n"


def _hook(command: str) -> dict[str, object]:
    return {
        "hooks": {
            "PreToolUse": [
                {
                    # Match-all, so every hook target deploys it (#6061: Copilot
                    # skips a group with a specific matcher).
                    "matcher": "*",
                    "hooks": [{"type": "command", "command": command}],
                }
            ]
        }
    }


def _publish(
    scenario: _Scenario,
    name: str,
    *,
    skill: str | None = None,
    skill_files: Mapping[str, bytes] | None = None,
    instruction: str | None = None,
    instruction_content: str | None = None,
    agent: str | None = None,
    hook_command: str | None = None,
    mcp: bool = False,
    mcp_env: dict[str, str] | None = None,
) -> _PublishedPackage:
    mcp_dependencies: tuple[dict[str, object], ...] = ()
    if mcp:
        mcp_dependencies = (
            {
                "name": "fixture-mcp",
                "registry": False,
                "transport": "stdio",
                "command": "printf",
                "args": ["fixture"],
                **({"env": mcp_env} if mcp_env is not None else {}),
            },
        )
    package = scenario.sources.create(
        name,
        mcp_dependencies=mcp_dependencies,
    )
    if skill is not None:
        skill_md = scenario.sources.add_skill(package, skill, _skill(skill))
        for relative, content in (skill_files or {}).items():
            support = skill_md.parent / relative
            support.parent.mkdir(parents=True, exist_ok=True)
            support.write_bytes(content)
    if instruction is not None:
        scenario.sources.add_instruction(
            package, instruction, instruction_content or _instruction(instruction)
        )
    if agent is not None:
        scenario.sources.add_agent(package, agent, _agent(agent))
    if hook_command is not None:
        scenario.sources.add_hook(package, "pretool", _hook(hook_command))

    repository = scenario.repositories.create(name, source_tree=package.root)
    commit = scenario.repositories.commit(repository, message=f"seed {name}")
    remote_url = f"https://github.com/{_OWNER}/{name}"
    environment = scenario.repositories.url_rewrite_subprocess_env(repository, remote_url)
    dependency: dict[str, object] = {
        "git": remote_url,
        "ref": commit.sha,
        "alias": name,
    }
    return _PublishedPackage(
        package=package,
        repository=repository,
        commit=commit,
        remote_url=remote_url,
        dependency=dependency,
        environment=environment,
    )


def _publish_legacy_plugin(
    scenario: _Scenario,
    name: str,
    *,
    skill: str,
) -> _PublishedPackage:
    package = scenario.sources.create(name)
    scenario.sources.add_skill(package, skill, _skill(skill))
    package.manifest_path.unlink()
    (package.root / "plugin.json").write_text(
        json.dumps({"name": package.name, "skills": ["./skills/"]}),
        encoding="ascii",
    )
    repository = scenario.repositories.create(package.name, source_tree=package.root)
    commit = scenario.repositories.commit(repository, message="publish legacy plugin")
    remote_url = f"https://github.com/{_OWNER}/{package.name}"
    return _PublishedPackage(
        package=package,
        repository=repository,
        commit=commit,
        remote_url=remote_url,
        dependency={
            "git": remote_url,
            "ref": commit.sha,
            "alias": package.name,
        },
        environment=scenario.repositories.url_rewrite_subprocess_env(repository, remote_url),
    )


def _publish_agent_plugin(
    scenario: _Scenario,
    name: str,
    *,
    skill: str,
) -> _PublishedPackage:
    source_root = scenario.isolated.package_root / name
    skill_dir = source_root / "skills" / skill
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(_skill(skill), encoding="ascii")
    (source_root / "plugin.json").write_text(
        json.dumps(
            {
                "$schema": PLUGIN_SCHEMA_ID,
                "name": name,
                "version": "1.0.0",
                "description": "Agent Plugin target exclusion fixture",
            },
            sort_keys=True,
        ),
        encoding="ascii",
    )
    repository = scenario.repositories.create(name, source_tree=source_root)
    commit = scenario.repositories.commit(repository, message="publish agent plugin")
    remote_url = f"https://github.com/{_OWNER}/{name}"
    return _PublishedPackage(
        package=LocalPackage(
            name=name,
            root=source_root,
            manifest_path=source_root / "plugin.json",
        ),
        repository=repository,
        commit=commit,
        remote_url=remote_url,
        dependency={
            "git": remote_url,
            "ref": commit.sha,
            "alias": name,
        },
        environment=scenario.repositories.url_rewrite_subprocess_env(repository, remote_url),
    )


def _result_evidence(result: CommandResult) -> str:
    return (
        f"cwd={result.cwd!s}\n"
        f"command={result.command!r}\n"
        f"returncode={result.returncode}\n"
        f"stdout={result.stdout!r}\n"
        f"stderr={result.stderr!r}"
    )


def _run_success(
    scenario: _Scenario,
    project: LocalPackage,
    args: tuple[str, ...],
    *,
    environment: dict[str, str],
    scenario_id: str,
) -> CommandResult:
    result = scenario.runner.run(
        args,
        scenario_id=scenario_id,
        cwd=project.root,
        env=environment,
    )
    assert result.returncode == 0, _result_evidence(result)
    return result


def _run_refused(
    scenario: _Scenario,
    project: LocalPackage,
    kept: Path,
    scenario_id: str,
    *,
    environment: dict[str, str],
) -> None:
    """Plain install keeps an edited managed file and names it (#4360, RA-012).

    The receipt proves the edit; with nothing new to deploy the install keeps
    the file, warns with the true reason and exits 0 (parity with skills),
    for dependency files and the project's own local content alike (#4873).
    """
    before = kept.read_bytes()
    result = scenario.runner.run(
        _INSTALL_ARGS, scenario_id=scenario_id, cwd=project.root, env=environment
    )
    text = " ".join(result.stdout.split())
    entry = kept.relative_to(project.root).as_posix()
    from apm_cli.integration.base_integrator import kept_edit_message

    assert result.returncode == 0, text
    assert kept_edit_message(entry, user_scope=False, proven_edit=True) in text, text
    assert "[!] [" in text and "] Kept " in text, text
    assert kept.read_bytes() == before


def _codex_header_lifecycle(
    scenario: _Scenario,
    scope: str,
) -> tuple[LocalPackage, Path, Path, Path, tuple[str, ...]]:
    """Author local manifests and config sentinels in the existing scenario."""
    consumer = scenario.consumers.create(
        "codex-header-consumer",
        targets=("codex",),
        mcp_dependencies=(
            {
                "name": "runtime-headers",
                "registry": False,
                "transport": "streamable-http",
                "url": "https://mcp.example.invalid/mcp",
            },
        ),
    )
    project_config = consumer.root / ".codex" / "config.toml"
    global_config = scenario.isolated.home / ".codex" / "config.toml"
    for config_path in (project_config, global_config):
        config_path.parent.mkdir(parents=True)
        config_path.write_text(
            '# user configuration\nmodel = "user-selected-model"\n'
            '[mcp_servers.user-authored]\ncommand = "user-command"\n',
            encoding="utf-8",
        )
    manifest_path = consumer.manifest_path
    config_path, opposite_path = project_config, global_config
    args = _INSTALL_ARGS
    if scope == "global":
        manifest_path = scenario.isolated.config_root / "apm.yml"
        manifest_path.write_bytes(consumer.manifest_path.read_bytes())
        config_path, opposite_path = global_config, project_config
        args = (*args, "--global")
    scenario.environment.update(
        {
            "APM_TEST_HEADER": "synthetic-header-secret",
            "APM_TEST_BEARER": "synthetic-bearer-secret",
            "APM_TEST_MODE": "synthetic-mode-secret",
            "APM_TEST_AUTHORIZATION": "Basic synthetic-auth-secret",
        }
    )
    return consumer, manifest_path, config_path, opposite_path, args


def _rewrite_codex_headers(manifest_path: Path, headers: dict[str, str]) -> None:
    """Change the actual declaration, not a rendered adapter or lockfile cache."""
    manifest = load_yaml(manifest_path)
    manifest["dependencies"]["mcp"][0]["headers"] = headers
    dump_yaml(manifest, manifest_path)


def _codex_header_snapshot(manifest_path: Path, config_path: Path) -> LifecycleStateSnapshot:
    """Capture lock ownership and the native config for either install scope."""
    if config_path.parent.parent == manifest_path.parent:
        return LifecycleStateSnapshot.capture(
            manifest_path.parent,
            config_paths=(PurePosixPath(".codex/config.toml"),),
        )
    return LifecycleStateSnapshot.capture(
        manifest_path.parent,
        external_roots=(
            LifecycleStateRoot(
                root_id="codex-user",
                target="codex",
                scope="user",
                path=config_path.parent,
                config_paths=(PurePosixPath("config.toml"),),
            ),
        ),
    )


@pytest.mark.parametrize("scope", ["project", "global"])
def test_required_codex_runtime_headers_follow_declaration_changes(
    tmp_path: Path,
    apm_binary_path: Path,
    scope: str,
) -> None:
    """Real installs converge native fields without secrets or cross-scope writes."""
    scenario = _new_scenario(tmp_path / "codex-headers", apm_binary_path)
    consumer, manifest_path, config_path, opposite_path, args = _codex_header_lifecycle(
        scenario, scope
    )
    opposite_bytes = opposite_path.read_bytes()
    declarations = (
        (
            {
                "X-Mode": "literal-mode",
                "X-Runtime": "${APM_TEST_HEADER}",
                "Authorization": "Bearer ${env:APM_TEST_BEARER}",
            },
            {
                "http_headers": {"X-Mode": "literal-mode"},
                "env_http_headers": {"X-Runtime": "APM_TEST_HEADER"},
                "bearer_token_env_var": "APM_TEST_BEARER",
            },
        ),
        (
            {"X-Mode": "${env:APM_TEST_MODE}", "Authorization": "${APM_TEST_AUTHORIZATION}"},
            {
                "env_http_headers": {
                    "X-Mode": "APM_TEST_MODE",
                    "Authorization": "APM_TEST_AUTHORIZATION",
                }
            },
        ),
        (
            {"X-Mode": "new-literal-mode", "Authorization": "bEaReR ${APM_TEST_BEARER}"},
            {
                "http_headers": {"X-Mode": "new-literal-mode"},
                "bearer_token_env_var": "APM_TEST_BEARER",
            },
        ),
        ({}, {}),
    )
    ownership = None
    for index, (headers, expected_fields) in enumerate(declarations):
        _rewrite_codex_headers(manifest_path, headers)
        result = _run_success(
            scenario,
            consumer,
            args,
            environment=scenario.environment,
            scenario_id=f"codex-runtime-headers-transition-{index}",
        )
        document = tomlkit.parse(config_path.read_text(encoding="utf-8"))
        rendered = dict(document["mcp_servers"]["runtime-headers"])
        endpoint = urlparse(rendered.pop("url"))
        assert (endpoint.scheme, endpoint.hostname, endpoint.path) == (
            "https",
            "mcp.example.invalid",
            "/mcp",
        )
        assert "id" not in rendered
        assert rendered == expected_fields
        assert document["model"] == "user-selected-model"
        assert document["mcp_servers"]["user-authored"] == {"command": "user-command"}
        assert opposite_path.read_bytes() == opposite_bytes
        for name in (
            "APM_TEST_HEADER",
            "APM_TEST_BEARER",
            "APM_TEST_MODE",
            "APM_TEST_AUTHORIZATION",
        ):
            secret = scenario.environment[name]
            assert secret not in config_path.read_text(encoding="utf-8")
            assert secret not in result.stdout + result.stderr
        installed = _codex_header_snapshot(manifest_path, config_path)
        lockfile = LockFile.read(manifest_path.parent / "apm.lock.yaml")
        assert lockfile is not None
        assert lockfile.mcp_target_servers == {"codex": ["runtime-headers"]}
        records = tuple(
            (record.locator.key, record.owners, record.active_owner)
            for record in installed.deployment_records
            if record.locator.target == "mcp"
        )
        assert records
        if ownership is None:
            ownership = records
        assert records == ownership
        _run_success(
            scenario,
            consumer,
            args,
            environment=scenario.environment,
            scenario_id=f"codex-runtime-headers-reinstall-{index}",
        )
        repeated = _codex_header_snapshot(manifest_path, config_path)
        assert repeated.lockfile_bytes == installed.lockfile_bytes
        assert repeated.semantic_bytes == installed.semantic_bytes
        assert repeated.files == installed.files
        assert opposite_path.read_bytes() == opposite_bytes


@pytest.mark.parametrize("scope", ["project", "global"])
def test_required_codex_legacy_header_noop_and_declaration_repair(
    tmp_path: Path,
    apm_binary_path: Path,
    scope: str,
) -> None:
    """Legacy headers and native edits survive until the operator reconciles them."""
    scenario = _new_scenario(tmp_path / "codex-headers", apm_binary_path)
    consumer, manifest_path, config_path, opposite_path, args = _codex_header_lifecycle(
        scenario, scope
    )
    opposite_bytes = opposite_path.read_bytes()
    unrelated_file = config_path.parent / "user-notes.txt"
    unrelated_bytes = b"Unrelated user file must survive the selected server rewrite.\n"
    unrelated_file.write_bytes(unrelated_bytes)
    original_targets = load_yaml(manifest_path)["targets"]
    _rewrite_codex_headers(manifest_path, {"X-Runtime": "${APM_TEST_HEADER}"})
    _run_success(
        scenario,
        consumer,
        args,
        environment=scenario.environment,
        scenario_id="codex-legacy-header-install",
    )
    baseline = config_path.read_bytes()
    # Old header spelling plus a manual addition is not a verifiable managed baseline.
    legacy = tomlkit.parse(config_path.read_text(encoding="utf-8"))
    server = legacy["mcp_servers"]["runtime-headers"]
    del server["env_http_headers"]
    server["http_headers"] = {"X-Runtime": "${APM_TEST_HEADER}"}
    server["startup_timeout_sec"] = 91
    config_path.write_text(tomlkit.dumps(legacy), encoding="utf-8")
    before = _codex_header_snapshot(manifest_path, config_path)
    for flags in ((), ("--force",), ("--frozen",)):
        result = scenario.runner.run(
            (*args, *flags),
            cwd=consumer.root,
            env=scenario.environment,
            scenario_id="codex-legacy-header-unchanged-conflict",
        )
        assert result.returncode != 0, _result_evidence(result)
        assert "conflicts with the existing codex" in result.stdout + result.stderr
        assert _codex_header_snapshot(manifest_path, config_path) == before
    unchanged = _codex_header_snapshot(manifest_path, config_path)
    assert unchanged.files == before.files
    assert unchanged.lockfile_bytes == before.lockfile_bytes
    assert unchanged.semantic_bytes == before.semantic_bytes
    assert unrelated_file.read_bytes() == unrelated_bytes
    assert opposite_path.read_bytes() == opposite_bytes

    _rewrite_codex_headers(manifest_path, {"X-Runtime": "${env:APM_TEST_HEADER}"})
    changed = _codex_header_snapshot(manifest_path, config_path)
    for flags in ((), ("--force",)):
        result = scenario.runner.run(
            (*args, *flags),
            cwd=consumer.root,
            env=scenario.environment,
            scenario_id="codex-legacy-header-declaration-conflict",
        )
        assert result.returncode != 0, _result_evidence(result)
        assert "conflicts with the existing codex" in result.stdout + result.stderr
        assert _codex_header_snapshot(manifest_path, config_path) == changed
        assert opposite_path.read_bytes() == opposite_bytes
        assert unrelated_file.read_bytes() == unrelated_bytes

    config_path.write_bytes(baseline)
    _run_success(
        scenario,
        consumer,
        args,
        environment=scenario.environment,
        scenario_id="codex-legacy-header-declaration-repair",
    )
    repaired = tomlkit.parse(config_path.read_text(encoding="utf-8"))
    server = repaired["mcp_servers"]["runtime-headers"]
    assert server["env_http_headers"] == {"X-Runtime": "APM_TEST_HEADER"}
    assert "http_headers" not in server
    assert "bearer_token_env_var" not in server
    assert "env" not in server
    # Only the operator removed the manual addition before this managed update.
    assert "startup_timeout_sec" not in server
    assert scenario.environment["APM_TEST_HEADER"] not in config_path.read_text(encoding="utf-8")
    assert repaired["model"] == "user-selected-model"
    assert repaired["mcp_servers"]["user-authored"] == {"command": "user-command"}
    assert opposite_path.read_bytes() == opposite_bytes
    assert unrelated_file.read_bytes() == unrelated_bytes
    assert load_yaml(manifest_path)["targets"] == original_targets
    after = _codex_header_snapshot(manifest_path, config_path)
    assert after.deployment_records == before.deployment_records


def _audit(
    scenario: _Scenario,
    project: LocalPackage,
    *,
    environment: dict[str, str],
    expected_returncode: int = 0,
    scenario_id: str,
) -> tuple[CommandResult, dict[str, object]]:
    result = scenario.runner.run(
        _AUDIT_ARGS,
        scenario_id=scenario_id,
        cwd=project.root,
        env=environment,
    )
    assert result.returncode == expected_returncode, _result_evidence(result)
    payload = json.loads(result.stdout)
    assert isinstance(payload, dict)
    return result, payload


def _audit_at(
    scenario: _Scenario,
    cwd: Path,
    *,
    environment: dict[str, str],
    expected_returncode: int = 0,
    scenario_id: str,
) -> tuple[CommandResult, dict[str, object]]:
    result = scenario.runner.run(
        _AUDIT_ALL_ARGS,
        scenario_id=scenario_id,
        cwd=cwd,
        env=environment,
    )
    assert result.returncode == expected_returncode, _result_evidence(result)
    payload = json.loads(result.stdout)
    assert isinstance(payload, dict)
    return result, payload


def _assert_replay_reported_once(payload: dict[str, object], remedy: str) -> None:
    """RA-005: one replay finding, said once.

    The drift check carries the materialization error in full; the other
    replay-backed checks only point to it.
    """
    owner = _check(payload, "drift")
    assert owner["message"] == "drift replay failed; see details", owner
    details = " ".join(str(detail) for detail in owner["details"])
    assert "installed package materialization is missing" in details, details
    assert remedy in details, details
    for name in ("config-consistency", "skill-subset-consistency"):
        assert _check(payload, name)["message"] == (
            "not verified: the install replay failed (reported under drift)"
        )


def _check(payload: dict[str, object], name: str) -> dict[str, object]:
    checks = _checks(payload)
    if name in checks:
        return checks[name]
    raise AssertionError(f"Missing audit check {name!r}")


def _checks(payload: dict[str, object]) -> dict[str, dict[str, object]]:
    checks = payload["checks"]
    assert isinstance(checks, list)
    by_name: dict[str, dict[str, object]] = {}
    for check in checks:
        assert isinstance(check, dict)
        name = check["name"]
        assert isinstance(name, str)
        by_name[name] = check
    return by_name


def _assert_global_audit_rules(
    payload: dict[str, object],
    *,
    failed: set[str] | frozenset[str],
) -> None:
    checks = _checks(payload)
    assert set(checks) == _GLOBAL_AUDIT_RULES
    actual_failed = {name for name, check in checks.items() if check["passed"] is False}
    assert actual_failed == failed
    assert payload["passed"] is (not failed)
    summary = payload["summary"]
    assert isinstance(summary, dict)
    assert summary["total"] == len(_GLOBAL_AUDIT_RULES)
    assert summary["failed"] == len(failed)
    assert summary["passed"] == len(_GLOBAL_AUDIT_RULES) - len(failed)
    for name in _GLOBAL_AUDIT_RULES - failed:
        assert checks[name]["passed"] is True, name


def _drift_kinds_for(
    payload: dict[str, object],
    expected_paths: set[str],
) -> set[tuple[str, str]]:
    drift = payload["drift"]
    assert isinstance(drift, dict)
    entries = drift["drift"]
    assert isinstance(entries, list)
    return {
        (entry["path"], entry["kind"])
        for entry in entries
        if isinstance(entry, dict) and entry.get("path") in expected_paths
    }


def _skill_deploy_path(target: str, skill_name: str) -> str:
    mapping = KNOWN_TARGETS[target].primitives["skills"]
    suffix = PurePosixPath(mapping.extension.lstrip("/"))
    return (PurePosixPath(mapping.subdir) / skill_name / suffix).as_posix()


def _external_root_specs(
    roots: Mapping[str, Path],
    *,
    config_paths: Mapping[str, tuple[PurePosixPath, ...]],
) -> tuple[LifecycleStateRoot, ...]:
    return tuple(
        LifecycleStateRoot(
            root_id=f"{target}-home",
            target=target,
            scope="user",
            path=root,
            config_paths=config_paths.get(target, ()),
        )
        for target, root in sorted(roots.items())
    )


def _apm_home_root(scenario: _Scenario) -> LifecycleStateRoot:
    return LifecycleStateRoot(
        root_id="apm-home",
        target="copilot",
        scope="user",
        path=scenario.isolated.config_root,
        config_paths=(PurePosixPath("apm.yml"), PurePosixPath("apm.lock.yaml")),
    )


def _deployment_paths(snapshot: LifecycleStateSnapshot) -> set[str]:
    return {record.locator.value for record in snapshot.deployment_records}


def _single_locked_dependency(project_root: Path) -> tuple[LockFile, object]:
    """Return the only package dependency recorded in the consumer lockfile."""
    lockfile = LockFile.read(project_root / "apm.lock.yaml")
    assert lockfile is not None, f"Expected lockfile at {project_root / 'apm.lock.yaml'}"
    dependencies = lockfile.get_package_dependencies()
    assert len(dependencies) == 1, f"Expected one locked dependency, got {dependencies!r}"
    return lockfile, dependencies[0]


def _publish_invalid_package_repository(
    scenario: _Scenario,
    name: str,
) -> tuple[LocalGitRepository, str]:
    """Publish a Git repository that cannot be classified as an APM package."""
    source_root = scenario.isolated.package_root / name
    source_root.mkdir()
    (source_root / "README.md").write_text("# invalid package fixture\n", encoding="utf-8")
    repository = scenario.repositories.create(name, source_tree=source_root)
    scenario.repositories.commit(repository, message=f"seed invalid {name}")
    return repository, f"https://github.com/{_OWNER}/{name}"


def _publish_nested_plugin_repository(
    scenario: _Scenario,
    name: str,
) -> tuple[LocalGitRepository, str]:
    """Publish a plugin whose real skill selector is a source-relative path."""
    source_root = scenario.isolated.package_root / name
    skill_dir = source_root / "skills" / "productivity" / "grill-me"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(_skill("grill-me"), encoding="utf-8")
    plugin_dir = source_root / ".claude-plugin"
    plugin_dir.mkdir()
    (plugin_dir / "plugin.json").write_text(
        json.dumps(
            {
                "name": name,
                "version": "1.0.0",
                "description": "Nested skill selector fixture",
                "author": {"name": "APM Test"},
                "license": "MIT",
                "skills": ["./skills/productivity/grill-me"],
            },
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    repository = scenario.repositories.create(name, source_tree=source_root)
    scenario.repositories.commit(repository, message=f"seed plugin {name}")
    return repository, f"https://github.com/{_OWNER}/{name}"


def _record_by_value(snapshot: LifecycleStateSnapshot, value: str):
    """Return the deployment record tracking one project-relative value."""
    for record in snapshot.deployment_records:
        if record.locator.value == value:
            return record
    raise AssertionError(f"Missing deployment record for {value!r}")


def _assert_same_state(
    expected: LifecycleStateSnapshot,
    actual: LifecycleStateSnapshot,
) -> None:
    assert actual.manifest_bytes == expected.manifest_bytes, "manifest bytes diverged"
    assert actual.deployment_records == expected.deployment_records, "deployment records diverged"
    assert actual.lockfile_bytes == expected.lockfile_bytes, "lockfile bytes diverged"
    assert actual.mcp_state_bytes == expected.mcp_state_bytes, "MCP state diverged"
    assert actual.lsp_state_bytes == expected.lsp_state_bytes, "LSP state diverged"
    assert actual.files == expected.files, "materialized files diverged"
    assert actual.semantic_bytes == expected.semantic_bytes, "semantic state diverged"


@pytest.mark.parametrize(
    ("args", "success_summary"),
    (
        (("update", "--yes", "--parallel-downloads", "0"), "Updated 2 APM dependencies."),
        (
            (*_LOCK_ARGS, "--update", "--verbose"),
            "Lockfile written to apm.lock.yaml",
        ),
    ),
    ids=("update", "lock-update"),
)
def test_required_failed_dependency_outcome_tuple_matches_durable_state(
    tmp_path: Path,
    apm_binary_path: Path,
    args: tuple[str, ...],
    success_summary: str,
) -> None:
    """Exit code, success summary, and lockfile state must agree on failure."""
    scenario = _new_scenario(tmp_path / "truthful-command-outcomes", apm_binary_path)
    child_repo, child_remote = _publish_invalid_package_repository(scenario, "missing-child")
    parent = scenario.sources.create(
        "truthful-parent",
        dependencies=({"git": child_remote},),
    )
    scenario.sources.add_skill(parent, "parent-skill", _skill("parent-skill"))
    parent_repo = scenario.repositories.create("truthful-parent", source_tree=parent.root)
    scenario.repositories.commit(parent_repo, message="seed parent with invalid transitive dep")
    parent_remote = f"https://github.com/{_OWNER}/truthful-parent"
    environment = scenario.repositories.url_rewrite_subprocess_env_many(
        (
            (child_repo, child_remote),
            (parent_repo, parent_remote),
        )
    )
    consumer = scenario.consumers.create(
        f"truthful-consumer-{args[0]}",
        dependencies=({"git": parent_remote},),
        targets=("claude",),
    )

    result = scenario.runner.run(
        args,
        scenario_id=f"truthful-command-outcomes-{args[0]}",
        cwd=consumer.root,
        env=environment,
    )

    assert (
        result.returncode,
        success_summary in result.stdout,
        (consumer.root / "apm.lock.yaml").exists(),
    ) == (1, False, False), _result_evidence(result)


def test_required_invalid_skill_subset_never_reaches_manifest_or_lockfile(
    tmp_path: Path,
    apm_binary_path: Path,
) -> None:
    """A bogus prefixed skill selector must fail before durable state is written."""
    scenario = _new_scenario(tmp_path / "invalid-skill-selector", apm_binary_path)
    plugin_repo, plugin_remote = _publish_nested_plugin_repository(scenario, "nested-skills")
    environment = scenario.repositories.url_rewrite_subprocess_env_many(
        ((plugin_repo, plugin_remote),)
    )
    consumer = scenario.consumers.create("invalid-skill-consumer", targets=("claude",))
    plugin_ref = plugin_repo.worktree.as_posix()
    invalid_selector = "prod/grill-me"
    valid_selector = "productivity/grill-me"

    invalid_result = scenario.runner.run(
        (
            "install",
            "--skill",
            invalid_selector,
            "--target",
            "claude",
            "--no-policy",
            "--parallel-downloads",
            "0",
            plugin_ref,
        ),
        scenario_id="invalid-skill-selector-install",
        cwd=consumer.root,
        env=environment,
    )
    manifest_after_failure = consumer.manifest_path.read_text(encoding="utf-8")
    lock_after_failure = consumer.root / "apm.lock.yaml"
    lock_after_failure_contents = (
        lock_after_failure.read_text(encoding="utf-8") if lock_after_failure.exists() else ""
    )

    assert invalid_selector not in manifest_after_failure
    assert invalid_selector not in lock_after_failure_contents
    assert not lock_after_failure.exists()
    assert invalid_result.returncode == 1, _result_evidence(invalid_result)

    _run_success(
        scenario,
        consumer,
        (
            "install",
            "--skill",
            valid_selector,
            "--target",
            "claude",
            "--no-policy",
            "--parallel-downloads",
            "0",
            plugin_ref,
        ),
        environment=environment,
        scenario_id="valid-skill-selector-install",
    )
    manifest = load_yaml(consumer.manifest_path)
    manifest["dependencies"]["apm"][0]["skills"] = [invalid_selector]
    dump_yaml(manifest, consumer.manifest_path)
    lock_path = consumer.root / "apm.lock.yaml"
    lock_document = load_yaml(lock_path)
    lock_document["dependencies"][0]["skill_subset"] = [invalid_selector]
    dump_yaml(lock_document, lock_path)

    audit_result, audit = _audit(
        scenario,
        consumer,
        environment=environment,
        expected_returncode=1,
        scenario_id="invalid-skill-selector-audit",
    )
    skill_subset_check = _check(audit, "skill-subset-consistency")

    assert invalid_selector in consumer.manifest_path.read_text(encoding="utf-8")
    assert invalid_selector in lock_path.read_text(encoding="utf-8")
    assert skill_subset_check["passed"] is False, _result_evidence(audit_result)


def test_required_agent_plugin_target_exclusion_noop_fails_without_mutating_state(
    tmp_path: Path,
    apm_binary_path: Path,
) -> None:
    """Issue #2796: a target-excluded Agent Plugin is not a successful no-op."""
    scenario = _new_scenario(tmp_path / "agent-plugin-target-exclusion", apm_binary_path)
    native = _publish_agent_plugin(scenario, "native-plugin", skill="native")
    consumer = scenario.consumers.create(
        "agent-plugin-noop-consumer",
        dependencies=(native.dependency,),
        targets=("codex",),
    )
    capture_args = {
        "targets": ("codex",),
        "config_paths": (
            PurePosixPath("apm.lock.yaml"),
            PurePosixPath(".codex/skills/native/SKILL.md"),
            PurePosixPath(".agents/skills/native/SKILL.md"),
        ),
    }
    before = LifecycleStateSnapshot.capture(consumer.root, **capture_args)

    install = scenario.runner.run(
        (*_INSTALL_ARGS, "--target", "codex", "--skill", "native"),
        scenario_id="agent-plugin-target-exclusion-noop",
        cwd=consumer.root,
        env=native.environment,
    )
    after = LifecycleStateSnapshot.capture(consumer.root, **capture_args)
    output = f"{install.stdout} {install.stderr}"
    output_compact = "".join(output.split())
    expected_command = (
        f"apm install '{_OWNER}/native-plugin/skills/native#{native.commit.sha}' --target codex"
    )

    assert install.returncode == 1, _result_evidence(install)
    assert "No selected target received this package" in output
    assert "".join(expected_command.split()) in output_compact
    assert "No changes" not in output
    _assert_same_state(before, after)

    ordinary = _publish(scenario, "ordinary-after-native", skill="ordinary")
    mixed_env = scenario.repositories.url_rewrite_subprocess_env_many(
        (
            (native.repository, native.remote_url),
            (ordinary.repository, ordinary.remote_url),
        )
    )
    mixed_consumer = scenario.consumers.create(
        "agent-plugin-mixed-consumer",
        dependencies=(native.dependency, ordinary.dependency),
        targets=("codex",),
    )

    mixed_install = _run_success(
        scenario,
        mixed_consumer,
        (*_INSTALL_ARGS, "--target", "codex"),
        environment=mixed_env,
        scenario_id="agent-plugin-target-exclusion-mixed",
    )
    mixed_output = f"{mixed_install.stdout} {mixed_install.stderr}"

    assert "No selected target received this package" in mixed_output
    assert "".join(expected_command.split()) in "".join(mixed_output.split())
    assert not (mixed_consumer.root / ".codex" / "skills" / "native").exists()
    lockfile = LockFile.read(mixed_consumer.root / "apm.lock.yaml")
    assert lockfile is not None
    locked_dependencies = lockfile.get_package_dependencies()
    assert any(
        dependency.name == "ordinary-after-native" and dependency.deployed_files
        for dependency in locked_dependencies
    )
    ordinary_dependency = next(
        dependency
        for dependency in locked_dependencies
        if dependency.name == "ordinary-after-native"
    )
    ordinary_skills = [
        path for path in ordinary_dependency.deployed_files if path.endswith("/SKILL.md")
    ]
    assert ordinary_skills
    expected_skill = ordinary.package.root / "skills" / "ordinary" / "SKILL.md"
    for relative_path in ordinary_skills:
        deployed_skill = mixed_consumer.root / relative_path
        assert deployed_skill.is_file()
        assert deployed_skill.read_bytes() == expected_skill.read_bytes()


def test_required_lsp_only_dry_run_reports_plan_without_writing_state(
    tmp_path: Path,
    apm_binary_path: Path,
) -> None:
    """Real CLI dry-run proof for LSP-only manifests."""
    scenario = _new_scenario(tmp_path / "lsp-only-dry-run", apm_binary_path)
    project = scenario.consumers.create(
        "lsp-only-consumer",
        lsp_dependencies=(
            "typescript-language-server",
            {
                "name": "pyright",
                "command": "pyright-langserver",
                "extensionToLanguage": {".py": "python"},
            },
        ),
        targets=("claude", "copilot"),
    )
    capture_args = {
        "targets": ("claude", "copilot"),
        "config_paths": (
            PurePosixPath("apm_modules"),
            PurePosixPath(".github/lsp.json"),
            PurePosixPath(".claude/skills/apm-lsp/.claude-plugin/plugin.json"),
        ),
        "external_roots": (
            LifecycleStateRoot(
                root_id="apm-home",
                target="claude",
                scope="user",
                path=scenario.isolated.config_root,
                config_paths=(
                    PurePosixPath("apm.yml"),
                    PurePosixPath("config.json"),
                ),
            ),
        ),
    }
    before = LifecycleStateSnapshot.capture(project.root, **capture_args)

    result = _run_success(
        scenario,
        project,
        (*_INSTALL_ARGS, "--dry-run"),
        environment=scenario.environment,
        scenario_id="lsp-only-dry-run-install",
    )
    after = LifecycleStateSnapshot.capture(project.root, **capture_args)

    assert "LSP servers to configure (2):" in result.stdout
    assert "typescript-language-server" in result.stdout
    assert "pyright" in result.stdout
    assert "No dependencies found" not in result.stdout
    assert after.lockfile_bytes is None
    assert after.file("apm_modules").kind == "missing"
    assert after.file(".github/lsp.json").kind == "missing"
    assert after.file(".claude/skills/apm-lsp/.claude-plugin/plugin.json").kind == "missing"
    assert after.file("apm.yml", root_id="apm-home").kind == "missing"
    assert after.file("config.json", root_id="apm-home").kind == "missing"
    _assert_same_state(before, after)


def test_required_bootstrap_dry_run_previews_manifest_without_writing_state(
    tmp_path: Path,
    apm_binary_path: Path,
) -> None:
    """Project-scope dry-run with no apm.yml previews bootstrap and writes nothing (#3836)."""
    scenario = _new_scenario(tmp_path / "bootstrap-dry-run", apm_binary_path)
    project_root = scenario.isolated.work_root / "bootstrap-consumer"
    local_sources = LocalPackageFactory(project_root)
    package = local_sources.create("pkg")
    local_sources.add_skill(package, "bootstrap", _skill("bootstrap"))
    capture_args = {
        "targets": ("claude",),
        "config_paths": (
            PurePosixPath("apm_modules"),
            PurePosixPath(".claude/skills/bootstrap/SKILL.md"),
        ),
        "external_roots": (_apm_home_root(scenario),),
    }
    before = LifecycleStateSnapshot.capture(project_root, **capture_args)
    assert before.manifest_bytes is None

    result = scenario.runner.run(
        (*_INSTALL_ARGS, "./pkg", "--dry-run", "--target", "claude"),
        scenario_id="bootstrap-dry-run-install",
        cwd=project_root,
        env=scenario.environment,
    )
    after = LifecycleStateSnapshot.capture(project_root, **capture_args)

    assert result.returncode == 0, _result_evidence(result)
    assert "Dry run: Would create apm.yml" in result.stdout
    assert "Created apm.yml" not in result.stdout
    assert after.manifest_bytes is None
    assert after.file("apm_modules").kind == "missing"
    assert after.file(".claude/skills/bootstrap/SKILL.md").kind == "missing"
    assert after.file("apm.yml", root_id="apm-home").kind == "missing"
    assert after.file("apm.lock.yaml", root_id="apm-home").kind == "missing"
    assert sorted(project_root.iterdir()) == [package.root]
    _assert_same_state(before, after)


def test_required_conflicted_lockfile_preserves_durable_state(
    tmp_path: Path,
    apm_binary_path: Path,
) -> None:
    """Required readers fail and preview warns without repairing conflicted state."""
    scenario = _new_scenario(tmp_path / "conflicted-lockfile", apm_binary_path)
    source = _publish(scenario, "conflict-kit", skill="preserved")
    consumer = scenario.consumers.create(
        "conflict-consumer", dependencies=(source.dependency,), targets=("copilot",)
    )
    _run_success(
        scenario,
        consumer,
        _INSTALL_ARGS,
        environment=source.environment,
        scenario_id="conflict-seed",
    )
    capture_args = {
        "targets": ("copilot",),
        "config_paths": (PurePosixPath("apm_modules"),),
    }
    before = LifecycleStateSnapshot.capture(consumer.root, **capture_args)
    lockfile = consumer.root / "apm.lock.yaml"
    good_bytes = lockfile.read_bytes()
    conflicted = good_bytes + b"\n<<<<<<< HEAD\n=======\n>>>>>>> feature\n"
    for suffix, exit_code in (((), 1), (("--frozen",), 1), (("--dry-run",), 0)):
        lockfile.write_bytes(conflicted)
        result = scenario.runner.run(
            (*_INSTALL_ARGS, *suffix),
            cwd=consumer.root,
            env=source.environment,
            scenario_id=f"conflict-{suffix[0] if suffix else 'install'}",
        )
        output = " ".join((result.stdout + result.stderr).split())
        assert result.returncode == exit_code, _result_evidence(result)
        assert "unresolved git merge conflict markers" in output
        assert "".join(str(lockfile).split()) in "".join(output.split())
        assert "retry your original command" in output
        assert lockfile.read_bytes() == conflicted
        # The semantic snapshot requires parseable YAML. Assert conflicted bytes
        # first, then restore only the test fixture to compare all other state.
        lockfile.write_bytes(good_bytes)
        _assert_same_state(before, LifecycleStateSnapshot.capture(consumer.root, **capture_args))


def test_required_unknown_host_qualified_virtual_install_fails_before_state_write(
    tmp_path: Path,
    apm_binary_path: Path,
) -> None:
    scenario = _new_scenario(tmp_path / "unknown-host-virtual", apm_binary_path)
    folded_source = scenario.sources.create("folded-host-source")
    scenario.sources.add_skill(folded_source, "jdk-installer", _skill("jdk-installer"))
    split_virtual_root = folded_source.root / "packages" / "skill"
    split_virtual_skill = split_virtual_root / "skills" / "jdk-installer"
    split_virtual_skill.mkdir(parents=True)
    dump_yaml(
        {
            "name": "split-virtual-source",
            "version": "0.1.0",
            "description": "Split virtual source for the unknown-host guard",
        },
        split_virtual_root / "apm.yml",
    )
    (split_virtual_skill / "SKILL.md").write_text(_skill("jdk-installer"), encoding="utf-8")
    folded_repository = scenario.repositories.create(
        "folded-host-source",
        source_tree=folded_source.root,
    )
    scenario.repositories.commit(folded_repository, message="seed folded host source")
    split_remote_url = "https://github.corp.example.com/acme/internal-skills"
    folded_remote_url = "https://github.corp.example.com/acme/internal-skills/packages/skill"
    consumer = scenario.consumers.create(
        "unknown-host-consumer",
        targets=("copilot",),
    )
    bad_reference = "github.corp.example.com/acme/internal-skills/packages/skill"
    dump_yaml(
        {
            "name": "unknown-host-consumer",
            "version": "0.1.0",
            "dependencies": {"apm": [bad_reference]},
            "targets": ["copilot"],
        },
        consumer.manifest_path,
    )
    capture_args = {
        "targets": ("copilot",),
        "config_paths": (
            PurePosixPath("apm.lock.yaml"),
            PurePosixPath("apm_modules"),
            PurePosixPath(".agents/skills/jdk-installer/SKILL.md"),
        ),
    }
    environment = scenario.repositories.url_rewrite_subprocess_env_many(
        (
            (folded_repository, split_remote_url),
            (folded_repository, folded_remote_url),
        ),
    )
    for name in ("GITHUB_HOST", "GITLAB_HOST", "APM_GITLAB_HOSTS", "ADO_HOST", "APM_ADO_HOSTS"):
        environment.pop(name, None)
    before = LifecycleStateSnapshot.capture(consumer.root, **capture_args)

    failed = scenario.runner.run(
        _INSTALL_ARGS,
        scenario_id="unknown-host-virtual-install",
        cwd=consumer.root,
        env=environment,
    )
    after = LifecycleStateSnapshot.capture(consumer.root, **capture_args)

    assert after.lockfile_bytes is None
    assert after.file("apm_modules").kind == "missing"
    assert after.file(".agents/skills/jdk-installer/SKILL.md").kind == "missing"
    assert not after.deployment_records
    _assert_same_state(before, after)
    assert failed.returncode != 0, _result_evidence(failed)
    combined_output = f"{failed.stdout}\n{failed.stderr}"
    normalized_output = " ".join(combined_output.split())
    assert "Unsupported package host: 'github.corp.example.com'." in normalized_output
    assert "Invalid repository format" not in combined_output


def _hook_commands(settings_path: Path) -> list[str]:
    if not settings_path.exists():
        return []
    document = json.loads(settings_path.read_text(encoding="utf-8"))
    commands: list[str] = []
    for entry in document.get("hooks", {}).get("PreToolUse", []):
        for hook in entry.get("hooks", []):
            command = hook.get("command")
            if isinstance(command, str):
                commands.append(command)
    return commands


def test_required_hybrid_manifest_installs_as_apm_package_through_cli_state_machine(
    tmp_path: Path,
    apm_binary_path: Path,
) -> None:
    scenario = _new_scenario(tmp_path / "hybrid-precedence", apm_binary_path)
    source = _publish(
        scenario,
        "hybrid-apm-kit",
        instruction="authoritative",
    )
    (source.repository.worktree / "plugin.json").write_text(
        json.dumps(
            {
                "$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
                "name": "hybrid.agent.plugin",
                "version": "1.0.0",
                "description": "Competing Agent Plugin fixture",
                "author": {"name": "APM Test"},
                "license": "MIT",
            },
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    (source.repository.worktree / ".claude-plugin").mkdir()
    source_commit = scenario.repositories.commit(
        source.repository,
        message="add competing plugin surfaces",
    )
    dependency = dict(source.dependency)
    dependency["ref"] = source_commit.sha
    consumer = scenario.consumers.create(
        "hybrid-precedence-consumer",
        dependencies=(dependency,),
        targets=("copilot",),
    )
    deployed_instruction = ".github/instructions/authoritative.instructions.md"
    capture_args = {
        "targets": ("copilot",),
        "config_paths": (PurePosixPath(deployed_instruction),),
    }
    before_install = LifecycleStateSnapshot.capture(consumer.root, **capture_args)

    install_result = _run_success(
        scenario,
        consumer,
        _INSTALL_ARGS,
        environment=source.environment,
        scenario_id="hybrid-precedence-install",
    )
    after_install = LifecycleStateSnapshot.capture(consumer.root, **capture_args)
    _lockfile, locked_dep = _single_locked_dependency(consumer.root)

    assert install_result.command == (str(apm_binary_path), *_INSTALL_ARGS)
    assert before_install.file(deployed_instruction).kind == "missing"
    assert (
        after_install.file(deployed_instruction).content == _instruction("authoritative").encode()
    )
    assert deployed_instruction in _deployment_paths(after_install)
    assert locked_dep.package_type == "apm_package"
    assert locked_dep.resolved_commit == source_commit.sha
    assert locked_dep.name == "hybrid-apm-kit"
    assert deployed_instruction in locked_dep.deployed_files
    assert deployed_instruction in locked_dep.deployed_file_hashes
    assert locked_dep.marketplace_plugin_name is None
    assert locked_dep.discovered_via is None
    assert locked_dep.source_url is None
    assert locked_dep.source_digest is None

    _run_success(
        scenario,
        consumer,
        ("uninstall", f"{_OWNER}/hybrid-apm-kit"),
        environment=scenario.environment,
        scenario_id="hybrid-precedence-uninstall",
    )
    after_uninstall = LifecycleStateSnapshot.capture(consumer.root, **capture_args)
    _, audit = _audit(
        scenario,
        consumer,
        environment=scenario.environment,
        scenario_id="hybrid-precedence-audit",
    )
    after_audit = LifecycleStateSnapshot.capture(consumer.root, **capture_args)

    assert after_uninstall.file(deployed_instruction).kind == "missing"
    assert is_empty_lock_text(after_uninstall.lockfile_bytes)
    assert not after_uninstall.deployment_records
    assert audit["passed"] is True
    assert audit["summary"]["failed"] == 0
    _assert_same_state(after_uninstall, after_audit)


def test_required_pack_install_compile_audit_closes_regular_package_state(
    tmp_path: Path,
    apm_binary_path: Path,
) -> None:
    scenario = _new_scenario(tmp_path / "pack-closure", apm_binary_path)
    source = _publish(
        scenario,
        "regular-kit-source",
        skill="triage",
        instruction="guard",
        agent="reviewer",
    )
    producer = scenario.consumers.create(
        "regular-kit",
        dependencies=(source.dependency,),
        targets=("copilot",),
    )
    producer_manifest = producer.manifest_path.read_bytes()

    _run_success(
        scenario,
        producer,
        _INSTALL_ARGS,
        environment=source.environment,
        scenario_id="pack-closure-install-producer",
    )
    _run_success(
        scenario,
        producer,
        (
            "pack",
            "--format",
            "claude-plugin",
            "--archive",
            "--archive-format",
            "zip",
            "--offline",
            "--output",
            "build",
        ),
        environment=source.environment,
        scenario_id="pack-closure-pack",
    )

    archive = producer.root / "build" / "regular-kit-0.1.0.zip"
    assert archive.is_file()
    with zipfile.ZipFile(archive) as bundle:
        names = set(bundle.namelist())
    assert any(name.endswith("/plugin.json") for name in names)
    assert any(name.endswith("/apm.lock.yaml") for name in names)

    consumer = scenario.consumers.create(
        "regular-kit-consumer",
        dependencies=(source.dependency,),
        targets=("copilot",),
    )
    _run_success(
        scenario,
        consumer,
        (
            "install",
            str(archive),
            "--target",
            "copilot",
            "--no-policy",
        ),
        environment=scenario.environment,
        scenario_id="pack-closure-install-consumer",
    )
    assert (consumer.root / ".agents" / "skills" / "triage" / "SKILL.md").is_file()
    assert (consumer.root / ".github" / "instructions" / "guard.instructions.md").is_file()
    _run_success(
        scenario,
        consumer,
        _INSTALL_ARGS,
        environment=source.environment,
        scenario_id="pack-closure-reconcile-declared-source",
    )
    _run_success(
        scenario,
        consumer,
        ("compile", "--target", "copilot", "--force-instructions"),
        environment=scenario.environment,
        scenario_id="pack-closure-compile",
    )
    _run_success(
        scenario,
        consumer,
        _INSTALL_ARGS,
        environment=source.environment,
        scenario_id="pack-closure-reconcile-after-compile",
    )
    _, audit = _audit(
        scenario,
        consumer,
        environment=scenario.environment,
        scenario_id="pack-closure-audit",
    )

    producer_state = LifecycleStateSnapshot.capture(producer.root, targets=("copilot",))
    consumer_state = LifecycleStateSnapshot.capture(consumer.root, targets=("copilot",))
    assert producer.manifest_path.read_bytes() == producer_manifest
    assert (
        producer_state.file(".agents/skills/triage/SKILL.md").content == _skill("triage").encode()
    )
    assert (
        consumer_state.file(".agents/skills/triage/SKILL.md").content == _skill("triage").encode()
    )
    assert ".github/instructions/guard.instructions.md" in _deployment_paths(consumer_state)
    compiled = [
        file
        for file in consumer_state.files
        if "compiled" in file.roles and file.content is not None
    ]
    assert compiled
    assert any(b"guard" in file.content for file in compiled if file.content is not None)
    assert audit["passed"] is True
    assert audit["summary"]["failed"] == 0


def test_required_target_widen_then_narrow_reconciles_owned_state(
    tmp_path: Path,
    apm_binary_path: Path,
) -> None:
    scenario = _new_scenario(tmp_path / "target-contraction", apm_binary_path)
    source = _publish(
        scenario,
        "scope-kit",
        skill="scope",
        instruction="scope",
        hook_command="echo scope",
    )
    consumer = scenario.consumers.create(
        "scope-consumer",
        dependencies=(source.dependency,),
        targets=("claude",),
    )

    _run_success(
        scenario,
        consumer,
        _INSTALL_ARGS,
        environment=source.environment,
        scenario_id="target-contraction-install-a",
    )
    state_a = LifecycleStateSnapshot.capture(consumer.root, targets=("claude",))

    scenario.consumers.set_targets(consumer, ("claude", "windsurf"))
    _run_success(
        scenario,
        consumer,
        _INSTALL_ARGS,
        environment=source.environment,
        scenario_id="target-contraction-install-a-b",
    )
    # Windsurf never read the hooks file APM wrote, so no phase writes one (#6694).
    windsurf_hooks = (
        PurePosixPath(".windsurf/hooks.json"),
        PurePosixPath(".windsurf/apm-hooks.json"),
    )
    state_ab = LifecycleStateSnapshot.capture(
        consumer.root,
        targets=("claude", "windsurf"),
        config_paths=windsurf_hooks,
    )

    scenario.consumers.set_targets(consumer, ("claude",))
    _run_success(
        scenario,
        consumer,
        _INSTALL_ARGS,
        environment=source.environment,
        scenario_id="target-contraction-install-a-final",
    )
    _run_success(
        scenario,
        consumer,
        ("prune",),
        environment=source.environment,
        scenario_id="target-contraction-prune-a-final",
    )
    state_final = LifecycleStateSnapshot.capture(
        consumer.root,
        targets=("claude", "windsurf"),
        config_paths=(
            PurePosixPath(".agents/skills/scope/SKILL.md"),
            PurePosixPath(".windsurf/rules/scope.md"),
            *windsurf_hooks,
        ),
    )
    _, audit = _audit(
        scenario,
        consumer,
        environment=source.environment,
        scenario_id="target-contraction-audit",
    )

    assert (
        state_a.file(".claude/skills/scope/SKILL.md").content
        == state_ab.file(".claude/skills/scope/SKILL.md").content
    )
    assert state_ab.file(".agents/skills/scope/SKILL.md").content == _skill("scope").encode()
    assert state_ab.file(".windsurf/rules/scope.md").kind == "file"
    for path in windsurf_hooks:
        assert state_ab.file(path.as_posix()).kind == "missing", path
        assert state_final.file(path.as_posix()).kind == "missing", path
    assert state_final.file(".agents/skills/scope/SKILL.md").kind == "missing"
    assert state_final.file(".windsurf/rules/scope.md").kind == "missing"
    assert (
        state_final.file(".claude/skills/scope/SKILL.md").content
        == state_a.file(".claude/skills/scope/SKILL.md").content
    )
    assert not any(record.locator.target == "windsurf" for record in state_final.deployment_records)
    assert audit["passed"] is True


def test_required_lock_preserves_bytes_and_provenance_until_install_prunes(
    tmp_path: Path,
    apm_binary_path: Path,
) -> None:
    """Real CLI lifecycle proof for issue #2296.

    `apm lock` must preserve dropped deployed bytes plus their lockfile
    provenance, then a later normal `apm install` must prune the same bytes
    through the canonical cleanup chokepoint while leaving unchanged targets
    untouched.
    """
    scenario = _new_scenario(tmp_path / "lock-provenance-prune", apm_binary_path)
    source = _publish(
        scenario,
        "lock-provenance-kit",
        instruction="guard",
        # Path-scoped so Claude keeps a .claude/rules/ deployment to track.
        instruction_content=_instruction("guard", "**/*.md"),
        skill="reviewer",
    )
    consumer = scenario.consumers.create(
        "lock-provenance-consumer",
        dependencies=(source.dependency,),
        targets=("claude", "copilot"),
    )
    tracked_paths = (
        PurePosixPath(".claude/rules/guard.md"),
        PurePosixPath(".claude/skills/reviewer/SKILL.md"),
        PurePosixPath(".github/instructions/guard.instructions.md"),
        PurePosixPath(".agents/skills/reviewer/SKILL.md"),
    )
    capture_args = {"targets": ("claude", "copilot"), "config_paths": tracked_paths}

    install_result = _run_success(
        scenario,
        consumer,
        _INSTALL_ARGS,
        environment=source.environment,
        scenario_id="lock-provenance-install-both",
    )
    installed = LifecycleStateSnapshot.capture(consumer.root, **capture_args)
    _installed_lock, installed_dep = _single_locked_dependency(consumer.root)
    dropped_instruction = ".github/instructions/guard.instructions.md"
    dropped_skill = ".agents/skills/reviewer/SKILL.md"
    kept_instruction = ".claude/rules/guard.md"
    kept_skill = ".claude/skills/reviewer/SKILL.md"

    assert install_result.command == (str(apm_binary_path), *_INSTALL_ARGS)
    assert installed.file(dropped_instruction).kind == "file"
    assert installed.file(dropped_skill).kind == "file"
    assert installed.file(kept_instruction).kind == "file"
    assert installed.file(kept_skill).kind == "file"
    assert {
        dropped_instruction,
        dropped_skill,
        kept_instruction,
        kept_skill,
    }.issubset(_deployment_paths(installed))
    dropped_instruction_hash = installed_dep.deployed_file_hashes[dropped_instruction]
    dropped_skill_hash = installed_dep.deployed_file_hashes[dropped_skill]
    installed_instruction_record = _record_by_value(installed, dropped_instruction)
    installed_skill_record = _record_by_value(installed, dropped_skill)

    scenario.consumers.set_targets(consumer, ("claude",))
    lock_result = _run_success(
        scenario,
        consumer,
        _LOCK_ARGS,
        environment=source.environment,
        scenario_id="lock-provenance-lock-claude-only",
    )
    locked = LifecycleStateSnapshot.capture(consumer.root, **capture_args)
    _locked_lock, locked_dep = _single_locked_dependency(consumer.root)

    assert lock_result.command == (str(apm_binary_path), *_LOCK_ARGS)
    assert locked.file(dropped_instruction).content == installed.file(dropped_instruction).content
    assert locked.file(dropped_skill).content == installed.file(dropped_skill).content
    assert locked.file(kept_instruction).content == installed.file(kept_instruction).content
    assert locked.file(kept_skill).content == installed.file(kept_skill).content
    assert dropped_instruction in locked_dep.deployed_files
    assert dropped_skill in locked_dep.deployed_files
    assert locked_dep.deployed_file_hashes[dropped_instruction] == dropped_instruction_hash
    assert locked_dep.deployed_file_hashes[dropped_skill] == dropped_skill_hash
    assert _record_by_value(locked, dropped_instruction) == installed_instruction_record
    assert _record_by_value(locked, dropped_skill) == installed_skill_record

    reinstall_result = _run_success(
        scenario,
        consumer,
        _INSTALL_ARGS,
        environment=source.environment,
        scenario_id="lock-provenance-install-prune-claude",
    )
    pruned = LifecycleStateSnapshot.capture(consumer.root, **capture_args)
    pruned_lock, pruned_dep = _single_locked_dependency(consumer.root)
    _, audit = _audit(
        scenario,
        consumer,
        environment=scenario.environment,
        scenario_id="lock-provenance-audit-final",
    )

    assert reinstall_result.command == (str(apm_binary_path), *_INSTALL_ARGS)
    assert pruned.file(dropped_instruction).kind == "missing"
    assert pruned.file(dropped_skill).kind == "missing"
    assert pruned.file(kept_instruction).content == installed.file(kept_instruction).content
    assert pruned.file(kept_skill).content == installed.file(kept_skill).content
    assert dropped_instruction not in (pruned_dep.deployed_files or [])
    assert dropped_skill not in (pruned_dep.deployed_files or [])
    assert dropped_instruction not in (pruned_dep.deployed_file_hashes or {})
    assert dropped_skill not in (pruned_dep.deployed_file_hashes or {})
    pruned_paths = _deployment_paths(pruned)
    assert dropped_instruction not in pruned_paths
    assert dropped_skill not in pruned_paths
    assert kept_instruction in pruned_paths
    assert kept_skill in pruned_paths
    assert not any(path.startswith(".github/") for path in pruned_paths)
    assert pruned_lock.deployment_ledger.records
    assert audit["passed"] is True
    assert audit["summary"]["failed"] == 0


def test_required_lock_preserves_user_edited_dropped_file_and_row(
    tmp_path: Path,
    apm_binary_path: Path,
) -> None:
    """Lock mode must never unlink a user-edited dropped deployment.

    The retained row and hash must continue to describe the last APM-deployed
    bytes so a later normal install can route the path through the user-edit
    safety gate instead of silently deleting it.
    """
    scenario = _new_scenario(tmp_path / "lock-user-edit", apm_binary_path)
    source = _publish(
        scenario,
        "lock-user-edit-kit",
        skill="reviewer",
    )
    consumer = scenario.consumers.create(
        "lock-user-edit-consumer",
        dependencies=(source.dependency,),
        targets=("claude", "copilot"),
    )
    tracked_paths = (
        PurePosixPath(".claude/skills/reviewer/SKILL.md"),
        PurePosixPath(".agents/skills/reviewer/SKILL.md"),
    )
    capture_args = {"targets": ("claude", "copilot"), "config_paths": tracked_paths}

    _run_success(
        scenario,
        consumer,
        _INSTALL_ARGS,
        environment=source.environment,
        scenario_id="lock-user-edit-install-both",
    )
    installed = LifecycleStateSnapshot.capture(consumer.root, **capture_args)
    _installed_lock, installed_dep = _single_locked_dependency(consumer.root)
    dropped_skill = ".agents/skills/reviewer/SKILL.md"
    kept_skill = ".claude/skills/reviewer/SKILL.md"
    dropped_record = _record_by_value(installed, dropped_skill)
    recorded_hash = installed_dep.deployed_file_hashes[dropped_skill]

    scenario.consumers.set_targets(consumer, ("claude",))
    edited_path = consumer.root / dropped_skill
    edited_path.write_text("# user-edited reviewer\n", encoding="utf-8")
    edited = LifecycleStateSnapshot.capture(consumer.root, **capture_args)
    assert edited.file(dropped_skill).content != installed.file(dropped_skill).content

    _run_success(
        scenario,
        consumer,
        _LOCK_ARGS,
        environment=source.environment,
        scenario_id="lock-user-edit-lock-claude-only",
    )
    locked = LifecycleStateSnapshot.capture(consumer.root, **capture_args)
    _locked_lock, locked_dep = _single_locked_dependency(consumer.root)

    assert locked.file(dropped_skill).content == b"# user-edited reviewer\n"
    assert locked.file(kept_skill).content == installed.file(kept_skill).content
    assert dropped_skill in locked_dep.deployed_files
    assert locked_dep.deployed_file_hashes[dropped_skill] == recorded_hash
    assert _record_by_value(locked, dropped_skill).content_hash == dropped_record.content_hash
    assert _record_by_value(locked, dropped_skill).owners == dropped_record.owners


@pytest.mark.parametrize(
    "apply_to",
    ["'**/*.py, src/**/*.{ts,tsx}'", "['**/*.py', 'src/**/*.{ts,tsx}']"],
    ids=["scalar", "sequence"],
)
def test_required_cursor_metadata_survives_install_compile_update(
    tmp_path: Path, apm_binary_path: Path, apply_to: str
) -> None:
    scenario = _new_scenario(tmp_path / "cursor-metadata", apm_binary_path)
    description = "Readable caf\u00e9 \u2014 Python and TypeScript"
    content = f"---\napplyTo: {apply_to}\ndescription: {description}\n---\n# Stable body\n"
    source = _publish(scenario, "cursor-kit", instruction="stable", instruction_content=content)
    targets = ("cursor", "claude", "copilot", "windsurf", "kiro", "antigravity")
    consumer = scenario.consumers.create(
        "cursor-consumer", dependencies=(source.dependency,), targets=targets
    )
    rule_path = consumer.root / ".cursor/rules/stable.mdc"
    sentinels = {
        ".cursor/rules/personal.mdc": b"---\nalwaysApply: true\n---\n# Personal rule\n",
        ".claude/rules/personal.md": b"# Personal Claude rule\n",
        ".cursor/mcp.json": b'{"mcpServers": {}}\n',
    }
    for relative, data in sentinels.items():
        path = consumer.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    expected = (
        f"---\ndescription: {description}\n"
        "globs: **/*.py, src/**/*.{ts,tsx}\n---\n\n# Stable body\n"
    ).encode()
    baseline = None
    for cycle in range(2):
        for command, args in (
            ("install", _INSTALL_ARGS),
            ("compile", ("compile", "--target", "cursor")),
        ):
            _run_success(
                scenario,
                consumer,
                args,
                environment=source.environment,
                scenario_id=f"cursor-{command}-{cycle}",
            )
            assert rule_path.read_bytes() == expected
            for relative, data in sentinels.items():
                assert (consumer.root / relative).read_bytes() == data
        snapshot = LifecycleStateSnapshot.capture(consumer.root, targets=targets)
        if baseline is not None:
            _assert_same_state(baseline, snapshot)
        baseline = snapshot

    for relative, marker in (
        (".claude/rules/stable.md", 'paths:\n  - "**/*.py"\n  - "src/**/*.{ts,tsx}"'),
        (".windsurf/rules/stable.md", 'globs:\n  - "**/*.py"\n  - "src/**/*.{ts,tsx}"'),
        (".kiro/steering/stable.md", 'fileMatchPattern:\n  - "**/*.py"\n  - "src/**/*.{ts,tsx}"'),
        (".agents/rules/stable.md", 'trigger: glob\nglobs: "**/*.py, src/**/*.{ts,tsx}"\n'),
    ):
        assert marker in (consumer.root / relative).read_text(encoding="utf-8")
    assert (consumer.root / ".github/instructions/stable.instructions.md").read_text(
        encoding="utf-8"
    ) == content

    updated = content.replace(description, "Updated readable description")
    (source.repository.worktree / ".apm/instructions/stable.instructions.md").write_text(
        updated, encoding="utf-8"
    )
    commit = scenario.repositories.commit(source.repository, message="update Cursor metadata")
    manifest = load_yaml(consumer.manifest_path)
    manifest["dependencies"]["apm"][0]["ref"] = commit.sha
    dump_yaml(manifest, consumer.manifest_path)
    for command, args in (
        ("install", _INSTALL_ARGS),
        ("compile", ("compile", "--target", "cursor")),
    ):
        _run_success(
            scenario,
            consumer,
            args,
            environment=source.environment,
            scenario_id=f"cursor-update-{command}",
        )
        assert rule_path.read_bytes() == expected.replace(
            description.encode("utf-8"), b"Updated readable description"
        )
        for relative, data in sentinels.items():
            assert (consumer.root / relative).read_bytes() == data


@pytest.mark.parametrize("with_native_group", [False, True], ids=["standalone", "merged"])
def test_required_claude_untyped_hook_upgrade_preserves_ownership_and_converges(
    tmp_path: Path, apm_binary_path: Path, with_native_group: bool
) -> None:
    """Real installs heal pre-fix handlers without executing or claiming user hooks."""
    scenario = _new_scenario(tmp_path / "claude-untyped", apm_binary_path)
    source = _publish(scenario, "flat-kit", hook_command="echo native")
    hook_root = source.repository.worktree / ".apm" / "hooks"
    if not with_native_group:
        (hook_root / "pretool.json").unlink()
    command = "echo must-not-run > hook-executed"
    flat = {"command": command, "matcher": "Write", "timeout": 10}
    (hook_root / "flat.json").write_text(
        json.dumps({"hooks": {"preToolUse": [flat]}}), encoding="ascii"
    )
    commit = scenario.repositories.commit(source.repository, message="publish untyped flat hook")
    consumer = scenario.consumers.create(
        "claude-consumer",
        dependencies=({**source.dependency, "ref": commit.sha},),
        targets=("claude",),
    )
    scenario.consumers.add_hook(
        consumer, "root", {"hooks": {"PreToolUse": [{"command": "echo root"}]}}
    )
    settings_path = consumer.root / ".claude/settings.json"
    sidecar_path = consumer.root / ".claude/apm-hooks.json"
    settings_path.parent.mkdir()
    user_group = {"matcher": "Read", "hooks": [{"type": "prompt", "prompt": "Keep user hook"}]}
    settings_path.write_text(
        json.dumps(
            {"permissions": {"deny": ["Bash(rm:*)"]}, "hooks": {"PreToolUse": [user_group]}}
        ),
        encoding="ascii",
    )
    sentinel = consumer.root / ".codex/hooks.json"
    sentinel.parent.mkdir()
    sentinel.write_bytes(b'{"hooks": {}, "user": "unchanged"}\n')
    authored = ArtifactSnapshot.capture(consumer.root / ".apm")

    _run_success(
        scenario,
        consumer,
        (*_INSTALL_ARGS, "--target", "claude"),
        environment=source.environment,
        scenario_id="claude-untyped-install",
    )
    expected_settings = json.loads(settings_path.read_text(encoding="utf-8"))
    expected_sidecar = json.loads(sidecar_path.read_text(encoding="utf-8"))
    groups = expected_settings["hooks"]["PreToolUse"]
    handlers = [handler for group in groups for handler in group["hooks"]]
    assert {"type": "command", "command": command, "timeout": 10} in handlers
    assert {"type": "command", "command": "echo root"} in handlers
    assert all(handler["type"] in {"command", "prompt"} for handler in handlers)
    assert user_group in groups
    assert len(groups) == 3 + int(with_native_group)
    assert {entry["_apm_source"] for entry in expected_sidecar["PreToolUse"]} == {
        f"{_OWNER}/flat-kit",
        "_local/claude-consumer",
    }
    assert all(entry["hooks"] != user_group["hooks"] for entry in expected_sidecar["PreToolUse"])

    # Recreate the previous renderer's untyped output and a renamed root source.
    legacy_settings = json.loads(settings_path.read_text(encoding="utf-8"))
    legacy_sidecar = json.loads(sidecar_path.read_text(encoding="utf-8"))
    for entries in (legacy_settings["hooks"]["PreToolUse"], legacy_sidecar["PreToolUse"]):
        for entry in entries:
            for handler in entry["hooks"]:
                if handler.get("command") in {command, "echo root"}:
                    handler.pop("type")
            if entry.get("_apm_source") == "_local/claude-consumer":
                entry["_apm_source"] = "old-checkout-name"
    settings_path.write_text(json.dumps(legacy_settings), encoding="ascii")
    sidecar_path.write_text(json.dumps(legacy_sidecar), encoding="ascii")

    baseline = None
    for cycle in range(2):
        _run_success(
            scenario,
            consumer,
            (*_INSTALL_ARGS, "--target", "claude"),
            environment=source.environment,
            scenario_id=f"claude-untyped-reinstall-{cycle}",
        )
        assert json.loads(settings_path.read_text(encoding="utf-8")) == expected_settings
        assert json.loads(sidecar_path.read_text(encoding="utf-8")) == expected_sidecar
        assert sentinel.read_bytes() == b'{"hooks": {}, "user": "unchanged"}\n'
        assert not (consumer.root / "hook-executed").exists()
        assert_unchanged(authored, ArtifactSnapshot.capture(consumer.root / ".apm"))
        snapshot = LifecycleStateSnapshot.capture(consumer.root, targets=("claude",))
        if baseline is not None:
            _assert_same_state(baseline, snapshot)
        baseline = snapshot


@pytest.mark.parametrize("legacy_shape", ["nested-untyped", "flat"])
@pytest.mark.parametrize("with_native_group", [False, True], ids=["standalone", "merged"])
def test_required_codex_untyped_hook_upgrade_preserves_ownership_and_converges(
    tmp_path: Path, apm_binary_path: Path, with_native_group: bool, legacy_shape: str
) -> None:
    """Real installs and updates heal pre-fix Codex handlers without claiming user hooks."""
    scenario = _new_scenario(tmp_path / "codex-untyped", apm_binary_path)
    source = _publish(scenario, "flat-kit", hook_command="echo native")
    hook_root = source.repository.worktree / ".apm" / "hooks"
    if not with_native_group:
        (hook_root / "pretool.json").unlink()
    command = "echo must-not-run > hook-executed"
    flat = {"command": command, "matcher": "Write", "timeout": 10}
    (hook_root / "flat.json").write_text(
        json.dumps({"hooks": {"PreToolUse": [flat]}}), encoding="ascii"
    )
    scenario.repositories.commit(source.repository, message="publish untyped flat hook")
    consumer = scenario.consumers.create(
        "codex-consumer",
        dependencies=({**source.dependency, "ref": "main"},),
        targets=("codex",),
    )
    scenario.consumers.add_hook(
        consumer, "root", {"hooks": {"PreToolUse": [{"command": "echo root"}]}}
    )
    hooks_path = consumer.root / ".codex/hooks.json"
    sidecar_path = consumer.root / ".codex/apm-hooks.json"
    hooks_path.parent.mkdir()
    user_group = {"matcher": "Read", "hooks": [{"type": "prompt"}]}
    manual_untyped = {"matcher": "Edit", "hooks": [{"command": "echo manual"}]}
    hooks_path.write_text(
        json.dumps({"hooks": {"PreToolUse": [user_group, manual_untyped]}}), encoding="ascii"
    )
    sentinel = consumer.root / ".claude/settings.json"
    sentinel.parent.mkdir()
    sentinel.write_bytes(b'{"hooks": {}, "user": "unchanged"}\n')
    authored = ArtifactSnapshot.capture(consumer.root / ".apm")
    owned_commands = {command, "echo root"}

    _run_success(
        scenario,
        consumer,
        (*_INSTALL_ARGS, "--target", "codex"),
        environment=source.environment,
        scenario_id="codex-untyped-install",
    )
    expected_hooks = json.loads(hooks_path.read_text(encoding="utf-8"))
    expected_sidecar = json.loads(sidecar_path.read_text(encoding="utf-8"))
    groups = expected_hooks["hooks"]["PreToolUse"]
    handlers = [handler for group in groups for handler in group["hooks"]]
    assert {"type": "command", "command": command, "timeout": 10} in handlers
    assert {"type": "command", "command": "echo root"} in handlers
    assert groups[:2] == [user_group, manual_untyped]
    assert len(groups) == 4 + int(with_native_group)
    assert {entry["_apm_source"] for entry in expected_sidecar["PreToolUse"]} == {
        f"{_OWNER}/flat-kit",
        "_local/codex-consumer",
    }
    assert all(
        entry["hooks"] not in (user_group["hooks"], manual_untyped["hooks"])
        for entry in expected_sidecar["PreToolUse"]
    )

    def write_legacy_output() -> None:
        """Recreate the previous renderer's untyped output and a renamed root source."""
        legacy_hooks = json.loads(hooks_path.read_text(encoding="utf-8"))
        legacy_sidecar = json.loads(sidecar_path.read_text(encoding="utf-8"))
        for entries in (legacy_hooks["hooks"]["PreToolUse"], legacy_sidecar["PreToolUse"]):
            for index, entry in enumerate(entries):
                handler = entry["hooks"][0]
                if handler.get("command") not in owned_commands:
                    continue
                handler.pop("type")
                if legacy_shape == "flat":
                    group = {key: value for key, value in entry.items() if key != "hooks"}
                    entries[index] = entry = {**handler, **group}
                if entry.get("_apm_source") == "_local/codex-consumer":
                    entry["_apm_source"] = "old-checkout-name"
        hooks_path.write_text(json.dumps(legacy_hooks), encoding="ascii")
        sidecar_path.write_text(json.dumps(legacy_sidecar), encoding="ascii")

    def assert_converged() -> None:
        assert json.loads(hooks_path.read_text(encoding="utf-8")) == expected_hooks
        assert json.loads(sidecar_path.read_text(encoding="utf-8")) == expected_sidecar
        assert sentinel.read_bytes() == b'{"hooks": {}, "user": "unchanged"}\n'
        assert not (consumer.root / "hook-executed").exists()
        assert_unchanged(authored, ArtifactSnapshot.capture(consumer.root / ".apm"))

    write_legacy_output()
    baseline = None
    for cycle in range(2):
        _run_success(
            scenario,
            consumer,
            (*_INSTALL_ARGS, "--target", "codex"),
            environment=source.environment,
            scenario_id=f"codex-untyped-reinstall-{cycle}",
        )
        assert_converged()
        snapshot = LifecycleStateSnapshot.capture(consumer.root, targets=("codex",))
        if baseline is not None:
            _assert_same_state(baseline, snapshot)
        baseline = snapshot

    commit_b = _publish_revision(scenario, source, "b")
    write_legacy_output()
    _run_success(
        scenario,
        consumer,
        ("update", "--yes", "--parallel-downloads", "0"),
        environment=source.environment,
        scenario_id="codex-untyped-update",
    )
    assert commit_b.sha in (consumer.root / "apm.lock.yaml").read_text(encoding="utf-8")
    assert_converged()


@pytest.mark.parametrize("alias", [".safe", "safe.", "foo..bar", "my-skill.v2"])
def test_required_reinstall_is_byte_idempotent_across_durable_state(
    tmp_path: Path,
    apm_binary_path: Path,
    alias: str,
) -> None:
    scenario = _new_scenario(tmp_path / "reinstall-idempotency", apm_binary_path)
    source = _publish(
        scenario,
        "stable-kit",
        skill="stable",
        instruction="stable",
    )
    consumer = scenario.consumers.create(
        "stable-consumer",
        version="9.0.0",
        dependencies=({**source.dependency, "alias": alias},),
        targets=("copilot",),
    )

    _run_success(
        scenario,
        consumer,
        _INSTALL_ARGS,
        environment=source.environment,
        scenario_id="reinstall-idempotency-install-first",
    )
    _run_success(
        scenario,
        consumer,
        ("compile", "--target", "copilot", "--force-instructions"),
        environment=source.environment,
        scenario_id="reinstall-idempotency-compile-first",
    )
    before = LifecycleStateSnapshot.capture(consumer.root, targets=("copilot",))
    before_artifacts = ArtifactSnapshot.capture(consumer.root)

    _run_success(
        scenario,
        consumer,
        _INSTALL_ARGS,
        environment=source.environment,
        scenario_id="reinstall-idempotency-install-second",
    )
    _run_success(
        scenario,
        consumer,
        ("compile", "--target", "copilot", "--force-instructions"),
        environment=source.environment,
        scenario_id="reinstall-idempotency-compile-second",
    )
    after = LifecycleStateSnapshot.capture(consumer.root, targets=("copilot",))
    after_artifacts = ArtifactSnapshot.capture(consumer.root)
    _, audit = _audit(
        scenario,
        consumer,
        environment=source.environment,
        scenario_id="reinstall-idempotency-audit",
    )

    _assert_same_state(before, after)
    assert_unchanged(before_artifacts, after_artifacts)
    assert after.file(".github/instructions/stable.instructions.md").kind == "file"
    assert audit["passed"] is True
    locked = LockFile.read(consumer.root / "apm.lock.yaml")
    assert locked is not None
    assert len(locked.dependencies) == 1
    dependency = next(iter(locked.dependencies.values()))
    installed = consumer.root / "apm_modules" / alias
    assert dependency.name == source.package.name
    assert dependency.version == load_yaml(source.package.manifest_path)["version"]
    assert dependency.name != consumer.name
    assert dependency.content_hash == compute_package_hash(installed)
    assert not (consumer.root / "apm_modules" / _OWNER).exists()

    for rejected in (".", ".."):
        manifest = load_yaml(consumer.manifest_path)
        manifest["dependencies"]["apm"][0]["alias"] = rejected
        dump_yaml(manifest, consumer.manifest_path)
        before_rejection = ArtifactSnapshot.capture(consumer.root)
        result = scenario.runner.run(
            _INSTALL_ARGS,
            cwd=consumer.root,
            env=source.environment,
            scenario_id=f"reinstall-reject-alias-{len(rejected)}",
        )
        assert result.returncode != 0, _result_evidence(result)
        assert "reserved directory names" in result.stdout + result.stderr
        assert_unchanged(before_rejection, ArtifactSnapshot.capture(consumer.root))


@pytest.mark.parametrize("carried_cache", ["intact", "edited"])
def test_required_partial_install_promotes_carried_rows_only_from_verified_bytes(
    tmp_path: Path,
    apm_binary_path: Path,
    carried_cache: str,
) -> None:
    """Hash framing hardening: a partial install re-hashes untouched rows from verified bytes."""
    scenario = _new_scenario(tmp_path / f"partial-promotion-{carried_cache}", apm_binary_path)
    # A package named on the command line is validated before install. On
    # github.com that is a REST probe, which never sees the fixture's Git URL
    # rewrite; a generic Git host is probed with git ls-remote, which does.
    published = {}
    for name in ("framing-first", "framing-second"):
        package = scenario.sources.create(name)
        scenario.sources.add_skill(package, name, _skill(name))
        repository = scenario.repositories.create(name, source_tree=package.root)
        commit = scenario.repositories.commit(repository, message=f"seed {name}")
        remote_url = f"https://git.fixture.invalid/{_OWNER}/{name}"
        published[name] = (
            repository,
            remote_url,
            {"git": remote_url, "ref": commit.sha, "alias": name},
        )
    environment = scenario.repositories.url_rewrite_subprocess_env_many(
        tuple((repository, url) for repository, url, _ in published.values())
    )
    consumer = scenario.consumers.create(
        "partial-promotion-consumer",
        dependencies=tuple(dependency for _, _, dependency in published.values()),
        targets=("claude",),
    )
    _run_success(
        scenario, consumer, _INSTALL_ARGS, environment=environment, scenario_id="partial-seed"
    )
    lock_path = consumer.root / "apm.lock.yaml"
    lock_document = load_yaml(lock_path)
    assert lock_document["lockfile_version"] == "4"
    caches = {
        name: consumer.root / "apm_modules" / name for name in ("framing-first", "framing-second")
    }
    lock_document["lockfile_version"] = "1"
    for row in lock_document["dependencies"]:
        row["content_hash"] = compute_package_hash(caches[row["alias"]], framed=False)
    dump_yaml(lock_document, lock_path)
    carried_skill = next(caches["framing-second"].rglob("SKILL.md"))
    if carried_cache == "edited":
        carried_skill.write_text("edited after install\n", encoding="utf-8")
    before = lock_path.read_bytes()

    _run_success(
        scenario,
        consumer,
        (*_INSTALL_ARGS, published["framing-first"][1]),
        environment=environment,
        scenario_id=f"partial-install-{carried_cache}",
    )

    if carried_cache == "edited":
        assert lock_path.read_bytes() == before
        return
    rows = {row["alias"]: row for row in load_yaml(lock_path)["dependencies"]}
    assert load_yaml(lock_path)["lockfile_version"] == "4"
    assert rows["framing-second"]["content_hash"] == compute_package_hash(caches["framing-second"])
    assert rows["framing-first"]["content_hash"] == compute_package_hash(caches["framing-first"])


def test_required_legacy_content_hash_upgrade_preserves_skills_and_converges(
    tmp_path: Path,
    apm_binary_path: Path,
) -> None:
    """Upgrade a receipt-less 0.28 plugin without dropping prior skill claims."""
    scenario = _new_scenario(tmp_path / "legacy-content-hash", apm_binary_path)
    source = _publish_legacy_plugin(
        scenario,
        "legacy-hash-kit",
        skill="legacy-hash",
    )
    consumer = scenario.consumers.create(
        "legacy-hash-consumer",
        dependencies=(source.dependency,),
        targets=("claude", "codex"),
    )
    capture_args = {
        "targets": ("claude", "codex"),
        "config_paths": (
            PurePosixPath(".claude/skills/legacy-hash/SKILL.md"),
            PurePosixPath(".agents/skills/legacy-hash/SKILL.md"),
        ),
    }

    _run_success(
        scenario,
        consumer,
        _INSTALL_ARGS,
        environment=source.environment,
        scenario_id="legacy-content-hash-install-current",
    )
    installed = LifecycleStateSnapshot.capture(consumer.root, **capture_args)
    lock_path = consumer.root / "apm.lock.yaml"
    lock_document = load_yaml(lock_path)
    dependencies = lock_document["dependencies"]
    assert len(dependencies) == 1
    locked_dependency = dependencies[0]
    current_content_hash = locked_dependency["content_hash"]
    prior_source_identity = {
        key: locked_dependency.get(key)
        for key in ("repo_url", "materialization_repo_url", "resolved_commit", "resolved_ref")
    }
    prior_deployed_files = list(locked_dependency["deployed_files"])
    prior_deployed_hashes = dict(locked_dependency["deployed_file_hashes"])

    assert source.dependency["alias"] == source.package.name
    cached_package = consumer.root / "apm_modules" / source.package.name
    receipt = cached_package / ".apm" / ".plugin-skill-sources.json"
    assert receipt.is_file()
    receipt.unlink()
    # APM 0.28 wrote lockfile version 1 with the legacy tree stream and no
    # parser-owned receipt, so hashing this receipt-less cache is its exact hash.
    legacy_content_hash = compute_package_hash(cached_package, framed=False)
    assert legacy_content_hash != current_content_hash
    assert lock_document["lockfile_version"] == "4"
    lock_document["lockfile_version"] = "1"
    lock_document["apm_version"] = "0.28.0"
    locked_dependency["content_hash"] = legacy_content_hash
    locked_dependency["package_type"] = "marketplace_plugin"
    dump_yaml(lock_document, lock_path)

    legacy = LifecycleStateSnapshot.capture(consumer.root, **capture_args)
    assert legacy.file(".claude/skills/legacy-hash/SKILL.md").kind == "file"
    assert legacy.file(".agents/skills/legacy-hash/SKILL.md").kind == "file"
    assert legacy.deployment_records == installed.deployment_records
    _, legacy_dependency = _single_locked_dependency(consumer.root)
    assert legacy_dependency.content_hash == legacy_content_hash
    assert legacy_dependency.deployed_files == prior_deployed_files
    assert legacy_dependency.deployed_file_hashes == prior_deployed_hashes
    assert {
        key: getattr(legacy_dependency, key)
        for key in ("repo_url", "materialization_repo_url", "resolved_commit", "resolved_ref")
    } == prior_source_identity

    _run_success(
        scenario,
        consumer,
        _INSTALL_ARGS,
        environment=source.environment,
        scenario_id="legacy-content-hash-upgrade",
    )
    upgraded = LifecycleStateSnapshot.capture(consumer.root, **capture_args)
    _, upgraded_dependency = _single_locked_dependency(consumer.root)

    assert (
        upgraded.file(".claude/skills/legacy-hash/SKILL.md").content
        == installed.file(".claude/skills/legacy-hash/SKILL.md").content
    )
    assert (
        upgraded.file(".agents/skills/legacy-hash/SKILL.md").content
        == installed.file(".agents/skills/legacy-hash/SKILL.md").content
    )
    assert upgraded_dependency.content_hash == current_content_hash
    assert load_yaml(lock_path)["lockfile_version"] == "4"
    assert upgraded_dependency.package_type == "marketplace_plugin"
    assert upgraded_dependency.deployed_files == prior_deployed_files
    assert upgraded_dependency.deployed_file_hashes == prior_deployed_hashes
    assert upgraded.deployment_records == legacy.deployment_records
    assert {
        key: getattr(upgraded_dependency, key)
        for key in ("repo_url", "materialization_repo_url", "resolved_commit", "resolved_ref")
    } == prior_source_identity

    _run_success(
        scenario,
        consumer,
        _INSTALL_ARGS,
        environment=source.environment,
        scenario_id="legacy-content-hash-convergence",
    )
    converged = LifecycleStateSnapshot.capture(consumer.root, **capture_args)

    _assert_same_state(upgraded, converged)


@pytest.mark.lifecycle_merge_group
def test_required_parallel_fresh_fetch_bypasses_legacy_cache_upgrade(
    tmp_path: Path,
    apm_binary_path: Path,
) -> None:
    """Fresh parallel downloads never enter the cached 0.28 compatibility path."""
    scenario = _new_scenario(tmp_path / "parallel-fresh-plugin", apm_binary_path)
    source = _publish_legacy_plugin(
        scenario,
        "parallel-fresh-plugin-kit",
        skill="parallel-fresh",
    )
    branch_dependency = dict(source.dependency)
    branch_dependency["ref"] = "main"
    consumer = scenario.consumers.create(
        "parallel-fresh-plugin-consumer",
        dependencies=(branch_dependency,),
        targets=("claude", "codex"),
    )
    _run_success(
        scenario,
        consumer,
        _INSTALL_ARGS,
        environment=source.environment,
        scenario_id="parallel-fresh-plugin-establish",
    )

    assert source.dependency["alias"] == source.package.name
    cached_package = consumer.root / "apm_modules" / source.package.name
    lock_path = consumer.root / "apm.lock.yaml"
    lock_document = load_yaml(lock_path)
    locked_dependency = lock_document["dependencies"][0]
    receipt = cached_package / ".apm" / ".plugin-skill-sources.json"
    assert receipt.is_file()
    receipt.unlink()
    legacy_content_hash = compute_package_hash(cached_package)
    lock_document["apm_version"] = "0.28.0"
    locked_dependency["package_type"] = "marketplace_plugin"
    locked_dependency["content_hash"] = legacy_content_hash
    dump_yaml(lock_document, lock_path)
    shutil.rmtree(cached_package)

    _run_success(
        scenario,
        consumer,
        _PARALLEL_INSTALL_ARGS,
        environment=source.environment,
        scenario_id="parallel-fresh-plugin-redownload",
    )
    refreshed = LifecycleStateSnapshot.capture(consumer.root, targets=("claude", "codex"))
    _, refreshed_dependency = _single_locked_dependency(consumer.root)
    assert refreshed.file(".claude/skills/parallel-fresh/SKILL.md").kind == "file"
    assert refreshed.file(".agents/skills/parallel-fresh/SKILL.md").kind == "file"
    assert refreshed_dependency.package_type == "marketplace_plugin"
    assert refreshed_dependency.resolved_commit == source.commit.sha

    _run_success(
        scenario,
        consumer,
        _PARALLEL_INSTALL_ARGS,
        environment=source.environment,
        scenario_id="parallel-fresh-plugin-convergence",
    )
    converged = LifecycleStateSnapshot.capture(consumer.root, targets=("claude", "codex"))
    _assert_same_state(refreshed, converged)


@pytest.mark.parametrize(
    ("invalid_cache", "replace_ref"),
    [
        *(
            pytest.param(invalid_cache, False, id=invalid_cache)
            for invalid_cache in (
                "plugin-path",
                "missing-hash",
                "missing-apm-yml",
                "missing-apm-dir",
                "apm-yml-symlink",
                "apm-dir-symlink",
                "package-root-symlink",
            )
        ),
        pytest.param("missing-apm-yml", True, id="replacement-missing-apm-yml"),
        pytest.param("missing-apm-dir", True, id="replacement-missing-apm-dir"),
    ],
)
@pytest.mark.lifecycle_merge_group
def test_required_invalid_receiptless_legacy_cache_fails_with_recovery(
    tmp_path: Path,
    apm_binary_path: Path,
    invalid_cache: str,
    replace_ref: bool,
) -> None:
    """Reject invalid reused caches, but permit a requested replacement fetch."""
    scenario = _new_scenario(
        tmp_path / f"invalid-legacy-cache-{invalid_cache}",
        apm_binary_path,
    )
    source = _publish_legacy_plugin(
        scenario,
        "invalid-legacy-plugin-kit",
        skill="legacy-skill",
    )
    consumer = scenario.consumers.create(
        "invalid-legacy-plugin-consumer",
        dependencies=(source.dependency,),
        targets=("claude", "codex"),
    )
    _run_success(
        scenario,
        consumer,
        _INSTALL_ARGS,
        environment=source.environment,
        scenario_id="invalid-legacy-plugin-establish",
    )

    assert source.dependency["alias"] == source.package.name
    cached_package = consumer.root / "apm_modules" / source.package.name
    receipt = cached_package / ".apm" / ".plugin-skill-sources.json"
    assert receipt.is_file()
    receipt.unlink()
    lock_path = consumer.root / "apm.lock.yaml"
    lock_document = load_yaml(lock_path)
    locked_dependency = lock_document["dependencies"][0]
    lock_document["apm_version"] = "0.28.0"
    locked_dependency["package_type"] = "marketplace_plugin"

    external_root: Path | None = None
    if invalid_cache == "plugin-path":
        external_root = cached_package.parent / "outside"
        external_root.mkdir()
        (external_root / "sentinel.txt").write_text("outside cache\n", encoding="ascii")
        (cached_package / "plugin.json").write_text(
            json.dumps({"name": source.package.name, "skills": ["../outside/"]}),
            encoding="ascii",
        )
    elif invalid_cache == "missing-apm-yml":
        (cached_package / "apm.yml").unlink()
    elif invalid_cache == "missing-apm-dir":
        shutil.rmtree(cached_package / ".apm")
    elif invalid_cache == "apm-yml-symlink":
        external_root = tmp_path / "external-apm-yml"
        external_root.mkdir()
        external_apm_yml = external_root / "apm.yml"
        (cached_package / "apm.yml").rename(external_apm_yml)
        try:
            (cached_package / "apm.yml").symlink_to(external_apm_yml)
        except OSError:
            pytest.skip("Symlinks not supported on this platform")
    elif invalid_cache == "apm-dir-symlink":
        external_root = tmp_path / "external-apm-dir"
        external_root.mkdir()
        external_apm_dir = external_root / ".apm"
        (cached_package / ".apm").rename(external_apm_dir)
        (external_apm_dir / "sentinel.txt").write_text("outside cache\n", encoding="ascii")
        try:
            (cached_package / ".apm").symlink_to(
                external_apm_dir,
                target_is_directory=True,
            )
        except OSError:
            pytest.skip("Symlinks not supported on this platform")
    elif invalid_cache == "package-root-symlink":
        external_root = tmp_path / "external-package"
        cached_package.rename(external_root)
        try:
            cached_package.symlink_to(external_root, target_is_directory=True)
        except OSError:
            pytest.skip("Symlinks not supported on this platform")

    if invalid_cache == "missing-hash":
        locked_dependency.pop("content_hash", None)
    elif invalid_cache == "package-root-symlink":
        locked_dependency["content_hash"] = compute_package_hash(external_root)
    else:
        locked_dependency["content_hash"] = compute_package_hash(cached_package)
    dump_yaml(lock_document, lock_path)
    if replace_ref:
        scenario.repositories.tag(source.repository, "replacement-ref", source.commit)
        manifest = load_yaml(consumer.manifest_path)
        manifest["dependencies"]["apm"][0]["ref"] = "replacement-ref"
        dump_yaml(manifest, consumer.manifest_path)

    before_state = LifecycleStateSnapshot.capture(consumer.root, targets=("claude", "codex"))
    before_artifacts = ArtifactSnapshotSet.capture({"project": consumer.root})
    before_cache = ArtifactSnapshot.capture(cached_package)
    before_external = ArtifactSnapshot.capture(external_root) if external_root is not None else None
    package_link_target = (
        cached_package.readlink() if invalid_cache == "package-root-symlink" else None
    )

    result = scenario.runner.run(
        _INSTALL_ARGS,
        scenario_id=f"invalid-legacy-plugin-{invalid_cache}",
        cwd=consumer.root,
        env=source.environment,
    )
    output = " ".join((result.stdout + result.stderr).split())

    if replace_ref:
        assert result.returncode == 0, _result_evidence(result)
        assert receipt.is_file()
        _, replaced = _single_locked_dependency(consumer.root)
        assert replaced.resolved_commit == source.commit.sha
        assert replaced.content_hash == compute_package_hash(cached_package)
        assert (cached_package / "apm.yml").is_file()
        for target in (".claude", ".agents"):
            deployed = consumer.root / target / "skills" / "legacy-skill" / "SKILL.md"
            assert deployed.read_text(encoding="utf-8") == _skill("legacy-skill")
        return

    assert result.returncode != 0, _result_evidence(result)
    compact_output = "".join(output.split())
    assert source.package.name in compact_output, _result_evidence(result)
    assert str(cached_package) in compact_output
    if invalid_cache == "package-root-symlink":
        assert "unsafe destination" in output
        assert "without removing its target" in output
        assert DEPENDENCY_ALIAS_INVALID.bind(fix="").option() in output
        assert "apm deps clean --yes" not in output
    elif invalid_cache == "plugin-path":
        assert "is invalid" in output
    elif invalid_cache == "missing-hash":
        assert "no content hash" in output
    elif invalid_cache == "missing-apm-yml":
        assert "required apm.yml is missing" in output
    elif invalid_cache == "missing-apm-dir":
        assert "required .apm directory is missing" in output
    else:
        assert "cache metadata contains a symlink" in output
    if invalid_cache != "package-root-symlink":
        assert "apm deps clean --yes" in output

    if package_link_target is not None:
        assert cached_package.is_symlink()
        assert cached_package.readlink() == package_link_target
    assert_unchanged(before_cache, ArtifactSnapshot.capture(cached_package))
    assert_snapshot_changes_within(
        before_artifacts,
        ArtifactSnapshotSet.capture({"project": consumer.root}),
        exact_paths={},
        tree_prefixes={"project": {cached_package.relative_to(consumer.root).as_posix()}},
    )
    if before_external is not None and external_root is not None:
        assert_unchanged(before_external, ArtifactSnapshot.capture(external_root))
    after_state = LifecycleStateSnapshot.capture(consumer.root, targets=("claude", "codex"))
    _assert_same_state(before_state, after_state)

    # Follow targeted-cache-removal guidance without following a bad root link.
    if package_link_target is not None:
        cached_package.unlink()
    elif cached_package.exists():
        shutil.rmtree(cached_package)
    _run_success(
        scenario,
        consumer,
        (*_INSTALL_ARGS, "--update"),
        environment=source.environment,
        scenario_id=f"invalid-legacy-plugin-{invalid_cache}-recovery",
    )
    assert receipt.is_file()
    assert (consumer.root / ".claude/skills/legacy-skill/SKILL.md").read_text(
        encoding="ascii"
    ) == _skill("legacy-skill")
    if before_external is not None and external_root is not None:
        assert_unchanged(before_external, ArtifactSnapshot.capture(external_root))
    _, recovered_audit = _audit(
        scenario,
        consumer,
        environment=source.environment,
        scenario_id=f"invalid-legacy-plugin-{invalid_cache}-recovered-audit",
    )
    assert recovered_audit["passed"] is True


def test_required_skill_support_files_with_consecutive_dots_deploy_and_uninstall(
    tmp_path: Path,
    apm_binary_path: Path,
) -> None:
    """A skill file named like Astro's ``[...slug].astro`` deploys, converges and is removed."""
    support_name = "template/src/pages/[...slug].astro"
    support_bytes = b"---\nconst { slug } = Astro.params;\n---\n<h1>{slug}</h1>\n"
    scenario = _new_scenario(tmp_path / "dotted-skill-file", apm_binary_path)
    source = _publish(
        scenario,
        "astro-kit",
        skill="astro",
        skill_files={support_name: support_bytes},
    )
    consumer = scenario.consumers.create(
        "astro-consumer",
        dependencies=(source.dependency,),
        targets=("copilot",),
    )
    profile = KNOWN_TARGETS["copilot"]
    mapping = profile.primitives["skills"]
    skill_dir = PurePosixPath(mapping.deploy_root or profile.root_dir) / mapping.subdir / "astro"
    deployed = (skill_dir / support_name).as_posix()

    _run_success(
        scenario,
        consumer,
        _INSTALL_ARGS,
        environment=source.environment,
        scenario_id="dotted-skill-file-install-first",
    )
    first = LifecycleStateSnapshot.capture(consumer.root, targets=("copilot",))
    first_artifacts = ArtifactSnapshot.capture(consumer.root)

    assert (consumer.root / deployed).read_bytes() == support_bytes
    _, locked = _single_locked_dependency(consumer.root)
    assert deployed in locked.deployed_files
    assert deployed in _deployment_paths(first)

    _run_success(
        scenario,
        consumer,
        _INSTALL_ARGS,
        environment=source.environment,
        scenario_id="dotted-skill-file-install-second",
    )
    _assert_same_state(first, LifecycleStateSnapshot.capture(consumer.root, targets=("copilot",)))
    assert_unchanged(first_artifacts, ArtifactSnapshot.capture(consumer.root))

    _run_success(
        scenario,
        consumer,
        ("uninstall", f"{_OWNER}/astro-kit"),
        environment=scenario.environment,
        scenario_id="dotted-skill-file-uninstall",
    )
    after_uninstall = LifecycleStateSnapshot.capture(consumer.root, targets=("copilot",))

    assert not (consumer.root / deployed).exists()
    assert not (consumer.root / skill_dir).exists()
    assert is_empty_lock_text(after_uninstall.lockfile_bytes)
    assert not after_uninstall.deployment_records


def test_required_dependency_prune_then_uninstall_cascades_owned_state(
    tmp_path: Path,
    apm_binary_path: Path,
) -> None:
    scenario = _new_scenario(tmp_path / "dependency-cascade", apm_binary_path)
    alpha = _publish(
        scenario,
        "alpha-kit",
        skill="alpha",
        instruction="alpha",
        hook_command="echo alpha",
    )
    beta = _publish(
        scenario,
        "beta-kit",
        skill="beta",
        instruction="beta",
        hook_command="echo beta",
    )
    consumer = scenario.consumers.create(
        "cascade-consumer",
        dependencies=(alpha.dependency,),
        targets=("claude",),
    )

    _run_success(
        scenario,
        consumer,
        _INSTALL_ARGS,
        environment=alpha.environment,
        scenario_id="dependency-cascade-install-alpha",
    )
    scenario.consumers.replace_apm_dependencies(
        consumer,
        (alpha.dependency, beta.dependency),
    )
    _run_success(
        scenario,
        consumer,
        _INSTALL_ARGS,
        environment=beta.environment,
        scenario_id="dependency-cascade-install-beta",
    )

    settings = consumer.root / ".claude" / "settings.json"
    assert scenario.consumers.remove_apm_dependency(consumer, beta.dependency)
    _run_success(
        scenario,
        consumer,
        ("prune",),
        environment=scenario.environment,
        scenario_id="dependency-cascade-prune-beta",
    )
    _, prune_audit = _audit(
        scenario,
        consumer,
        environment=scenario.environment,
        scenario_id="dependency-cascade-audit-alpha",
    )
    after_prune = LifecycleStateSnapshot.capture(consumer.root, targets=("claude",))

    assert alpha.dependency["alias"] == "alpha-kit"
    assert beta.dependency["alias"] == "beta-kit"
    assert not (consumer.root / "apm_modules" / "beta-kit").exists()
    assert (consumer.root / "apm_modules" / "alpha-kit").is_dir()
    _, remaining = _single_locked_dependency(consumer.root)
    assert remaining.alias == "alpha-kit"
    assert LockedDependency.from_dict(remaining.to_dict()).to_dependency_ref().alias == "alpha-kit"
    assert "echo beta" not in _hook_commands(settings)
    assert _hook_commands(settings) == ["echo alpha"]
    assert not any(
        "beta-kit" in owner for record in after_prune.deployment_records for owner in record.owners
    )
    assert prune_audit["passed"] is True

    _run_success(
        scenario,
        consumer,
        ("uninstall", f"{_OWNER}/alpha-kit"),
        environment=scenario.environment,
        scenario_id="dependency-cascade-uninstall-alpha",
    )
    _, uninstall_audit = _audit(
        scenario,
        consumer,
        environment=scenario.environment,
        scenario_id="dependency-cascade-audit-empty",
    )
    after_uninstall = LifecycleStateSnapshot.capture(consumer.root, targets=("claude",))
    manifest = load_yaml(consumer.manifest_path)

    assert not manifest.get("dependencies", {}).get("apm")
    assert is_empty_lock_text(after_uninstall.lockfile_bytes)
    assert not after_uninstall.deployment_records
    assert _hook_commands(settings) == []
    assert uninstall_audit["passed"] is True


@pytest.mark.parametrize("first_parent", ["root-a", "root-b"])
def test_required_diamond_uninstall_preserves_shared_instructions_until_last_parent(
    tmp_path: Path,
    apm_binary_path: Path,
    first_parent: str,
) -> None:
    """Guard #2852's already-correct survivor rebuild across sequential uninstalls."""
    scenario = _new_scenario(tmp_path / "diamond-uninstall", apm_binary_path)
    shared = scenario.consumers.create("shared")
    source_instruction = scenario.consumers.add_instruction(
        shared, "shared", _instruction("shared")
    )
    parents = [
        scenario.consumers.create(name, dependencies=({"path": "../shared"},))
        for name in ("root-a", "root-b")
    ]
    consumer = scenario.consumers.create(
        "diamond-consumer",
        dependencies=tuple({"path": f"../{parent.name}"} for parent in parents),
        targets=("copilot",),
    )
    deployed_instruction = ".github/instructions/shared.instructions.md"
    user_note = consumer.root / ".github" / "instructions" / "user-notes.txt"
    user_note.parent.mkdir(parents=True)
    user_note.write_bytes(b"Keep this user-authored note.\n")
    capture_args = {
        "targets": ("copilot",),
        "config_paths": (PurePosixPath(deployed_instruction),),
    }
    roots = {
        "project": consumer.root,
        "user": scenario.isolated.home,
        "shared-source": shared.root,
        **{parent.name: parent.root for parent in parents},
    }
    _run_success(
        scenario,
        consumer,
        (*_INSTALL_ARGS, "--target", "copilot"),
        environment=scenario.environment,
        scenario_id="diamond-install",
    )
    assert user_note.read_bytes() == b"Keep this user-authored note.\n"
    installed = LifecycleStateSnapshot.capture(consumer.root, **capture_args)
    assert installed.file(deployed_instruction).content == source_instruction.read_bytes()
    assert installed.lockfile_bytes is not None
    lock = LockFile.from_yaml(installed.lockfile_bytes.decode("utf-8"))
    dependencies = {dep.repo_url: dep for dep in lock.get_package_dependencies()}
    assert set(dependencies) == {"_local/root-a", "_local/root-b", "_local/shared"}
    # Empty parent deployment claims are the legacy-cleanup trigger in #2852.
    assert dependencies["_local/root-a"].deployed_files == []
    assert dependencies["_local/root-b"].deployed_files == []
    shared_record = next(
        record
        for record in installed.deployment_records
        if record.locator.value == deployed_instruction
    )
    # No repository; work/ is below / and HOME's ancestors: the owner is ../ (#5418).
    shared_root, consumer_root = shared.root.resolve(), consumer.root.resolve()
    shared_owner = f"local:{Path(os.path.relpath(shared_root, consumer_root)).as_posix()}"
    assert shared_record.owners == (shared_owner,)
    assert shared_record.active_owner == shared_owner
    assert deployed_instruction in dependencies["_local/shared"].deployed_files
    modules = consumer.root / "apm_modules"
    installed_sources = {
        name: dep.to_dependency_ref().get_install_path(modules)
        for name, dep in dependencies.items()
    }
    source_snapshots = {
        name: ArtifactSnapshot.capture(path) for name, path in installed_sources.items()
    }
    for path in installed_sources.values():
        assert (path / "apm.yml").is_file()

    last_parent = "root-b" if first_parent == "root-a" else "root-a"
    for index, parent_name in enumerate((first_parent, last_parent)):
        before = ArtifactSnapshotSet.capture(roots)
        _run_success(
            scenario,
            consumer,
            ("uninstall", f"../{parent_name}"),
            environment=scenario.environment,
            scenario_id=f"diamond-uninstall-{parent_name}",
        )
        after = LifecycleStateSnapshot.capture(consumer.root, **capture_args)
        assert_snapshot_changes_within(
            before,
            ArtifactSnapshotSet.capture(roots),
            exact_paths={
                "project": {
                    "apm.yml",
                    "apm.lock.yaml",
                    ".github",
                    ".github/instructions",
                    deployed_instruction,
                }
            },
            # The survivor rebuild rewrites the shared instruction, so its local
            # deployment receipt is updated in the existing store (#3701).
            tree_prefixes={"project": {"apm_modules"}, "user": {".apm/deployment-receipts"}},
        )
        assert not installed_sources[f"_local/{parent_name}"].exists()
        manifest_dependencies = (
            load_yaml(consumer.manifest_path).get("dependencies", {}).get("apm", [])
        )
        if index == 0:
            assert manifest_dependencies == [{"path": f"../{last_parent}"}]
            assert after.file(deployed_instruction) == installed.file(deployed_instruction)
            assert after.deployment_records == installed.deployment_records
            assert after.lockfile_bytes is not None
            survivor_lock = LockFile.from_yaml(after.lockfile_bytes.decode("utf-8"))
            survivors = {dep.repo_url: dep for dep in survivor_lock.get_package_dependencies()}
            assert set(survivors) == {f"_local/{last_parent}", "_local/shared"}
            shared_survivor = survivors["_local/shared"]
            assert shared_survivor.resolved_by == f"_local/{last_parent}"
            assert shared_survivor.deployed_files == dependencies["_local/shared"].deployed_files
            assert (
                shared_survivor.deployed_file_hashes
                == dependencies["_local/shared"].deployed_file_hashes
            )
            for name in survivors:
                assert_unchanged(
                    source_snapshots[name], ArtifactSnapshot.capture(installed_sources[name])
                )
        else:
            assert manifest_dependencies == []
            assert after.file(deployed_instruction).kind == "missing"
            assert is_empty_lock_text(after.lockfile_bytes)
            assert after.deployment_records == ()
            assert not list(modules.glob("**/apm.yml"))


def test_required_tamper_is_detected_and_repair_restores_last_good_state(
    tmp_path: Path,
    apm_binary_path: Path,
) -> None:
    scenario = _new_scenario(tmp_path / "tamper-repair", apm_binary_path)
    source = _publish(
        scenario,
        "repair-kit",
        skill="repair",
        instruction="repair",
    )
    consumer = scenario.consumers.create(
        "repair-consumer",
        dependencies=(source.dependency,),
        targets=("copilot",),
    )

    _run_success(
        scenario,
        consumer,
        _INSTALL_ARGS,
        environment=source.environment,
        scenario_id="tamper-repair-install",
    )
    _run_success(
        scenario,
        consumer,
        ("compile", "--target", "copilot", "--force-instructions"),
        environment=source.environment,
        scenario_id="tamper-repair-compile",
    )
    last_good = LifecycleStateSnapshot.capture(consumer.root, targets=("copilot",))
    lock_path = consumer.root / "apm.lock.yaml"
    lock_bytes = lock_path.read_bytes()
    lock = load_yaml(lock_path)
    assert lock["deployments"]
    lock["deployments"][0]["owners"] = ["mutation-owner"]
    lock["deployments"][0]["active_owner"] = "mutation-owner"
    dump_yaml(lock, lock_path)
    mutated = LifecycleStateSnapshot.capture(consumer.root, targets=("copilot",))
    with pytest.raises(AssertionError, match="deployment records diverged"):
        _assert_same_state(last_good, mutated)
    lock_path.write_bytes(lock_bytes)

    deployed_instruction = consumer.root / ".github" / "instructions" / "repair.instructions.md"
    deployed_instruction.write_text("# tampered\n", encoding="utf-8")
    _, failed_audit = _audit(
        scenario,
        consumer,
        environment=source.environment,
        expected_returncode=1,
        scenario_id="tamper-repair-audit-failed",
    )
    failed_checks = {check["name"] for check in failed_audit["checks"] if not check["passed"]}
    assert failed_checks == {"content-integrity", "drift"}
    assert any(
        ".github/instructions/repair.instructions.md" in detail
        for check in failed_audit["checks"]
        if not check["passed"]
        for detail in check.get("details", [])
    )

    # The tampered file has no deployment evidence (#4360): install keeps it
    # and exits 1; the printed remedy (move it aside, then install) restores it.
    _run_refused(
        scenario,
        consumer,
        deployed_instruction,
        "tamper-repair-reinstall-refused",
        environment=source.environment,
    )
    deployed_instruction.unlink()
    _run_success(
        scenario,
        consumer,
        _INSTALL_ARGS,
        environment=source.environment,
        scenario_id="tamper-repair-reinstall",
    )
    _, clean_audit = _audit(
        scenario,
        consumer,
        environment=source.environment,
        scenario_id="tamper-repair-audit-clean",
    )
    repaired = LifecycleStateSnapshot.capture(consumer.root, targets=("copilot",))

    _assert_same_state(last_good, repaired)
    assert clean_audit["passed"] is True


def test_required_global_lock_ignores_inactive_experimental_resolver(
    tmp_path: Path,
    apm_binary_path: Path,
) -> None:
    """Global lockfile generation must not run inactive experimental resolvers."""
    scenario = _new_scenario(tmp_path / "global-inactive-resolver", apm_binary_path)
    source = _publish(scenario, "inactive-resolver-kit", skill="inactive-resolver")
    cwd = scenario.isolated.work_root
    cloud_storage = scenario.isolated.home / "Library" / "CloudStorage"
    cowork_mounts = (
        cloud_storage / "OneDrive-Org",
        cloud_storage / "OneDrive-SharedLibraries-Team",
    )
    for mount in cowork_mounts:
        mount.mkdir(parents=True)
    targets = ("copilot", "claude", "codex")
    scenario.isolated.config_root.mkdir(parents=True, exist_ok=True)
    dump_yaml(
        {
            "name": "global-inactive-resolver-consumer",
            "version": "0.1.0",
            "dependencies": {"apm": [source.dependency]},
            "targets": list(targets),
        },
        scenario.isolated.config_root / "apm.yml",
    )

    install = scenario.runner.run(
        (
            "install",
            "--global",
            "--no-policy",
            "--parallel-downloads",
            "0",
        ),
        scenario_id="global-inactive-resolver-install",
        cwd=cwd,
        env=source.environment,
    )

    assert install.returncode == 0, _result_evidence(install)
    lockfile = LockFile.read(scenario.isolated.config_root / "apm.lock.yaml")
    assert lockfile is not None
    dependencies = lockfile.get_package_dependencies()
    assert len(dependencies) == 1
    deployed_files = dependencies[0].deployed_files
    assert deployed_files
    assert all(not path.startswith("cowork://") for path in deployed_files)
    copilot_skill_path = (
        scenario.isolated.home / ".agents" / "skills" / "inactive-resolver" / "SKILL.md"
    )
    claude_skill_path = (
        scenario.isolated.home / ".claude" / "skills" / "inactive-resolver" / "SKILL.md"
    )
    assert copilot_skill_path.is_file()
    assert claude_skill_path.is_file()
    for mount in cowork_mounts:
        assert not (mount / "Documents" / "Cowork" / "skills" / "inactive-resolver").exists()


def _exercise_global_revision_commands(
    scenario: _Scenario,
    source: _PublishedPackage,
    commit_a: GitCommit,
    run: Callable[..., CommandResult],
    capture: Callable[[], LifecycleStateSnapshot],
    assert_revision: Callable[[GitCommit, str], None],
    artifact_roots: Mapping[str, Path],
    compiled_path: Path,
    install_args: tuple[str, ...],
    manifest_path: Path,
    lock_path: Path,
) -> GitCommit:
    """Advance one installed workspace, retaining byte and ownership oracles."""
    installed = capture()
    assert_revision(commit_a, "a")
    before = ArtifactSnapshotSet.capture(artifact_roots)
    run(install_args, "global-reinstall-a")
    _assert_same_state(installed, capture())
    assert_snapshot_set_unchanged(before, ArtifactSnapshotSet.capture(artifact_roots))
    for args in (
        ("deps", "list", "--global"),
        ("deps", "tree", "--global"),
        ("deps", "why", source.package.name, "--global", "--json"),
        ("view", source.package.name, "--global"),
        ("info", source.package.name, "--global"),
    ):
        result = run(args, f"global-reader-{'-'.join(args[:2])}")
        assert source.package.name in result.stdout, _result_evidence(result)
        _assert_same_state(installed, capture())
        assert_snapshot_set_unchanged(before, ArtifactSnapshotSet.capture(artifact_roots))

    for args, expected_text in (
        (("deps", "info", source.package.name), source.package.name),
        (("cache", "info"), "Git repositories"),
        (("cache", "prune", "--days", "30"), "Pruned 0 SHA group(s)"),
    ):
        result = run(
            args,
            f"global-compatible-{'-'.join(args[:2])}",
            command_cwd=manifest_path.parent,
        )
        assert expected_text in result.stdout, _result_evidence(result)
        _assert_same_state(installed, capture())
        assert_snapshot_set_unchanged(before, ArtifactSnapshotSet.capture(artifact_roots))
    # targets observes project markers, not the user-scope deployment inventory.
    targets = run(("targets", "--json"), "global-compatible-targets")
    target_rows = json.loads(targets.stdout)
    assert target_rows and all(row["status"] == "inactive" for row in target_rows)
    # find is a project-relative lookup; legacy absolute global records are not supported.
    found = run(
        ("find", str(compiled_path.parent / "skills" / "global-audit" / "SKILL.md")),
        "global-find-absolute-refusal",
        command_cwd=manifest_path.parent,
        expected_returncode=1,
    )
    # apm find keeps stdout for package names; errors go to stderr (#3994).
    assert "is not tracked by any installed package" in " ".join(found.stderr.split()), (
        _result_evidence(found)
    )
    _assert_same_state(installed, capture())
    assert_snapshot_set_unchanged(before, ArtifactSnapshotSet.capture(artifact_roots))

    native_path = compiled_path.parent / "rules" / "revision.md"
    hermes_path = artifact_roots["hermes"] / "AGENTS.md"
    run(("compile", "--global"), "global-compile-a")
    assert native_path.read_text(encoding="ascii") == "# revision-a\n"
    assert not compiled_path.exists()
    assert "# revision-a" in hermes_path.read_text(encoding="ascii")
    assert_snapshot_changes_within(
        before,
        ArtifactSnapshotSet.capture(artifact_roots),
        exact_paths={"hermes": {"AGENTS.md"}},
        tree_prefixes={},
    )
    native_a = native_path.read_bytes()
    before_lock = capture()
    run(("lock", "--global", "--no-policy", "--parallel-downloads", "0"), "global-lock-a")
    assert capture().deployment_records == before_lock.deployment_records
    assert capture().files == before_lock.files
    assert_revision(commit_a, "a")
    locked_a = capture()
    export_a = run(("lock", "export", "--global"), "global-lock-export-a")
    assert json.loads(export_a.stdout)["bomFormat"] == "CycloneDX"
    assert commit_a.sha in export_a.stdout
    _assert_same_state(locked_a, capture())

    installed_a = capture()
    commit_b = _publish_revision(scenario, source, "b")
    outdated = run(
        ("outdated", "--global", "--parallel-checks", "0", "--verbose"), "global-outdated-b"
    )
    assert commit_b.sha[:7] in outdated.stdout, _result_evidence(outdated)
    _assert_same_state(installed_a, capture())
    assert_revision(commit_a, "a")
    before = ArtifactSnapshotSet.capture(artifact_roots)
    run(
        ("update", "--global", "--dry-run", "--parallel-downloads", "0"),
        "global-update-preview-b",
    )
    _assert_same_state(installed_a, capture())
    assert_snapshot_set_unchanged(before, ArtifactSnapshotSet.capture(artifact_roots))
    run((*install_args, "--frozen"), "global-frozen-replay-a")
    _assert_same_state(installed_a, capture())
    run(("update", "--global", "--yes", "--parallel-downloads", "0"), "global-update-b")
    assert_revision(commit_b, "b")
    assert capture().deployment_records != installed_a.deployment_records
    before_compile = ArtifactSnapshotSet.capture(artifact_roots)
    run(("compile", "--global"), "global-compile-b")
    assert native_path.read_text(encoding="ascii") == "# revision-b\n"
    assert native_path.read_bytes() != native_a
    assert not compiled_path.exists()
    hermes_b = hermes_path.read_text(encoding="ascii")
    assert "# revision-b" in hermes_b
    assert "# revision-a" not in hermes_b
    assert_snapshot_changes_within(
        before_compile,
        ArtifactSnapshotSet.capture(artifact_roots),
        exact_paths={"hermes": {"AGENTS.md"}},
        tree_prefixes={},
    )
    installed_b = capture()
    export_b = run(("lock", "export", "--global", "--format", "spdx"), "global-lock-export-b")
    assert json.loads(export_b.stdout)["spdxVersion"].startswith("SPDX-")
    assert commit_b.sha in export_b.stdout
    _assert_same_state(installed_b, capture())
    for args, scenario_id in (
        (("compile", "--global", "--dry-run"), "global-compile-preview-b"),
        (("compile", "--global"), "global-compile-noop-b"),
        ((*install_args, "--dry-run"), "global-install-preview-b"),
        ((*install_args, "--update"), "global-install-update-noop-b"),
        (("deps", "update", "--global", "--parallel-downloads", "0"), "global-deps-update-noop-b"),
        (
            ("lock", "--global", "--no-policy", "--parallel-downloads", "0", "--update"),
            "global-lock-update-b",
        ),
    ):
        run(args, scenario_id)
        _assert_same_state(installed_b, capture())
    run((*install_args, "--frozen"), "global-frozen-replay-b")
    _assert_same_state(installed_b, capture())

    manifest_bytes = manifest_path.read_bytes()
    manifest = load_yaml(manifest_path)
    manifest["dependencies"]["apm"][0]["ref"] = commit_a.sha
    dump_yaml(manifest, manifest_path)
    stale = capture()
    run((*install_args, "--frozen"), "global-frozen-refusal", expected_returncode=1)
    _assert_same_state(stale, capture())
    manifest_path.write_bytes(manifest_bytes)
    before = ArtifactSnapshotSet.capture(artifact_roots)
    run(install_args, "global-reinstall-b")
    _assert_same_state(installed_b, capture())
    assert_snapshot_set_unchanged(before, ArtifactSnapshotSet.capture(artifact_roots))
    _exercise_frozen_full_pin_commands(
        run,
        capture,
        assert_revision,
        manifest_path,
        lock_path,
        install_args,
        artifact_roots,
        commit_a,
        commit_b,
    )
    return commit_b


def _exercise_frozen_full_pin_commands(
    run: Callable[..., CommandResult],
    capture: Callable[[], LifecycleStateSnapshot],
    assert_revision: Callable[[GitCommit, str], None],
    manifest_path: Path,
    lock_path: Path,
    install_args: tuple[str, ...],
    artifact_roots: Mapping[str, Path],
    commit_a: GitCommit,
    commit_b: GitCommit,
) -> None:
    """Refuse a corrupt locked commit even when its declared full pin still matches."""
    original_manifest = manifest_path.read_bytes()
    manifest = load_yaml(manifest_path)
    manifest["dependencies"]["apm"][0]["ref"] = commit_a.sha
    dump_yaml(manifest, manifest_path)
    run(install_args, "global-full-pin-install-a")
    assert_revision(commit_a, "a")
    accepted = capture()
    pinned_lock = lock_path.read_bytes()
    lock = load_yaml(lock_path)
    assert len(lock["dependencies"]) == 1
    locked = lock["dependencies"][0]
    assert (locked["resolved_ref"], locked["resolved_commit"]) == (commit_a.sha, commit_a.sha)
    locked["resolved_commit"] = commit_b.sha
    dump_yaml(lock, lock_path)

    corrupted = capture()
    before = ArtifactSnapshotSet.capture(artifact_roots)
    refused = run(
        (*install_args, "--frozen"),
        "global-full-pin-commit-refusal",
        expected_returncode=1,
    )
    diagnostic = " ".join((refused.stdout + refused.stderr).split())
    assert f"manifest commit '{commit_a.sha}'" in diagnostic, _result_evidence(refused)
    assert f"lockfile resolved_commit '{commit_b.sha}'" in diagnostic, _result_evidence(refused)
    _assert_same_state(corrupted, capture())
    assert_snapshot_set_unchanged(before, ArtifactSnapshotSet.capture(artifact_roots))

    lock_path.write_bytes(pinned_lock)
    before = ArtifactSnapshotSet.capture(artifact_roots)
    run((*install_args, "--frozen"), "global-full-pin-recovery-a")
    _assert_same_state(accepted, capture())
    assert_snapshot_set_unchanged(before, ArtifactSnapshotSet.capture(artifact_roots))
    assert_revision(commit_a, "a")
    manifest_path.write_bytes(original_manifest)
    run(install_args, "global-full-pin-restore-branch-b")
    assert_revision(commit_b, "b")


def _semver_transport_environment(scenario: _Scenario, source: _PublishedPackage) -> dict[str, str]:
    """Map real Git operations locally without changing selected transport."""
    shim = GitCredentialShimFactory(scenario.isolated.root / "semver-git-shim").create(
        base_env=dict(scenario.environment),
        real_git=Path(get_git_executable()).resolve(),
        remote_map={urlparse(source.remote_url).path.lstrip("/"): source.repository.file_url},
        credential="",
    )
    return dict(shim.environment)


def _exercise_frozen_semver_transport_commands(
    run: Callable[..., CommandResult],
    capture: Callable[[], LifecycleStateSnapshot],
    manifest_path: Path,
    lock_path: Path,
    install_args: tuple[str, ...],
    artifact_roots: Mapping[str, Path],
    secure_url: str,
    expected_commit: GitCommit,
) -> None:
    """Refuse both transport flips without conflating a range with its selected tag."""
    original_manifest = manifest_path.read_bytes()
    insecure_url = urlparse(secure_url)._replace(scheme="http").geturl()
    hostname = urlparse(secure_url).hostname
    assert hostname is not None
    approved_args = (*install_args, "--allow-insecure", "--allow-insecure-host", hostname)
    for initial_url, changed_url, direction in (
        (secure_url, insecure_url, "https-to-http"),
        (insecure_url, secure_url, "http-to-https"),
    ):
        manifest = load_yaml(manifest_path)
        dependency = manifest["dependencies"]["apm"][0]
        dependency.update(git=initial_url, ref="^1.0.0", allow_insecure=True)
        dump_yaml(manifest, manifest_path)
        run(approved_args, f"semver-{direction}-install")
        lock = LockFile.read(lock_path)
        assert lock is not None
        locked = lock.get_package_dependencies()
        assert len(locked) == 1
        assert locked[0].constraint == "^1.0.0"
        assert locked[0].resolved_ref == "v1.0.0"
        assert locked[0].resolved_commit == expected_commit.sha
        assert locked[0].is_insecure == (urlparse(initial_url).scheme == "http")
        accepted_manifest = manifest_path.read_bytes()
        accepted = capture()
        before = ArtifactSnapshotSet.capture(artifact_roots)
        run((*approved_args, "--frozen"), f"semver-{direction}-replay")
        _assert_same_state(accepted, capture())
        assert_snapshot_set_unchanged(before, ArtifactSnapshotSet.capture(artifact_roots))

        dependency["git"] = changed_url
        dump_yaml(manifest, manifest_path)
        refused = capture()
        before = ArtifactSnapshotSet.capture(artifact_roots)
        result = run(
            (*approved_args, "--frozen"),
            f"semver-{direction}-refusal",
            expected_returncode=1,
        )
        assert "transport differs from apm.lock.yaml" in result.stdout + result.stderr
        _assert_same_state(refused, capture())
        assert_snapshot_set_unchanged(before, ArtifactSnapshotSet.capture(artifact_roots))

        manifest_path.write_bytes(accepted_manifest)
        before = ArtifactSnapshotSet.capture(artifact_roots)
        run((*approved_args, "--frozen"), f"semver-{direction}-recovery")
        _assert_same_state(accepted, capture())
        assert_snapshot_set_unchanged(before, ArtifactSnapshotSet.capture(artifact_roots))

    manifest_path.write_bytes(original_manifest)
    run(install_args, "semver-restore-original-declaration")


def test_required_frozen_semver_transport_refusal_recovers(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    scenario = _new_scenario(tmp_path / "frozen-semver-transport", apm_binary_path)
    source = _publish(scenario, "semver-kit", skill="semver-kit")
    scenario.repositories.tag(source.repository, "v1.0.0", source.commit)
    environment = _semver_transport_environment(scenario, source)
    consumer = scenario.consumers.create(
        "semver-consumer", dependencies=(source.dependency,), targets=("claude",)
    )
    user_file = consumer.root / "user-owned.txt"
    user_file.write_bytes(b"preserve user content\n")
    roots = {"project": consumer.root, "home": scenario.isolated.home}

    def run(
        args: tuple[str, ...], scenario_id: str, *, expected_returncode: int = 0
    ) -> CommandResult:
        result = scenario.runner.run(
            args, scenario_id=scenario_id, cwd=consumer.root, env=environment
        )
        assert result.returncode == expected_returncode, _result_evidence(result)
        assert user_file.read_bytes() == b"preserve user content\n"
        return result

    _exercise_frozen_semver_transport_commands(
        run,
        lambda: LifecycleStateSnapshot.capture(consumer.root, targets=("claude",)),
        consumer.manifest_path,
        consumer.root / "apm.lock.yaml",
        _INSTALL_ARGS,
        roots,
        source.remote_url,
        source.commit,
    )


@pytest.mark.parametrize("aliased_home", [False, True])
def test_required_global_audit_rule_matrix_for_external_roots(
    aliased_home: bool,
    tmp_path: Path,
    apm_binary_path: Path,
) -> None:
    scenario = _new_scenario(tmp_path / "global-audit-matrix", apm_binary_path)
    source = _publish(scenario, "global-audit-kit", skill="global-audit")
    commit_a = _publish_revision(scenario, source, "a")
    dependency = {**source.dependency, "ref": "main"}
    cwd = scenario.isolated.work_root
    targets = ("claude", "hermes")
    external_roots = {target: scenario.isolated.root / f"{target}-home" for target in targets}
    for root in external_roots.values():
        root.mkdir(parents=True)

    sentinel_paths = {
        target: PurePosixPath("user-owned") / f"{target}.sentinel" for target in targets
    }
    for target, sentinel in sentinel_paths.items():
        sentinel_path = external_roots[target] / sentinel
        sentinel_path.parent.mkdir(parents=True)
        sentinel_path.write_bytes(f"{target}-owned-by-user\n".encode("ascii"))

    environment = _semver_transport_environment(scenario, source)
    if aliased_home:
        alias = scenario.isolated.root / "home-alias"
        try:
            alias.symlink_to(scenario.isolated.home, target_is_directory=True)
        except (OSError, NotImplementedError):
            pytest.skip("directory symlinks unavailable")
        environment["HOME"] = str(alias)
        environment["USERPROFILE"] = str(alias)
        environment["APM_HOME"] = str(alias / ".apm")
    for target, root in external_roots.items():
        environment[_EXTERNAL_USER_ROOT_ENV[target]] = str(root)

    skill_paths = {
        target: PurePosixPath(_skill_deploy_path(target, "global-audit")) for target in targets
    }
    snapshot_paths = {
        target: (sentinel_paths[target], skill_paths[target], PurePosixPath("CLAUDE.md"))
        for target in targets
    }
    capture_roots = _external_root_specs(external_roots, config_paths=snapshot_paths)
    physical_apm_home = scenario.isolated.config_root
    artifact_roots = {
        "home": scenario.isolated.home,
        "caller": cwd,
        **external_roots,
    }
    home_sentinel, caller_sentinel = (
        scenario.isolated.home / "user-owned.txt",
        cwd / "user-owned.txt",
    )
    home_sentinel.write_bytes(b"home-user-owned\n")
    caller_sentinel.write_bytes(b"caller-user-owned\n")

    def capture() -> LifecycleStateSnapshot:
        return LifecycleStateSnapshot.capture(physical_apm_home, external_roots=capture_roots)

    def run(
        args: tuple[str, ...],
        scenario_id: str,
        *,
        expected_returncode: int = 0,
        command_cwd: Path | None = None,
        create_identity: bool = False,
    ) -> CommandResult:
        before = ArtifactSnapshotSet.capture(artifact_roots)
        result = scenario.runner.run(
            args, scenario_id=scenario_id, cwd=command_cwd or cwd, env=environment
        )
        assert result.returncode == expected_returncode, _result_evidence(result)
        assert_snapshot_changes_within(
            before,
            ArtifactSnapshotSet.capture(artifact_roots),
            exact_paths={
                "home": {
                    ".local",
                    ".local/state",
                    ".local/state/gh",
                    ".local/state/gh/device-id",
                    ".apm-local",
                    ".apm-local/.apm-lifecycle.lock",
                    *(
                        {".apm-local", ".apm-local/.gitignore", ".apm-local/installation"}
                        if create_identity
                        else set()
                    ),
                },
                **{
                    target: {
                        "skills",
                        "rules",
                        "rules/revision.md",
                        "CLAUDE.md",
                        "AGENTS.md",
                        ".apm",
                    }
                    for target in targets
                },
            },
            tree_prefixes={
                "home": {".apm"},
                **{target: {"skills/global-audit", ".apm"} for target in targets},
            },
        )
        assert home_sentinel.read_bytes() == b"home-user-owned\n"
        assert caller_sentinel.read_bytes() == b"caller-user-owned\n"
        for target in targets:
            assert (external_roots[target] / sentinel_paths[target]).read_bytes() == (
                f"{target}-owned-by-user\n".encode("ascii")
            )
        if aliased_home:
            assert alias.is_symlink()
            assert alias.readlink() == scenario.isolated.home
        return result

    scenario.isolated.config_root.mkdir(parents=True, exist_ok=True)
    dump_yaml(
        {
            "name": "global-audit-consumer",
            "version": "0.1.0",
            "dependencies": {"apm": [dependency]},
            "targets": list(targets),
        },
        scenario.isolated.config_root / "apm.yml",
    )

    install_args = ("install", "--global", "--no-policy", "--parallel-downloads", "0")
    run(install_args, "global-audit-install", create_identity=True)
    installed = capture()
    installed_home = LifecycleStateSnapshot.capture(
        cwd,
        external_roots=(_apm_home_root(scenario),),
    )
    assert installed_home.file("apm.lock.yaml", root_id="apm-home").kind == "file"

    source_skill_bytes = (_skill("global-audit") + "\nrevision-a\n").encode()
    for target in targets:
        assert (
            installed.file(skill_paths[target].as_posix(), root_id=f"{target}-home").content
            == source_skill_bytes
        )
        assert installed.file(
            sentinel_paths[target].as_posix(), root_id=f"{target}-home"
        ).content == f"{target}-owned-by-user\n".encode("ascii")

    lock_path = physical_apm_home / "apm.lock.yaml"

    def assert_revision(commit: GitCommit, revision: str) -> None:
        lock = LockFile.read(lock_path)
        assert lock is not None
        dependencies = lock.get_package_dependencies()
        assert len(dependencies) == 1
        assert (
            dependencies[0].resolved_commit,
            dependency["alias"],
            dependencies[0].alias,
            LockedDependency.from_dict(dependencies[0].to_dict()).to_dependency_ref().alias,
        ) == (commit.sha, source.package.name, source.package.name, source.package.name)
        assert dependencies[0].content_hash
        modules = physical_apm_home / "apm_modules"
        assert (
            modules / source.package.name / "skills" / "global-audit" / "SKILL.md"
        ).read_bytes() == (_skill("global-audit") + f"\nrevision-{revision}\n").encode()
        assert not (modules / _OWNER / source.package.name).exists()
        for target in targets:
            assert (external_roots[target] / skill_paths[target]).read_bytes() == (
                _skill("global-audit") + f"\nrevision-{revision}\n"
            ).encode()
        assert capture().deployment_records
        _assert_skill_receipt(
            scenario,
            scenario.isolated.home,
            scope="user",
            owner=f"{_OWNER}/{source.package.name}",
            expected={target: external_roots[target] / skill_paths[target] for target in targets},
            bound=True,
            user_env={_EXTERNAL_USER_ROOT_ENV[t]: str(root) for t, root in external_roots.items()},
        )

    manifest_path = physical_apm_home / "apm.yml"

    commit_b = _exercise_global_revision_commands(
        scenario,
        source,
        commit_a,
        run,
        capture,
        assert_revision,
        artifact_roots,
        external_roots["claude"] / "CLAUDE.md",
        install_args,
        manifest_path,
        lock_path,
    )
    scenario.repositories.tag(source.repository, "v1.0.0", commit_b)
    _exercise_frozen_semver_transport_commands(
        run,
        capture,
        manifest_path,
        lock_path,
        install_args,
        artifact_roots,
        source.remote_url,
        commit_b,
    )
    assert_revision(commit_b, "b")
    installed = capture()

    def audit_row(
        scenario_id: str,
        *,
        failed: set[str] | frozenset[str],
        expected_returncode: int | None = None,
    ) -> dict[str, object]:
        if expected_returncode is None:
            expected_returncode = 1 if failed else 0
        before = ArtifactSnapshotSet.capture(artifact_roots)
        state_before = capture()
        _, payload = _audit_at(
            scenario,
            scenario.isolated.config_root,
            environment=environment,
            expected_returncode=expected_returncode,
            scenario_id=scenario_id,
        )
        _assert_global_audit_rules(payload, failed=failed)
        _assert_same_state(state_before, capture())
        assert_snapshot_set_unchanged(before, ArtifactSnapshotSet.capture(artifact_roots))
        return payload

    def assert_clean(scenario_id: str) -> dict[str, object]:
        clean_payload = audit_row(scenario_id, failed=set())
        assert _check(clean_payload, "drift")["passed"] is True
        assert clean_payload["drift"] == {"drift": []}
        return clean_payload

    clean_audit = assert_clean("global-audit-clean")
    assert _check(clean_audit, "deployed-files-present")["passed"] is True
    assert _check(clean_audit, "content-integrity")["passed"] is True
    post_clean_audit = capture()
    _assert_same_state(installed, post_clean_audit)

    claude_skill = external_roots["claude"] / skill_paths["claude"]
    hermes_skill = external_roots["hermes"] / skill_paths["hermes"]
    claude_skill_bytes = claude_skill.read_bytes()
    hermes_skill_bytes = hermes_skill.read_bytes()

    claude_skill.unlink()
    deleted_before_audit = LifecycleStateSnapshot.capture(cwd, external_roots=capture_roots)
    deleted_audit = audit_row(
        "global-audit-deleted-file",
        failed={"deployed-files-present", "drift"},
    )
    deleted_after_audit = LifecycleStateSnapshot.capture(cwd, external_roots=capture_roots)
    assert _check(deleted_audit, "content-integrity")["passed"] is True
    assert _drift_kinds_for(deleted_audit, {str(claude_skill)}) == {
        (str(claude_skill), "unintegrated")
    }
    _assert_same_state(deleted_before_audit, deleted_after_audit)
    claude_skill.write_bytes(claude_skill_bytes)
    assert_clean("global-audit-after-delete-restore")

    claude_skill.write_bytes(b"# user drift\n")
    edited_before_audit = LifecycleStateSnapshot.capture(cwd, external_roots=capture_roots)
    edited_audit = audit_row(
        "global-audit-edited-file",
        failed={"content-integrity", "drift"},
    )
    edited_after_audit = LifecycleStateSnapshot.capture(cwd, external_roots=capture_roots)
    assert _check(edited_audit, "deployed-files-present")["passed"] is True
    assert _drift_kinds_for(edited_audit, {str(claude_skill)}) == {(str(claude_skill), "modified")}
    _assert_same_state(edited_before_audit, edited_after_audit)
    claude_skill.write_bytes(claude_skill_bytes)
    assert_clean("global-audit-after-edit-restore")

    modules_dir = scenario.isolated.config_root / "apm_modules"
    modules_backup = scenario.isolated.root / "apm-modules-backup"
    shutil.move(str(modules_dir), str(modules_backup))
    package_removed_before_audit = LifecycleStateSnapshot.capture(
        cwd,
        external_roots=capture_roots,
    )
    package_removed_audit = audit_row(
        "global-audit-package-dir-removed",
        failed={"config-consistency", "drift", "skill-subset-consistency"},
    )
    package_removed_after_audit = LifecycleStateSnapshot.capture(
        cwd,
        external_roots=capture_roots,
    )
    assert _check(package_removed_audit, "no-orphaned-packages")["passed"] is True
    assert _check(package_removed_audit, "deployed-files-present")["passed"] is True
    assert _check(package_removed_audit, "content-integrity")["passed"] is True
    _assert_replay_reported_once(package_removed_audit, "apm install --global")
    _assert_same_state(package_removed_before_audit, package_removed_after_audit)
    shutil.move(str(modules_backup), str(modules_dir))
    assert_clean("global-audit-after-package-restore")

    lock_path = scenario.isolated.config_root / "apm.lock.yaml"
    lock_bytes = lock_path.read_bytes()
    lock = load_yaml(lock_path)
    lock["deployments"][0]["owners"] = ["missing-owner"]
    lock["deployments"][0]["active_owner"] = "missing-owner"
    dump_yaml(lock, lock_path)
    ledger_before_audit = LifecycleStateSnapshot.capture(cwd, external_roots=capture_roots)
    # The mirror projected from the edited ledger disagrees too (#6609, QL rule (e)).
    ledger_audit = audit_row(
        "global-audit-ledger-owner-fault",
        failed={"deployment-ledger-owners", "lockfile-mirror-consistent"},
    )
    ledger_after_audit = LifecycleStateSnapshot.capture(cwd, external_roots=capture_roots)
    assert _check(ledger_audit, "deployed-files-present")["passed"] is True
    assert _check(ledger_audit, "content-integrity")["passed"] is True
    assert _check(ledger_audit, "drift")["passed"] is True
    _assert_same_state(ledger_before_audit, ledger_after_audit)
    lock_path.write_bytes(lock_bytes)
    assert_clean("global-audit-after-ledger-restore")

    outside = scenario.isolated.root / "outside-owned.md"
    outside.write_bytes(b"outside-user-owned\n")
    claude_skill.unlink()
    claude_skill.symlink_to(outside)
    symlink_before_audit = LifecycleStateSnapshot.capture(cwd, external_roots=capture_roots)
    symlink_audit = audit_row(
        "global-audit-unsafe-symlink",
        failed={"deployed-files-present", "content-integrity", "drift"},
    )
    symlink_after_audit = LifecycleStateSnapshot.capture(cwd, external_roots=capture_roots)
    assert _drift_kinds_for(symlink_audit, {str(claude_skill)}) == {
        (str(claude_skill), "unintegrated")
    }
    assert outside.read_bytes() == b"outside-user-owned\n"
    assert (
        symlink_after_audit.file(skill_paths["claude"].as_posix(), root_id="claude-home").kind
        == "symlink"
    )
    assert (
        symlink_after_audit.file(
            skill_paths["claude"].as_posix(), root_id="claude-home"
        ).link_target
        == symlink_before_audit.file(
            skill_paths["claude"].as_posix(), root_id="claude-home"
        ).link_target
    )
    _assert_same_state(symlink_before_audit, symlink_after_audit)
    claude_skill.unlink()
    claude_skill.write_bytes(claude_skill_bytes)
    assert_clean("global-audit-after-symlink-restore")

    claude_skill.unlink()
    hermes_skill.write_bytes(b"# second fault\n")
    combo_before_audit = LifecycleStateSnapshot.capture(cwd, external_roots=capture_roots)
    combo_audit = audit_row(
        "global-audit-combined-missing-and-edited",
        failed={"deployed-files-present", "content-integrity", "drift"},
    )
    combo_after_audit = LifecycleStateSnapshot.capture(cwd, external_roots=capture_roots)
    assert _drift_kinds_for(combo_audit, {str(claude_skill), str(hermes_skill)}) == {
        (str(claude_skill), "unintegrated"),
        (str(hermes_skill), "modified"),
    }
    _assert_same_state(combo_before_audit, combo_after_audit)
    claude_skill.write_bytes(claude_skill_bytes)
    hermes_skill.write_bytes(hermes_skill_bytes)
    assert_clean("global-audit-after-combo-restore")

    before_clean = capture()
    run(("cache", "clean", "--yes"), "global-cache-clean")
    _assert_same_state(before_clean, capture())
    run(("deps", "clean", "--dry-run"), "global-deps-clean-preview", command_cwd=physical_apm_home)
    _assert_same_state(before_clean, capture())
    run(("deps", "clean", "--yes"), "global-deps-clean", command_cwd=physical_apm_home)
    assert not modules_dir.exists()
    assert capture().deployment_records == before_clean.deployment_records
    audit_row(
        "global-audit-after-deps-clean",
        failed={"config-consistency", "drift", "skill-subset-consistency"},
    )
    run(install_args, "global-rehydrate-after-deps-clean")
    assert_revision(commit_b, "b")
    assert_clean("global-audit-after-rehydrate")

    run(
        ("uninstall", "--global", source.remote_url),
        "global-audit-uninstall",
    )
    removed = LifecycleStateSnapshot.capture(cwd, external_roots=capture_roots)
    for target in targets:
        assert (
            removed.file(skill_paths[target].as_posix(), root_id=f"{target}-home").kind == "missing"
        )
        assert removed.file(
            sentinel_paths[target].as_posix(), root_id=f"{target}-home"
        ).content == f"{target}-owned-by-user\n".encode("ascii")
    removed_home = LifecycleStateSnapshot.capture(
        cwd,
        external_roots=(_apm_home_root(scenario),),
    )
    assert removed_home.file("apm.lock.yaml", root_id="apm-home").kind == "file"

    _, final_audit = _audit_at(
        scenario,
        scenario.isolated.config_root,
        environment=environment,
        scenario_id="global-audit-after-uninstall",
    )
    assert final_audit["passed"] is True
    assert final_audit["summary"]["failed"] == 0
    manifest = load_yaml(manifest_path)
    manifest["dependencies"]["apm"] = [dependency]
    dump_yaml(manifest, manifest_path)
    run(install_args, "global-reinstall-after-removal")
    assert_revision(commit_b, "b")
    assert_clean("global-audit-reinstalled")
    run(("uninstall", "--global", source.remote_url), "global-uninstall-closure")
    _, closure = _audit_at(
        scenario,
        physical_apm_home,
        environment=environment,
        scenario_id="global-audit-closure",
    )
    assert closure["passed"] is True
    assert is_empty_lock(lock_path)
    for target in targets:
        assert not (external_roots[target] / skill_paths[target]).exists()


def test_required_failed_lock_write_restores_state_and_recovers(
    tmp_path: Path,
    apm_binary_path: Path,
) -> None:
    scenario = _new_scenario(tmp_path / "lock-release", apm_binary_path)
    source = _publish(scenario, "lock-release-kit", skill="lock-release")
    consumer = scenario.consumers.create(
        "lock-release-consumer",
        dependencies=(source.dependency,),
        targets=("copilot",),
    )

    _run_success(
        scenario,
        consumer,
        _INSTALL_ARGS,
        environment=source.environment,
        scenario_id="lock-release-install-baseline",
    )
    receipt = _assert_skill_receipt(
        scenario,
        consumer.root,
        scope="project",
        owner=f"{_OWNER}/{source.package.name}",
        expected={"copilot": consumer.root / ".agents/skills/lock-release/SKILL.md"},
        bound=True,
    )
    scenario.consumers.set_targets(consumer, ("claude",))
    capture_args = {
        "targets": ("claude", "copilot"),
        "config_paths": (
            PurePosixPath(".agents/skills/lock-release/SKILL.md"),
            PurePosixPath(".claude/skills/lock-release/SKILL.md"),
        ),
    }
    before_failure = LifecycleStateSnapshot.capture(consumer.root, **capture_args)
    before_artifacts = ArtifactSnapshotSet.capture(
        {
            "project": consumer.root,
            "user": scenario.isolated.home,
        }
    )
    failing_environment = dict(source.environment)
    failing_environment["APM_TEST_FAIL_LOCK_REPLACE"] = "1"
    failed = scenario.runner.run(
        _INSTALL_ARGS,
        scenario_id="lock-release-write-failure",
        cwd=consumer.root,
        env=failing_environment,
    )
    assert failed.returncode != 0, _result_evidence(failed)
    # #4282: the failed attempt restores every deployed file and its receipt.
    assert "Deployed files restored to their previous state." in (failed.stdout + failed.stderr), (
        _result_evidence(failed)
    )
    after_failure = LifecycleStateSnapshot.capture(consumer.root, **capture_args)
    after_artifacts = ArtifactSnapshotSet.capture(
        {
            "project": consumer.root,
            "user": scenario.isolated.home,
        }
    )
    assert after_failure == before_failure
    assert (
        after_failure.file(".agents/skills/lock-release/SKILL.md").content
        == _skill("lock-release").encode()
    )
    assert after_failure.file(".claude/skills/lock-release/SKILL.md").kind == "missing"
    assert_snapshot_set_unchanged(before_artifacts, after_artifacts)
    assert list(consumer.root.glob("apm-atomic-*")) == []
    restored_receipt_bytes = receipt.read_bytes()

    _run_success(
        scenario,
        consumer,
        _INSTALL_ARGS,
        environment=source.environment,
        scenario_id="lock-release-followup-install",
    )
    _assert_skill_receipt(
        scenario,
        consumer.root,
        scope="project",
        owner=f"{_OWNER}/{source.package.name}",
        expected={"claude": consumer.root / ".claude/skills/lock-release/SKILL.md"},
        bound=True,
    )
    assert receipt.read_bytes() != restored_receipt_bytes
    before_audit = ArtifactSnapshotSet.capture(
        {"project": consumer.root, "user": scenario.isolated.home}
    )
    _, audit = _audit(
        scenario,
        consumer,
        environment=source.environment,
        scenario_id="lock-release-followup-audit",
    )
    assert_snapshot_set_unchanged(
        before_audit,
        ArtifactSnapshotSet.capture({"project": consumer.root, "user": scenario.isolated.home}),
    )
    released = LifecycleStateSnapshot.capture(consumer.root, **capture_args)
    assert (
        released.file(".claude/skills/lock-release/SKILL.md").content
        == _skill("lock-release").encode()
    )
    assert released.file(".agents/skills/lock-release/SKILL.md").kind == "missing"
    assert audit["passed"] is True
    preserved = consumer.root / "preserved-skill.md"
    (consumer.root / ".claude/skills/lock-release/SKILL.md").rename(preserved)
    _run_success(
        scenario,
        consumer,
        _INSTALL_ARGS,
        environment=source.environment,
        scenario_id="lock-release-restore-written-baseline",
    )
    _assert_skill_receipt(
        scenario,
        consumer.root,
        scope="project",
        owner=f"{_OWNER}/{source.package.name}",
        expected={"claude": consumer.root / ".claude/skills/lock-release/SKILL.md"},
        bound=True,
    )
    assert preserved.read_bytes() == _skill("lock-release").encode()
    assert (
        consumer.root / ".claude/skills/lock-release/SKILL.md"
    ).read_bytes() == preserved.read_bytes()


@pytest.mark.parametrize(
    ("target", "mcp_path"),
    [("claude", ".mcp.json"), ("cursor", ".cursor/mcp.json")],
)
def test_required_mixed_primitives_survive_reinstall_without_state_loss(
    tmp_path: Path,
    apm_binary_path: Path,
    target: str,
    mcp_path: str,
) -> None:
    scenario = _new_scenario(tmp_path / "mixed-primitives", apm_binary_path)
    mcp_env = (
        {"REFERENCE": "${CURSOR_TOKEN}", "STATIC": "authored-value"} if target == "cursor" else None
    )
    source = _publish(
        scenario,
        "mixed-kit",
        skill="mixed",
        instruction="mixed",
        # Path-scoped so Claude keeps a .claude/rules/ deployment to track.
        instruction_content=_instruction("mixed", "**/*.md"),
        hook_command="echo mixed",
        mcp=True,
        mcp_env=mcp_env,
    )
    consumer = scenario.consumers.create(
        "mixed-consumer",
        dependencies=(source.dependency,),
        targets=(target,),
    )
    profile = KNOWN_TARGETS[target]
    skill_mapping = profile.primitives["skills"]
    instruction_mapping = profile.primitives["instructions"]
    skill_path = (
        PurePosixPath(skill_mapping.deploy_root or profile.root_dir)
        / skill_mapping.subdir
        / "mixed"
        / "SKILL.md"
    ).as_posix()
    instruction_path = (
        PurePosixPath(profile.root_dir)
        / instruction_mapping.subdir
        / f"mixed{instruction_mapping.extension}"
    ).as_posix()
    hook_sidecar = f"{profile.root_dir}/apm-hooks.json"
    capture_args = {
        "targets": (target,),
        "config_paths": (PurePosixPath(mcp_path),),
    }
    environment = dict(source.environment)
    environment["CURSOR_TOKEN"] = "lifecycle-first-sentinel"

    first = _run_success(
        scenario,
        consumer,
        _INSTALL_ARGS,
        environment=environment,
        scenario_id="mixed-primitives-install-first",
    )
    before = LifecycleStateSnapshot.capture(consumer.root, **capture_args)
    environment["CURSOR_TOKEN"] = "lifecycle-second-sentinel"
    second = _run_success(
        scenario,
        consumer,
        _INSTALL_ARGS,
        environment=environment,
        scenario_id="mixed-primitives-install-second",
    )
    after = LifecycleStateSnapshot.capture(consumer.root, **capture_args)
    _, audit = _audit(
        scenario,
        consumer,
        environment=environment,
        scenario_id="mixed-primitives-audit",
    )

    assert before.file(skill_path).kind == "file"
    assert before.file(skill_path).content == after.file(skill_path).content
    assert before.file(instruction_path).kind == "file"
    assert before.file(instruction_path).content == after.file(instruction_path).content
    if target == "claude":
        assert _hook_commands(consumer.root / ".claude" / "settings.json") == ["echo mixed"]
    else:
        hooks = json.loads((consumer.root / profile.hooks_config_display).read_text())
        assert hooks["hooks"]
        assert "echo mixed" in json.dumps(hooks)
    assert after.file(hook_sidecar).kind == "file"
    assert before.file(mcp_path).kind == "file"
    assert before.file(mcp_path).content == after.file(mcp_path).content
    mcp_document = json.loads(after.file(mcp_path).content or b"{}")
    assert list(mcp_document["mcpServers"]) == ["fixture-mcp"]
    if target == "cursor":
        assert mcp_document["mcpServers"]["fixture-mcp"]["env"] == {
            "REFERENCE": "${env:CURSOR_TOKEN}",
            "STATIC": "authored-value",
        }
        for sentinel in ("lifecycle-first-sentinel", "lifecycle-second-sentinel"):
            assert sentinel not in json.dumps(mcp_document)
            assert sentinel not in first.stdout + first.stderr + second.stdout + second.stderr
    assert before.mcp_state_bytes == after.mcp_state_bytes
    assert before.semantic_bytes == after.semantic_bytes
    assert audit["passed"] is True


def _author_local_skill(consumer: LocalPackage, name: str, content: str | None = None) -> None:
    """Author one of the consumer project's own ``.apm/skills``."""
    path = consumer.root / ".apm" / "skills" / name / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content or _skill(name), encoding="ascii")


def _remove_local_skill(consumer: LocalPackage, name: str) -> None:
    shutil.rmtree(consumer.root / ".apm" / "skills" / name)


def _local_skill_rows(project_root: Path, skill_name: str) -> dict[str, str]:
    """Return ``value -> target`` for the project's own rows naming *skill_name*."""
    lockfile = LockFile.read(project_root / "apm.lock.yaml")
    assert lockfile is not None
    return {
        record.locator.value: record.locator.target
        for record in lockfile.deployment_ledger.records.values()
        if "." in record.owners and PurePosixPath(record.locator.value).parts[2:3] == (skill_name,)
    }


def _skill_on_disk(project_root: Path, root: str, skill_name: str) -> bool:
    return (project_root / root / "skills" / skill_name / "SKILL.md").is_file()


def _install_and_audit(
    scenario: _Scenario,
    consumer: LocalPackage,
    *,
    environment: dict[str, str],
    scenario_id: str,
    targets: tuple[str, ...],
) -> LifecycleStateSnapshot:
    """Install, prove a repeat install settles, then prove audit passes without mutating."""
    _run_success(
        scenario,
        consumer,
        _INSTALL_ARGS,
        environment=environment,
        scenario_id=f"{scenario_id}-install",
    )
    settled = LifecycleStateSnapshot.capture(consumer.root, targets=targets)
    _run_success(
        scenario,
        consumer,
        _INSTALL_ARGS,
        environment=environment,
        scenario_id=f"{scenario_id}-reinstall",
    )
    _assert_same_state(settled, LifecycleStateSnapshot.capture(consumer.root, targets=targets))
    before_audit = ArtifactSnapshot.capture(consumer.root)
    _, audit = _audit(
        scenario,
        consumer,
        environment=environment,
        scenario_id=f"{scenario_id}-audit",
    )
    assert audit["passed"] is True
    assert_unchanged(before_audit, ArtifactSnapshot.capture(consumer.root))
    return settled


def test_required_local_skill_rename_delete_and_target_drop_reconcile_shared_root(
    tmp_path: Path,
    apm_binary_path: Path,
) -> None:
    """Issue #3179: the project's own skills leave no ``.agents`` copy or lock row behind."""
    scenario = _new_scenario(tmp_path / "local-shared-root", apm_binary_path)
    source = _publish(scenario, "local-root-kit", skill="dep-skill")
    consumer = scenario.consumers.create(
        "local-root-consumer",
        dependencies=(source.dependency,),
        targets=("claude", "copilot"),
    )
    targets = ("claude", "copilot")
    root = consumer.root

    _author_local_skill(consumer, "demo-v1")
    _install_and_audit(
        scenario, consumer, environment=source.environment, scenario_id="local-v1", targets=targets
    )
    assert _local_skill_rows(root, "demo-v1") == {
        ".claude/skills/demo-v1": "claude",
        ".claude/skills/demo-v1/SKILL.md": "claude",
        ".agents/skills/demo-v1": "copilot",
        ".agents/skills/demo-v1/SKILL.md": "copilot",
    }

    _remove_local_skill(consumer, "demo-v1")
    _author_local_skill(consumer, "demo-v2")
    _install_and_audit(
        scenario,
        consumer,
        environment=source.environment,
        scenario_id="local-rename",
        targets=targets,
    )
    assert _local_skill_rows(root, "demo-v1") == {}
    assert not _skill_on_disk(root, ".claude", "demo-v1")
    assert not _skill_on_disk(root, ".agents", "demo-v1")
    assert _skill_on_disk(root, ".agents", "demo-v2")
    assert _skill_on_disk(root, ".agents", "dep-skill")

    _remove_local_skill(consumer, "demo-v2")
    _author_local_skill(consumer, "demo-v3")
    _install_and_audit(
        scenario,
        consumer,
        environment=source.environment,
        scenario_id="local-delete",
        targets=targets,
    )
    assert _local_skill_rows(root, "demo-v2") == {}
    assert not _skill_on_disk(root, ".agents", "demo-v2")

    scenario.consumers.set_targets(consumer, ("claude",))
    _install_and_audit(
        scenario,
        consumer,
        environment=source.environment,
        scenario_id="local-drop-copilot",
        targets=("claude",),
    )
    assert _local_skill_rows(root, "demo-v3") == {
        ".claude/skills/demo-v3": "claude",
        ".claude/skills/demo-v3/SKILL.md": "claude",
    }
    assert not _skill_on_disk(root, ".agents", "demo-v3")
    assert not _skill_on_disk(root, ".agents", "dep-skill")

    tampered = root / ".claude" / "skills" / "demo-v3" / "SKILL.md"
    tampered.write_text(_skill("demo-v3") + "\ntampered\n", encoding="ascii")
    before_audit = ArtifactSnapshot.capture(root)
    _, audit = _audit(
        scenario,
        consumer,
        environment=source.environment,
        expected_returncode=1,
        scenario_id="local-tamper-audit",
    )
    assert audit["passed"] is False
    assert_unchanged(before_audit, ArtifactSnapshot.capture(root))


def test_required_shared_root_file_survives_until_its_last_target_claim_leaves(
    tmp_path: Path,
    apm_binary_path: Path,
) -> None:
    """Dropping one of two ``.agents/skills`` targets keeps the file; dropping both removes it."""
    scenario = _new_scenario(tmp_path / "shared-root-claims", apm_binary_path)
    consumer = scenario.consumers.create(
        "shared-root-consumer",
        targets=("claude", "codex", "copilot"),
    )
    root = consumer.root
    _author_local_skill(consumer, "shared")
    _install_and_audit(
        scenario,
        consumer,
        environment=scenario.environment,
        scenario_id="shared-all",
        targets=("claude", "codex", "copilot"),
    )

    scenario.consumers.set_targets(consumer, ("claude", "codex"))
    _install_and_audit(
        scenario,
        consumer,
        environment=scenario.environment,
        scenario_id="shared-drop-copilot",
        targets=("claude", "codex"),
    )
    assert _skill_on_disk(root, ".agents", "shared")
    assert _local_skill_rows(root, "shared")[".agents/skills/shared/SKILL.md"] == "codex"

    scenario.consumers.set_targets(consumer, ("claude",))
    _install_and_audit(
        scenario,
        consumer,
        environment=scenario.environment,
        scenario_id="shared-drop-codex",
        targets=("claude",),
    )
    assert not _skill_on_disk(root, ".agents", "shared")
    assert set(_local_skill_rows(root, "shared")) == {
        ".claude/skills/shared",
        ".claude/skills/shared/SKILL.md",
    }


def test_required_target_only_install_keeps_unprocessed_sibling_claims(
    tmp_path: Path,
    apm_binary_path: Path,
) -> None:
    """``--target claude`` must not discard the declared copilot target's local claims."""
    scenario = _new_scenario(tmp_path / "target-only-sibling", apm_binary_path)
    consumer = scenario.consumers.create("target-only-consumer", targets=("claude", "copilot"))
    root = consumer.root
    _author_local_skill(consumer, "demo")
    full = _install_and_audit(
        scenario,
        consumer,
        environment=scenario.environment,
        scenario_id="target-only-full",
        targets=("claude", "copilot"),
    )

    _run_success(
        scenario,
        consumer,
        (*_INSTALL_ARGS, "--target", "claude"),
        environment=scenario.environment,
        scenario_id="target-only-claude",
    )
    assert _skill_on_disk(root, ".agents", "demo")
    assert _local_skill_rows(root, "demo")[".agents/skills/demo/SKILL.md"] == "copilot"

    _run_success(
        scenario,
        consumer,
        _INSTALL_ARGS,
        environment=scenario.environment,
        scenario_id="target-only-full-again",
    )
    after = LifecycleStateSnapshot.capture(root, targets=("claude", "copilot"))
    assert after.deployment_records == full.deployment_records
    assert after.files == full.files


def test_required_unattributed_local_rows_contract_and_preserve_user_state(
    tmp_path: Path,
    apm_binary_path: Path,
) -> None:
    """Ambiguous historical rows, edits and untracked files survive without ownership guesses."""
    scenario = _new_scenario(tmp_path / "legacy-local-rows", apm_binary_path)
    consumer = scenario.consumers.create("legacy-rows-consumer", targets=("claude", "copilot"))
    root = consumer.root
    _author_local_skill(consumer, "renamed")
    _author_local_skill(consumer, "edited")
    _run_success(
        scenario,
        consumer,
        _INSTALL_ARGS,
        environment=scenario.environment,
        scenario_id="legacy-rows-seed",
    )
    lock_path = root / "apm.lock.yaml"
    lock_document = load_yaml(lock_path)
    for row in lock_document["deployments"]:
        if row["value"].startswith(".agents/"):
            row["target"] = "legacy"
    dump_yaml(lock_document, lock_path)
    untracked = root / ".agents" / "skills" / "handmade" / "SKILL.md"
    untracked.parent.mkdir(parents=True)
    untracked.write_text(_skill("handmade"), encoding="ascii")
    edited = root / ".agents" / "skills" / "edited" / "SKILL.md"
    edited.write_text(_skill("edited") + "\nlocal note\n", encoding="ascii")

    _remove_local_skill(consumer, "renamed")
    _remove_local_skill(consumer, "edited")
    _author_local_skill(consumer, "renamed-v2")
    _run_success(
        scenario,
        consumer,
        _INSTALL_ARGS,
        environment=scenario.environment,
        scenario_id="legacy-rows-contract",
    )
    settled = LifecycleStateSnapshot.capture(root, targets=("claude", "copilot"))
    _run_success(
        scenario,
        consumer,
        _INSTALL_ARGS,
        environment=scenario.environment,
        scenario_id="legacy-rows-settle",
    )

    _assert_same_state(settled, LifecycleStateSnapshot.capture(root, targets=("claude", "copilot")))
    assert _local_skill_rows(root, "renamed") == {
        ".agents/skills/renamed": "legacy",
        ".agents/skills/renamed/SKILL.md": "legacy",
    }
    assert _skill_on_disk(root, ".agents", "renamed")
    assert not _skill_on_disk(root, ".claude", "renamed")
    assert _local_skill_rows(root, "renamed-v2")[".agents/skills/renamed-v2/SKILL.md"] == "copilot"
    assert untracked.read_text(encoding="ascii") == _skill("handmade")
    assert edited.read_text(encoding="ascii") == _skill("edited") + "\nlocal note\n"
    assert ".agents/skills/edited/SKILL.md" in _local_skill_rows(root, "edited")
    before_audit = ArtifactSnapshot.capture(root)
    _, audit = _audit(
        scenario,
        consumer,
        environment=scenario.environment,
        expected_returncode=1,
        scenario_id="legacy-rows-read-only-audit",
    )
    assert audit["passed"] is False
    assert_unchanged(before_audit, ArtifactSnapshot.capture(root))


def test_required_target_only_install_keeps_claims_whose_recorded_target_left(
    tmp_path: Path,
    apm_binary_path: Path,
) -> None:
    """A shared file stays when its recorded target left but an unprocessed sibling governs it."""
    scenario = _new_scenario(tmp_path / "target-only-departed", apm_binary_path)
    consumer = scenario.consumers.create(
        "departed-target-consumer", targets=("claude", "codex", "copilot")
    )
    root = consumer.root
    _author_local_skill(consumer, "shared")
    _install_and_audit(
        scenario,
        consumer,
        environment=scenario.environment,
        scenario_id="departed-full",
        targets=("claude", "codex", "copilot"),
    )
    assert _local_skill_rows(root, "shared")[".agents/skills/shared/SKILL.md"] == "codex"

    scenario.consumers.set_targets(consumer, ("claude", "copilot"))
    _run_success(
        scenario,
        consumer,
        (*_INSTALL_ARGS, "--target", "claude"),
        environment=scenario.environment,
        scenario_id="departed-target-only",
    )
    assert _skill_on_disk(root, ".agents", "shared")
    assert ".agents/skills/shared/SKILL.md" in _local_skill_rows(root, "shared")

    _install_and_audit(
        scenario,
        consumer,
        environment=scenario.environment,
        scenario_id="departed-full-again",
        targets=("claude", "copilot"),
    )
    assert _local_skill_rows(root, "shared")[".agents/skills/shared/SKILL.md"] == "copilot"


def test_required_deleting_all_local_content_cleans_its_deployments(
    tmp_path: Path,
    apm_binary_path: Path,
) -> None:
    """Removing the whole ``.apm/`` tree of a dependency-free project still cleans up."""
    scenario = _new_scenario(tmp_path / "local-tree-deleted", apm_binary_path)
    consumer = scenario.consumers.create("tree-deleted-consumer", targets=("claude", "copilot"))
    root = consumer.root
    _author_local_skill(consumer, "only")
    _install_and_audit(
        scenario,
        consumer,
        environment=scenario.environment,
        scenario_id="tree-deleted-seed",
        targets=("claude", "copilot"),
    )

    shutil.rmtree(root / ".apm")
    result = _run_success(
        scenario,
        consumer,
        _INSTALL_ARGS,
        environment=scenario.environment,
        scenario_id="tree-deleted-install",
    )

    # Each removed skill directory is named once; its SKILL.md is folded in (#4193).
    assert "  - .agents/skills/only/\n  - .claude/skills/only/\n" in result.stdout
    assert "Cleaned 2 stale files" in result.stdout
    assert _local_skill_rows(root, "only") == {}
    assert not _skill_on_disk(root, ".agents", "only")
    assert not _skill_on_disk(root, ".claude", "only")
    _install_and_audit(
        scenario,
        consumer,
        environment=scenario.environment,
        scenario_id="tree-deleted-settle",
        targets=("claude", "copilot"),
    )


def test_required_repo_to_subdirectory_switch_trims_superseded_checkout(
    tmp_path: Path,
    apm_binary_path: Path,
) -> None:
    """A whole-repo dependency switched to ``path:`` entries leaves no stale checkout (#2926)."""
    scenario = _new_scenario(tmp_path / "repo-to-subdirectory", apm_binary_path)
    name = "skill-bundle"
    source_root = scenario.isolated.package_root / name
    for skill in ("skills/alpha", "skills/beta", ".codex/skills/release"):
        (source_root / skill).mkdir(parents=True)
        (source_root / skill / "SKILL.md").write_text(
            _skill(PurePosixPath(skill).name), encoding="ascii"
        )
    (source_root / "src").mkdir()
    (source_root / "src" / "index.ts").write_text("export {};\n", encoding="ascii")
    (source_root / "README.md").write_text("# skill bundle\n", encoding="ascii")
    repository = scenario.repositories.create(name, source_tree=source_root)
    commit = scenario.repositories.commit(repository, message="seed skill bundle")
    remote_url = f"https://github.com/{_OWNER}/{name}"
    environment = scenario.repositories.url_rewrite_subprocess_env(repository, remote_url)
    consumer = scenario.consumers.create(
        "repo-to-subdirectory-consumer",
        dependencies=({"git": remote_url, "ref": commit.sha},),
        targets=("claude",),
    )
    checkout = consumer.root / "apm_modules" / _OWNER / name

    def run(args: tuple[str, ...], scenario_id: str) -> str:
        result = _run_success(
            scenario, consumer, args, environment=environment, scenario_id=scenario_id
        )
        return result.stdout

    run(_INSTALL_ARGS, "repo-to-subdirectory-whole")
    assert (checkout / "README.md").is_file()
    assert "orphaned" not in run(("deps", "list"), "repo-to-subdirectory-list-whole").lower()

    manifest = load_yaml(consumer.manifest_path)
    manifest["dependencies"]["apm"] = [
        {"git": remote_url, "ref": commit.sha, "path": path}
        for path in ("skills/alpha", "skills/beta")
    ]
    dump_yaml(manifest, consumer.manifest_path)
    run(("update", "--yes", "--parallel-downloads", "0"), "repo-to-subdirectory-update")

    remaining = {
        path.relative_to(checkout).as_posix()
        for path in checkout.rglob("*")
        if path.is_file() and path.name != ".apm-pin"
    }
    assert remaining == {"skills/alpha/SKILL.md", "skills/beta/SKILL.md"}
    listed = run(("deps", "list"), "repo-to-subdirectory-list")
    assert "orphaned" not in listed.lower()
    tree = run(("deps", "tree"), "repo-to-subdirectory-tree")
    for path in ("skills/alpha", "skills/beta"):
        assert f"{_OWNER}/{name}/{path}" in listed
        assert f"{_OWNER}/{name}/{path}" in tree
    pruned = run(("prune", "--dry-run"), "repo-to-subdirectory-prune")
    assert "No orphaned packages found" in pruned


def _retarget_published(
    scenario: _Scenario, published: _PublishedPackage, target: str
) -> dict[str, object]:
    """Declare the package's own ``target:`` and return a dependency pinned to it."""
    manifest_path = published.repository.worktree / "apm.yml"
    manifest = load_yaml(manifest_path)
    manifest["target"] = target
    dump_yaml(manifest, manifest_path)
    commit = scenario.repositories.commit(published.repository, message=f"target {target}")
    return {**published.dependency, "ref": commit.sha}


def test_required_configured_hook_routing_lifecycle(
    tmp_path: Path,
    apm_binary_path: Path,
) -> None:
    """Hook routing follows apm.yml across install, repeat, audit and uninstall (#3226)."""
    scenario = _new_scenario(tmp_path / "configured-hook-routing", apm_binary_path)
    claude_kit = _publish(scenario, "claude-kit", hook_command="echo claude")
    copilot_kit = _publish(scenario, "copilot-kit", hook_command="echo copilot")
    claude_dependency = _retarget_published(scenario, claude_kit, "claude")
    copilot_dependency = _retarget_published(scenario, copilot_kit, "copilot")
    consumer = scenario.consumers.create(
        "configured-hooks-consumer",
        dependencies=(claude_dependency,),
        targets=("claude", "copilot"),
    )
    settings = consumer.root / ".claude" / "settings.json"
    copilot_hooks = consumer.root / ".github" / "hooks"

    def copilot_commands() -> set[str]:
        if not copilot_hooks.is_dir():
            return set()
        return {
            command
            for path in copilot_hooks.glob("*.json")
            for command in ("echo claude", "echo copilot")
            if command in path.read_text(encoding="utf-8")
        }

    _run_success(
        scenario,
        consumer,
        _INSTALL_ARGS,
        environment=claude_kit.environment,
        scenario_id="configured-hooks-install-claude",
    )
    scenario.consumers.replace_apm_dependencies(consumer, (claude_dependency, copilot_dependency))
    _run_success(
        scenario,
        consumer,
        _INSTALL_ARGS,
        environment=copilot_kit.environment,
        scenario_id="configured-hooks-install-both",
    )
    assert _hook_commands(settings) == ["echo claude"]
    assert copilot_commands() == {"echo copilot"}
    installed = LifecycleStateSnapshot.capture(consumer.root, targets=("claude", "copilot"))

    _run_success(
        scenario,
        consumer,
        _INSTALL_ARGS,
        environment=copilot_kit.environment,
        scenario_id="configured-hooks-repeat",
    )
    _assert_same_state(
        installed, LifecycleStateSnapshot.capture(consumer.root, targets=("claude", "copilot"))
    )
    _, installed_audit = _audit(
        scenario,
        consumer,
        environment=scenario.environment,
        scenario_id="configured-hooks-audit",
    )
    assert installed_audit["passed"] is True

    # A package that relied on retired filename routing is refused before any write.
    legacy_kit = _publish(scenario, "legacy-kit")
    legacy_hooks = legacy_kit.repository.worktree / ".apm" / "hooks"
    legacy_hooks.mkdir(parents=True)
    for name, command in (("hooks.json", "echo generic"), ("x-claude-hooks.json", "echo x")):
        (legacy_hooks / name).write_text(json.dumps(_hook(command)), encoding="ascii")
    legacy_commit = scenario.repositories.commit(
        legacy_kit.repository, message="legacy filename routing"
    )
    scenario.consumers.replace_apm_dependencies(
        consumer,
        (
            claude_dependency,
            copilot_dependency,
            {**legacy_kit.dependency, "ref": legacy_commit.sha},
        ),
    )
    settings_before = settings.read_bytes()
    refused = scenario.runner.run(
        _INSTALL_ARGS,
        scenario_id="configured-hooks-legacy-refused",
        cwd=consumer.root,
        env=legacy_kit.environment,
    )
    assert refused.returncode != 0, _result_evidence(refused)
    assert "would newly activate" in refused.stdout + refused.stderr
    assert settings.read_bytes() == settings_before
    assert "echo generic" not in json.dumps(_hook_commands(settings))
    assert copilot_commands() == {"echo copilot"}

    scenario.consumers.replace_apm_dependencies(consumer, (claude_dependency, copilot_dependency))
    _run_success(
        scenario,
        consumer,
        ("uninstall", f"{_OWNER}/copilot-kit"),
        environment=scenario.environment,
        scenario_id="configured-hooks-uninstall-copilot",
    )
    _, uninstall_audit = _audit(
        scenario,
        consumer,
        environment=scenario.environment,
        scenario_id="configured-hooks-audit-after-uninstall",
    )
    assert _hook_commands(settings) == ["echo claude"]
    assert copilot_commands() == set()
    assert uninstall_audit["passed"] is True


def test_required_update_failing_after_deploy_records_what_it_deployed(
    tmp_path: Path,
    apm_binary_path: Path,
) -> None:
    """An update whose MCP write fails after deploy commits the lockfile for the deployed files."""
    scenario = _new_scenario(tmp_path / "update-after-deploy", apm_binary_path)
    source = _publish(scenario, "update-kit", skill="update-kit")
    tracking = {key: value for key, value in source.dependency.items() if key != "ref"}
    consumer = scenario.consumers.create(
        "update-consumer", dependencies=(tracking,), targets=("claude",)
    )
    manifest = load_yaml(consumer.root / "apm.yml")
    manifest["dependencies"]["mcp"] = [
        {"name": "update-srv", "registry": False, "transport": "stdio", "command": "update-srv"}
    ]
    dump_yaml(manifest, consumer.root / "apm.yml")
    _run_success(
        scenario,
        consumer,
        (*_INSTALL_ARGS, "--target", "claude"),
        environment=source.environment,
        scenario_id="update-after-deploy-install",
    )

    revision_b = _publish_revision(scenario, source, "b")
    mcp_config = consumer.root / ".mcp.json"
    mcp_config.unlink()
    mcp_config.mkdir()
    failed = scenario.runner.run(
        ("update", "--yes", "--parallel-downloads", "0"),
        scenario_id="update-after-deploy-mcp-failure",
        cwd=consumer.root,
        env=source.environment,
    )

    assert failed.returncode != 0, _result_evidence(failed)
    deployed = consumer.root / ".claude/skills/update-kit/SKILL.md"
    assert "revision-b" in deployed.read_text(encoding="ascii"), _result_evidence(failed)
    locked = LockFile.read(consumer.root / "apm.lock.yaml")
    assert locked is not None
    assert [dep.resolved_commit for dep in locked.get_package_dependencies()] == [revision_b.sha], (
        _result_evidence(failed)
    )
