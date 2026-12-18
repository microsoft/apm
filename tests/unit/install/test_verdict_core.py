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


def test_a_hit_digest_retains_no_input_bytes() -> None:
    """A hit MACs every keyed input but keeps none of them (#6578): what it retains
    grows with the number of inputs, never with their bytes (a 5 MB governed file)."""
    import tracemalloc

    tracemalloc.start()
    try:
        digest = verdict_core.Digest(b"k" * 32)
        before = tracemalloc.get_traced_memory()[0]
        digest.put("governed:big", b"x" * (5 << 20))
        digest.put("governed:small", b"y")
        retained = tracemalloc.get_traced_memory()[0] - before
    finally:
        tracemalloc.stop()

    assert retained < 64 << 10, f"a hit digest retained {retained} bytes"
    assert digest.tags == []  # no per-input digest on a hit


def test_a_recording_digest_keeps_one_short_tag_per_input() -> None:
    """A record (or a miss's explanation) keys each input by a 16-hex-digit tag."""
    digest = verdict_core.Digest(b"k" * 32, tagged=True)
    digest.put("governed:big", b"x" * (5 << 20))
    digest.put("governed:small", b"y")

    assert [tag for tag, _ in digest.tags] == ["governed:big", "governed:small"]
    assert all(len(value) == 16 for _, value in digest.tags)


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
