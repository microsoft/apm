"""apm targets add/remove: the team set in apm.yml, edited in place (#5955)."""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.core.errors import UnknownTargetError
from apm_cli.core.team_targets import add_team_target, remove_team_target

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I2", "P-INV-I5")]

_MANIFEST = (
    "# The team project.\n"
    "name: team  # display name\n"
    "version: 1.0.0\n"
    "targets: [claude] # harnesses the team commits\n"
    "dependencies:\n"
    "  apm:\n"
    "    - path: ./packages/review  # shared skill\n"
)


def _project(tmp_path: Path, text: str = _MANIFEST) -> Path:
    (tmp_path / "apm.yml").write_text(text, encoding="utf-8")
    return tmp_path


def test_add_then_remove_keeps_every_comment_and_key_in_order(tmp_path: Path) -> None:
    """The edit is comment-preserving: only the spacing before an inline comment may move."""
    root = _project(tmp_path)
    original = (root / "apm.yml").read_text(encoding="utf-8")

    team, _ = add_team_target(root, ["cursor"])
    added = (root / "apm.yml").read_text(encoding="utf-8")
    team_after, _ = remove_team_target(root, ["cursor"])

    assert team == ["claude", "cursor"] and team_after == ["claude"]
    assert "targets: [claude, cursor] # harnesses the team commits" in added
    assert "    - path: ./packages/review  # shared skill" in added
    restored = (root / "apm.yml").read_text(encoding="utf-8")
    assert [line.split() for line in restored.splitlines()] == [
        line.split() for line in original.splitlines()
    ]


def test_adding_a_team_target_twice_changes_nothing(tmp_path: Path) -> None:
    root = _project(tmp_path)
    original = (root / "apm.yml").read_bytes()

    team, unchanged = add_team_target(root, ["claude"])

    assert (team, unchanged) == (["claude"], ["claude"])
    assert (root / "apm.yml").read_bytes() == original


def test_an_unknown_harness_is_refused_with_the_known_names(tmp_path: Path) -> None:
    root = _project(tmp_path)
    original = (root / "apm.yml").read_bytes()

    with pytest.raises(UnknownTargetError, match=r"claude") as refused:
        add_team_target(root, ["not-a-harness"])

    assert "not-a-harness" in str(refused.value)
    assert (root / "apm.yml").read_bytes() == original


def test_a_singular_target_is_folded_into_the_team_list(tmp_path: Path) -> None:
    root = _project(tmp_path, "name: team\nversion: 1.0.0\ntarget: claude\n")

    team, _ = add_team_target(root, ["copilot"])

    text = (root / "apm.yml").read_text(encoding="utf-8")
    assert team == ["claude", "copilot"]
    assert "target:" not in text.replace("targets:", "")
    assert "targets:" in text and "copilot" in text
