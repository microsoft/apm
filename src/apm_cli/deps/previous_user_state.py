"""One kept generation of the user-scope apm.yml and apm.lock.yaml (#6330).

A project rolls back through git. The user-scope manifest and lockfile under
``~/.apm`` are usually not in git, so when an ``apm install -g``, ``apm update
-g`` or ``apm uninstall -g`` commits a changed user lockfile, the pair as it was
when the command started is kept under ``~/.apm/previous/``. Restoring that
pair and running ``apm install -g`` brings back the earlier deployment.

The lifecycle lock owner (``install/locking.py``) captures the pair once it
holds the lock, before the command reads or edits any state (``install -g
<pkg>`` edits apm.yml before its lockfile scope opens); the lockfile write
authority (``deps/lockfile_write_authority.py``) keeps it after the first
commit that publishes a changed user lockfile and has run its after-commit
actions. Only a ``-g`` invocation reads
the user pair, so project commands pay no extra I/O. A run that commits
nothing, or leaves the user lockfile byte-identical, never touches the kept
pair. The new pair is written into a staging directory (manifest first, lock
last) and swapped in, so a crash keeps the previous generation whole. Keeping
it is best effort: it never fails the command that changed the lockfile.
"""

from __future__ import annotations

import contextlib
import contextvars
import os
import shutil
from dataclasses import dataclass
from pathlib import Path

PREVIOUS_DIR = "previous"
_STAGING = ".previous.staging"
_RETIRED = ".previous.retired"
_MANIFEST = "apm.yml"
# Installed-binary fault seam: end the process once the staged manifest is written.
_FAULT_ENV = "APM_TEST_PREVIOUS_STATE"


_CAPTURED: contextvars.ContextVar[UserStateSnapshot | None] = contextvars.ContextVar(
    "apm_previous_user_state", default=None
)


@contextlib.contextmanager
def captured_for_command():
    """Hold the pair this ``-g`` command started from; nested operations keep the first."""
    if _CAPTURED.get() is not None:
        yield
        return
    token = _CAPTURED.set(capture())
    try:
        yield
    finally:
        _CAPTURED.reset(token)


def command_snapshot() -> UserStateSnapshot | None:
    """The pair captured when this command took the lifecycle lock, else a fresh capture."""
    return _CAPTURED.get() or capture()


@dataclass(frozen=True)
class UserStateSnapshot:
    """The user-scope pair as a command found it."""

    lockfile: Path
    lockfile_bytes: bytes
    manifest_bytes: bytes | None


def capture() -> UserStateSnapshot | None:
    """Read the user-scope pair for a ``-g`` command; ``None`` otherwise or with no lockfile."""
    from apm_cli.marketplace.catalog_origin import invocation_user_scope

    if not invocation_user_scope():
        return None
    from apm_cli.core.scope import get_apm_home
    from apm_cli.deps.lockfile import get_lockfile_path

    home = get_apm_home()
    _recover(home)
    lockfile = Path(os.path.abspath(get_lockfile_path(home)))
    try:
        lockfile_bytes = _read_lockfile(lockfile) if lockfile.is_file() else None
        if lockfile_bytes is None:
            return None
        manifest = home / _MANIFEST
        manifest_bytes = _read(manifest) if manifest.is_file() else None
    except OSError:
        return None
    return UserStateSnapshot(lockfile, lockfile_bytes, manifest_bytes)


def keep(snapshot: UserStateSnapshot, published: list[Path]) -> bool:
    """Keep *snapshot* as the previous pair when the commit changed the user lockfile."""
    if snapshot.lockfile not in published:
        return False
    try:
        if _read_lockfile(snapshot.lockfile) == snapshot.lockfile_bytes:
            return False
    except OSError:
        return False
    home = snapshot.lockfile.parent
    staging = home / _STAGING
    with contextlib.suppress(OSError, ValueError):
        shutil.rmtree(staging, ignore_errors=True)
        staging.mkdir(mode=0o700)
        if snapshot.manifest_bytes is not None:
            _write(staging / _MANIFEST, snapshot.manifest_bytes)
        if os.environ.get(_FAULT_ENV) == "kill-after-manifest":
            os._exit(137)
        _write(staging / snapshot.lockfile.name, snapshot.lockfile_bytes)
        _swap_in(home, staging)
        return True
    return False


def _swap_in(home: Path, staging: Path) -> None:
    """Replace ``previous/`` with the complete *staging* pair."""
    kept, retired = home / PREVIOUS_DIR, home / _RETIRED
    shutil.rmtree(retired, ignore_errors=True)
    if kept.exists():
        os.replace(kept, retired)
    os.replace(staging, kept)
    shutil.rmtree(retired, ignore_errors=True)


def _recover(home: Path) -> None:
    """Put back a generation a crash left retired, and drop an unfinished staging pair."""
    kept, retired = home / PREVIOUS_DIR, home / _RETIRED
    with contextlib.suppress(OSError):
        if retired.is_dir() and not kept.exists():
            os.replace(retired, kept)
        shutil.rmtree(retired, ignore_errors=True)
        shutil.rmtree(home / _STAGING, ignore_errors=True)


def _read_lockfile(path: Path) -> bytes:
    from apm_cli.deps.lockfile_regular import read_lockfile_bytes

    return read_lockfile_bytes(path)


def _read(path: Path) -> bytes:
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0))
    with os.fdopen(descriptor, "rb") as handle:
        return handle.read()


def _write(path: Path, data: bytes) -> None:
    from apm_cli.utils.atomic_io import atomic_write_text

    atomic_write_text(path, data.decode("utf-8"), new_file_mode=0o600, normalize_line_endings=False)
