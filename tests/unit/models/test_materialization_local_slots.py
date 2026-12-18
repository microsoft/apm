"""MaterializationSlots refuses two local sources on one ``_local`` slot (#6544).

Pure model cells: each claims declarations on an in-memory slot table and reads
the collision message; nothing is written.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.models.dependency.materialization import MaterializationSlots
from apm_cli.models.dependency.reference import DependencyReference

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise(
        "P-LAW-reference.distinct_declarations_distinct_slots",
        "P-LAW-output.ci_local_path_nondisclosure",
    ),
]


def test_two_root_local_directories_cannot_claim_one_slot(tmp_path: Path) -> None:
    """#6544: ./a/pkg and ./b/pkg are two packages; one ``_local/pkg`` slot would drop one."""
    slots = MaterializationSlots(tmp_path / "apm_modules")

    assert slots.claim(DependencyReference.parse("./a/pkg")) is None
    assert slots.claim(DependencyReference.parse("./b/pkg")) == (
        "./a/pkg and ./b/pkg are different packages that would both install to "
        "apm_modules/_local/pkg. Remove one of them, or set 'alias:' on one so it "
        "installs to its own directory."
    )


def test_absolute_local_collision_labels_never_name_their_parent_folders_in_ci(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6544: in shared CI logs the two sources stay distinct and redacted (local_path_field)."""
    monkeypatch.setenv("CI", "true")
    slots = MaterializationSlots(tmp_path / "apm_modules")
    first, second = (tmp_path / "private-a" / "pkg", tmp_path / "private-b" / "pkg")

    assert slots.claim(DependencyReference.parse(first.as_posix())) is None
    message = slots.claim(DependencyReference.parse(second.as_posix())) or ""

    assert "would both install to apm_modules/_local/pkg" in message
    assert str(tmp_path) not in message and "private-" not in message, message
    labels = message.split(" are different packages")[0].split(" and ")
    assert len(set(labels)) == 2 and all(label.startswith("[local-path]") for label in labels)


def test_one_root_local_path_claimed_twice_dedupes(tmp_path: Path) -> None:
    """Control: the same local path declared twice is one package, never a collision."""
    slots = MaterializationSlots(tmp_path / "apm_modules")

    assert slots.claim(DependencyReference.parse("./a/pkg")) is None
    assert slots.claim(DependencyReference.parse("./a/pkg")) is None


def test_a_case_only_root_local_collision_is_refused(tmp_path: Path) -> None:
    """#6544: ./a/pkg and ./b/Pkg share one slot on a case-insensitive disk."""
    slots = MaterializationSlots(tmp_path / "apm_modules")

    assert slots.claim(DependencyReference.parse("./a/pkg")) is None
    assert "would both install to apm_modules/_local/Pkg" in (
        slots.claim(DependencyReference.parse("./b/Pkg")) or ""
    )


def test_a_different_transitive_local_source_cannot_share_a_root_slot(tmp_path: Path) -> None:
    """#6544: a declared local source on a root local's slot is a second package."""
    slots = MaterializationSlots(tmp_path / "apm_modules")
    mid = DependencyReference.parse("acme/mid")

    assert slots.claim(DependencyReference.parse("./a/pkg")) is None
    assert slots.claim(DependencyReference.parse("../pkg"), mid) == (
        "./a/pkg and ../pkg (required by acme/mid) are different packages that would "
        "both install to apm_modules/_local/pkg. Remove one of them, or set 'alias:' "
        "on one so it installs to its own directory."
    )


def test_a_git_and_an_oci_dependency_never_share_one_identity(tmp_path):
    """req-oci-004 (#6989): reached transitively, the collision is a declaration error."""
    git = DependencyReference.parse("codeberg.org/acme/skill")
    oci = DependencyReference.parse("oci://codeberg.org/acme/skill@sha256:" + "0" * 64)
    slots = MaterializationSlots(tmp_path / "apm_modules")

    assert slots.claim(git) is None
    collision = slots.claim(oci, parent=DependencyReference.parse("acme/parent"))

    assert collision is not None and "two sources" in collision
    assert "codeberg.org/acme/skill" in collision and "acme/parent" in collision
    assert MaterializationSlots(tmp_path / "m").claim(oci) is None
