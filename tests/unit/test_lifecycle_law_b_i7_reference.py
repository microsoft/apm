"""Law B in I7: the failure reference is the state before plus the actor's writes.

I7 judged a failed command against the pre-command snapshot only, so a rollback
that put the old apm.yml over a save the user made while the command ran passed
(the bytes equal the snapshot). With ``Operation.actor_writes`` declared, every
save the actor made must still hold its bytes; these cells plant the overwrite
and keep I7 red on it, and silent when the save survives.
"""

from __future__ import annotations

import hashlib
from dataclasses import replace
from pathlib import Path

import pytest

from tests.lifecycle import oracles
from tests.utils.apm_lifecycle_runner import CommandResult
from tests.utils.artifact_snapshot import ArtifactSnapshotSet
from tests.utils.lifecycle_state import LifecycleStateSnapshot

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-INV-I7", "P-LAW-transaction.failed_command_keeps_concurrent_user_edit"),
]

_PRIOR = b"name: p\nversion: 1.0.0\n"
_SAVE = _PRIOR + b"# the user's own save\n"


def _observe(project: Path) -> oracles.Observation:
    return oracles.Observation(
        state=LifecycleStateSnapshot.capture(project),
        artifacts=ArtifactSnapshotSet.capture({"project": project}),
        deployed=frozenset(),
        deploy_root=project,
        lock=None,
    )


def _i7(tmp_path: Path, end: bytes, actor: dict[str, str]) -> list[str]:
    project = tmp_path / "project"
    project.mkdir()
    manifest = project / "apm.yml"
    manifest.write_bytes(_PRIOR)
    before = _observe(project)
    manifest.write_bytes(end)  # what the failed command leaves after the actor's save
    after = _observe(project)
    result = CommandResult(("apm", "install"), 1, "", "Error: the lockfile write failed", project)
    op = oracles.Operation(name="install", command="install", actor_writes=actor)
    found = oracles._CHECKS["I7"](before, after, result, None, op) or []
    return [violation.message for violation in found]


def test_a_rollback_over_the_users_save_is_an_i7_violation(tmp_path: Path) -> None:
    """The planted violation: the save is declared, the rollback put the prior bytes back."""
    found = _i7(tmp_path, _PRIOR, {"apm.yml": hashlib.sha256(_SAVE).hexdigest()})

    assert found == ["failed install overwrote the user's save of apm.yml"]
    assert (tmp_path / "project" / "apm.yml").read_bytes() == _PRIOR


def test_a_kept_save_is_the_reference_not_a_changed_manifest(tmp_path: Path) -> None:
    found = _i7(tmp_path, _SAVE, {"apm.yml": hashlib.sha256(_SAVE).hexdigest()})

    assert found == []
    assert (tmp_path / "project" / "apm.yml").read_bytes() == _SAVE


def test_without_an_actor_a_changed_manifest_is_still_a_violation(tmp_path: Path) -> None:
    """Negative control: no declared save, so the changed apm.yml is the command's."""
    found = _i7(tmp_path, _SAVE, {})

    assert found == ["failed install changed the manifest"]
    assert (tmp_path / "project" / "apm.yml").read_bytes() == _SAVE


# Designed partial progress (tests/lifecycle/partial_progress.py): a failed step may
# leave state moved only when it owns the moved paths, names a remedy, and that remedy,
# run by the step, converges. I7 calls the shared predicate; it never decides alone.
_REMEDY_OUTPUT = "Error: the lockfile write failed\nRun 'apm install' to finish.\n"


def _i7_progress(tmp_path: Path, remedy, own_writes: tuple[str, ...]) -> list[str]:
    project = tmp_path / "project"
    project.mkdir()
    manifest = project / "apm.yml"
    manifest.write_bytes(_SAVE)
    before = _observe(project)
    manifest.write_bytes(_PRIOR)  # the failed step's own manifest edit stays
    after = _observe(project)
    result = CommandResult(("apm", "uninstall"), 1, "", _REMEDY_OUTPUT, project)
    op = oracles.Operation(
        name="uninstall", command="uninstall", own_writes=own_writes, remedy=remedy
    )
    found = oracles._CHECKS["I7"](before, after, result, None, op) or []
    return [violation.message for violation in found]


def test_a_converging_named_remedy_makes_moved_state_designed_progress(tmp_path: Path) -> None:
    remedy = oracles.RemedyRun(("install",), 0, 0, ())

    found = _i7_progress(tmp_path, remedy, ("project:apm.yml",))

    assert found == []
    assert (tmp_path / "project" / "apm.yml").read_bytes() == _PRIOR


def test_a_remedy_that_does_not_converge_keeps_the_i7_violation(tmp_path: Path) -> None:
    """The planted violation: the second remedy run still changes the lockfile."""
    remedy = oracles.RemedyRun(("install",), 0, 0, ("project:apm.lock.yaml",))

    found = _i7_progress(tmp_path, remedy, ("project:apm.yml",))

    assert found[0] == "failed uninstall changed the manifest"
    assert "(iii)" in found[1] and "did not converge" in found[1]
    assert len(found) == 2


def test_moved_state_the_step_does_not_own_is_never_designed_progress(tmp_path: Path) -> None:
    remedy = oracles.RemedyRun(("install",), 0, 0, ())

    found = _i7_progress(tmp_path, remedy, ())

    assert found == [
        "failed uninstall changed the manifest",
        "failed uninstall is not designed partial progress: "
        "(i) changed project:apm.yml, not a write it owns",
    ]


def _i7_with(tmp_path: Path, act, **observed) -> list[str]:
    """A failed install around *act* (the actor's or the command's writes)."""
    project = tmp_path / "project"
    (project / ".github").mkdir(parents=True)
    (project / "apm.yml").write_bytes(_PRIOR)
    (project / ".github" / "notes.md").write_bytes(b"mine\n")
    before = _observe(project)
    op = act(project)
    after = _observe(project)
    before, after = (replace(obs, **observed) if observed else obs for obs in (before, after))
    result = CommandResult(("apm", "install"), 1, "", _REMEDY_OUTPUT, project)
    found = oracles._CHECKS["I7"](before, after, result, None, op) or []
    return [violation.message for violation in found]


def _actor_saves_mcp(project: Path, extra: str | None = None) -> oracles.Operation:
    (project / ".vscode").mkdir()
    (project / ".vscode" / "mcp.json").write_bytes(b"{}\n")
    if extra:
        (project / extra).mkdir()
        (project / extra / "a.md").write_bytes(b"apm\n")
    sha = hashlib.sha256(b"{}\n").hexdigest()
    return oracles.Operation(
        name="install", command="install", actor_writes={".vscode/mcp.json": sha}
    )


def test_a_folder_the_actors_save_created_is_the_actors(tmp_path: Path) -> None:
    """The actor saves a new .vscode/mcp.json: neither it nor its new folder is APM's."""
    assert _i7_with(tmp_path, _actor_saves_mcp) == []


def test_a_new_folder_without_an_actor_save_is_still_the_commands(tmp_path: Path) -> None:
    """Negative control: a folder the command created, with its file, stays an I7 move."""
    found = _i7_with(tmp_path, lambda project: _actor_saves_mcp(project, ".cursor"))

    assert found == [
        "failed install changed durable files: ['project:.cursor', 'project:.cursor/a.md']"
    ]


def test_an_overwritten_user_edit_is_never_designed_progress(tmp_path: Path) -> None:
    """A step that owns a path the user edited, overwrites it and names a converging
    remedy is still red: the user's protected edit is not the step's to move."""

    def overwrite(project: Path) -> oracles.Operation:
        (project / ".github" / "notes.md").write_bytes(b"apm's\n")
        return oracles.Operation(
            name="install",
            command="install",
            own_writes=("project:.github/notes.md",),
            remedy=oracles.RemedyRun(("install",), 0, 0, ()),
        )

    found = _i7_with(
        tmp_path, overwrite, user_bytes={".github/notes.md": hashlib.sha256(b"mine\n").hexdigest()}
    )

    assert "failed install changed durable files: ['project:.github/notes.md']" in found
    assert any("(i) changed the user-edited project:.github/notes.md" in f for f in found), found


def test_apm_writing_into_an_actor_saved_path_is_never_designed_progress(tmp_path: Path) -> None:
    """The actor's save is excused only while it holds the actor's bytes: a step that
    owns the path, writes over the save and names a converging remedy is still red."""

    def overwrite_the_save(project: Path) -> oracles.Operation:
        (project / ".github" / "notes.md").write_bytes(b"apm's\n")
        return oracles.Operation(
            name="install",
            command="install",
            own_writes=("project:.github/notes.md",),
            actor_writes={".github/notes.md": hashlib.sha256(b"the user's save\n").hexdigest()},
            remedy=oracles.RemedyRun(("install",), 0, 0, ()),
        )

    found = _i7_with(tmp_path, overwrite_the_save)

    assert "failed install overwrote the user's save of .github/notes.md" in found
    assert any("(i) changed the user-edited project:.github/notes.md" in f for f in found), found
