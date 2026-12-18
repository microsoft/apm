"""apm pack --archive replaces the directory bundle an earlier pack wrote (#6555).

PROMISE: P-LAW-ownership.preserve_unowned -- `--archive` produces "a `.zip`
archive instead of a directory" (docs/src/content/docs/reference/cli/pack.md),
so switching one --output directory from a directory bundle to an archive
leaves the archive and no stale directory of that package and version, while
a file pack did not write there survives byte for byte.

CELL: OP=pack FORMAT=agent-plugin|claude MODE=directory->archive
OUTPUT=shared-with-a-user-file. The Claude plugin path already retired its
directory before #6556 and is the negative control.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.lifecycle import driver
from tests.utils.artifact_snapshot import ArtifactSnapshot

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-ownership.preserve_unowned"),
]

_NAME = "agent-pack-1.2.3"
_USER_FILE = "notes.txt"
_USER_BYTES = b"written by the release job, not by apm pack\n"


def _package(project: Path) -> None:
    (project / "apm.yml").write_text(
        "name: agent-pack\nversion: 1.2.3\ndescription: Agent pack.\n"
        "license: MIT\ndependencies: {}\n",
        encoding="utf-8",
    )
    skill = project / ".apm/skills/review/SKILL.md"
    skill.parent.mkdir(parents=True, exist_ok=True)
    skill.write_text("---\nname: review\ndescription: Review.\n---\nReview.\n", encoding="utf-8")


def _pack(world, *flags: str) -> None:
    result = driver.run(world, ["apm", "pack", *flags, "--output", "./build"])
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    "format_flags",
    [("--format", "agent-plugin"), ("--format", "claude")],
    ids=["agent-plugin", "claude-plugin-control"],
)
def test_an_archive_pack_replaces_the_directory_bundle_and_keeps_a_user_file(
    lifecycle_world, format_flags: tuple[str, ...]
) -> None:
    project = lifecycle_world.project
    _package(project)
    build = project / "build"

    _pack(lifecycle_world, *format_flags)
    assert (build / _NAME).is_dir()
    (build / _USER_FILE).write_bytes(_USER_BYTES)
    before = ArtifactSnapshot.capture(build)

    _pack(lifecycle_world, *format_flags, "--archive")

    after = ArtifactSnapshot.capture(build)
    top = {path for path in after.paths if "/" not in path}
    # Decisive: the archive replaced the directory; the user's file is untouched.
    assert top == {f"{_NAME}.zip", _USER_FILE}
    assert (build / _USER_FILE).read_bytes() == _USER_BYTES
    assert not (build / _NAME).exists()
    # Nothing else in --output changed: only the bundle went and the archive came.
    changed = before.paths ^ after.paths
    assert all(path == f"{_NAME}.zip" or path.startswith(_NAME) for path in changed), changed
