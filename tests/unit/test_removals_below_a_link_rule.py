"""Lifecycle invariant I10 flags a recorded removal below a link (#6453).

A capture never descends into a link, so a path below one only reaches I10
from a recorded snapshot set; the rule still names it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.lifecycle.oracles import removals_through_links
from tests.utils.artifact_snapshot import ArtifactEntry, ArtifactSnapshot, ArtifactSnapshotSet

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I10")]


def test_i10_flags_a_removal_below_a_link() -> None:
    link = ArtifactEntry(relative_path="link", kind="symlink", fingerprint="elsewhere")
    below = ArtifactEntry(relative_path="link/skill/SKILL.md", kind="file", fingerprint="0")
    before = ArtifactSnapshotSet(
        snapshots=(("home", ArtifactSnapshot(Path("home"), True, (link, below))),)
    )
    after = ArtifactSnapshotSet(
        snapshots=(("home", ArtifactSnapshot(Path("home"), True, (link,))),)
    )

    assert removals_through_links(before, after) == [
        "removed home:link/skill/SKILL.md at link home:link"
    ]


@pytest.mark.parametrize(
    "fingerprint",
    [
        pytest.param("/dotfiles/claude", id="plain"),
        pytest.param("\\\\?\\/dotfiles/claude", id="extended-prefix"),
    ],
)
def test_i10_follows_a_link_target_recorded_with_the_extended_prefix(fingerprint: str) -> None:
    """Windows readlink spells a target \\\\?\\C:\\...; I10 still maps it into its root."""
    link = ArtifactEntry(relative_path=".claude", kind="symlink", fingerprint=fingerprint)
    skill = ArtifactEntry(relative_path="claude/skills/x/SKILL.md", kind="file", fingerprint="0")
    home = ("home", ArtifactSnapshot(Path("/home"), True, (link,)))
    before = ArtifactSnapshotSet(
        snapshots=(home, ("dotfiles", ArtifactSnapshot(Path("/dotfiles"), True, (skill,))))
    )
    after = ArtifactSnapshotSet(
        snapshots=(home, ("dotfiles", ArtifactSnapshot(Path("/dotfiles"), True, ())))
    )

    assert removals_through_links(before, after) == [
        "removed dotfiles:claude/skills/x/SKILL.md through link home:.claude"
    ]


@pytest.mark.parametrize(
    ("spelled", "plain"),
    [
        pytest.param("\\\\?\\C:\\dotfiles", "C:\\dotfiles", id="drive"),
        pytest.param("\\\\?\\UNC\\srv\\share\\dot", "\\\\srv\\share\\dot", id="unc"),
        pytest.param("/home/dotfiles", "/home/dotfiles", id="plain"),
    ],
)
def test_the_extended_prefix_owner_strips_drive_and_unc_spellings(spelled: str, plain: str) -> None:
    from apm_cli.utils.path_security import strip_extended_prefix_text

    assert strip_extended_prefix_text(spelled) == plain


def test_i10_follows_a_link_target_spelled_in_another_case(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Windows volume is case-insensitive: a link to C:\\Dotfiles\\Claude names the
    root captured as c:\\dotfiles\\claude. A folding volume is faked on any OS."""
    from tests.lifecycle import oracles

    monkeypatch.setattr(oracles, "_fold", str.casefold)
    link = ArtifactEntry(relative_path=".claude", kind="symlink", fingerprint="/Dotfiles/Claude")
    skill = ArtifactEntry(relative_path="Skills/x/SKILL.md", kind="file", fingerprint="0")
    home = ("home", ArtifactSnapshot(Path("/home"), True, (link,)))
    before = ArtifactSnapshotSet(
        snapshots=(home, ("dotfiles", ArtifactSnapshot(Path("/dotfiles/claude"), True, (skill,))))
    )
    after = ArtifactSnapshotSet(
        snapshots=(home, ("dotfiles", ArtifactSnapshot(Path("/dotfiles/claude"), True, ())))
    )

    assert removals_through_links(before, after) == [
        "removed dotfiles:Skills/x/SKILL.md through link home:.claude"
    ]
