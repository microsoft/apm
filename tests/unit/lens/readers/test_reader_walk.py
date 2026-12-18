"""The bounded walker and file readers: hostile inputs never hang, abort, or over-read."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from apm_cli.lens.readers import walk as walk_module
from apm_cli.lens.readers.walk import (
    FRONTMATTER_CAP,
    read_file,
    read_frontmatter_block,
    root_status,
    walk,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-COMPAT-harness-conformance")]

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="FIFOs and POSIX links")


def test_absent_root_is_absent_not_empty(tmp_path: Path) -> None:
    assert walk(str(tmp_path / "missing"), 1).status == "absent"
    empty = tmp_path / "empty"
    empty.mkdir()
    result = walk(str(empty), 1)
    assert (result.status, result.entries) == ("read", ())


def test_a_file_where_a_folder_is_documented_is_unreadable(tmp_path: Path) -> None:
    target = tmp_path / "skills"
    target.write_text("x", encoding="utf-8")
    assert root_status(str(target), follow_user_link=False) == ("unreadable", "not a directory")


def test_walk_stops_at_the_entry_cap_and_reports_truncated(tmp_path: Path) -> None:
    for index in range(30):
        (tmp_path / f"d{index:02d}").mkdir()
    result = walk(str(tmp_path), 1, max_entries=10)
    assert result.status == "truncated"
    assert len(result.entries) == 10


def test_walk_respects_depth_and_leaf(tmp_path: Path) -> None:
    (tmp_path / "group" / "skill").mkdir(parents=True)
    (tmp_path / "group" / "skill" / "SKILL.md").write_text("---\n---\n", encoding="utf-8")
    (tmp_path / "leaf").mkdir()
    (tmp_path / "leaf" / "SKILL.md").write_text("x", encoding="utf-8")
    shallow = walk(str(tmp_path), 1)
    assert sorted(entry.rel for entry in shallow.entries) == ["group", "leaf"]
    deep = walk(str(tmp_path), 2, leaf=lambda path: os.path.exists(os.path.join(path, "SKILL.md")))
    assert sorted(entry.rel for entry in deep.entries) == ["group", "group/skill", "leaf"]


@posix_only
def test_symlink_loop_below_a_root_is_listed_never_followed(tmp_path: Path) -> None:
    (tmp_path / "loop").symlink_to(tmp_path / "loop")
    (tmp_path / "up").symlink_to(tmp_path)
    result = walk(str(tmp_path), 5)
    assert result.status == "read"
    assert {(entry.name, entry.is_link, entry.is_dir) for entry in result.entries} == {
        ("loop", True, False),
        ("up", True, False),
    }


@posix_only
def test_linked_root_is_followed_only_when_user_owned(tmp_path: Path, monkeypatch) -> None:
    real = tmp_path / "real"
    real.mkdir()
    (real / "a").mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    monkeypatch.setattr(walk_module, "user_owned_link", lambda path: False)
    assert walk(str(link), 1, follow_user_link=True).status == "unreadable"
    assert walk(str(link), 1, follow_user_link=True).reason == "link not followed"
    monkeypatch.setattr(walk_module, "user_owned_link", lambda path: True)
    assert walk(str(link), 1, follow_user_link=False).reason == "link not followed"
    followed = walk(str(link), 1, follow_user_link=True)
    assert (followed.status, [entry.name for entry in followed.entries]) == ("read", ["a"])


@posix_only
def test_fifo_settings_file_never_blocks(tmp_path: Path) -> None:
    fifo = tmp_path / "settings.json"
    os.mkfifo(fifo)
    result = read_file(str(fifo), 1024)
    assert (result.status, result.reason) == ("unreadable", "not a regular file")


@posix_only
def test_fifo_skill_md_frontmatter_never_blocks(tmp_path: Path) -> None:
    fifo = tmp_path / "SKILL.md"
    os.mkfifo(fifo)
    assert read_frontmatter_block(str(fifo)) is None


def test_oversized_settings_file_is_unreadable(tmp_path: Path) -> None:
    big = tmp_path / "settings.json"
    big.write_bytes(b"{" + b" " * 2048 + b"}")
    result = read_file(str(big), 1024)
    assert (result.status, result.reason) == ("unreadable", "larger than 1024 bytes")


@posix_only
def test_linked_settings_file_in_a_project_is_not_followed(tmp_path: Path) -> None:
    real = tmp_path / "real.json"
    real.write_text("{}", encoding="utf-8")
    link = tmp_path / "settings.json"
    link.symlink_to(real)
    result = read_file(str(link), 1024)
    assert (result.status, result.reason, result.is_link) == (
        "unreadable",
        "link not followed",
        True,
    )


def test_huge_unclosed_frontmatter_reads_at_most_the_cap(tmp_path: Path, monkeypatch) -> None:
    skill = tmp_path / "SKILL.md"
    with skill.open("wb") as handle:
        handle.write(b"---\ndescription: x\n")
        handle.write(b"k: v\n" * (10 * 1024 * 1024 // 5))
    read_sizes: list[int] = []
    real_open = walk_module.open_regular_file

    class Counting:
        def __init__(self, handle) -> None:
            self._handle = handle

        def __enter__(self):
            return self

        def __exit__(self, *exc) -> None:
            self._handle.close()

        def read(self, size: int = -1) -> bytes:
            data = self._handle.read(size)
            read_sizes.append(len(data))
            return data

    def counting_open(path, *, follow_links=False):
        return Counting(real_open(path, follow_links=follow_links))

    # The I/O boundary (path_security.open_regular_file), not the reader itself.
    monkeypatch.setattr(walk_module, "open_regular_file", counting_open)
    assert read_frontmatter_block(str(skill)) is None
    assert sum(read_sizes) == FRONTMATTER_CAP


def test_closed_frontmatter_is_returned(tmp_path: Path) -> None:
    skill = tmp_path / "SKILL.md"
    skill.write_bytes(b"---\nname: a\ndescription: b\n---\nbody\n")
    assert read_frontmatter_block(str(skill)) == "name: a\ndescription: b\n"


def test_document_without_frontmatter_returns_none(tmp_path: Path) -> None:
    skill = tmp_path / "SKILL.md"
    skill.write_text("# title\n---\n", encoding="utf-8")
    assert read_frontmatter_block(str(skill)) is None


@posix_only
def test_root_owned_gate_is_rejudged_on_the_opened_file(tmp_path: Path, monkeypatch) -> None:
    managed = tmp_path / "managed-settings.json"
    managed.write_text("{}", encoding="utf-8")
    real_lstat = os.lstat

    def root_owned_lstat(path, *args, **kwargs):
        # The path judged before the open looks root-owned; the opened file is not.
        found = real_lstat(path, *args, **kwargs)
        if os.fspath(path) != str(managed):
            return found
        values = list(found)
        values[4] = 0
        return os.stat_result(values)

    monkeypatch.setattr(os, "lstat", root_owned_lstat)
    result = read_file(str(managed), 1024, root_owned=True)
    assert (result.status, result.reason) == ("unreadable", "not root-owned or world-writable")


@posix_only
def test_folder_swapped_for_a_link_below_the_root_is_refused(tmp_path: Path) -> None:
    real = tmp_path / "elsewhere"
    real.mkdir()
    (real / "secret").mkdir()
    swapped = tmp_path / "swapped"
    swapped.symlink_to(real)
    with pytest.raises(OSError):
        walk_module._list_dir(str(swapped), below_root=True)
    assert [row[0] for row in walk_module._list_dir(str(real), below_root=True)] == ["secret"]


class _Entry:
    def __init__(self, name: str) -> None:
        self.name = name

    def is_symlink(self) -> bool:
        return False

    def is_dir(self, follow_symlinks: bool = True) -> bool:
        return False

    def is_file(self, follow_symlinks: bool = True) -> bool:
        return True

    def stat(self, follow_symlinks: bool = True) -> os.stat_result:
        # A plain file: Windows asks every entry whether it is a junction, so its
        # attribute fields are 0, never None (POSIX ignores them).
        return os.stat_result(
            (0o100644, 0, 0, 1, 0, 0, 0, 0, 0, 0), {"st_file_attributes": 0, "st_reparse_tag": 0}
        )


def test_a_huge_directory_is_read_only_up_to_the_entry_allowance() -> None:
    """The cap bounds the work: at most allowance + 1 entries are drained (#6342 :444)."""
    from apm_cli.lens.readers.walk import _entries

    drained = []

    def entries():
        for index in range(500):
            drained.append(index)
            yield _Entry(f"f{index:03d}")

    rows = _entries(entries(), 10)

    assert len(drained) == 11
    assert len(rows) == 11
    assert rows == sorted(rows)
