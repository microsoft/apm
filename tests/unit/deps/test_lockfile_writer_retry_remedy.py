"""LOCKFILE-WRITER-RETRY-REMEDY: every failed lockfile commit ends with one catalog remedy.

A command that already failed and reported its remedy keeps its exit code and gets one
continuation line when the writer scope's retry commit (#6383) fails too. A commit that
fails on success is reported once, ``[x]`` then the remedy, and marked reported so the
CLI's last-resort handler adds no bare ``Error:`` line."""

from __future__ import annotations

from pathlib import Path

import click
import pytest

from apm_cli.deps.lockfile_write_authority import (
    LockfileCommitError,
    LockfileWriter,
    lockfile_write_scope,
    stage_lockfile,
)
from apm_cli.install.errors import PolicyViolationError

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-lockfile-write-authority")]

DOC_A = "lockfile_version: '4'\ndependencies: []\n"
DOC_B = "lockfile_version: '4'\ndependencies:\n- repo_url: acme/x\n"


@pytest.fixture
def lock(tmp_path: Path) -> Path:
    path = tmp_path / "apm.lock.yaml"
    path.write_text(DOC_A, encoding="utf-8")
    return path


@pytest.fixture
def persistent_fault(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_args: object, **_kwargs: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("apm_cli.utils.atomic_io.atomic_write_text", fail)


def _lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.strip()]


@pytest.mark.parametrize(
    "failure",
    [SystemExit(2), click.exceptions.Exit(3)],
    ids=["sys-exit", "click-exit"],
)
def test_a_failed_retry_after_a_reported_failure_keeps_its_exit_and_names_a_remedy(
    lock: Path, persistent_fault: None, capfd: pytest.CaptureFixture[str], failure: BaseException
) -> None:
    with pytest.raises(type(failure)) as raised, lockfile_write_scope(LockfileWriter.PRUNE):
        stage_lockfile(lock, DOC_B)
        raise failure

    code = raised.value.code if isinstance(failure, SystemExit) else raised.value.exit_code
    assert code == (2 if isinstance(failure, SystemExit) else 3)
    err = _lines(capfd.readouterr().err)
    assert len(err) == 1, err
    assert "apm.lock.yaml" in err[0] and "run 'apm " in err[0], err
    assert not err[0].startswith("Error:"), err
    assert lock.read_text(encoding="utf-8") == DOC_A


@pytest.mark.parametrize(
    "failure",
    [KeyboardInterrupt(), PolicyViolationError("blocked by org policy")],
    ids=["interrupt", "policy-refusal"],
)
def test_an_interrupt_or_a_refusal_abandons_silently(
    lock: Path, persistent_fault: None, capfd: pytest.CaptureFixture[str], failure: BaseException
) -> None:
    with pytest.raises(type(failure)), lockfile_write_scope(LockfileWriter.INSTALL):
        stage_lockfile(lock, DOC_B)
        raise failure

    assert _lines(capfd.readouterr().err) == []
    assert lock.read_text(encoding="utf-8") == DOC_A


def test_a_successful_retry_after_a_reported_failure_prints_nothing_new(
    lock: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """Negative control: with no fault the retry commits what the command changed."""
    with pytest.raises(SystemExit) as raised, lockfile_write_scope(LockfileWriter.PRUNE):
        stage_lockfile(lock, DOC_B)
        raise SystemExit(1)

    assert raised.value.code == 1
    assert _lines(capfd.readouterr().err) == []
    assert lock.read_text(encoding="utf-8") == DOC_B


def test_a_failed_commit_on_success_is_reported_once_with_its_remedy(
    lock: Path, persistent_fault: None, capfd: pytest.CaptureFixture[str]
) -> None:
    from apm_cli.core.remediation import LOCKFILE_COMMIT_FAILED

    with pytest.raises(LockfileCommitError) as raised, lockfile_write_scope(LockfileWriter.TARGETS):
        stage_lockfile(lock, DOC_B)

    err = _lines(capfd.readouterr().err)
    assert raised.value.reported, err
    assert len(err) == 2 and "Could not generate apm.lock.yaml" in err[0], err
    assert err[1] == LOCKFILE_COMMIT_FAILED.sentence(), err
    assert lock.read_text(encoding="utf-8") == DOC_A
