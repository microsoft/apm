"""One kept generation of the user-scope apm.yml and apm.lock.yaml (#6330).

A project rolls back through git. The user-scope manifest and lockfile under
``~/.apm`` are usually not in git, so when an ``apm install -g``, ``apm update
-g`` or ``apm uninstall -g`` commits a changed user lockfile, the pair as it was
when the command started is kept under ``~/.apm/previous/``. Restoring that
pair and running ``apm install -g`` brings back the earlier deployment.

The lockfile write authority (``deps/lockfile_write_authority.py``) is the one
caller: it captures the pair when a writer scope opens and keeps it the first
time that scope publishes the user lockfile. A run that commits nothing, or
leaves the user lockfile byte-identical, never touches the kept pair. Keeping
it is best effort: it never fails the command that changed the lockfile.
"""

from __future__ import annotations

import contextlib
import os
from dataclasses import dataclass
from pathlib import Path

PREVIOUS_DIR = "previous"
_MANIFEST = "apm.yml"


@dataclass(frozen=True)
class UserStateSnapshot:
    """The user-scope pair as a command found it."""

    lockfile: Path
    lockfile_bytes: bytes
    manifest_bytes: bytes | None


def capture() -> UserStateSnapshot | None:
    """Read the user-scope pair, or ``None`` when no user lockfile exists yet."""
    from apm_cli.core.scope import get_apm_home
    from apm_cli.deps.lockfile import get_lockfile_path

    home = get_apm_home()
    lockfile = Path(os.path.abspath(get_lockfile_path(home)))
    try:
        lockfile_bytes = lockfile.read_bytes() if lockfile.is_file() else None
        if lockfile_bytes is None:
            return None
        manifest = home / _MANIFEST
        manifest_bytes = manifest.read_bytes() if manifest.is_file() else None
    except OSError:
        return None
    return UserStateSnapshot(lockfile, lockfile_bytes, manifest_bytes)


def keep(snapshot: UserStateSnapshot, published: list[Path]) -> bool:
    """Keep *snapshot* as the previous pair when the commit changed the user lockfile."""
    if snapshot.lockfile not in published:
        return False
    try:
        if snapshot.lockfile.read_bytes() == snapshot.lockfile_bytes:
            return False
    except OSError:
        return False
    kept = snapshot.lockfile.parent / PREVIOUS_DIR
    with contextlib.suppress(OSError, ValueError):
        kept.mkdir(mode=0o700, exist_ok=True)
        _write(kept / snapshot.lockfile.name, snapshot.lockfile_bytes)
        if snapshot.manifest_bytes is None:
            (kept / _MANIFEST).unlink(missing_ok=True)
        else:
            _write(kept / _MANIFEST, snapshot.manifest_bytes)
        return True
    return False


def _write(path: Path, data: bytes) -> None:
    from apm_cli.utils.atomic_io import atomic_write_text

    atomic_write_text(path, data.decode("utf-8"), new_file_mode=0o600, normalize_line_endings=False)
