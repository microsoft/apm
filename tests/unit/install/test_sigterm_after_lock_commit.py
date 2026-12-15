"""A SIGTERM after the install's lockfile commit finishes the install (#6457)."""

from __future__ import annotations

import contextlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.core.termination import request_termination
from apm_cli.deps.lockfile_write_authority import (
    LockfileWriter,
    flush_lockfile_writes,
    lockfile_write_scope,
    stage_lockfile,
)
from apm_cli.install.pipeline import _run_phase
from apm_cli.install.transaction import InstallTransaction
from apm_cli.integration import write_seam
from apm_cli.models.results import InstallResult

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-LAW-transaction.failed_command_preserves_state"),
]


def _sigterm(*, dropped: bool) -> None:
    with contextlib.suppress(KeyboardInterrupt) if dropped else contextlib.nullcontext():
        request_termination()


@pytest.mark.parametrize("dropped", [False, True], ids=["delivered", "dropped"])
@pytest.mark.parametrize("gap", ["after_flush", "after_scope"])
def test_a_sigterm_after_the_lockfile_commit_finishes_the_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dropped: bool, gap: str
) -> None:
    """Once the lockfile is on disk, a SIGTERM (delivered, or dropped by a finalizer) cannot
    roll back: after native registration flushed it, or after the writer scope closed and
    before the CLI completes the transaction. Lockfile, deployed files and manifest agree."""
    monkeypatch.setenv("APM_HOME", str(tmp_path / "apm-home"))
    project = tmp_path / "project"
    lock, deployed, manifest = project / "apm.lock.yaml", project / "a.md", project / "apm.yml"
    project.mkdir()
    manifest.write_text("name: p\n", encoding="utf-8")
    transaction = InstallTransaction(
        manifest_path=manifest,
        apm_modules_dir=project / "apm_modules",
        validation=None,
        logger=None,
        acquire_lock=False,
    )
    # Before the fix the interrupt escaped here and rolled the manifest back.
    with contextlib.suppress(KeyboardInterrupt):
        try:  # the install command's own rollback guard
            with lockfile_write_scope(LockfileWriter.INSTALL):
                transaction.journal_deploy_writes()
                write_seam.write_text_lf(deployed, "a\n")
                transaction.publish_manifest("name: p\ndependencies: {}\n")
                stage_lockfile(lock, "lockfile_version: '1'\n")
                transaction.release_deploy_targets()
                flush_lockfile_writes()
                if gap == "after_flush":
                    _sigterm(dropped=dropped)
                    _run_phase(
                        "finalize", SimpleNamespace(run=lambda _ctx: None), SimpleNamespace()
                    )
            if gap == "after_scope":
                _sigterm(dropped=dropped)
            transaction.commit(InstallResult())
        except BaseException:
            transaction.rollback()
            raise

    assert transaction.committed
    assert lock.read_text(encoding="utf-8") == "lockfile_version: '1'\n"
    assert deployed.read_text(encoding="utf-8") == "a\n"
    assert manifest.read_text(encoding="utf-8") == "name: p\ndependencies: {}\n"
