"""install-commit-order owner: the config files an install projects match what it writes (#4956)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.adapters.client.vscode import VSCodeClientAdapter
from apm_cli.core.scope import InstallScope
from apm_cli.core.target_detection import EffectiveTargetDecision
from apm_cli.deps.lockfile import LockFile
from apm_cli.install.commit_gate import refuse_unmanaged_files
from apm_cli.install.config_writes import (
    _materialized_roots,
    lsp_config_files,
    mcp_config_files,
    pipeline_config_files,
    writing_runtimes,
)
from apm_cli.install.lsp.integration import LspPreflight
from apm_cli.models.apm_package import APMPackage
from apm_cli.models.dependency.lsp import LSPDependency
from apm_cli.policy.schema import UnmanagedFilesPolicy

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-install-commit-order")]

_KIRO = ".kiro/settings/mcp.json"


def test_an_explicitly_selected_target_root_is_projected_before_it_exists(tmp_path: Path) -> None:
    decision = EffectiveTargetDecision(["kiro"], "--target")

    roots = _materialized_roots(decision, user_scope=False)

    assert mcp_config_files(["kiro"], project_root=tmp_path, user_scope=False) == ()
    assert mcp_config_files(
        ["kiro"], project_root=tmp_path, user_scope=False, materialized_roots=roots
    ) == (_KIRO,)
    assert _materialized_roots(decision, user_scope=True) == []


def test_projecting_a_vscode_config_never_creates_the_directory(tmp_path: Path) -> None:
    mcp_config_files(["vscode"], project_root=tmp_path, user_scope=False)

    assert not (tmp_path / ".vscode").exists()
    assert VSCodeClientAdapter(project_root=tmp_path).peek_config_path() == str(
        tmp_path / ".vscode" / "mcp.json"
    )


def test_a_dependency_restricted_to_claude_does_not_reach_kiro() -> None:
    restricted = SimpleNamespace(name="srv", targets=["claude"])

    assert writing_runtimes(["claude", "kiro"], [restricted], None) == ["claude"]
    assert writing_runtimes(["claude", "kiro"], [SimpleNamespace(name="all")], None) == [
        "claude",
        "kiro",
    ]


def test_a_runtime_that_holds_recorded_servers_stays_projected() -> None:
    restricted = SimpleNamespace(name="srv", targets=["claude"])
    lock = SimpleNamespace(mcp_target_servers={"kiro": ["old"], "claude": []})

    assert writing_runtimes(["claude", "kiro"], [restricted], lock) == ["claude", "kiro"]


def test_lsp_configs_are_projected_only_for_lsp_runtimes_a_server_reaches(tmp_path: Path) -> None:
    server = LSPDependency.from_dict(
        {"name": "srv", "command": "srv-ls", "extensionToLanguage": {".x": "x"}}
    )

    assert lsp_config_files(
        ["cursor", "claude", "copilot"], [server], project_root=tmp_path, user_scope=False
    ) == (".github/lsp.json", ".claude/skills/apm-lsp/.claude-plugin/plugin.json")
    assert lsp_config_files(["copilot"], [], project_root=tmp_path, user_scope=False) == ()
    assert not (tmp_path / ".github").exists()


class _Logger:
    def __init__(self) -> None:
        self.violations: list[tuple[str, str]] = []

    def policy_violation(self, dep_ref: str, reason: str, severity: str, **_kw: object) -> None:
        self.violations.append((severity, f"{dep_ref} {reason}"))


def test_unmanaged_files_warn_reports_a_projected_config_without_blocking(tmp_path: Path) -> None:
    (tmp_path / ".kiro").mkdir()
    policy = SimpleNamespace(
        enforcement="block",
        unmanaged_files=UnmanagedFilesPolicy(action="warn"),
    )
    logger = _Logger()

    refuse_unmanaged_files(
        logger,
        policy,
        tmp_path,
        None,
        dry_run=False,
        projected_writes=(_KIRO,),
    )

    assert [severity for severity, _ref in logger.violations] == ["warn"]
    assert _KIRO in logger.violations[0][1]


def test_the_pipeline_projects_no_loose_lsp_config_for_a_native_plugin_of_this_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A native Claude plugin queued this run loads its LSP server itself (#4956)."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("APM_HOME", str(tmp_path / "apm-home"))
    (tmp_path / "apm.yml").write_text("name: root\nversion: 1.0.0\n", encoding="utf-8")
    lock_text = "lockfile_version: '1'\ndependencies:\n- repo_url: acme/native\n"
    lock_text += f"  resolved_commit: {'a' * 40}\n  depth: 1\n"
    (tmp_path / "apm.lock.yaml").write_text(lock_text, encoding="utf-8")
    lock = LockFile.read(tmp_path / "apm.lock.yaml")
    (dependency,) = lock.get_package_dependencies()
    package = dependency.to_dependency_ref().get_install_path(tmp_path / "apm_modules")
    package.mkdir(parents=True)
    server = "{name: native-ls, command: native-ls, extensionToLanguage: {'.n': n}}"
    (package / "apm.yml").write_text(
        f"name: native\nversion: 1.0.0\ndependencies:\n  lsp:\n  - {server}\n", encoding="utf-8"
    )

    def projected(native_keys: dict[str, frozenset[str]]) -> tuple[str, ...]:
        ctx = SimpleNamespace(
            lsp_preflight=LspPreflight(),
            target_decision=EffectiveTargetDecision(["claude", "copilot"], "--target"),
            scope=InstallScope.PROJECT,
            apm_package=APMPackage.from_apm_yml(tmp_path / "apm.yml"),
            apm_dir=tmp_path,
            project_root=tmp_path,
            source_root=tmp_path,
            existing_lockfile=lock,
            no_policy=True,
            claude_native_keys=native_keys,
            preview_mcp_dependencies=None,
        )
        return pipeline_config_files(ctx)

    assert projected({}) == (
        ".github/lsp.json",
        ".claude/skills/apm-lsp/.claude-plugin/plugin.json",
    )
    assert projected({dependency.get_unique_key(): frozenset({"claude", "copilot"})}) == ()
