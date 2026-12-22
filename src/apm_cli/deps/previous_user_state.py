"""One kept generation of the user-scope apm.yml and apm.lock.yaml (#6330).

A project rolls back through git. The user-scope manifest and lockfile under
``~/.apm`` are usually not in git, so when an ``apm install -g``, ``apm update
-g`` or ``apm uninstall -g`` commits a changed user lockfile, the pair as it was
when the command started is kept under ``~/.apm/previous/``. Restoring that
pair and running ``apm install -g`` brings back the earlier deployment.

The lifecycle lock owner (``install/locking.py``) is the one caller: it
captures the pair once it holds the lock, before the command reads or edits
any state (``install -g <pkg>`` edits apm.yml before its lockfile scope
opens), and keeps it only when the outermost operation exits without error,
after every commit and rollback of the command. A lockfile flush in the
middle of a command that later fails (a native plugin refusal) keeps nothing. Only a ``-g`` invocation reads
the user pair, so project commands pay no extra I/O. A run that commits
nothing, or leaves the user lockfile byte-identical, never touches the kept
pair. The new pair is written into a staging directory (manifest first, lock
last) and swapped in, so a crash keeps the previous generation whole; the next
changing ``-g`` run tidies what a crash left (capture itself never writes). Keeping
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
# What this command's lockfile commits and rollbacks left at each path (no re-read).
_PUBLISHED: contextvars.ContextVar[dict[Path, bytes | None] | None] = contextvars.ContextVar(
    "apm_previous_user_published", default=None
)


def note_published(path: Path, data: bytes | None) -> None:
    """Record the bytes a commit or rollback left at *path* (``None``: removed)."""
    published = _PUBLISHED.get()
    if published is not None:
        published[path] = data


@contextlib.contextmanager
def captured_for_command():
    """Capture the pair a ``-g`` command starts from; keep it once the command succeeds.

    Nested operations join the outermost one. Any exception (a refusal, an
    interrupt, ``sys.exit``) keeps nothing.
    """
    if _CAPTURED.get() is not None:
        yield
        return
    snapshot = capture()
    published: dict[Path, bytes | None] = {}
    token = _CAPTURED.set(snapshot)
    published_token = _PUBLISHED.set(published)
    succeeded = False
    try:
        yield
        succeeded = True
    except BaseException as error:
        succeeded = _clean_exit(error)
        raise
    finally:
        _CAPTURED.reset(token)
        _PUBLISHED.reset(published_token)
        if succeeded and snapshot is not None and snapshot.lockfile in published:
            keep(snapshot, published[snapshot.lockfile])


def _clean_exit(error: BaseException) -> bool:
    """A command that stops with exit status 0 (``sys.exit(0)``, Click's ``ctx.exit()``)."""
    if isinstance(error, SystemExit):
        return error.code in (0, None)
    import click

    return isinstance(error, click.exceptions.Exit) and error.exit_code == 0


@dataclass(frozen=True)
class UserStateSnapshot:
    """The user-scope pair as a command found it."""

    lockfile: Path
    lockfile_bytes: bytes
    manifest_bytes: bytes | None


def capture() -> UserStateSnapshot | None:
    """Read the user-scope pair for a ``-g`` command; ``None`` otherwise or with no lockfile."""
    from apm_cli.core.scope import invocation_user_scope  # never the marketplace stack (#7130)

    if not invocation_user_scope():
        return None
    from apm_cli.core.scope import get_apm_home
    from apm_cli.deps.lockfile import get_lockfile_path

    home = get_apm_home()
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


def keeps_previous_pair(before: object | None, after: object | None) -> bool:
    """The one decision (#6330): keep the pair when an existing user lockfile changed.

    *before* and *after* are the user lockfile's bytes (or any equal-iff-equal
    fingerprint of them) when the command started and once it committed;
    ``None`` is no lockfile. A first lockfile, a removed one or identical
    bytes keep nothing. The lifecycle kit's changed-set oracle reads it too.
    """
    return before is not None and after is not None and before != after


def keep(snapshot: UserStateSnapshot, current: bytes | None) -> bool:
    """Keep *snapshot* when the command left *current* (its committed user lockfile)."""
    if not keeps_previous_pair(snapshot.lockfile_bytes, current):
        return False
    home = snapshot.lockfile.parent
    staging = home / _STAGING
    with contextlib.suppress(OSError, ValueError):
        _recover(home)  # only a changing run writes here; capture stays read-only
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
    kept, retired, staging = home / PREVIOUS_DIR, home / _RETIRED, home / _STAGING
    with contextlib.suppress(OSError):
        if retired.is_dir() and not kept.exists():
            os.replace(retired, kept)
        if retired.exists():
            shutil.rmtree(retired, ignore_errors=True)
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)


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
