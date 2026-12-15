"""Lifecycle invariant I10 flags removal through a link, never unlinking (#6453).

A path removed below a link or below a link's target was deleted through the
link. Retiring a plain copy, or removing the link itself, deletes nothing
through a link and stays silent.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from tests.lifecycle.oracles import removals_through_links
from tests.utils.artifact_snapshot import ArtifactEntry, ArtifactSnapshot, ArtifactSnapshotSet

pytestmark = [
    pytest.mark.component,
    pytest.mark.skipif(os.name == "nt", reason="needs an unprivileged symlink"),
    pytest.mark.promise("P-INV-I10"),
]


def _tree(tmp_path: Path) -> Path:
    root = tmp_path / "home"
    (root / "real" / "skill").mkdir(parents=True)
    (root / "real" / "skill" / "SKILL.md").write_text("linked\n")
    (root / "copy" / "skill").mkdir(parents=True)
    (root / "copy" / "skill" / "SKILL.md").write_text("plain\n")
    (root / "link").symlink_to(root / "real", target_is_directory=True)
    return root


@pytest.mark.parametrize(
    ("remove", "flagged"),
    [
        pytest.param("real/skill/SKILL.md", True, id="below-a-links-target"),
        pytest.param("copy/skill", False, id="plain-copy-retire"),
        pytest.param("link", False, id="the-link-itself"),
    ],
)
def test_i10_flags_only_removal_through_a_link(tmp_path: Path, remove: str, flagged: bool) -> None:
    root = _tree(tmp_path)
    before = ArtifactSnapshotSet.capture({"home": root})
    target = root / remove
    if target.is_symlink() or target.is_file():
        target.unlink()
    else:
        shutil.rmtree(target)
    after = ArtifactSnapshotSet.capture({"home": root})

    found = removals_through_links(before, after)

    assert bool(found) is flagged, found
    assert (root / "real" / "skill" / "SKILL.md").exists() is (remove != "real/skill/SKILL.md")


def test_i10_flags_a_removal_below_a_link(tmp_path: Path) -> None:
    # Capture never descends into a link, so a path below one comes from a recorded set.
    link = ArtifactEntry(relative_path="link", kind="symlink", fingerprint="elsewhere")
    below = ArtifactEntry(relative_path="link/skill/SKILL.md", kind="file", fingerprint="0")
    before = ArtifactSnapshotSet(
        snapshots=(("home", ArtifactSnapshot(tmp_path, True, (link, below))),)
    )
    after = ArtifactSnapshotSet(snapshots=(("home", ArtifactSnapshot(tmp_path, True, (link,))),))

    assert removals_through_links(before, after) == [
        "removed home:link/skill/SKILL.md at link home:link"
    ]
