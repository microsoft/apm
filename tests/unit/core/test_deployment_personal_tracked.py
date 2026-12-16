"""A personal harness's tracked-file guard costs a set lookup per write (#6608 item 7, #5955).

``protect_tracked_personal`` marks the files git tracks under this run's personal
roots; ``tracked_personal_refusal`` then refuses a write over a marked file, or over a
folder holding one (a skill directory). The guard must not rescan every marked path
for every write: N writes against M marks is N set lookups, not N*M prefix scans. The
invariant stays exact: a marked file and each folder above it are refused; a sibling
whose name merely starts the same is not.
"""

from __future__ import annotations

import pytest

from apm_cli.core.deployment_personal import (
    protect_tracked_personal,
    tracked_personal_refusal,
    writing_for,
)
from apm_cli.core.invocation_memo import invocation_scope

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-ownership.preserve_unowned")]


class _CountedPath(str):
    """A marked path that counts the prefix scans made against it."""

    scans = 0

    def startswith(self, *args, **kwargs):  # type: ignore[override]
        type(self).scans += 1
        return super().startswith(*args, **kwargs)


def _refused(rel_path: str) -> bool:
    with writing_for("claude"):
        return tracked_personal_refusal(rel_path, force=True) is not None


def test_checking_n_writes_against_m_tracked_files_scans_no_marked_path():
    marks = [_CountedPath(f"tracked/dir{i}/file{i}.md") for i in range(200)]
    writes = [f".claude/skills/skill{i}" for i in range(50)]
    _CountedPath.scans = 0
    with invocation_scope():
        protect_tracked_personal(marks, ["claude"])
        refused = [_refused(path) for path in writes]

    assert refused == [False] * len(writes)
    assert _CountedPath.scans == 0, f"{_CountedPath.scans} prefix scans for {len(writes)} writes"


@pytest.mark.parametrize(
    ("rel_path", "refused"),
    [
        (".claude/skills/review/SKILL.md", True),  # the marked file itself
        (".claude/skills/review", True),  # its skill folder
        (".claude/skills/review/", True),
        (".claude/skills", True),  # any folder above it
        (".claude/skills/rev", False),  # a sibling whose name starts the same
        (".claude/skills/review-extra", False),
        (".claude/skills/other", False),
    ],
)
def test_a_marked_file_and_every_folder_above_it_are_refused(rel_path: str, refused: bool):
    with invocation_scope():
        protect_tracked_personal([".claude/skills/review/SKILL.md"], ["claude"])
        assert _refused(rel_path) is refused


def test_marks_added_by_a_later_call_are_refused_too():
    with invocation_scope():
        protect_tracked_personal([".claude/skills/a/SKILL.md"], ["claude"])
        protect_tracked_personal([".claude/agents/b.md"], ["claude"])
        assert _refused(".claude/skills/a")
        assert _refused(".claude/agents")
        assert not _refused(".claude/skills/b")
