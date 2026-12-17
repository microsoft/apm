"""The verified-state record primitives judge what they read, walk and key (#6050).

Each cell pins one load-bearing condition of ``install/verdict_core.py``: a record
input that is not a regular file is never read, a linked directory inside a walked
input is never entered, and the digest keeps tag/data boundaries and absent/empty
apart.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from apm_cli.install import verdict_core

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I2")]

_POSIX = pytest.mark.skipif(os.name == "nt", reason="FIFOs and POSIX symlinks")


def _input(tmp_path: Path, kind: str) -> Path:
    target = tmp_path / "real.txt"
    target.write_bytes(b"secret\n")
    path = tmp_path / "input"
    if kind == "fifo":
        os.mkfifo(path)
    elif kind == "directory":
        path.mkdir()
    else:
        path.symlink_to(target)
    return path


@_POSIX
@pytest.mark.parametrize("kind", ["fifo", "directory", "symlink"])
def test_a_record_input_that_is_not_a_regular_file_is_never_read(tmp_path: Path, kind: str) -> None:
    path = _input(tmp_path, kind)
    digest = verdict_core.Digest(b"k")

    with pytest.raises(OSError):
        digest.file("input", path)

    assert digest.tags == []  # nothing keyed: the record misses


@_POSIX
def test_a_linked_directory_inside_a_walked_input_is_not_entered(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "x.md").write_text("x\n", encoding="utf-8")
    base = tmp_path / "input"
    (base / "sub").mkdir(parents=True)
    (base / "sub" / "a.md").write_text("a\n", encoding="utf-8")
    (base / "link").symlink_to(outside, target_is_directory=True)

    walked = sorted(path.relative_to(base).as_posix() for path in verdict_core.walk_files(base))

    assert walked == ["link", "sub/a.md"]


def _hex(*puts: tuple[str, bytes]) -> str:
    digest = verdict_core.Digest(b"k")
    for tag, data in puts:
        digest.put(tag, data)
    return digest.hexdigest()


def test_a_tag_never_runs_into_its_data() -> None:
    # Without the tag's length prefix both streams are the same bytes.
    split = _hex(("t", b"x"), ("u", b""))
    joined = _hex(("t\x01\x00\x00\x00\x00\x00\x00\x00xu", b""))

    assert split != joined


def test_an_absent_input_never_keys_like_an_empty_one(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.write_bytes(b"")
    absent, present = verdict_core.Digest(b"k"), verdict_core.Digest(b"k")

    absent.file("input", tmp_path / "missing")
    present.file("input", empty)

    assert absent.hexdigest() != present.hexdigest()


def test_the_output_tee_records_text_and_forwards_every_write() -> None:
    """Click's ``write(b"")`` probe never reaches the record; bytes are kept as text (#6802)."""

    class _Stream:
        def __init__(self) -> None:
            self.writes: list[object] = []

        def write(self, data: object) -> int:
            self.writes.append(data)
            return len(data)  # type: ignore[arg-type]

    stream = _Stream()
    tee = verdict_core.Tee(stream)

    for data in (b"", b"x", "y"):
        tee.write(data)

    assert stream.writes == [b"", b"x", "y"]
    assert tee.parts == ["x", "y"]
    assert "".join(tee.parts) == "xy"


_RECORDED_MAC_INPUTS = (
    ("lock", b"lockfile_version: '4'\n"),
    ("env:HOME", b"\x01/home/u"),
    ("governed:.github/prompts/a.md", b"\x01body\n"),
)
# The MAC of _RECORDED_MAC_INPUTS under b"k" * 32, recorded before per-input digests
# became lazy (#6824 follow-up): the record's MAC must not move.
_RECORDED_MAC = "e9c948551be8fec1038ec8c648835a04d363a55179e2cecec2acd44e31e883c7"


@pytest.mark.parametrize("tagged", [True, False])
def test_the_record_mac_is_byte_identical_with_or_without_input_digests(tagged: bool) -> None:
    """#6824 follow-up (QL): a replay keys no per-input digests, and its MAC over the
    same inputs, in the same order, is the one a writer records."""
    digest = verdict_core.Digest(b"k" * 32, tagged=tagged)
    for tag, data in _RECORDED_MAC_INPUTS:
        digest.put(tag, data)

    assert digest.hexdigest() == _RECORDED_MAC
    assert [tag for tag, _ in digest.tags] == (
        [t for t, _ in _RECORDED_MAC_INPUTS] if tagged else []
    )
