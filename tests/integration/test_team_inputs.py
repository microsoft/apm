"""Gather the inferred team's inputs from git and say so once per clone (#5955).

``gather_team_inputs`` reads the COMMITTED ``apm.lock.yaml`` (``HEAD``, never
the working tree) and the git-tracked harness root markers, for
``infer_team_set``. ``inferred_team_notice`` claims this clone's one ``[i]``
line in the per-clone state dir the personal overlay owns.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from apm_cli.core.deployment_state import (
    DeploymentLedger,
    DeploymentLocator,
    DeploymentRecord,
    LocatorKind,
)
from apm_cli.core.team_inference import (
    INFERRED_FROM_LOCK,
    INFERRED_FROM_LOCK_AND_MARKERS,
    InferredTeam,
    infer_team_set,
)
from apm_cli.core.team_inputs import gather_team_inputs, inferred_team_notice
from apm_cli.deps.lockfile import LockFile

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-OWN-inferred-team-harness-set", "P-LAW-team.upgrade_is_silent"),
]


@pytest.fixture(autouse=True)
def _host_safe_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Git discovery stops at tmp_path; no inherited GIT_* routing or host config."""
    for name in [n for n in os.environ if n.startswith("GIT_")]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("HOME", str(tmp_path / "host-home"))
    monkeypatch.setenv("APM_HOME", str(tmp_path / "host-home" / ".apm"))


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True,
        capture_output=True,
    )


def _repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "--quiet")
    return root


def _write(root: Path, relative: str, text: str = "x\n") -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _lock_text(*targets: str) -> str:
    lock = LockFile()
    records = {}
    for target in targets:
        locator = DeploymentLocator(
            kind=LocatorKind.PROJECT_RELATIVE,
            target=target,
            value=f".{target}/rules/a.md",
            runtime=None,
            scope="project",
        )
        records[locator.key] = DeploymentRecord(
            locator=locator, owners=("pkg",), active_owner="pkg", content_hash=None
        )
    lock.deployment_ledger = DeploymentLedger(records=records)
    return lock.to_yaml()


def _commit(root: Path, *relatives: str) -> None:
    _git(root, "add", "--", *relatives)
    _git(root, "commit", "--quiet", "-m", "c")


def _tree(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(root.rglob("*"))
        if path.is_file() and ".git" not in path.relative_to(root).parts
    }


def _assert_tree_unchanged(root: Path, before: dict[str, str]) -> None:
    assert _tree(root) == before


def test_outside_git_keeps_todays_behaviour(tmp_path: Path) -> None:
    project = tmp_path / "plain"
    _write(project, "apm.lock.yaml", _lock_text("claude"))
    _write(project, ".claude/settings.json")
    before = _tree(project)

    inputs = gather_team_inputs(project)

    assert inputs == (None, None)
    assert infer_team_set(*inputs) is None
    _assert_tree_unchanged(project, before)


def test_an_uncommitted_lock_is_no_lock(tmp_path: Path) -> None:
    project = _repo(tmp_path / "repo")
    _write(project, "apm.lock.yaml", _lock_text("claude"))
    _write(project, "README.md")
    _commit(project, "README.md")
    before = _tree(project)

    lock_records, _markers = gather_team_inputs(project)

    assert lock_records is None
    assert infer_team_set(*gather_team_inputs(project)) is None
    _assert_tree_unchanged(project, before)


def test_only_the_committed_lock_names_the_team(tmp_path: Path) -> None:
    project = _repo(tmp_path / "repo")
    _write(project, "apm.lock.yaml", _lock_text("copilot"))
    _commit(project, "apm.lock.yaml")
    # This developer's own uncommitted install added a personal harness row.
    _write(project, "apm.lock.yaml", _lock_text("copilot", "cursor"))
    before = _tree(project)

    inferred = infer_team_set(*gather_team_inputs(project))

    assert inferred == InferredTeam(frozenset({"copilot"}), INFERRED_FROM_LOCK)
    _assert_tree_unchanged(project, before)


def test_tracked_markers_join_and_untracked_or_home_folders_stay_personal(
    tmp_path: Path,
) -> None:
    project = _repo(tmp_path / "repo")
    _write(project, "apm.lock.yaml", _lock_text())
    _write(project, ".claude/settings.json")
    _write(project, "GEMINI.md")
    _commit(project, "apm.lock.yaml", ".claude/settings.json", "GEMINI.md")
    _write(project, ".cursor/rules/mine.mdc")
    _write(tmp_path / "host-home", ".cursor/rules/global.mdc")
    before = _tree(project)

    lock_records, markers = gather_team_inputs(project)
    inferred = infer_team_set(lock_records, markers)

    assert lock_records == {}
    assert inferred == InferredTeam(frozenset({"claude", "gemini"}), INFERRED_FROM_LOCK_AND_MARKERS)
    _assert_tree_unchanged(project, before)


def test_an_unreadable_committed_lock_keeps_todays_behaviour(tmp_path: Path) -> None:
    project = _repo(tmp_path / "repo")
    _write(project, "apm.lock.yaml", "lockfile_version: [unclosed\n")
    _commit(project, "apm.lock.yaml")
    before = _tree(project)

    inputs = gather_team_inputs(project)

    assert inputs[0] is None
    assert infer_team_set(*inputs) is None
    _assert_tree_unchanged(project, before)


def test_the_notice_is_one_line_once_per_clone_outside_the_project(tmp_path: Path) -> None:
    project = _repo(tmp_path / "repo")
    _write(project, "apm.lock.yaml", _lock_text("claude"))
    _commit(project, "apm.lock.yaml")
    before = _tree(project)
    inferred = infer_team_set(*gather_team_inputs(project))
    assert inferred is not None

    first = inferred_team_notice(project, inferred)
    second = inferred_team_notice(project, inferred)

    assert first is not None
    assert "\n" not in first
    assert first.isascii()
    assert "claude" in first
    assert "apm targets add" in first
    assert second is None
    assert (project / ".git" / "apm" / "notices.json").is_file()
    _assert_tree_unchanged(project, before)


def test_a_new_clone_gets_its_own_notice(tmp_path: Path) -> None:
    origin = _repo(tmp_path / "origin")
    _write(origin, "apm.lock.yaml", _lock_text("claude"))
    _commit(origin, "apm.lock.yaml")
    inferred = infer_team_set(*gather_team_inputs(origin))
    assert inferred is not None
    assert inferred_team_notice(origin, inferred) is not None
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "--quiet", str(origin), str(clone)], check=True)
    before = _tree(clone)

    notice = inferred_team_notice(clone, inferred)

    assert notice is not None
    assert inferred_team_notice(clone, inferred) is None
    _assert_tree_unchanged(clone, before)


def test_no_notice_without_an_inferred_team(tmp_path: Path) -> None:
    project = tmp_path / "plain"
    _write(project, "README.md")
    before = _tree(project)

    notice = inferred_team_notice(project, None)

    assert notice is None
    _assert_tree_unchanged(project, before)
