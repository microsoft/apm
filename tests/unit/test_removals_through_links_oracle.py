"""Lifecycle invariant I10 flags removal through a link, never unlinking (#6453).

A path removed below a link's target was deleted through the link (a path
below a link itself: test_removals_below_a_link_rule.py). Retiring a plain copy, or removing the link itself, deletes nothing
through a link and stays silent.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from tests.lifecycle.oracles import removals_through_links
from tests.utils.artifact_snapshot import ArtifactSnapshotSet

pytestmark = [
    pytest.mark.unit,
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
    (root / "alias").symlink_to(root / "link", target_is_directory=True)
    return root


@pytest.mark.parametrize(
    ("remove", "flagged"),
    [
        pytest.param("real/skill/SKILL.md", True, id="below-a-links-target"),
        pytest.param("copy/skill", False, id="plain-copy-retire"),
        pytest.param("link", False, id="the-link-itself"),
        pytest.param("alias", False, id="a-link-to-a-link"),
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


def _user_root_world(tmp_path: Path) -> tuple[Path, Path]:
    home, dotfiles = tmp_path / "home", tmp_path / "dotfiles"
    (dotfiles / "claude" / "skills" / "x").mkdir(parents=True)
    (dotfiles / "claude" / "skills" / "x" / "SKILL.md").write_text("apm\n")
    (dotfiles / "claude" / "notes.md").write_text("mine\n")
    home.mkdir()
    (home / ".claude").symlink_to(dotfiles / "claude", target_is_directory=True)
    return home, dotfiles


@pytest.mark.parametrize(
    ("command", "user_scope", "remove", "flagged"),
    [
        pytest.param("uninstall", True, "skills/x/SKILL.md", False, id="user-scope-proven-file"),
        pytest.param(
            "install", True, "skills/x/SKILL.md", True, id="user-scope-proven-file-on-install"
        ),
        pytest.param("uninstall", False, "skills/x/SKILL.md", True, id="project-scope-proven-file"),
        pytest.param("uninstall", True, "notes.md", True, id="user-scope-unrecorded-file"),
    ],
)
def test_i10_allows_uninstall_g_to_remove_a_lock_recorded_file_through_a_user_link(
    tmp_path: Path, command: str, user_scope: bool, remove: str, flagged: bool
) -> None:
    """I10-X1 (links.scope_policy, #5578): only a proven file, only under ``uninstall -g``."""
    from apm_cli.deps.lockfile import LockFile
    from tests.lifecycle import oracles

    home, dotfiles = _user_root_world(tmp_path)
    lock = LockFile()
    lock.local_deployed_file_hashes = {".claude/skills/x/SKILL.md": "recorded"}

    def observe() -> oracles.Observation:
        artifacts = ArtifactSnapshotSet.capture({"home": home, "dotfiles": dotfiles})
        return oracles.Observation(None, artifacts, frozenset(), home, lock, user_scope=user_scope)

    before = observe()
    (dotfiles / "claude" / remove).unlink()
    after = observe()

    found = oracles._CHECKS["I10"](before, after, None, None, oracles.Operation(command))

    assert bool(found) is flagged, found
    assert (dotfiles / "claude" / remove).exists() is False
    assert (home / ".claude").is_symlink()


@pytest.mark.parametrize(
    ("plant", "flagged"),
    [
        pytest.param(True, True, id="user-file-under-recorded-directory"),
        pytest.param(False, False, id="recorded-directory-with-only-recorded-content"),
    ],
)
def test_i10_x1_never_lets_a_recorded_directory_vouch_for_an_unrecorded_file(
    tmp_path: Path, plant: bool, flagged: bool
) -> None:
    """I10-X1 exempts recorded paths only: a recorded directory and its recorded files
    may go through the user's link in ``uninstall -g``, a user file planted inside it may not.
    """
    import shutil

    from apm_cli.deps.lockfile import LockFile
    from tests.lifecycle import oracles

    home, dotfiles = _user_root_world(tmp_path)
    if plant:
        (dotfiles / "claude" / "skills" / "x" / "user-notes.md").write_text("mine\n")
    lock = LockFile()
    lock.local_deployed_file_hashes = {
        ".claude/skills/x": "recorded",
        ".claude/skills/x/SKILL.md": "recorded",
    }

    def observe() -> oracles.Observation:
        artifacts = ArtifactSnapshotSet.capture({"home": home, "dotfiles": dotfiles})
        return oracles.Observation(None, artifacts, frozenset(), home, lock, user_scope=True)

    before = observe()
    shutil.rmtree(dotfiles / "claude" / "skills" / "x")
    after = observe()

    found = oracles._CHECKS["I10"](before, after, None, None, oracles.Operation("uninstall"))

    assert bool(found) is flagged, found
    if plant:
        assert found == [
            oracles.Violation(
                "I10",
                "uninstall removed dotfiles:claude/skills/x/user-notes.md through link home:.claude",
            )
        ]


@pytest.mark.parametrize(
    ("link", "alias", "case_folding", "remove", "flagged"),
    [
        pytest.param(
            ".claude", "z-alias", False, "skills/x/SKILL.md", False, id="two-links-to-one-target"
        ),
        pytest.param(
            ".claude", "z-alias", False, "notes.md", True, id="two-links-unrecorded-file-flags"
        ),
        pytest.param(
            ".Claude",
            None,
            True,
            "skills/x/SKILL.md",
            False,
            id="mixed-case-link-on-a-case-folding-volume",
        ),
        pytest.param(
            ".Claude", None, True, "notes.md", True, id="mixed-case-unrecorded-file-flags"
        ),
    ],
)
def test_i10_x1_proves_a_recorded_file_through_any_spelling_of_its_link(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    link: str,
    alias: str | None,
    case_folding: bool,
    remove: str,
    flagged: bool,
) -> None:
    """I10-X1 judges every link to the target, compared as the volume compares paths:
    a second link to the same folder, or ``~/.Claude`` beside a lock row for
    ``.claude/...`` on Windows, never turns an authorized ``uninstall -g`` red, and
    neither spelling lets an unrecorded file go unflagged.
    """
    from apm_cli.deps.lockfile import LockFile
    from tests.lifecycle import oracles

    if case_folding:
        monkeypatch.setattr(oracles, "_fold", str.casefold)  # how win32 compares paths
    home, dotfiles = tmp_path / "home", tmp_path / "dotfiles"
    (dotfiles / "claude" / "skills" / "x").mkdir(parents=True)
    (dotfiles / "claude" / "skills" / "x" / "SKILL.md").write_text("apm\n")
    (dotfiles / "claude" / "notes.md").write_text("mine\n")
    home.mkdir()
    for name in filter(None, (link, alias)):
        (home / name).symlink_to(dotfiles / "claude", target_is_directory=True)
    lock = LockFile()
    lock.local_deployed_file_hashes = {".claude/skills/x/SKILL.md": "recorded"}

    def observe() -> oracles.Observation:
        artifacts = ArtifactSnapshotSet.capture({"home": home, "dotfiles": dotfiles})
        return oracles.Observation(None, artifacts, frozenset(), home, lock, user_scope=True)

    before = observe()
    (dotfiles / "claude" / remove).unlink()
    after = observe()

    found = oracles._CHECKS["I10"](before, after, None, None, oracles.Operation("uninstall"))

    assert [v.message.split(" through link ")[0] for v in found] == (
        [f"uninstall removed dotfiles:claude/{remove}"] if flagged else []
    ), found


@pytest.mark.parametrize(
    ("overlap", "remove", "flagged"),
    [
        pytest.param(True, "skills/x/SKILL.md", False, id="overlapping-targets-proven-file"),
        pytest.param(True, "notes.md", True, id="overlapping-targets-unrecorded-file-flags"),
        pytest.param(False, "skills/x/SKILL.md", False, id="non-overlapping-control"),
    ],
)
def test_i10_x1_judges_a_removal_by_its_most_specific_link_target(
    tmp_path: Path, overlap: bool, remove: str, flagged: bool
) -> None:
    """I10-X1: with ``home/.claude -> dotfiles/claude`` beside ``home/z-root -> dotfiles``,
    the deeper ``.claude`` route proves a lock-recorded removal under ``uninstall -g``;
    the shallower ``z-root`` target must not hide it."""
    from apm_cli.deps.lockfile import LockFile
    from tests.lifecycle import oracles

    home, dotfiles = _user_root_world(tmp_path)
    if overlap:
        (home / "z-root").symlink_to(dotfiles, target_is_directory=True)
    lock = LockFile()
    lock.local_deployed_file_hashes = {".claude/skills/x/SKILL.md": "recorded"}

    def observe() -> oracles.Observation:
        artifacts = ArtifactSnapshotSet.capture({"home": home, "dotfiles": dotfiles})
        return oracles.Observation(None, artifacts, frozenset(), home, lock, user_scope=True)

    before = observe()
    (dotfiles / "claude" / remove).unlink()
    after = observe()

    found = oracles._CHECKS["I10"](before, after, None, None, oracles.Operation("uninstall"))

    assert bool(found) is flagged, found
    assert (dotfiles / "claude" / remove).exists() is False


@pytest.mark.parametrize(
    ("chained", "remove", "flagged"),
    [
        pytest.param(True, "skills/x/SKILL.md", False, id="chained-links-proven-file"),
        pytest.param(True, "notes.md", True, id="chained-links-unrecorded-file-flags"),
        pytest.param(False, "skills/x/SKILL.md", False, id="direct-link-control"),
    ],
)
def test_i10_x1_proves_a_recorded_file_through_chained_links(
    tmp_path: Path, chained: bool, remove: str, flagged: bool
) -> None:
    """I10-X1: ``home/.claude -> .config/claude`` with ``home/.config -> dotfiles`` reaches
    the same files as a direct ``home/.claude -> dotfiles/claude``; a lock-recorded removal
    through the chain is proven under ``uninstall -g``, an unrecorded one still flags."""
    from apm_cli.deps.lockfile import LockFile
    from tests.lifecycle import oracles

    home, dotfiles = tmp_path / "home", tmp_path / "dotfiles"
    (dotfiles / "claude" / "skills" / "x").mkdir(parents=True)
    (dotfiles / "claude" / "skills" / "x" / "SKILL.md").write_text("apm\n")
    (dotfiles / "claude" / "notes.md").write_text("mine\n")
    home.mkdir()
    if chained:
        (home / ".config").symlink_to(dotfiles, target_is_directory=True)
        (home / ".claude").symlink_to(Path(".config") / "claude", target_is_directory=True)
    else:
        (home / ".claude").symlink_to(dotfiles / "claude", target_is_directory=True)
    lock = LockFile()
    lock.local_deployed_file_hashes = {".claude/skills/x/SKILL.md": "recorded"}

    def observe() -> oracles.Observation:
        artifacts = ArtifactSnapshotSet.capture({"home": home, "dotfiles": dotfiles})
        return oracles.Observation(None, artifacts, frozenset(), home, lock, user_scope=True)

    before = observe()
    (dotfiles / "claude" / remove).unlink()
    after = observe()

    found = oracles._CHECKS["I10"](before, after, None, None, oracles.Operation("uninstall"))

    assert bool(found) is flagged, found
    assert (dotfiles / "claude" / remove).exists() is False


def test_i10_a_link_cycle_beside_the_chain_terminates_and_still_judges(tmp_path: Path) -> None:
    """The hop walk is cycle-guarded: ``home/a -> b`` and ``home/b -> a`` never loop, and a
    recorded removal through ``home/.claude -> dotfiles/claude`` is still proven."""
    from apm_cli.deps.lockfile import LockFile
    from tests.lifecycle import oracles

    home, dotfiles = _user_root_world(tmp_path)
    (home / "a").symlink_to("b", target_is_directory=True)
    (home / "b").symlink_to("a", target_is_directory=True)
    lock = LockFile()
    lock.local_deployed_file_hashes = {".claude/skills/x/SKILL.md": "recorded"}

    def observe() -> oracles.Observation:
        artifacts = ArtifactSnapshotSet.capture({"home": home, "dotfiles": dotfiles})
        return oracles.Observation(None, artifacts, frozenset(), home, lock, user_scope=True)

    before = observe()
    (dotfiles / "claude" / "skills" / "x" / "SKILL.md").unlink()
    after = observe()

    found = oracles._CHECKS["I10"](before, after, None, None, oracles.Operation("uninstall"))

    assert found == [], found
