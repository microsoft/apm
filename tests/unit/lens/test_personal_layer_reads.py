"""apm list never claims an applied personal skill is intact when it could not read it.

An OSError injected at the os boundary (``os.scandir`` for a subfolder,
``open`` for a recorded file) makes the folder ``unverifiable``; ``apm list``
still renders the inventory and exits 0 (#6358, #6402).
"""

from __future__ import annotations

import builtins
import json
import os
from pathlib import Path

import pytest
from click.testing import CliRunner

from apm_cli.cli import cli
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


def _personal_states(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[int, dict[str, tuple[str, str]]]:
    """Exit code and ``{name: (state, content)}`` of every personal row of ``apm list``."""
    monkeypatch.chdir(project)
    monkeypatch.setenv("HOME", str(project.parent / "home"))
    monkeypatch.setenv("APM_HOME", str(project.parent / "home" / ".apm"))
    result = CliRunner().invoke(cli, ["list", "-f", "json"], catch_exceptions=False)
    data = json.loads(result.stdout)
    states = {
        item["name"]: (item["state"], item["locations"][0]["evidence"]["content"])
        for item in data["items"]
        if item["source"]["layer"] == "apm-profile"
    }
    return result.exit_code, states


def test_no_fault_control_lists_matches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The same cell with no injected error: the folder matches its record."""
    project = _applied_project(tmp_path)
    assert _personal_states(project, monkeypatch) == (0, {"my-a": ("ok", "matches")})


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
    assert _personal_states(project, monkeypatch) == (0, {"my-a": ("unverifiable", "unverifiable")})


def test_an_unreadable_recorded_file_is_unverifiable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _applied_project(tmp_path)
    blocked = os.path.realpath(project / _SKILL / "SKILL.md")
    real_open = builtins.open

    def guarded_open(file, *args, **kwargs):
        if isinstance(file, (str, os.PathLike)) and os.path.realpath(os.fspath(file)) == blocked:
            raise PermissionError(13, "Permission denied", os.fspath(file))
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", guarded_open)
    assert _personal_states(project, monkeypatch) == (0, {"my-a": ("unverifiable", "unverifiable")})
