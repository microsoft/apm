"""apm list inspects an applied personal skill at a cost linear in its files (#6507)."""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.personal.store import STATE_APPLIED, AppliedProfile, file_digest

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-personal-skill-selection")]

_SKILL = ".claude/skills/my-a"


class _CountedPath(str):
    """A recorded path that counts equality checks made against it."""

    compares = 0
    __hash__ = str.__hash__

    def __eq__(self, other: object) -> bool:
        type(self).compares += 1
        return str.__eq__(self, other)


def test_listing_one_large_skill_costs_linear_comparisons(tmp_path: Path) -> None:
    """Cost cell: inspecting a skill of n files makes O(n) path comparisons, not O(n^2)."""
    from apm_cli.lens.personal_layer import _folder_content

    folder = tmp_path / _SKILL
    folder.mkdir(parents=True)
    n = 300
    files: dict[str, str] = {}
    for i in range(n):
        path = folder / f"f{i:03}.md"
        path.write_text(f"{i}\n", encoding="ascii")
        files[_CountedPath(f"{_SKILL}/f{i:03}.md")] = file_digest(path)
    applied = AppliedProfile(state=STATE_APPLIED, files=files)
    _CountedPath.compares = 0
    content, _present = _folder_content(tmp_path, _SKILL, applied)
    assert content == "matches"
    assert _CountedPath.compares <= 4 * n, _CountedPath.compares
