"""A command resolves the project root once for the personal instruction record.

finalize renders the exclude (excluded_paths) and the commit re-keys the record
(rehome_record); each used to resolve the worktree root and the folder identity
again (+4 realpath on the install perf floor, #7032). Within one invocation the
second pass resolves nothing new.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from apm_cli.compilation import personal_instructions
from apm_cli.core.invocation_memo import invocation_scope

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I5")]


def _subproject(tmp_path: Path) -> Path:
    (tmp_path / ".git" / "apm").mkdir(parents=True)
    project = tmp_path / "moved"
    project.mkdir()
    record = {"instructions": {"files": {"moved/CLAUDE.local.md": {"harness": "claude"}}}}
    (tmp_path / ".git" / "apm" / "harness-overlay.json").write_text(
        json.dumps(record), encoding="utf-8"
    )
    return project


def test_the_record_resolves_the_project_root_once_per_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _subproject(tmp_path)
    real = os.path.realpath
    calls: list[str] = []

    def counted(path, *args, **kwargs):
        calls.append(os.fspath(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os.path, "realpath", counted)
    with invocation_scope():
        first = personal_instructions.excluded_paths(project)
        after_render = len(calls)
        personal_instructions.rehome_record(project)
        second = personal_instructions.excluded_paths(project)

    assert first == second == {"moved/CLAUDE.local.md"}
    assert after_render > 0
    assert len(calls) == after_render, calls[after_render:]


def test_a_project_without_a_personal_record_resolves_no_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The -g journey and every project with no personal record: nothing to rehome, so
    the exclude render resolves neither the worktree root nor the folder identity."""
    project = tmp_path / "proj"
    (tmp_path / ".git" / "apm").mkdir(parents=True)
    project.mkdir()
    real = os.path.realpath
    calls: list[str] = []

    def counted(path, *args, **kwargs):
        calls.append(os.fspath(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os.path, "realpath", counted)
    with invocation_scope():
        rehomed = personal_instructions._rehomed_keys(project, {})
        excluded = personal_instructions.excluded_paths(project, {})

    assert rehomed == {}
    assert excluded == set()
    assert calls == []
