"""Check 16 counts a personal file as APM's only when the clone's receipt proves it (#5955 (c)).

A personal harness's file is never locked. An audit may classify it as APM's
(not unmanaged) only when this clone's overlay receipt proves it (its identity,
its bytes) and APM's managed ``.git/info/exclude`` block keeps it out of git.
Driven through the real receipt, exclude block and check; nothing is patched.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from apm_cli.install.overlay_state import (
    ReceiptEntry,
    excluded_personal_files,
    file_digest,
    render_exclude,
    save_receipt,
)
from apm_cli.policy.policy_checks import _check_unmanaged_files
from apm_cli.policy.schema import UnmanagedFilesPolicy

pytestmark = [pytest.mark.component, pytest.mark.promise("P-INV-I3")]

_SKILL = ".claude/skills/p-skill/SKILL.md"
_POLICY = UnmanagedFilesPolicy(action="deny", directories=[".claude"])


def _clone(root: Path) -> Path:
    root.mkdir(parents=True)
    subprocess.run(["git", "init", "--quiet", str(root)], check=True)
    (root / ".git" / "info").mkdir(exist_ok=True)
    return root


def _personal(project: Path, data: bytes = b"---\nname: p-skill\n---\n") -> Path:
    path = project / _SKILL
    path.parent.mkdir(parents=True)
    path.write_bytes(data)
    save_receipt(project, {_SKILL: ReceiptEntry("claude", file_digest(path) or "", "pkg")})
    return path


def _flagged(project: Path) -> bool:
    result = _check_unmanaged_files(project, None, _POLICY)
    return any(_SKILL in line for line in result.details)


def test_a_receipted_excluded_personal_file_is_apms(tmp_path: Path) -> None:
    project = _clone(tmp_path / "project")
    _personal(project)

    assert excluded_personal_files(project) == {_SKILL}
    assert not _flagged(project)
    assert _SKILL in (project / ".git" / "info" / "exclude").read_text(encoding="utf-8")


def test_a_personal_file_whose_exclude_line_is_gone_is_unmanaged(tmp_path: Path) -> None:
    """Negative control: a file git could commit is never classified as personal."""
    project = _clone(tmp_path / "project")
    _personal(project)
    (project / ".git" / "info" / "exclude").write_text("", encoding="utf-8")

    assert excluded_personal_files(project) == frozenset()
    assert _flagged(project)
    assert (project / _SKILL).is_file()  # classified, never deleted


def test_an_edited_personal_file_is_unmanaged(tmp_path: Path) -> None:
    project = _clone(tmp_path / "project")
    path = _personal(project)
    path.write_bytes(b"---\nname: my own skill\n---\n")

    assert excluded_personal_files(project) == frozenset()
    assert _flagged(project)
    assert path.read_bytes() == b"---\nname: my own skill\n---\n"  # the edit is kept


def test_another_installations_receipt_proves_nothing(tmp_path: Path) -> None:
    first = _clone(tmp_path / "first")
    _personal(first)
    second = _clone(tmp_path / "second")
    (second / _SKILL).parent.mkdir(parents=True)
    shutil.copy2(first / _SKILL, second / _SKILL)
    shutil.copytree(first / ".git" / "apm", second / ".git" / "apm", dirs_exist_ok=True)
    # The block is this clone's own, so only the receipt's identity can fail.
    block = render_exclude("", second.resolve(), [_SKILL])
    (second / ".git" / "info" / "exclude").write_text(block, encoding="utf-8")

    assert excluded_personal_files(second) == frozenset()
    assert _flagged(second)
    assert (second / _SKILL).read_bytes() == (first / _SKILL).read_bytes()  # kept
