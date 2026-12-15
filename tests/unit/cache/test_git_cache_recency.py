"""Real local-Git regressions for successful checkout access and pruning."""

from __future__ import annotations

import errno
import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest

from apm_cli.cache.git_cache import GitCache
from apm_cli.cache.locking import shard_lock
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_git_repository import LocalGitRepositoryFactory

pytestmark = pytest.mark.component

_STALE_NS = 946684800000000000
_FRESH_NS = 4102444800000000000
_REMOTE = "https://gitlab.example.invalid/cache/recency.git"


@pytest.fixture
def recency_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Keep Git metadata below MAX_PATH, including main's worker-depth layout."""
    # Per-test names exhaust Git's config.worktree path budget. Retain an extra
    # worker component so the unsharded Windows gate also exercises main's depth.
    return tmp_path_factory.mktemp("r") / "popen-gw0"


def _populated_cache(
    tmp_path: Path, sparse_paths: list[str] | None
) -> tuple[GitCache, dict[str, str], tuple[Path, Path, Path]]:
    """Populate three real revisions in an isolated Git cache."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    repositories = LocalGitRepositoryFactory(
        isolated.repository_root, env=isolated.subprocess_env()
    )
    repository = repositories.create("recency")
    skills = repository.worktree / "skills"
    skills.mkdir()
    commits = []
    for name in ("used", "stale", "fresh"):
        (skills / "content.txt").write_text(name, encoding="ascii")
        commits.append(repositories.commit(repository, message=name))
    environment = repositories.url_rewrite_subprocess_env(repository, _REMOTE)
    cache = GitCache(isolated.cache_root)
    try:
        used, stale, fresh = (
            cache.get_checkout(
                _REMOTE, None, locked_sha=commit.sha, env=environment, sparse_paths=sparse_paths
            )
            for commit in commits
        )
    except RuntimeError as exc:
        if isinstance(exc.__cause__, subprocess.CalledProcessError):
            pytest.fail(f"Local Git fixture failed: {exc.__cause__.stderr}")
        raise
    return cache, environment, (used, stale, fresh)


@pytest.mark.windows_compat
@pytest.mark.parametrize(
    ("refresh", "sparse_paths"),
    [
        pytest.param(False, None, id="hit-full"),
        pytest.param(False, ["skills"], id="hit-sparse"),
        pytest.param(True, None, id="write-dedup-full"),
        pytest.param(True, ["skills"], id="write-dedup-sparse"),
    ],
)
def test_successful_checkout_reuse_survives_prune(
    recency_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    sparse_paths: list[str] | None,
    refresh: bool,
) -> None:
    """Access refreshes the shared SHA root, not merely its variant directory."""
    cache, environment, (used, stale, fresh) = _populated_cache(recency_root, sparse_paths)
    original_inode = used.stat().st_ino
    lock_path = Path(shard_lock(used).lock_file)
    # The shard lock file outlives its release on every platform (cache/locking.py),
    # so no unlink can refresh the SHA root: only the recorded access may.
    lock_path.touch()
    for checkout in (used, stale):
        os.utime(checkout.parent, ns=(_STALE_NS, _STALE_NS))
    os.utime(fresh.parent, ns=(_FRESH_NS, _FRESH_NS))

    reused = GitCache(cache._cache_root, refresh=refresh).get_checkout(
        _REMOTE, None, locked_sha=used.parent.name, env=environment, sparse_paths=sparse_paths
    )

    assert reused == used
    assert reused.stat().st_ino == original_inode
    assert (reused / "skills/content.txt").read_text(encoding="ascii") == "used"
    assert lock_path.is_file()
    assert cache.prune(max_age_days=30) == 1
    assert used.is_dir()
    assert not stale.parent.exists()
    assert fresh.is_dir()


@pytest.mark.windows_compat
@pytest.mark.parametrize("refresh", [False, True], ids=["hit", "write-dedup"])
@pytest.mark.parametrize("sparse_paths", [None, ["skills"]], ids=["full", "sparse"])
@pytest.mark.parametrize(
    ("error_type", "error_number", "message"),
    [
        pytest.param(PermissionError, errno.EACCES, "Permission denied", id="permission"),
        pytest.param(FileNotFoundError, errno.ENOENT, "Missing checkout", id="missing"),
        pytest.param(OSError, errno.EIO, "Input/output error", id="io-error"),
    ],
)
def test_checkout_recency_error_contract(
    recency_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    refresh: bool,
    sparse_paths: list[str] | None,
    error_type: type[OSError],
    error_number: int,
    message: str,
) -> None:
    """Only denied recency metadata is non-fatal, with a visible recovery hint."""
    cache, environment, (used, _stale, _fresh) = _populated_cache(recency_root, sparse_paths)
    error = error_type(error_number, message)
    original_inode = used.stat().st_ino
    original_utime = os.utime

    def fail_recency(path: Path, *args: object, **kwargs: object) -> None:
        if Path(path) == used.parent:
            raise error
        original_utime(path, *args, **kwargs)

    monkeypatch.setattr(os, "utime", fail_recency)
    reader = GitCache(cache._cache_root, refresh=refresh)
    with caplog.at_level(logging.WARNING, logger="apm_cli.cache.git_cache"):
        if isinstance(error, PermissionError):
            reused = reader.get_checkout(
                _REMOTE,
                None,
                locked_sha=used.parent.name,
                env=environment,
                sparse_paths=sparse_paths,
            )
            assert reused == used
            assert reused.stat().st_ino == original_inode
            assert (reused / "skills/content.txt").read_text(encoding="ascii") == "used"
            assert str(used.parent) in caplog.text
            assert "Permission denied" in caplog.text
            assert "cache prune may evict" in caplog.text
            assert "Check cache permissions or set APM_CACHE_DIR" in caplog.text
        else:
            with pytest.raises(type(error)) as raised:
                reader.get_checkout(
                    _REMOTE,
                    None,
                    locked_sha=used.parent.name,
                    env=environment,
                    sparse_paths=sparse_paths,
                )
            assert raised.value is error
            # The contract is "no warning": debug records from other loggers (the
            # in-process fetch, when an earlier test left apm_cli at DEBUG) are not.
            assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


@pytest.mark.windows_compat
def test_recency_permission_warning_reaches_default_cli_stderr(recency_root: Path) -> None:
    """The real CLI logging configuration exposes the backend warning by default."""
    cache, environment, (used, _stale, _fresh) = _populated_cache(recency_root, None)
    environment.pop("APM_LOG_LEVEL", None)
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import sys
from pathlib import Path
from unittest.mock import patch
from apm_cli.cache.git_cache import GitCache
from apm_cli.cli import _configure_logging

_configure_logging()
with patch("apm_cli.cache.git_cache.os.utime", side_effect=PermissionError("Denied timestamp")):
    checkout = GitCache(Path(sys.argv[1])).get_checkout(sys.argv[2], None, locked_sha=sys.argv[3])
print(checkout)
""",
            str(cache._cache_root),
            _REMOTE,
            used.parent.name,
        ],
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert str(used) in result.stdout
    assert "[!] Cannot update Git cache recency" in result.stderr
    assert "Denied timestamp" in result.stderr
    assert "cache prune may evict" in result.stderr
    assert "APM_CACHE_DIR" in result.stderr


@pytest.mark.windows_compat
def test_prune_and_clean_remove_the_lock_files_a_release_leaves(recency_root: Path) -> None:
    """Shard lock files outlive release; they go with the entries prune and clean remove."""
    cache, _environment, (used, stale, fresh) = _populated_cache(recency_root, None)
    locks = {
        name: Path(shard_lock(checkout).lock_file)
        for name, checkout in (("used", used), ("stale", stale), ("fresh", fresh))
    }
    assert all(lock.is_file() for lock in locks.values()), locks
    for checkout in (used, stale):
        os.utime(checkout.parent, ns=(_STALE_NS, _STALE_NS))
    os.utime(fresh.parent, ns=(_FRESH_NS, _FRESH_NS))

    assert cache.prune(max_age_days=30) == 2
    assert not locks["used"].exists() and not locks["stale"].exists()
    assert locks["fresh"].is_file() and fresh.is_dir()

    assert cache.clean_all() == []
    leftovers = [p for p in cache._cache_root.rglob("*.lock")]
    assert leftovers == []
