"""GitCache's bucket roots stay owner-only without moving their ctime (T-current, #5384).

An unconditional chmod on every cache open moved each root's ctime, so a run that
only read the cache looked like it had changed it (the re-pass record then missed
under load). The roots are now created 0o700 and chmodded only when a mode was
loosened; a link keeps today's behaviour.
"""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from apm_cli.cache.git_cache import GitCache
from apm_cli.cache.paths import get_git_checkouts_path, get_git_db_path

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-INV-I2"),
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes and ctimes"),
]


def _roots(cache_root: Path) -> tuple[Path, Path]:
    return get_git_db_path(cache_root), get_git_checkouts_path(cache_root)


def test_opening_the_cache_twice_leaves_its_roots_ctime_unchanged(tmp_path: Path) -> None:
    GitCache(tmp_path)
    before = [os.lstat(root).st_ctime_ns for root in _roots(tmp_path)]
    GitCache(tmp_path)
    after = [os.lstat(root).st_ctime_ns for root in _roots(tmp_path)]
    assert after == before
    assert [stat.S_IMODE(os.lstat(root).st_mode) for root in _roots(tmp_path)] == [0o700, 0o700]


def test_a_loosened_root_is_repaired_to_owner_only(tmp_path: Path) -> None:
    GitCache(tmp_path)
    for root in _roots(tmp_path):
        os.chmod(root, 0o755)  # noqa: S103  (the loosened mode under test)
    GitCache(tmp_path)
    assert [stat.S_IMODE(os.lstat(root).st_mode) for root in _roots(tmp_path)] == [0o700, 0o700]


def test_a_symlinked_cache_root_gets_owner_only_buckets_in_its_target(tmp_path: Path) -> None:
    real = tmp_path / "real-cache"
    real.mkdir()
    link = tmp_path / "cache"
    link.symlink_to(real, target_is_directory=True)
    GitCache(link)
    before = [os.lstat(root).st_ctime_ns for root in _roots(real)]
    GitCache(link)
    assert [os.lstat(root).st_ctime_ns for root in _roots(real)] == before
    assert [stat.S_IMODE(os.lstat(root).st_mode) for root in _roots(real)] == [0o700, 0o700]


def test_a_linked_bucket_keeps_todays_behaviour(tmp_path: Path) -> None:
    """A link at a bucket path is followed, as Path.mkdir(exist_ok=True) and chmod did."""
    target = tmp_path / "elsewhere"
    target.mkdir(mode=0o755)
    os.chmod(target, 0o755)  # noqa: S103  (a linked bucket, loosened)
    get_git_checkouts_path(tmp_path).parent.mkdir(parents=True, exist_ok=True)
    get_git_checkouts_path(tmp_path).symlink_to(target, target_is_directory=True)
    GitCache(tmp_path)
    assert stat.S_IMODE(os.stat(target).st_mode) == 0o700


def test_a_file_at_a_bucket_path_is_refused_as_before(tmp_path: Path) -> None:
    bucket = get_git_db_path(tmp_path)
    bucket.parent.mkdir(parents=True, exist_ok=True)
    bucket.write_text("not a directory", encoding="utf-8")
    with pytest.raises(FileExistsError):
        GitCache(tmp_path)


def test_a_loose_root_whose_chmod_does_not_take_fails_closed(tmp_path: Path) -> None:
    """The repair is re-verified: a loosened root that stays loose refuses to open."""
    GitCache(tmp_path)
    os.chmod(get_git_db_path(tmp_path), 0o755)  # noqa: S103  (the loosened mode under test)
    with patch("os.chmod"), pytest.raises(PermissionError):
        GitCache(tmp_path)


def test_a_root_owned_by_another_user_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As the unconditional chmod's EPERM did: another user could loosen it after the check."""
    GitCache(tmp_path)
    db_root = get_git_db_path(tmp_path)
    owner = os.lstat(db_root).st_uid
    monkeypatch.setattr(os, "geteuid", lambda: owner + 1)
    with pytest.raises(PermissionError, match="owned by another user") as refused:
        GitCache(tmp_path)
    assert str(db_root) in str(refused.value)


def test_root_may_open_a_root_it_does_not_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """euid 0 is exempt, exactly as chmod's own permission rule is (sudo flows unchanged)."""
    GitCache(tmp_path)
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    GitCache(tmp_path)
    assert stat.S_IMODE(os.lstat(get_git_db_path(tmp_path)).st_mode) == 0o700
