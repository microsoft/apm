"""Command-boundary tests for uninstall selection failures."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from apm_cli.codex_plugins.client import CodexNativeError
from apm_cli.commands.uninstall.cli import _cleanup_stale_lsp, uninstall
from apm_cli.commands.uninstall.engine import (
    IntegrationCleanupOutcome,
    LocalSlotRefresh,
    _activate_staged_local_refresh,
    _recover_local_refresh_backups,
    _stage_shared_local_survivors,
)
from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.utils.path_security import PathTraversalError
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.utils.artifact_snapshot import ArtifactSnapshot, assert_unchanged

pytestmark = pytest.mark.component


def _write_manifest(project: Path, dependencies: Sequence[object]) -> None:
    dump_yaml(
        {
            "name": "uninstall-selection-test",
            "version": "1.0.0",
            "dependencies": {"apm": list(dependencies)},
        },
        project / "apm.yml",
    )


def test_native_codex_refusal_reports_retained_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A native refusal must name its cause and retained APM state, not filesystem failure."""
    package = "owner/installed"
    _write_manifest(tmp_path, [package])
    dependency = LockedDependency(repo_url=package)
    lock_path = tmp_path / "apm.lock.yaml"
    LockFile(dependencies={dependency.get_unique_key(): dependency}).write(lock_path)
    content = tmp_path / "apm_modules/owner/installed/SKILL.md"
    content.parent.mkdir(parents=True)
    content.write_text("owned package")
    before = {path: path.read_bytes() for path in (tmp_path / "apm.yml", lock_path, content)}
    monkeypatch.chdir(tmp_path)
    with (
        patch("apm_cli.commands.uninstall.cli._fire_uninstall_scripts"),
        patch(
            "apm_cli.codex_plugins.registrar.remove_codex_plugins",
            side_effect=CodexNativeError("Retire customized native settings using Codex."),
        ),
    ):
        result = CliRunner().invoke(uninstall, [package])
    assert result.exit_code == 1
    output = " ".join(result.output.split())
    assert "Codex native removal incomplete" in output
    assert "Retire customized native settings using Codex." in output
    assert "APM package files, declarations, and lockfile ownership were retained" in output
    assert "Traceback" not in output
    assert before == {path: path.read_bytes() for path in before}


def test_global_lsp_cleanup_failure_uses_global_recovery_command(tmp_path: Path) -> None:
    """User-scope cleanup must not prescribe a project-scope reinstall."""
    logger = MagicMock()
    with patch(
        "apm_cli.install.lsp.integration.reconcile_lsp_after_uninstall",
        side_effect=OSError("foreign config"),
    ):
        updated, error = _cleanup_stale_lsp(
            apm_package=MagicMock(),
            manifest_path=tmp_path / "apm.yml",
            lockfile=MagicMock(),
            lockfile_path=tmp_path / "apm.lock.yaml",
            modules_dir=tmp_path / "apm_modules",
            deploy_root=tmp_path,
            user_scope=True,
            logger=logger,
        )

    assert updated is False
    assert isinstance(error, OSError)
    message = logger.error.call_args.args[0]
    assert "'apm install --global'" in message
    assert not (tmp_path / "apm.lock.yaml").exists()


def test_uninstall_help_points_to_actionable_dependency_keys() -> None:
    """The terminal discovery surface names the inventory source."""
    result = CliRunner().invoke(uninstall, ["--help"])

    assert result.exit_code == 0
    normalized_output = " ".join(result.output.split())
    assert "direct locked keys from 'apm deps list'" in normalized_output
    assert "pre-uninstall scripts still run" in normalized_output


def test_missing_identifier_exits_nonzero_without_scripts_or_writes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A no-match result is a scriptable failure and an atomic no-op."""
    project = tmp_path / "project"
    project.mkdir()
    _write_manifest(project, ["owner/installed"])
    before = ArtifactSnapshot.capture(project)
    monkeypatch.chdir(project)

    with patch("apm_cli.commands.uninstall.cli._fire_uninstall_scripts") as fire_scripts:
        result = CliRunner().invoke(uninstall, ["owner/missing"])

    assert result.exit_code != 0
    assert "no changes were made" in result.output.lower()
    assert_unchanged(before, ArtifactSnapshot.capture(project))
    fire_scripts.assert_not_called()


def test_partial_batch_failure_is_atomic(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One missing requested package prevents removal of every matched package."""
    project = tmp_path / "project"
    project.mkdir()
    _write_manifest(project, ["owner/installed"])
    before = ArtifactSnapshot.capture(project)
    monkeypatch.chdir(project)

    with patch("apm_cli.commands.uninstall.cli._fire_uninstall_scripts") as fire_scripts:
        result = CliRunner().invoke(
            uninstall,
            ["owner/installed", "owner/missing"],
        )

    assert result.exit_code != 0
    assert "no changes were made" in result.output.lower()
    assert_unchanged(before, ArtifactSnapshot.capture(project))
    fire_scripts.assert_not_called()


def test_portable_alias_without_lock_has_actionable_read_only_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A missing alias mapping explains how to restore or bypass the lock."""
    project = tmp_path / "project"
    project.mkdir()
    _write_manifest(project, ["../packages/Local Package"])
    before = ArtifactSnapshot.capture(project)
    monkeypatch.chdir(project)

    with patch("apm_cli.commands.uninstall.cli._fire_uninstall_scripts") as fire_scripts:
        result = CliRunner().invoke(uninstall, ["_local/Local Package"])

    normalized_output = " ".join(result.output.split())
    assert result.exit_code != 0
    assert "regenerate apm.lock.yaml" in normalized_output
    assert "exact path from apm.yml" in normalized_output
    assert str(tmp_path) not in result.output
    assert_unchanged(before, ArtifactSnapshot.capture(project))
    fire_scripts.assert_not_called()


def test_ambiguous_alias_exits_nonzero_without_leaking_paths_or_writes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Duplicate local aliases fail closed and direct users to the manifest."""
    project = tmp_path / "project"
    project.mkdir()
    first = "../one/Shared Package"
    second = "../two/Shared Package"
    alias = "_local/Shared Package"
    _write_manifest(project, [first, second])
    locked_dependencies = {}
    for path in (first, second):
        dependency = LockedDependency(
            repo_url=alias,
            source="local",
            local_path=path,
        )
        locked_dependencies[dependency.get_unique_key()] = dependency
    LockFile(dependencies=locked_dependencies).write(project / "apm.lock.yaml")
    before = ArtifactSnapshot.capture(project)
    monkeypatch.chdir(project)

    with patch("apm_cli.commands.uninstall.cli._fire_uninstall_scripts") as fire_scripts:
        result = CliRunner().invoke(uninstall, [alias])

    assert result.exit_code != 0
    assert "ambiguous" in result.output.lower()
    assert "exact path from apm.yml" in result.output.lower()
    assert str(tmp_path) not in result.output
    assert_unchanged(before, ArtifactSnapshot.capture(project))
    fire_scripts.assert_not_called()


def test_windows_duplicate_declaration_reports_only_portable_alias(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A duplicate exact Windows declaration is removed whole (#3693) and named
    without host path leakage."""
    project = tmp_path / "project"
    project.mkdir()
    declared_path = r"C:\Users\runner\Shared Package"
    _write_manifest(project, [declared_path, declared_path])
    monkeypatch.chdir(project)

    result = CliRunner().invoke(uninstall, [declared_path])

    assert result.exit_code == 0, result.output
    assert "_local/Shared Package" in result.output
    assert declared_path not in result.output
    assert declared_path not in (project / "apm.yml").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "declared_path_factory",
    (
        lambda root: str(root / "source" / "Local Package"),
        lambda _root: r"C:\Users\runner\Local Package",
    ),
)
def test_successful_alias_uses_portable_lifecycle_payloads(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    declared_path_factory: Callable[[Path], str],
) -> None:
    """Pre/post events and diagnostics never expose a selected absolute path."""
    project = tmp_path / "project"
    project.mkdir()
    declared_path = declared_path_factory(tmp_path)
    alias = "_local/Local Package"
    _write_manifest(project, [declared_path])
    dependency = LockedDependency(
        repo_url=alias,
        source="local",
        local_path=declared_path,
    )
    LockFile(dependencies={dependency.get_unique_key(): dependency}).write(
        project / "apm.lock.yaml"
    )
    monkeypatch.chdir(project)

    with (
        patch("apm_cli.commands.uninstall.cli._fire_uninstall_scripts") as fire_scripts,
        patch(
            "apm_cli.commands.uninstall.cli._remove_packages_from_disk",
            return_value=0,
        ),
        patch(
            "apm_cli.commands.uninstall.cli._cleanup_transitive_orphans",
            return_value=(0, set()),
        ),
        patch(
            "apm_cli.commands.uninstall.cli._sync_integrations_after_uninstall",
            return_value=IntegrationCleanupOutcome({}, {}, [], 0),
        ),
        patch("apm_cli.commands.uninstall.cli._cleanup_stale_mcp"),
    ):
        result = CliRunner().invoke(uninstall, [alias])

    assert result.exit_code == 0, result.output
    assert declared_path not in result.output
    assert fire_scripts.call_count == 2
    assert all(call.kwargs["packages"] == (alias,) for call in fire_scripts.call_args_list)


@pytest.mark.windows_compat
def test_mcp_cleanup_failure_preserves_lock_and_live_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Uninstall must not persist dropped ownership when native cleanup would fail."""
    project = tmp_path / "project"
    project.mkdir()
    package = "owner/installed"
    _write_manifest(project, [package])
    dependency = LockedDependency(repo_url=package)
    lock_path = project / "apm.lock.yaml"
    LockFile(
        dependencies={dependency.get_unique_key(): dependency},
        mcp_servers=["owned-server"],
        mcp_target_servers={"antigravity": ["owned-server"]},
    ).write(lock_path)
    config_path = project / ".agents" / "mcp_config.json"
    config_path.parent.mkdir()
    config_path.write_text(
        '{"mcpServers":["malformed"]}',
        encoding="utf-8",
    )
    lock_before = lock_path.read_bytes()
    config_before = config_path.read_bytes()
    monkeypatch.chdir(project)

    with (
        patch("apm_cli.commands.uninstall.cli._fire_uninstall_scripts"),
        patch(
            "apm_cli.commands.uninstall.cli._remove_packages_from_disk",
            return_value=0,
        ),
        patch(
            "apm_cli.commands.uninstall.cli._cleanup_transitive_orphans",
            return_value=(0, set()),
        ),
        patch(
            "apm_cli.commands.uninstall.cli._sync_integrations_after_uninstall",
            return_value=IntegrationCleanupOutcome({}, {}, [], 0),
        ),
    ):
        result = CliRunner().invoke(uninstall, [package])

    # The #5593 transaction contract: the uninstall preflight refuses the config it
    # could not rewrite before any change, instead of failing after the removal.
    assert result.exit_code == 1
    output = " ".join(result.output.split())
    assert output.count("its 'mcpServers' table is not an object.") == 1
    assert output.count("Uninstall refused before any change.") == 1
    assert lock_path.read_bytes() == lock_before
    assert config_path.read_bytes() == config_before


def test_preserved_hook_makes_completed_package_removal_nonzero(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Incomplete managed-hook cleanup must not report complete success."""
    project = tmp_path / "project"
    project.mkdir()
    package = "owner/installed"
    _write_manifest(project, [package])
    dependency = LockedDependency(repo_url=package)
    LockFile(dependencies={dependency.get_unique_key(): dependency}).write(
        project / "apm.lock.yaml"
    )
    monkeypatch.chdir(project)

    with (
        patch("apm_cli.commands.uninstall.cli._fire_uninstall_scripts"),
        patch(
            "apm_cli.commands.uninstall.cli._remove_packages_from_disk",
            return_value=0,
        ),
        patch(
            "apm_cli.commands.uninstall.cli._cleanup_transitive_orphans",
            return_value=(0, set()),
        ),
        patch(
            "apm_cli.commands.uninstall.cli._sync_integrations_after_uninstall",
            return_value=IntegrationCleanupOutcome(
                {},
                {},
                [".copilot/hooks/preserved.json"],
                1,
            ),
        ),
        patch("apm_cli.commands.uninstall.cli._cleanup_stale_mcp"),
    ):
        result = CliRunner().invoke(uninstall, [package])

    assert result.exit_code == 1
    assert "managed hook cleanup is incomplete" in result.output
    assert "Uninstall complete" not in result.output


@pytest.mark.parametrize("failure", [None, "lock", "receipt"])
def test_survivor_receipts_bind_only_after_successful_final_lock_persistence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str | None
) -> None:
    removed, survivor = "owner/removed", "owner/survivor"
    _write_manifest(tmp_path, [removed, survivor])
    lock_path = tmp_path / "apm.lock.yaml"
    LockFile(
        dependencies={key: LockedDependency(repo_url=key) for key in (removed, survivor)}
    ).write(lock_path)
    before = lock_path.read_bytes()
    monkeypatch.chdir(tmp_path)
    session = MagicMock()
    original_write = LockFile.write

    def persist(lockfile: LockFile, path: Path) -> None:
        if failure == "lock":
            raise OSError("injected final lock persistence failure")
        original_write(lockfile, path)

    def bind(lockfile: LockFile) -> None:
        assert set(LockFile.read(lock_path).dependencies) == {survivor}
        assert lock_path.read_bytes() == lockfile.to_yaml().encode("utf-8")
        if failure == "receipt":
            raise OSError("injected receipt publication failure")

    session.bind_committed_claims.side_effect = bind
    with (
        patch("apm_cli.commands.uninstall.cli._fire_uninstall_scripts"),
        patch("apm_cli.commands.uninstall.cli._remove_packages_from_disk", return_value=0),
        patch(
            "apm_cli.commands.uninstall.cli._cleanup_transitive_orphans", return_value=(0, set())
        ),
        patch(
            "apm_cli.commands.uninstall.cli._sync_integrations_after_uninstall",
            return_value=IntegrationCleanupOutcome({}, {}, [], 0, session),
        ),
        patch.object(LockFile, "write", autospec=True, side_effect=persist),
    ):
        result = CliRunner().invoke(uninstall, [removed])
    if failure == "lock":
        session.bind_committed_claims.assert_not_called()
        assert lock_path.read_bytes() == before
        assert "Failed to update lockfile" in result.output
    else:
        session.bind_committed_claims.assert_called_once()
        assert result.exit_code == (1 if failure == "receipt" else 0), result.output
        if failure == "receipt":
            assert "injected receipt publication failure" in result.output
            assert "Uninstall complete" not in result.output


@pytest.mark.parametrize("survivor_mode", ("missing", "malformed"))
def test_shared_slot_staging_failure_is_nonzero_and_read_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    survivor_mode: str,
) -> None:
    """An unavailable survivor aborts before scripts or manifest mutation."""
    project = tmp_path / "project"
    project.mkdir()
    removed_path = "../one/Shared Package"
    missing_survivor = "../missing/Shared Package"
    alias = "_local/Shared Package"
    _write_manifest(project, [removed_path, missing_survivor])
    dependencies = {}
    for declared_path in (removed_path, missing_survivor):
        dependency = LockedDependency(
            repo_url=alias,
            source="local",
            local_path=declared_path,
        )
        dependencies[dependency.get_unique_key()] = dependency
    LockFile(dependencies=dependencies).write(project / "apm.lock.yaml")
    installed = project / "apm_modules" / "_local" / "Shared Package"
    installed.mkdir(parents=True)
    (installed / "apm.yml").write_text(
        "name: stale-shared\nversion: 1.0.0\n",
        encoding="ascii",
    )
    if survivor_mode == "malformed":
        survivor = tmp_path / "missing" / "Shared Package"
        survivor.mkdir(parents=True)
        (survivor / "apm.yml").write_text("name: [\n", encoding="ascii")
    before = ArtifactSnapshot.capture(project)
    monkeypatch.chdir(project)

    with patch("apm_cli.commands.uninstall.cli._fire_uninstall_scripts") as fire_scripts:
        result = CliRunner().invoke(uninstall, [removed_path])

    assert result.exit_code != 0
    assert "could not be staged" in " ".join(result.output.split())
    assert str(tmp_path) not in result.output
    assert_unchanged(before, ArtifactSnapshot.capture(project))
    assert fire_scripts.call_count == 1
    assert fire_scripts.call_args.args[0] == "pre-uninstall"


def test_exact_uninstall_fails_when_multiple_shared_slot_survivors_remain(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exact selection does not guess which of two physical survivors wins."""
    project = tmp_path / "project"
    project.mkdir()
    declared_paths = [
        "../one/Shared Package",
        "../two/Shared Package",
        "../three/Shared Package",
    ]
    alias = "_local/Shared Package"
    _write_manifest(project, declared_paths)
    dependencies = {}
    for declared_path in declared_paths:
        dependency = LockedDependency(
            repo_url=alias,
            source="local",
            local_path=declared_path,
        )
        dependencies[dependency.get_unique_key()] = dependency
    LockFile(dependencies=dependencies).write(project / "apm.lock.yaml")
    # Installed state: without apm_modules/ the offline still-needed check
    # refuses first, since the survivors' sources cannot prove ../one unused.
    (project / "apm_modules").mkdir()
    before = ArtifactSnapshot.capture(project)
    monkeypatch.chdir(project)

    result = CliRunner().invoke(uninstall, [declared_paths[0]])

    assert result.exit_code != 0
    normalized = " ".join(result.output.split())
    assert "at most one declaration remains" in normalized
    assert str(tmp_path) not in result.output
    assert_unchanged(before, ArtifactSnapshot.capture(project))


def test_pre_uninstall_manifest_edits_are_reloaded_and_preserved(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A pre hook may add unrelated dependencies without stale overwrite."""
    project = tmp_path / "project"
    project.mkdir()
    _write_manifest(project, ["owner/installed"])
    dependency = LockedDependency(repo_url="owner/installed")
    LockFile(dependencies={dependency.get_unique_key(): dependency}).write(
        project / "apm.lock.yaml"
    )
    monkeypatch.chdir(project)

    def fire_script(event_name: str, **_kwargs: object) -> None:
        if event_name != "pre-uninstall":
            return
        manifest = load_yaml(project / "apm.yml")
        manifest["dependencies"]["apm"].append("owner/added-by-hook")
        dump_yaml(manifest, project / "apm.yml")

    with (
        patch(
            "apm_cli.commands.uninstall.cli._fire_uninstall_scripts",
            side_effect=fire_script,
        ),
        patch(
            "apm_cli.commands.uninstall.cli._remove_packages_from_disk",
            return_value=0,
        ),
        patch(
            "apm_cli.commands.uninstall.cli._cleanup_transitive_orphans",
            return_value=(0, set()),
        ),
        patch(
            "apm_cli.commands.uninstall.cli._sync_integrations_after_uninstall",
            return_value=IntegrationCleanupOutcome({}, {}, [], 0),
        ),
        patch("apm_cli.commands.uninstall.cli._cleanup_stale_mcp"),
    ):
        result = CliRunner().invoke(uninstall, ["owner/installed"])

    assert result.exit_code == 0, result.output
    assert load_yaml(project / "apm.yml")["dependencies"]["apm"] == ["owner/added-by-hook"]


def test_duplicate_identifier_removes_manifest_entry_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Repeated equivalent arguments remain idempotent within one command."""
    project = tmp_path / "project"
    project.mkdir()
    package = "owner/installed"
    _write_manifest(project, [package])
    dependency = LockedDependency(repo_url=package)
    LockFile(dependencies={dependency.get_unique_key(): dependency}).write(
        project / "apm.lock.yaml"
    )
    monkeypatch.chdir(project)

    with (
        patch("apm_cli.commands.uninstall.cli._fire_uninstall_scripts") as fire_scripts,
        patch(
            "apm_cli.commands.uninstall.cli._remove_packages_from_disk",
            return_value=0,
        ),
        patch(
            "apm_cli.commands.uninstall.cli._cleanup_transitive_orphans",
            return_value=(0, set()),
        ),
        patch(
            "apm_cli.commands.uninstall.cli._sync_integrations_after_uninstall",
            return_value=IntegrationCleanupOutcome({}, {}, [], 0),
        ),
        patch("apm_cli.commands.uninstall.cli._cleanup_stale_mcp"),
    ):
        result = CliRunner().invoke(uninstall, [package, package])

    assert result.exit_code == 0, result.output
    assert load_yaml(project / "apm.yml")["dependencies"]["apm"] == []
    assert fire_scripts.call_count == 2
    assert all(call.kwargs["packages"] == (package,) for call in fire_scripts.call_args_list)


def test_interrupted_local_refresh_backup_is_recovered(
    tmp_path: Path,
) -> None:
    """A deterministic backup restores the package slot on the next run."""
    modules_dir = tmp_path / "apm_modules"
    local_root = modules_dir / "_local"
    backup = local_root / ".Shared Package.apm-uninstall-backup"
    backup.mkdir(parents=True)
    (backup / "apm.yml").write_text(
        "name: shared\nversion: 1.0.0\n",
        encoding="ascii",
    )
    logger = MagicMock()

    _recover_local_refresh_backups(modules_dir, logger)

    restored = local_root / "Shared Package"
    assert restored.is_dir()
    assert not backup.exists()
    logger.progress.assert_called_once()


def test_local_refresh_staging_accepts_native_agent_plugin_without_apm_yml(
    tmp_path: Path,
) -> None:
    """Uninstall survivor staging consumes native validation projection."""
    from apm_cli.agent_plugins import PLUGIN_SCHEMA_ID

    modules_dir = tmp_path / "apm_modules"
    install_path = modules_dir / "_local" / "native-plugin"
    project_root = tmp_path / "project"
    project_root.mkdir()
    parsed = MagicMock()
    parsed.get_install_path.return_value = install_path
    survivor = MagicMock()
    survivor.get_unique_key.return_value = "local:native-plugin"

    def copy_native_plugin(_survivor, staged_path, *_args, **_kwargs):
        staged_path.mkdir(parents=True)
        (staged_path / "plugin.json").write_text(
            f'{{"$schema":"{PLUGIN_SCHEMA_ID}","name":"native.plugin","version":"1.0.0"}}',
            encoding="ascii",
        )
        return staged_path

    with (
        patch("apm_cli.commands.uninstall.engine._parse_dependency_entry", return_value=parsed),
        patch(
            "apm_cli.commands.uninstall.engine._surviving_local_refs_at_install_path",
            return_value=[survivor],
        ),
        patch(
            "apm_cli.install.phases.local_content._copy_local_package",
            side_effect=copy_native_plugin,
        ),
    ):
        refreshes = _stage_shared_local_survivors(
            [object()],
            [survivor],
            modules_dir,
            project_root,
            MagicMock(),
        )

    assert refreshes[install_path].staged_path.is_dir()
    assert not (refreshes[install_path].staged_path / "apm.yml").exists()


def test_local_refresh_activation_rejects_outside_install_path(
    tmp_path: Path,
) -> None:
    """Rename activation reasserts containment at its own boundary."""
    modules_dir = tmp_path / "apm_modules"
    staged = modules_dir / "_local" / ".apm-uninstall-refresh-test"
    staged.mkdir(parents=True)
    refresh = LocalSlotRefresh(
        install_path=tmp_path.parent / "outside",
        staged_path=staged,
        survivor_keys=("survivor",),
    )

    with pytest.raises(PathTraversalError):
        _activate_staged_local_refresh(refresh, modules_dir)
