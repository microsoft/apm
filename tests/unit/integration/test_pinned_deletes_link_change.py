"""R198u (#5720): batched -g deletes keep the #5598/R168 link invariant.

PROMISE: P-LAW-links.scope_policy -- a ``-g`` delete never goes through a link
the user does not own, judged at delete time. ``write_seam.pinned_deletes()``
pins each verified directory with an ``O_NOFOLLOW`` fd and deletes relative to
it (one HOME walk per directory, not per file); a link put in after the
batch opened, a replaced final component, a missing parent, an exception inside
the batch and a platform without ``dir_fd`` must all behave as the per-delete
walk does: refuse a foreign link by name, follow a user-owned one, change
nothing outside HOME's verified tree, and leak no descriptor.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import sys
from pathlib import Path

import pytest

from apm_cli.core.invocation_memo import invocation_scope
from apm_cli.integration import write_seam
from apm_cli.utils.path_security import PathTraversalError, following_user_links

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-LAW-links.scope_policy"),
    pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink"),
]


def _foreign(monkeypatch: pytest.MonkeyPatch, *paths: Path) -> None:
    monkeypatch.setenv(
        "APM_TEST_FOREIGN_OWNED",
        os.pathsep.join(dict.fromkeys(str(p) for q in paths for p in (q, q.resolve()))),
    )


def _tree(root: Path) -> dict[str, object]:
    return {
        p.relative_to(root).as_posix(): (
            ("link", os.readlink(p)) if p.is_symlink() else p.read_bytes() if p.is_file() else "dir"
        )
        for p in sorted(root.rglob("*"))
    }


def _skills(home: Path, names: tuple[str, ...] = ("a", "b", "c")) -> Path:
    skills = home / ".claude" / "skills"
    for name in names:
        (skills / name).mkdir(parents=True)
        (skills / name / "SKILL.md").write_text(f"{name}\n", encoding="utf-8")
    return skills


def _foreign_tree(tmp_path: Path, names: tuple[str, ...] = ("a", "b", "c")) -> Path:
    foreign = tmp_path / "foreign-skills"
    for name in names:
        (foreign / name).mkdir(parents=True)
        (foreign / name / "SKILL.md").write_text(f"theirs-{name}\n", encoding="utf-8")
    return foreign


def _open_fds() -> set[str]:
    return set(os.listdir("/dev/fd"))


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "home"
    root.mkdir()
    monkeypatch.setenv("HOME", str(root))
    return root


def test_an_ancestor_replaced_by_a_foreign_link_mid_batch_is_refused(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cell 1: ~/.claude/skills becomes a foreign link after the batch's first delete.
    The next delete is refused by name and the foreign tree stays byte-identical."""
    skills = _skills(home)
    foreign = _foreign_tree(tmp_path)
    _foreign(monkeypatch, foreign)
    before = _tree(foreign)
    with invocation_scope(), following_user_links([home / ".claude"]):
        with write_seam.pinned_deletes():
            write_seam.unlink(skills / "a" / "SKILL.md")
            shutil.rmtree(skills)
            skills.symlink_to(foreign, target_is_directory=True)
            with pytest.raises(PathTraversalError, match="skills"):
                write_seam.unlink(skills / "b" / "SKILL.md")
            with pytest.raises(PathTraversalError, match="skills"):
                write_seam.rmdir(skills / "c")
    assert _tree(foreign) == before


def test_a_final_component_replaced_by_a_foreign_link_is_refused(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cell 2: the skill directory itself is replaced by a foreign link after the
    parent was pinned; rmdir of it is refused and the target is untouched."""
    skills = _skills(home)
    foreign = _foreign_tree(tmp_path, ("b",))
    _foreign(monkeypatch, foreign)
    before = _tree(foreign)
    with invocation_scope(), following_user_links([home / ".claude"]):
        with write_seam.pinned_deletes():
            write_seam.unlink(skills / "a" / "SKILL.md")
            write_seam.rmdir(skills / "a")
            shutil.rmtree(skills / "b")
            (skills / "b").symlink_to(foreign / "b", target_is_directory=True)
            with pytest.raises((PathTraversalError, OSError)):
                write_seam.rmdir(skills / "b")
    assert (skills / "b").is_symlink()
    assert _tree(foreign) == before
    assert not (skills / "a").exists()


def test_a_missing_parent_raises_as_the_walk_does(home: Path) -> None:
    """Cell 3: a parent that vanished mid-batch gives FileNotFoundError (missing_ok
    honored), never a delete elsewhere."""
    skills = _skills(home, ("a",))
    with invocation_scope(), following_user_links([home / ".claude"]):
        with write_seam.pinned_deletes():
            write_seam.unlink(skills / "a" / "SKILL.md")
            write_seam.rmdir(skills / "a")
            write_seam.unlink(skills / "gone" / "SKILL.md", missing_ok=True)
            with pytest.raises(FileNotFoundError):
                write_seam.unlink(skills / "gone" / "SKILL.md")
    assert sorted(p.name for p in skills.iterdir()) == []


def test_a_user_owned_linked_harness_root_is_still_followed(home: Path, tmp_path: Path) -> None:
    """Cell 4: a dotfiles ~/.claude the user owns is written through, as before."""
    dotfiles = tmp_path / "dotfiles" / "claude"
    dotfiles.mkdir(parents=True)
    (home / ".claude").symlink_to(dotfiles, target_is_directory=True)
    skills = _skills(home, ("a", "b"))
    with invocation_scope(), following_user_links([home / ".claude"]):
        with write_seam.pinned_deletes():
            for name in ("a", "b"):
                write_seam.unlink(skills / name / "SKILL.md")
                write_seam.rmdir(skills / name)
    assert (home / ".claude").is_symlink()
    assert sorted(p.name for p in (dotfiles / "skills").iterdir()) == []


def test_pinned_descriptors_close_when_the_batch_raises(home: Path) -> None:
    """Cell 5: an exception inside the batch closes every pinned fd."""
    skills = _skills(home)
    before = _open_fds()
    with invocation_scope(), following_user_links([home / ".claude"]):
        with pytest.raises(RuntimeError, match="boom"), write_seam.pinned_deletes():
            for name in ("a", "b"):
                write_seam.unlink(skills / name / "SKILL.md")
            raise RuntimeError("boom")
    assert _open_fds() == before
    assert (skills / "c" / "SKILL.md").is_file()


def test_without_dir_fd_the_per_delete_walk_still_refuses(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cell 6 (Windows twin): with no ``dir_fd`` support the batch falls back to the
    per-delete walk; deletes land and a replacing foreign link is still refused."""
    monkeypatch.setattr(os, "supports_dir_fd", set())
    skills = _skills(home)
    foreign = _foreign_tree(tmp_path)
    _foreign(monkeypatch, foreign)
    before = _tree(foreign)
    with invocation_scope(), following_user_links([home / ".claude"]):
        with write_seam.pinned_deletes():
            write_seam.unlink(skills / "a" / "SKILL.md")
            write_seam.rmdir(skills / "a")
            shutil.rmtree(skills)
            skills.symlink_to(foreign, target_is_directory=True)
            with pytest.raises(PathTraversalError, match="skills"):
                write_seam.unlink(skills / "b" / "SKILL.md")
    assert _tree(foreign) == before


def test_a_verified_directory_renamed_mid_batch_loses_only_the_listed_files(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-198u-moved (QL): the pinned skills directory is renamed mid-batch and a
    foreign link takes its place. The batch removes only the files it was asked to
    (the record-proven rows); a user file inside the moved directory stays, and
    nothing outside it changes."""
    skills = _skills(home)
    (skills / "b" / "notes.md").write_text("mine\n", encoding="utf-8")
    foreign = _foreign_tree(tmp_path)
    _foreign(monkeypatch, foreign)
    before = _tree(foreign)
    moved = skills.with_name("skills.moved")
    with invocation_scope(), following_user_links([home / ".claude"]):
        with write_seam.pinned_deletes():
            write_seam.unlink(skills / "a" / "SKILL.md")
            skills.rename(moved)
            skills.symlink_to(foreign, target_is_directory=True)
            # The per-delete walk refuses; a pinned fd deletes inside the moved directory.
            with contextlib.suppress(PathTraversalError):
                write_seam.unlink(skills / "b" / "SKILL.md")
    assert _tree(foreign) == before
    assert (moved / "b" / "notes.md").read_text(encoding="utf-8") == "mine\n"
    assert (moved / "c" / "SKILL.md").read_text(encoding="utf-8") == "c\n"
    assert not (moved / "a" / "SKILL.md").exists()


def test_a_link_retargeted_between_verdict_and_open_is_never_pinned(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-198u fstat fold: ~/.claude -> dotfiles (user owned) is judged, then retargeted
    to a foreign tree before the batch opens it. The opened fd's identity differs from
    the verdict's, so the batch never deletes there; the walk refuses by name."""
    dotfiles = tmp_path / "dotfiles" / "claude"
    dotfiles.mkdir(parents=True)
    claude = home / ".claude"
    claude.symlink_to(dotfiles, target_is_directory=True)
    _skills(home, ("a",))
    foreign = tmp_path / "foreign-claude"
    (foreign / "skills" / "a").mkdir(parents=True)
    (foreign / "skills" / "a" / "SKILL.md").write_text("theirs\n", encoding="utf-8")
    _foreign(monkeypatch, foreign)
    before = _tree(foreign)
    real_open = os.open

    def change_then_open(path, flags, *args, **kwargs):
        following = not flags & os.O_NOFOLLOW  # the open after the verdict, never before
        if path == ".claude" and following and kwargs.get("dir_fd") is not None:
            if os.readlink(claude) != str(foreign):
                claude.unlink()
                claude.symlink_to(foreign, target_is_directory=True)
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", change_then_open)
    if os.open not in os.supports_dir_fd:
        os.supports_dir_fd.add(os.open)
    with invocation_scope(), following_user_links([claude]):
        with write_seam.pinned_deletes(), pytest.raises(PathTraversalError):
            write_seam.unlink(claude / "skills" / "a" / "SKILL.md")
    assert _tree(foreign) == before
    assert (dotfiles / "skills" / "a" / "SKILL.md").read_text(encoding="utf-8") == "a\n"


@write_seam.pinning_deletes
def _project_batch(steps, project_root: Path) -> None:
    for step in steps:
        step()


def test_a_project_directory_replaced_by_a_link_mid_batch_changes_only_the_root(
    tmp_path: Path,
) -> None:
    """QL A2 (#5720): at project scope the batch pins below the deploy root, which the
    cleanup entry point passes as its project_root. A skills directory replaced by a link
    after the first delete never redirects the next one: it lands in the directory that
    was verified, and nothing outside the root changes (the path gates then refuse the
    link by name, rc 1: RT ls01..ls30 project cells)."""
    project = tmp_path / "proj"
    skills = _skills(project)
    outside = _foreign_tree(tmp_path)
    before = _tree(outside)

    def replace() -> None:
        skills.rename(skills.with_name("skills.orig"))
        skills.symlink_to(outside, target_is_directory=True)

    with invocation_scope():
        _project_batch(
            [
                lambda: write_seam.unlink(skills / "a" / "SKILL.md"),
                replace,
                lambda: write_seam.unlink(skills / "b" / "SKILL.md"),
            ],
            project,
        )

    assert _tree(outside) == before
    assert not (project / ".claude" / "skills.orig" / "b" / "SKILL.md").exists()


def test_preflight_pins_a_user_owned_link_and_opens_no_extra_descriptor(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-5720-preflight: a user-owned link below a root is pinned to the directory judged,
    a delete under it lands there after the link is changed, a foreign link is refused
    before any change, and the command boundary closes every held descriptor."""
    from apm_cli.utils.path_security import (
        close_preflight_link_pins,
        pin_user_links_before_changes,
    )

    dotfiles = tmp_path / "dotfiles"
    (dotfiles / "s").mkdir(parents=True)
    (dotfiles / "s" / "SKILL.md").write_text("s\n", encoding="utf-8")
    (home / ".claude").mkdir()
    link = home / ".claude" / "skills"
    link.symlink_to(dotfiles, target_is_directory=True)
    replacement = _foreign_tree(tmp_path)
    before_fds, before = _open_fds(), _tree(replacement)

    with invocation_scope(), following_user_links([home / ".claude"]):
        assert pin_user_links_before_changes([link / "s" / "SKILL.md"]) is None
        link.unlink()
        link.symlink_to(replacement, target_is_directory=True)
        with write_seam.pinned_deletes():
            write_seam.unlink(link / "s" / "SKILL.md", missing_ok=True)
        close_preflight_link_pins()
        _foreign(monkeypatch, replacement)
        refused = pin_user_links_before_changes([link / "a" / "SKILL.md"])
        close_preflight_link_pins()

    assert not (dotfiles / "s" / "SKILL.md").exists()
    assert _tree(replacement) == before
    assert refused is not None and "skills" in refused
    assert _open_fds() == before_fds
