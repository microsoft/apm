"""Selected-profile uninstall retires personal copies only after a saved lock, against
the owners the lock installed before (#6985 x #6970, T2 carry position 6).

At the CLI the profile path runs at user scope, which holds no personal state
(overlay_retire.retire_uninstalled returns early there), so these cells exercise the
real owner and replace only its collaborators: the lock write fault seam, the
personal-state reads, and the retirement itself.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from apm_cli.commands.uninstall.cli import _finish_selected_profile_uninstall
from apm_cli.deps.lockfile import LockedDependency, LockFile

pytestmark = [pytest.mark.component, pytest.mark.promise("P-INV-I7", "P-INV-I1")]


def _finish(tmp_path: Path, logger) -> None:
    manifest = tmp_path / "apm.yml"
    manifest.write_text("name: proj\nversion: 1.0.0\n", encoding="utf-8")
    lockfile = LockFile()
    lockfile.add_dependency(LockedDependency(repo_url="owner/kept", host="github.com"))
    _finish_selected_profile_uninstall(
        lockfile=lockfile,
        lockfile_path=tmp_path / "apm.lock.yaml",
        lock_updated=True,
        retained_count=1,
        labels=("owner/kept",),
        scope=None,
        manifest_path=manifest,
        logger=logger,
        verbose=False,
        deploy_root=tmp_path,
    )


@pytest.fixture
def retirements(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """Every personal retirement the owner asks for, with the ``before`` it passes."""
    calls: list[object] = []

    def retire(project_root, lockfile, *, before=None, named=None, **_kw):
        calls.append(before)
        return []

    monkeypatch.setattr("apm_cli.install.overlay_retire.retire_uninstalled", retire)
    monkeypatch.setattr(
        "apm_cli.install.overlay_pull_risk.personal_state_present", lambda root: True
    )
    monkeypatch.setattr(
        "apm_cli.install.overlay_state.committed_live_owners", lambda root: {"owner/removed"}
    )
    return calls


def test_a_failed_profile_lock_save_retires_nothing_and_exits_incomplete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, retirements: list[object]
) -> None:
    monkeypatch.setenv("APM_TEST_FAIL_LOCK_REPLACE", "1")
    logger = MagicMock()

    with pytest.raises(SystemExit) as exc:
        _finish(tmp_path, logger)

    assert exc.value.code == 1
    assert retirements == []
    errors = " ".join(str(call.args[0]) for call in logger.error.call_args_list)
    assert "Uninstall incomplete: apm.lock.yaml was not updated" in errors
    assert not (tmp_path / "apm.lock.yaml").exists()


def test_a_saved_profile_lock_retires_against_the_owners_installed_before(
    tmp_path: Path, retirements: list[object]
) -> None:
    logger = MagicMock()

    _finish(tmp_path, logger)

    assert retirements == [frozenset({"owner/removed"})]
    assert "owner/kept" in (tmp_path / "apm.lock.yaml").read_text(encoding="utf-8")
    assert not logger.error.call_args_list
