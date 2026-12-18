"""Audit leaves out exactly this checkout's personal copies, never a team file (#6490)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from apm_cli.personal.store import (
    STATE_APPLIED,
    AppliedProfile,
    AppliedSkill,
    Checkout,
    Record,
    audit_exclusions,
    write_record,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-personal-skill-selection")]

_MINE = ".claude/skills/my-a/SKILL.md"
_SHARED = ".claude/skills/my-b/SKILL.md"


def _recorded(tmp_path: Path) -> Path:
    project = tmp_path / "project"
    (project / ".git").mkdir(parents=True)
    checkout = Checkout(
        project=Path(os.path.realpath(project)), git_dir=Path(os.path.realpath(project / ".git"))
    )
    applied = AppliedProfile(
        state=STATE_APPLIED,
        skills={"my-a": AppliedSkill(source="/x/pa", dirs={".claude/skills/my-a": ["claude"]})},
        files={_MINE: "sha256:aa", _SHARED: "sha256:bb"},
    )
    write_record(checkout, Record(profiles={"mine": applied}))
    return project


def test_a_team_claimed_path_is_never_excluded(tmp_path: Path) -> None:
    project = _recorded(tmp_path)
    result = audit_exclusions(project, {_SHARED})
    assert result.paths == frozenset({_MINE})
    assert result.unreadable is False and result.warning is None


def test_exclusions_are_exact_paths(tmp_path: Path) -> None:
    project = _recorded(tmp_path)
    excluded = audit_exclusions(project, set()).paths
    assert excluded == frozenset({_MINE, _SHARED})
    assert ".claude/skills/my-a" not in excluded


def test_an_unreadable_record_excludes_nothing(tmp_path: Path) -> None:
    project = _recorded(tmp_path)
    (project / ".git" / "apm" / "personal-skills.json").write_text("{", encoding="ascii")
    assert audit_exclusions(project, set()) == (frozenset(), True, None)


def test_an_unreadable_checkout_excludes_nothing_and_warns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A Git folder audit cannot examine never aborts audit: nothing is excluded, one [!]."""
    from apm_cli.lens.ci_scope import CI_ENV_VARS
    from apm_cli.security.file_scanner import _personal_copies

    project = _recorded(tmp_path)
    marker = os.path.realpath(project / ".git")
    real_lstat = os.lstat

    def lstat(path, *args, **kwargs):  # the I/O boundary: examining the marker is denied
        if os.fspath(path) == marker:
            raise PermissionError(13, "Permission denied", marker)
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", lstat)
    for name in CI_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    result = audit_exclusions(project, set())
    assert result.paths == frozenset() and result.unreadable is True
    assert result.warning is not None and "Permission denied" in result.warning
    assert _personal_copies(project, {}) == frozenset()
    err = capsys.readouterr().err
    assert err.count("[!]") == 1 and "scanned like any other file" in err


def test_a_record_that_cannot_be_examined_is_unreadable_never_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6608 A1 class sweep (QL): read_record took a denied lstat of the record as no
    record, so nothing was excluded as if no personal skill existed. Only a missing
    record is absent; one that cannot be examined is unreadable. Control: missing."""
    from apm_cli.personal.store import read_record

    project = _recorded(tmp_path)
    checkout = Checkout(
        project=Path(os.path.realpath(project)), git_dir=Path(os.path.realpath(project / ".git"))
    )
    record = os.fspath(checkout.record_path)
    real_lstat = os.lstat

    def lstat(path, *args, **kwargs):  # the I/O boundary: examining the record is denied
        if os.fspath(path) == record:
            raise PermissionError(13, "Permission denied", record)
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", lstat)
    denied = read_record(checkout)
    monkeypatch.setattr(os, "lstat", real_lstat)
    os.remove(record)
    missing = read_record(checkout)

    assert denied.problem == "unreadable", denied
    assert missing.problem is None and not missing.profiles, missing
