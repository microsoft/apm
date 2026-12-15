"""Table test at the owner: which stale paths are a local dependency's own source (#6553)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from apm_cli.integration.cleanup_support import inside_own_source

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-LAW-ownership.preserve_unowned", "P-OWN-file-level-deploy-sync-cleanup"),
]

ROOT = Path("/work/project")


@pytest.mark.parametrize(
    ("dep_key", "rel_path", "expected"),
    [
        ("./.claude/skills/review", ".claude/skills/review", True),
        ("./.claude/skills/review", ".claude/skills/review/SKILL.md", True),
        ("./.claude/skills/review", ".claude/skills/review-two/SKILL.md", False),
        ("./.claude/skills/review", ".agents/skills/review/SKILL.md", False),
        # A case-insensitive filesystem sees one folder; a match only releases a claim.
        ("./.Claude/Skills/Review", ".claude/skills/review/SKILL.md", True),
        # Reverse, on a case-sensitive filesystem: ./.claude/skills/review is declared and a
        # distinct sibling ./.Claude/skills/review was deployed. The sibling's claim matches,
        # so it is released and kept on disk, never deleted; the declared source is untouched.
        ("./.claude/skills/review", ".Claude/skills/review/SKILL.md", True),
        ("local:.claude/skills/review", ".claude/skills/review", True),
        ("local:/work/project/.claude/skills/review", ".claude/skills/review/a.txt", True),
        ("/work/project/.claude/skills/review", ".claude/skills/review/a.txt", True),
        ("/elsewhere/skills/review", ".claude/skills/review", False),
        ("../outside/review", ".claude/skills/review", False),
        ("microsoft/apm-sample-package", ".claude/skills/review", False),
        ("_local/review", ".claude/skills/review", False),
    ],
)
def test_own_source_containment(dep_key: str, rel_path: str, expected: bool) -> None:
    assert inside_own_source(dep_key, ROOT, rel_path) is expected


def test_user_scope_key_expands_home(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", "/home/u")
    assert inside_own_source("~/.claude/skills/review", Path("/home/u"), ".claude/skills/review")


def test_a_key_on_another_drive_is_not_inside(monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows raises ValueError from relpath across drives; that is never a match."""

    def other_drive(path: str, start: str | None = None) -> str:
        raise ValueError("path is on mount 'D:', start on mount 'C:'")

    monkeypatch.setattr(os.path, "relpath", other_drive)
    assert inside_own_source("/abs/skills/review", ROOT, ".claude/skills/review") is False
