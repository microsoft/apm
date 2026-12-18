"""A dry-run preview writes nothing, and an unseamed write fails loud (#5541 v4)."""

from __future__ import annotations

import contextlib
import os
import sqlite3
from pathlib import Path

import pytest

from apm_cli.integration import write_seam

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I5")]


def test_seam_writes_are_skipped_while_previewing(tmp_path: Path) -> None:
    target = tmp_path / "settings.json"
    existing = tmp_path / "keep.json"
    existing.write_text("{}", encoding="utf-8")

    with write_seam.previewing():
        write_seam.mkdir(tmp_path / "dir", parents=True, exist_ok=True)
        write_seam.atomic_write_text(target, "{}")
        assert write_seam.write_json_config(target, {"a": 1}) is True
        write_seam.unlink(existing)

    assert sorted(path.name for path in tmp_path.iterdir()) == ["keep.json"]
    assert existing.read_text(encoding="utf-8") == "{}"


@pytest.mark.parametrize(
    "mutation",
    ["write", "remove", "rename", "mkdir", "sqlite-file"],
)
def test_an_unseamed_write_raises_and_changes_nothing(tmp_path: Path, mutation: str) -> None:
    existing = tmp_path / "keep.json"
    existing.write_text("{}", encoding="utf-8")
    before = {path.name: path.read_bytes() for path in tmp_path.iterdir()}
    actions = {
        "write": lambda: (tmp_path / "new.json").write_text("x", encoding="utf-8"),
        "remove": lambda: os.remove(existing),
        "rename": lambda: os.rename(existing, tmp_path / "moved.json"),
        "mkdir": lambda: os.mkdir(tmp_path / "made"),
        "sqlite-file": lambda: sqlite3.connect(tmp_path / "state.db").execute("create table t(x)"),
    }

    with pytest.raises(
        write_seam.UnseamedPreviewWriteError, match="outside the integrator write seam"
    ):
        with write_seam.previewing():
            actions[mutation]()

    assert {path.name: path.read_bytes() for path in tmp_path.iterdir()} == before


@pytest.mark.skipif(not hasattr(os, "fchmod"), reason="descriptor metadata calls are POSIX")
@pytest.mark.parametrize("change", ["fchmod", "fchown", "futimes"])
def test_a_metadata_change_through_a_read_only_descriptor_raises(
    tmp_path: Path, change: str
) -> None:
    """A descriptor opened read-only can still change metadata: it is the write (AUD C1)."""
    existing = tmp_path / "keep.json"
    existing.write_text("{}", encoding="utf-8")
    existing.chmod(0o644)
    os.utime(existing, ns=(1_000_000_000, 1_000_000_000))
    before = existing.stat()
    fd = os.open(existing, os.O_RDONLY)
    actions = {
        "fchmod": lambda: os.fchmod(fd, 0o600),
        "fchown": lambda: os.fchown(fd, before.st_uid, before.st_gid),
        "futimes": lambda: os.utime(fd, ns=(2_000_000_000, 2_000_000_000)),
    }
    try:
        with pytest.raises(write_seam.UnseamedPreviewWriteError, match="descriptor"):
            with write_seam.previewing():
                actions[change]()
    finally:
        os.close(fd)

    after = existing.stat()
    assert (after.st_mode, after.st_uid, after.st_gid, after.st_mtime_ns) == (
        before.st_mode,
        before.st_uid,
        before.st_gid,
        before.st_mtime_ns,
    )


def test_a_swallowed_violation_still_fails_the_preview(tmp_path: Path) -> None:
    with pytest.raises(write_seam.UnseamedPreviewWriteError):
        with write_seam.previewing():
            # An integrator that swallows everything still cannot hide it.
            with contextlib.suppress(BaseException):
                (tmp_path / "new.json").write_text("x", encoding="utf-8")

    assert not (tmp_path / "new.json").exists()


def test_writes_work_again_after_the_preview(tmp_path: Path) -> None:
    with write_seam.previewing():
        pass
    write_seam.atomic_write_text(tmp_path / "after.json", "{}")
    (tmp_path / "plain.json").write_text("{}", encoding="utf-8")

    assert (tmp_path / "after.json").read_text(encoding="utf-8") == "{}"


def test_an_in_memory_database_is_not_a_write() -> None:
    with write_seam.previewing():
        rows = sqlite3.connect(":memory:").execute("select 1").fetchall()

    assert rows == [(1,)]
