"""apm list never claims an applied personal skill is intact when it could not read it.

An OSError injected at the os boundary (``os.scandir`` for a subfolder,
``os.open`` for a recorded file) makes the folder ``unverifiable``; ``apm list``
still renders the inventory and exits 0 (#6358, #6402).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from click.testing import CliRunner

from apm_cli.cli import cli
from apm_cli.lens.ci_scope import CI_ENV_VARS
from apm_cli.personal.store import (
    STATE_APPLIED,
    AppliedProfile,
    AppliedSkill,
    Checkout,
    Record,
    file_digest,
    write_record,
)

pytestmark = [pytest.mark.component, pytest.mark.promise("P-OWN-personal-skill-selection")]

_SKILL = ".claude/skills/my-a"


def _applied_project(root: Path) -> Path:
    project = root / "project"
    (project / ".git").mkdir(parents=True)
    (project / "apm.yml").write_text("name: proj\nversion: 1.0.0\n", encoding="ascii")
    folder = project / _SKILL / "refs"
    folder.mkdir(parents=True)
    (project / _SKILL / "SKILL.md").write_text("---\nname: my-a\n---\nA\n", encoding="ascii")
    (folder / "notes.md").write_text("notes\n", encoding="ascii")
    files = {
        rel: file_digest(project / rel) for rel in (f"{_SKILL}/SKILL.md", f"{_SKILL}/refs/notes.md")
    }
    applied = AppliedProfile(
        state=STATE_APPLIED,
        skills={"my-a": AppliedSkill(source="/x/pa", dirs={_SKILL: ["claude"]})},
        files=files,
    )
    checkout = Checkout(
        project=Path(os.path.realpath(project)), git_dir=Path(os.path.realpath(project / ".git"))
    )
    write_record(checkout, Record(profiles={"mine-a": applied}))
    return project


def _list(project: Path, monkeypatch: pytest.MonkeyPatch):
    """Run ``apm list -f json`` in *project* (the CLI result)."""
    monkeypatch.chdir(project)
    # These cells need personal rows, which a CI run never lists (#6500):
    # clear the generic flag and every provider marker the CI predicate reads.
    for variable in CI_ENV_VARS:  # from the CI predicate's owner, never a copy
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setenv("HOME", str(project.parent / "home"))
    monkeypatch.setenv("APM_HOME", str(project.parent / "home" / ".apm"))
    return CliRunner().invoke(cli, ["list", "-f", "json"], catch_exceptions=False)


def _personal_rows(stdout: str) -> dict[str, tuple[str, str]]:
    """``{name: (state, content)}`` of every personal row in ``apm list`` JSON."""
    return {
        item["name"]: (item["state"], item["locations"][0]["evidence"]["content"])
        for item in json.loads(stdout)["items"]
        if item["source"]["layer"] == "apm-profile"
    }


def test_no_fault_control_lists_matches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The same cell with no injected error: the folder matches its record."""
    project = _applied_project(tmp_path)
    result = _list(project, monkeypatch)
    assert result.exit_code == 0
    assert _personal_rows(result.stdout) == {"my-a": ("ok", "matches")}


def test_an_unreadable_subfolder_is_unverifiable_not_ok(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _applied_project(tmp_path)
    blocked = os.path.realpath(project / _SKILL / "refs")
    real_scandir = os.scandir

    def scandir(path=".", *args, **kwargs):
        if os.path.realpath(os.fspath(path)) == blocked:
            raise PermissionError(13, "Permission denied", os.fspath(path))
        return real_scandir(path, *args, **kwargs)

    monkeypatch.setattr(os, "scandir", scandir)
    result = _list(project, monkeypatch)
    assert result.exit_code == 0
    assert "Traceback" not in result.stdout + result.stderr
    assert _personal_rows(result.stdout) == {"my-a": ("unverifiable", "unverifiable")}


def test_an_unreadable_recorded_file_is_unverifiable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _applied_project(tmp_path)
    blocked = os.path.realpath(project / _SKILL / "SKILL.md")
    real_open = os.open

    def guarded_open(path, flags, *args, **kwargs):
        if os.path.realpath(os.fspath(path)) == blocked:
            raise PermissionError(13, "Permission denied", os.fspath(path))
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", guarded_open)
    result = _list(project, monkeypatch)
    assert result.exit_code == 0
    assert "Traceback" not in result.stdout + result.stderr
    assert _personal_rows(result.stdout) == {"my-a": ("unverifiable", "unverifiable")}


def test_a_skill_folder_it_cannot_reach_is_unverifiable_not_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A recorded folder under a parent without search permission is not proven gone."""
    project = _applied_project(tmp_path)
    blocked = os.path.abspath(project / ".claude" / "skills") + os.sep
    real_lstat = os.lstat

    def searchless_lstat(path, *args, **kwargs):
        # abspath, not realpath: realpath itself calls os.lstat.
        if kwargs.get("dir_fd") is None and os.path.abspath(os.fspath(path)).startswith(blocked):
            raise PermissionError(13, "Permission denied", os.fspath(path))
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", searchless_lstat)
    result = _list(project, monkeypatch)
    assert result.exit_code == 0
    assert "Traceback" not in result.stdout + result.stderr
    assert _personal_rows(result.stdout) == {"my-a": ("unverifiable", "unverifiable")}
