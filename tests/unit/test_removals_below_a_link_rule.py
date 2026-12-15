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
