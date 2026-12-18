"""I7 and I1 consult the designed-partial-progress predicate, and only with a run remedy (#6966).

tests/lifecycle/partial_progress.py owns the predicate and its negative controls;
these cells prove the I7 and I1 wiring: owned moves with a converging named remedy
pass, and the same moves with a user file changed, or with no remedy run, still fail.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.utils.content_hash import compute_file_hash
from tests.lifecycle import oracles
from tests.lifecycle.partial_progress import RemedyRun
from tests.utils.artifact_snapshot import ArtifactSnapshotSet
from tests.utils.lifecycle_state import LifecycleStateSnapshot

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-INV-I1", "P-INV-I7"),
]

_SKILL = ".claude/skills/s1/SKILL.md"
_FAILED = "[!] Failed to update lockfile. Run 'apm install' to bring apm.lock.yaml in line.\n"
_CONVERGED = RemedyRun(("install",), 0, 0, ())


def _checks(
    root: Path,
    *,
    remedy: RemedyRun | None,
    user_file: bool = False,
    extra: tuple = (),
    drop_folder: bool = False,
) -> tuple:
    """(I7 messages, I1 result) after a failed uninstall removed the recorded skill.

    *extra* names more files to create first; *drop_folder* removes ``.claude/skills`` whole.
    """
    (root / "apm.yml").write_text("name: app\n", encoding="ascii")
    (root / "apm.lock.yaml").write_text("lockfile_version: '1'\n", encoding="ascii")
    for relative in (_SKILL, "notes.md", *extra):
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        (root / relative).write_text("v1\n", encoding="ascii")
    dependency = LockedDependency(
        repo_url="_local/pkg",
        deployed_files=[_SKILL],
        deployed_file_hashes={_SKILL: compute_file_hash(root / _SKILL)},
    )
    lock = LockFile(dependencies={"_local/pkg": dependency})

    def observe() -> oracles.Observation:
        return oracles.Observation(
            LifecycleStateSnapshot.capture(root),
            ArtifactSnapshotSet.capture({"project": root}),
            frozenset(),
            root,
            lock,
        )

    before = observe()
    (root / _SKILL).unlink()
    if drop_folder:
        shutil.rmtree(root / ".claude" / "skills")
    if user_file:
        (root / "notes.md").write_text("v2\n", encoding="ascii")
    after = observe()
    result = SimpleNamespace(returncode=1, stdout=_FAILED, stderr="", command=("uninstall",))
    own = ("project:apm.yml", "project:apm.lock.yaml", "project:apm_modules", f"project:{_SKILL}")
    op = oracles.operation_for(("uninstall", "./pkg"), own_writes=own, remedy=remedy)
    allowed = SimpleNamespace(allowed_surfaces=frozenset)
    i7 = oracles._CHECKS["I7"](before, after, result, allowed, op)
    i1 = oracles._CHECKS["I1"](before, after, result, allowed, op)
    return [v.message for v in i7], i1


def test_owned_moves_with_a_converging_remedy_pass_i7_and_are_exempt_from_i1(
    tmp_path: Path,
) -> None:
    i7, i1 = _checks(tmp_path, remedy=_CONVERGED)

    assert i7 == []
    assert i1 is None


def test_a_changed_user_file_still_fails_i7_and_keeps_the_i1_violation(tmp_path: Path) -> None:
    i7, i1 = _checks(tmp_path, remedy=_CONVERGED, user_file=True)

    assert (
        "failed uninstall is not designed partial progress: (i) changed project:notes.md, not a write it owns"
        in i7
    )
    assert [v.message for v in i1] == [f"recorded file is missing: {_SKILL}"]


def test_without_a_run_remedy_the_moves_fail_i7_and_i1(tmp_path: Path) -> None:
    i7, i1 = _checks(tmp_path, remedy=None)

    assert i7 == [f"failed uninstall changed durable files: ['project:{_SKILL}']"]
    assert [v.message for v in i1] == [f"recorded file is missing: {_SKILL}"]


def test_an_emptied_folder_above_the_owned_skill_is_judged_by_its_files(tmp_path: Path) -> None:
    """J32:9: removing the last skill removes .claude/skills too; that is owned progress."""
    i7, i1 = _checks(tmp_path, remedy=_CONVERGED, drop_folder=True)

    assert i7 == []
    assert i1 is None


def test_a_user_file_inside_the_emptied_folder_still_fails_i7(tmp_path: Path) -> None:
    i7, _ = _checks(
        tmp_path, remedy=_CONVERGED, extra=(".claude/skills/mine.md",), drop_folder=True
    )

    assert (
        "failed uninstall is not designed partial progress: "
        "(i) changed project:.claude/skills/mine.md, not a write it owns"
    ) in i7


def test_a_deleted_folder_that_held_a_user_file_fails_i7(tmp_path: Path) -> None:
    i7, _ = _checks(
        tmp_path,
        remedy=_CONVERGED,
        extra=(".claude/skills/user-skill/SKILL.md",),
        drop_folder=True,
    )

    problems = [line for line in i7 if "not designed partial progress" in line]
    assert (
        "failed uninstall is not designed partial progress: "
        "(i) changed project:.claude/skills/user-skill, not a write it owns"
    ) in problems
