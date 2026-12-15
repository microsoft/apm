"""A cached checkout entry that is not a directory is discarded and the cache heals (#5652).

PROMISE: P-LAW-filesystem.regular_files_only -- APM never opens, reads through
or waits on a FIFO, socket or device; a link is removed as a link, its target
never touched.
PROMISE: P-LAW-outcome.status_matches_state -- the install that meets the
obstruction succeeds and leaves a valid checkout in its place, so the next
install reuses it instead of fetching again.

Before the fix eviction ran ``rmtree`` on the entry, which cannot remove a
FIFO, so every install fell back to a fresh clone and the cache never healed.

CELL: OP=install SRC=git PRIM=skill SCOPE=project CACHE=checkout-variant
      FTYPE={fifo,link-to-dir,dir-garbage}
"""

from __future__ import annotations

import os
import shutil
import stat
import sys
from pathlib import Path

import pytest

from tests.lifecycle import driver

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.lifecycle_smoke,
    pytest.mark.platform_sensitive,
    pytest.mark.promise(
        "P-LAW-filesystem.regular_files_only",
        "P-LAW-outcome.status_matches_state",
    ),
]

_needs_posix = pytest.mark.skipif(
    sys.platform == "win32" or not hasattr(os, "mkfifo"),
    reason="FIFOs and unprivileged symlinks are POSIX-only here",
)


def _evidence(result) -> str:
    return f"exit={result.returncode}\nstdout={result.stdout}\nstderr={result.stderr}"


def _checkout_entry(cache: Path) -> Path:
    """The one checkout variant (``checkouts_v1/<shard>/<sha>/<variant>``) the install wrote."""
    entries = [
        variant
        for shard in (cache / "git" / "checkouts_v1").iterdir()
        if shard.is_dir()
        for sha in shard.iterdir()
        if sha.is_dir()
        for variant in sha.iterdir()
        if variant.is_dir() and not variant.is_symlink() and ".inc." not in variant.name
    ]
    assert len(entries) == 1, entries
    return entries[0]


def _fresh_install(world) -> object:
    shutil.rmtree(world.project / "apm_modules", ignore_errors=True)
    return driver.run(world, "install")


@_needs_posix
@pytest.mark.parametrize("kind", ["fifo", "link-to-dir", "dir-garbage"])
def test_a_non_directory_checkout_entry_is_discarded_and_the_cache_heals(
    lifecycle_world, tmp_path: Path, kind: str
) -> None:
    world = lifecycle_world
    cache = world.cache_root
    assert cache is not None
    first = driver.run(world, f"install {world.packages['p-skill:git'].spec}")
    assert first.returncode == 0, _evidence(first)
    entry = _checkout_entry(cache)
    shutil.rmtree(entry)
    outside = tmp_path / "outside"
    if kind == "fifo":
        os.mkfifo(entry)
    elif kind == "dir-garbage":
        # A directory that is no git checkout: the trust check discards it.
        entry.mkdir()
        (entry / "junk.txt").write_text("not a checkout\n", encoding="utf-8")
    else:
        outside.mkdir()
        (outside / "keep.txt").write_text("user data\n", encoding="utf-8")
        os.symlink(outside, entry)

    healed = _fresh_install(world)

    assert healed.returncode == 0, _evidence(healed)
    # Named once, as one console line in #5640's wording (no raw logging line).
    output = " ".join((healed.stdout + healed.stderr).split())
    assert output.count("Discarding cached git repository") == 1, _evidence(healed)
    reason = "unreadable git state" if kind == "dir-garbage" else "not a directory"
    assert f"({reason}" in output and "; fetching it again." in output, _evidence(healed)
    assert "WARNING apm_cli" not in output, _evidence(healed)
    assert entry.is_dir() and not entry.is_symlink(), "the cache entry was not rebuilt"
    assert not (entry / "junk.txt").exists(), "the garbage entry was reused"
    assert not stat.S_ISFIFO(entry.lstat().st_mode)
    assert any((world.project / "apm_modules").rglob("SKILL.md")), _evidence(healed)
    if kind == "link-to-dir":
        assert (outside / "keep.txt").read_text(encoding="utf-8") == "user data\n"
        assert sorted(p.name for p in outside.iterdir()) == ["keep.txt"]
    rebuilt = entry.lstat().st_ino

    reused = _fresh_install(world)

    assert reused.returncode == 0, _evidence(reused)
    assert entry.lstat().st_ino == rebuilt, "the healed cache entry was not reused"
