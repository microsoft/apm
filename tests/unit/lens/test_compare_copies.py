"""Same-name copies compared by content (``apm list`` FILES labels).

Size first: the relative file set and sizes come from lstat only, and raw bytes
are read only when they match. Reads are counted at the I/O boundary
(``os.open``), never by patching the lens.
"""

from __future__ import annotations

import os
import time

import pytest

from apm_cli.lens.inventory import (
    _CompareBudget,
    _copy_shape,
    _CopyHashes,
    _same_bytes,
    compare_copies,
)
from apm_cli.lens.model import Evidence, Item, Location, Source

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-LAW-list.read_only", "P-LAW-list.nondisclosure"),
]


def _skill(path, scope="user", layer="unrecorded"):
    loc = Location(path=str(path), entry=None, harnesses=(), targets=(), evidence=Evidence())
    return Item("skill", "genesis", scope, Source(layer, "none", "reads"), "found", (loc,))


def _tree(root, files: dict[str, bytes]):
    for rel, data in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return root


@pytest.fixture
def opens(monkeypatch):
    real = os.open
    seen: list[str] = []

    def counted(path, *args, **kwargs):
        seen.append(os.fspath(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", counted)
    return seen


def _classes(items):
    return [loc.content_class for item in compare_copies(items) for loc in item.locations]


def _file_opens(seen):
    return [p for p in seen if os.path.isfile(p)]


def test_a_single_copy_is_never_opened(tmp_path, opens):
    a = _tree(tmp_path / "a", {"SKILL.md": b"x"})
    assert _classes([_skill(a)]) == [None]
    assert _file_opens(opens) == []


def test_byte_identical_copies_are_the_same(tmp_path, opens):
    a = _tree(tmp_path / "a", {"SKILL.md": b"hi\n", "ref/x.md": b"r"})
    b = _tree(tmp_path / "b", {"SKILL.md": b"hi\n", "ref/x.md": b"r"})
    first, second = _classes([_skill(a), _skill(b)])
    assert first is not None
    assert first == second
    assert len(_file_opens(opens)) == 4


def test_different_sizes_are_different_files_with_zero_reads(tmp_path, opens):
    a = _tree(tmp_path / "a", {"SKILL.md": b"a\r\nb\r\n"})
    b = _tree(tmp_path / "b", {"SKILL.md": b"a\nb\n"})
    first, second = _classes([_skill(a), _skill(b)])
    assert None not in (first, second)
    assert first != second
    assert _file_opens(opens) == []


def test_equal_size_line_ending_swap_is_different_files(tmp_path):
    a = _tree(tmp_path / "a", {"SKILL.md": b"a\r\nbb\n"})
    b = _tree(tmp_path / "b", {"SKILL.md": b"a\nbb\r\n"})
    first, second = _classes([_skill(a), _skill(b)])
    assert None not in (first, second)
    assert first != second


def test_reading_stops_at_the_first_differing_file(tmp_path, opens):
    a = _tree(tmp_path / "a", {"a.md": b"1", "b.md": b"2", "c.md": b"3"})
    b = _tree(tmp_path / "b", {"a.md": b"9", "b.md": b"2", "c.md": b"3"})
    first, second = _classes([_skill(a), _skill(b)])
    assert first != second
    assert sorted(os.path.basename(p) for p in _file_opens(opens)) == ["a.md", "a.md"]


def test_a_link_below_a_copy_is_not_compared_and_not_opened(tmp_path, opens):
    outside = _tree(tmp_path / "outside", {"secret.md": b"s"})
    a = _tree(tmp_path / "a", {"SKILL.md": b"x"})
    os.symlink(outside / "secret.md", a / "link.md")
    b = _tree(tmp_path / "b", {"SKILL.md": b"x", "link.md": b"s"})
    first, _ = _classes([_skill(a), _skill(b)])
    assert first is None
    assert not any("secret" in p for p in opens)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX FIFO")
def test_a_fifo_inside_a_copy_is_not_compared_and_never_hangs(tmp_path, opens):
    a = _tree(tmp_path / "a", {"SKILL.md": b"x"})
    os.mkfifo(a / "pipe")
    b = _tree(tmp_path / "b", {"SKILL.md": b"x", "pipe": b""})
    started = time.monotonic()
    first, _ = _classes([_skill(a), _skill(b)])
    assert first is None
    assert time.monotonic() - started < 5
    assert not any(p.endswith("pipe") for p in opens)


def test_a_copy_over_the_file_cap_is_not_compared_or_opened(tmp_path, opens):
    big = b"x" * (1024 * 1024 + 1)
    a = _tree(tmp_path / "a", {"SKILL.md": big})
    b = _tree(tmp_path / "b", {"SKILL.md": big})
    started = time.monotonic()
    assert _classes([_skill(a), _skill(b)]) == [None, None]
    assert time.monotonic() - started < 5
    assert _file_opens(opens) == []


def test_the_command_byte_budget_stops_reading_and_labels_not_compared(tmp_path):
    a = _tree(tmp_path / "a", {"SKILL.md": b"0123456789"})
    b = _tree(tmp_path / "b", {"SKILL.md": b"0123456789"})
    budget = _CompareBudget(bytes_left=15)
    out = compare_copies([_skill(a), _skill(b)], budget)
    assert [loc.content_class for item in out for loc in item.locations] == [0, None]
    assert budget.hashed_bytes == 10


def test_the_same_physical_copy_is_read_once(tmp_path, opens):
    a = _tree(tmp_path / "a", {"SKILL.md": b"x"})
    os.symlink(a, tmp_path / "alias")
    first, second = _classes([_skill(a), _skill(tmp_path / "alias")])
    assert first == second == 0
    assert _file_opens(opens) == []


def test_compare_writes_nothing(tmp_path):
    a = _tree(tmp_path / "a", {"SKILL.md": b"x"})
    b = _tree(tmp_path / "b", {"SKILL.md": b"x"})
    before = {p: p.stat().st_mtime_ns for p in tmp_path.rglob("*")}
    compare_copies([_skill(a), _skill(b)])
    assert {p: p.stat().st_mtime_ns for p in tmp_path.rglob("*")} == before


def test_a_truncated_walk_is_not_compared(tmp_path):
    files = {f"f{i:04d}.md": b"x" for i in range(2001)}
    a = _tree(tmp_path / "a", files)
    b = _tree(tmp_path / "b", files)
    assert _classes([_skill(a), _skill(b)]) == [None, None]


@pytest.mark.skipif(not hasattr(os, "getuid"), reason="POSIX owner ids")
def test_a_root_link_owned_by_another_user_is_not_compared(tmp_path, monkeypatch, opens):
    real = _tree(tmp_path / "real", {"SKILL.md": b"x"})
    link = tmp_path / "link"
    os.symlink(real, link)
    b = _tree(tmp_path / "b", {"SKILL.md": b"x"})
    real_lstat, real_scandir = os.lstat, os.scandir
    listed: list[str] = []

    def foreign(path, *args, **kwargs):
        st = real_lstat(path, *args, **kwargs)
        if os.fspath(path) == str(link):
            values = list(st)
            values[4] = os.getuid() + 1
            return os.stat_result(values)
        return st

    def counted_scandir(path=".", *args, **kwargs):
        listed.append(str(path))
        return real_scandir(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", foreign)
    monkeypatch.setattr(os, "scandir", counted_scandir)
    first, _ = _classes([_skill(link), _skill(b)])
    assert first is None
    assert not any(p.startswith((str(link), str(real))) for p in listed)
    assert not any(p.startswith((str(link), str(real))) for p in opens)
    # The realpath memo never labels a refused link "same" as its target.
    assert _classes([_skill(real), _skill(link), _skill(b)])[1] is None


def _swapped(tmp_path, swap):
    """Shape both copies, then change one member of ``a`` before any read."""
    a = _tree(tmp_path / "a", {"SKILL.md": b"same bytes"})
    b = _tree(tmp_path / "b", {"SKILL.md": b"same bytes"})
    shape_a, shape_b = _copy_shape(str(a)), _copy_shape(str(b))
    assert shape_a == shape_b == (("SKILL.md", 10),)
    member = a / "SKILL.md"
    member.unlink()
    swap(member)
    budget = _CompareBudget()
    left = _CopyHashes(str(a), shape_a, budget)
    right = _CopyHashes(str(b), shape_b, budget)
    return _same_bytes(left, right), budget


def test_a_member_swapped_to_a_link_after_the_shape_pass_is_never_same(tmp_path, opens):
    """TOCTOU (QL QM5): a member replaced by a link after lstat is refused, never followed."""
    outside = _tree(tmp_path / "outside", {"SKILL.md": b"same bytes"})
    same, budget = _swapped(tmp_path, lambda m: os.symlink(outside / "SKILL.md", m))
    assert same is None
    assert not any(p.startswith(str(outside)) for p in opens)
    assert budget.hashed_bytes == 0


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX FIFO")
def test_a_member_swapped_to_a_fifo_after_the_shape_pass_is_not_compared(tmp_path):
    started = time.monotonic()
    same, budget = _swapped(tmp_path, os.mkfifo)
    assert same is None
    assert budget.hashed_bytes == 0
    assert time.monotonic() - started < 5


def test_a_member_swapped_to_a_directory_after_the_shape_pass_is_not_compared(tmp_path):
    same, budget = _swapped(tmp_path, lambda m: m.mkdir())
    assert same is None
    assert budget.hashed_bytes == 0


def test_a_member_resized_after_the_shape_pass_is_not_compared(tmp_path):
    same, budget = _swapped(tmp_path, lambda m: m.write_bytes(b"same bytes, longer"))
    assert same is None
    assert budget.hashed_bytes == 0
