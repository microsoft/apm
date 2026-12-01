"""Component contract for uninstall hook-cleanup failures."""

import os
from collections.abc import Callable
from pathlib import Path

import pytest
from click.testing import CliRunner, Result

from apm_cli.commands.uninstall.cli import uninstall
from apm_cli.core.deployment_ledger import (
    DeploymentLedgerCodec,
)
from apm_cli.core.deployment_state import (
    DeploymentLedger,
    DeploymentLocator,
    DeploymentRecord,
    LocatorKind,
)
from apm_cli.core.remediation import INTEGRATIONS_UNSYNCED
from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.utils.content_hash import compute_file_hash
from apm_cli.utils.yaml_io import dump_yaml
from tests.utils.deployment_evidence import seed_receipts

pytestmark = pytest.mark.component


def _prepare_hook_install(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    hook_content: str = '{"version": 1}\n',
) -> tuple[str, Path]:
    """Create one lock-backed Copilot hook installation.

    As on the machine that installed it, the hook carries a local deployment
    receipt: cleanup deletes a lockfile-listed file only with deployment
    evidence (req-lk-024, #3701). The locked package is not fetchable here,
    so no render of it is available.
    """
    package = "owner/installed"
    hook_path = ".github/hooks/installed-hooks.json"
    hook_file = tmp_path / hook_path
    hook_file.parent.mkdir(parents=True)
    hook_file.write_text(hook_content, encoding="ascii")
    dump_yaml(
        {
            "name": "hook-cleanup-failure",
            "version": "1.0.0",
            "targets": ["copilot"],
            "dependencies": {"apm": [package]},
        },
        tmp_path / "apm.yml",
    )
    dependency = LockedDependency(repo_url=package, deployed_files=[hook_path])
    dependency_key = dependency.get_unique_key()
    locator = DeploymentLocator(
        kind=LocatorKind.PROJECT_RELATIVE,
        target="copilot",
        value=hook_path,
        runtime=None,
        scope="project",
    )
    record = DeploymentRecord(
        locator=locator,
        owners=(dependency_key,),
        active_owner=dependency_key,
        content_hash=compute_file_hash(hook_file),
    )
    LockFile(
        dependencies={dependency_key: dependency},
        deployment_ledger=DeploymentLedger(records={locator.key: record}),
        _deployments_present=True,
    ).write(tmp_path / "apm.lock.yaml")
    seed_receipts(tmp_path, [hook_file], target="copilot", owner=dependency_key)
    monkeypatch.setattr("apm_cli.integration.cleanup._render_locked", lambda *_a, **_k: None)
    return package, hook_file


def _assert_incomplete_cleanup(result: Result, hook_file: Path) -> None:
    """Assert the user-visible incomplete-cleanup contract."""
    assert result.exit_code == 1
    assert hook_file.exists()
    text = " ".join(result.output.split())
    assert text.count("Kept managed hook path ") == 1, text  # I9: named once
    assert (
        "APM could not clean its hook entries, so it left the file as it was. Repair it, or "
        "replace a linked one with a regular file, then rerun the command to finish cleanup."
    ) in text, text
    assert "managed hook cleanup is incomplete" in result.output
    assert "Uninstall complete" not in result.output


def _inject_after_target_preflight(
    monkeypatch: pytest.MonkeyPatch, callback: Callable[[], int]
) -> None:
    """Race target cleanup after its gate, independently of disk-removal ordering."""
    from importlib import import_module

    command = import_module("apm_cli.commands.uninstall.cli")
    original = command._abort_if_retained_target_cleanup_paths

    def after_preflight(*args, **kwargs) -> None:
        original(*args, **kwargs)
        callback()

    monkeypatch.setattr(command, "_abort_if_retained_target_cleanup_paths", after_preflight)


def test_uninstall_reports_real_managed_hook_unlink_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A HookIntegrator unlink failure reaches the CLI as a nonzero outcome."""
    package, hook_file = _prepare_hook_install(tmp_path, monkeypatch)
    original_unlink = os.unlink
    failure_active = False
    hook_identity = None
    failed: list[str] = []

    def fail_hook_unlink(path, *args, dir_fd=None, **kwargs) -> None:
        # Cleanup deletes relative to a pinned directory (os.unlink(name, dir_fd=...),
        # #5720) or by path: fail either spelling of the hook file, by identity.
        if failure_active and hook_identity is not None:
            try:
                info = os.stat(path, dir_fd=dir_fd, follow_symlinks=False)
            except OSError:
                info = None
            if info is not None and (info.st_dev, info.st_ino) == hook_identity:
                failed.append("pinned" if dir_fd is not None else "path")
                raise OSError("simulated hook unlink failure")
        if dir_fd is None:
            original_unlink(path, *args, **kwargs)
        else:
            original_unlink(path, *args, dir_fd=dir_fd, **kwargs)

    def recreate_hook_after_preflight(*_args, **_kwargs) -> int:
        nonlocal failure_active
        hook_file.parent.mkdir(parents=True, exist_ok=True)
        hook_file.write_text('{"version": 1}\n', encoding="ascii")
        nonlocal hook_identity
        stat = hook_file.stat()
        hook_identity = (stat.st_dev, stat.st_ino)
        failure_active = True
        return 0

    monkeypatch.setattr(os, "unlink", fail_hook_unlink)
    monkeypatch.setattr(os, "supports_dir_fd", {*os.supports_dir_fd, fail_hook_unlink})
    _inject_after_target_preflight(monkeypatch, recreate_hook_after_preflight)
    monkeypatch.chdir(tmp_path)

    result = CliRunner().invoke(uninstall, [package])

    assert failed, "the injected unlink failure never fired"
    _assert_incomplete_cleanup(result, hook_file)


def test_uninstall_preserves_hook_replaced_after_provenance_preflight(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A user replacement racing cleanup fails the final provenance gate."""
    package, hook_file = _prepare_hook_install(tmp_path, monkeypatch)
    user_content = '{"user": "replacement"}\n'

    def replace_hook_after_preflight(*_args, **_kwargs) -> int:
        hook_file.parent.mkdir(parents=True, exist_ok=True)
        hook_file.write_text(user_content, encoding="ascii")
        return 0

    _inject_after_target_preflight(monkeypatch, replace_hook_after_preflight)
    monkeypatch.chdir(tmp_path)

    result = CliRunner().invoke(uninstall, [package])

    _assert_incomplete_cleanup(result, hook_file)
    assert hook_file.read_text(encoding="ascii") == user_content
    assert "edited since APM deployed it" in result.output


def test_uninstall_preserves_symlink_replaced_after_provenance_preflight(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A user symlink racing cleanup must pass through the provenance gate."""
    package, hook_file = _prepare_hook_install(tmp_path, monkeypatch, hook_content="")
    outside_file = tmp_path / "user-hook.json"
    user_content = '{"user": "outside"}\n'
    outside_file.write_text(user_content, encoding="ascii")

    def replace_hook_with_symlink(*_args, **_kwargs) -> int:
        hook_file.parent.mkdir(parents=True, exist_ok=True)
        hook_file.symlink_to(outside_file)
        return 0

    _inject_after_target_preflight(monkeypatch, replace_hook_with_symlink)
    monkeypatch.chdir(tmp_path)

    result = CliRunner().invoke(uninstall, [package])

    _assert_incomplete_cleanup(result, hook_file)
    assert hook_file.is_symlink()
    assert outside_file.read_text(encoding="ascii") == user_content
    assert "replaced by a symlink" in result.output


def test_uninstall_reports_integration_cleanup_exception_nonzero(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An integration exception is actionable and never reports success."""
    package, _hook_file = _prepare_hook_install(tmp_path, monkeypatch)

    def fail_integration_cleanup(*_args, **_kwargs) -> None:
        raise OSError("sensitive internal detail")

    monkeypatch.setattr(
        "apm_cli.commands.uninstall.cli._sync_integrations_after_uninstall",
        fail_integration_cleanup,
    )
    monkeypatch.chdir(tmp_path)

    result = CliRunner().invoke(uninstall, [package])

    assert result.exit_code == 1
    assert "Integration cleanup did not finish" in result.output
    assert INTEGRATIONS_UNSYNCED.sentence() in result.output
    assert "sensitive internal detail" not in result.output
    assert "Uninstall complete" not in result.output


def test_cleanup_snapshot_prefers_canonical_ledger_hash() -> None:
    """Divergent compatibility hashes cannot override canonical provenance."""
    hook_path = ".github/hooks/installed-hooks.json"
    dependency = LockedDependency(
        repo_url="owner/installed",
        deployed_files=[hook_path],
        deployed_file_hashes={hook_path: "sha256:legacy"},
    )
    dependency_key = dependency.get_unique_key()
    locator = DeploymentLocator(
        kind=LocatorKind.PROJECT_RELATIVE,
        target="copilot",
        value=hook_path,
        runtime=None,
        scope="project",
    )
    record = DeploymentRecord(
        locator=locator,
        owners=(dependency_key,),
        active_owner=dependency_key,
        content_hash="sha256:canonical",
    )
    lockfile = LockFile(
        dependencies={dependency_key: dependency},
        deployment_ledger=DeploymentLedger(records={locator.key: record}),
        _deployments_present=True,
    )

    snapshot = DeploymentLedgerCodec.cleanup_snapshot(lockfile, {dependency_key})

    assert snapshot.paths == frozenset({hook_path})
    assert snapshot.hashes == {hook_path: "sha256:canonical"}


@pytest.mark.skipif(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="a read-only directory does not stop root or a Windows unlink",
)
def test_uninstall_reports_a_hook_its_directory_will_not_let_it_remove(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A real unlink failure (the hook's directory is read-only) fails the uninstall."""
    package, hook_file = _prepare_hook_install(tmp_path, monkeypatch)

    def lock_hook_directory_after_preflight(*_args, **_kwargs) -> int:
        hook_file.parent.mkdir(parents=True, exist_ok=True)
        hook_file.write_text('{"version": 1}\n', encoding="ascii")
        hook_file.parent.chmod(0o555)
        return 0

    _inject_after_target_preflight(monkeypatch, lock_hook_directory_after_preflight)
    monkeypatch.chdir(tmp_path)
    try:
        result = CliRunner().invoke(uninstall, [package])
    finally:
        hook_file.parent.chmod(0o755)

    _assert_incomplete_cleanup(result, hook_file)
