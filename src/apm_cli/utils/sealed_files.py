"""Verified file bytes that readers use instead of the file on disk (#5838).

A cached local plugin image is reused only after its manifest, skill-source
receipt and deployable members were checked against its source and a fresh
in-memory synthesis. The image stays writable for the rest of the command, so
readers take the verified manifest and receipt from here, and a member is
deployed only from bytes that hash to its verified digest.

Seals live for one CLI invocation: :func:`apm_cli.core.invocation_memo.invocation_scope`
clears them when a command starts and ends, so nothing sealed by one command
answers another. Keys are logical absolute paths, never resolved, so a link
swapped in after the check cannot redirect a lookup; each image root is sealed
both as given and resolved.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path

_LOCK = threading.Lock()
_FILES: dict[str, bytes] = {}
_MEMBERS: dict[str, str] = {}
_ROOTS: dict[str, str] = {}


class SealedImageChangedError(RuntimeError):
    """A sealed image member changed between its verification and its deployment."""


def _key(path: str | Path) -> str:
    return os.path.normcase(os.path.normpath(os.path.abspath(os.fspath(path))))


def _forms(root: str | Path) -> set[str]:
    return {_key(root), _key(Path(root).resolve())}


def reset() -> None:
    """Forget every seal (a command starts or ends)."""
    with _LOCK:
        _FILES.clear()
        _MEMBERS.clear()
        _ROOTS.clear()


def seal_image(
    root: str | Path, files: dict[str, bytes], members: dict[str, str], *, owner: str = ""
) -> None:
    """Serve *files* (relative path -> bytes) and bind *members* (relative path -> sha256).

    *owner* names the plugin in a refusal.
    """
    with _LOCK:
        for base in _forms(root):
            _ROOTS[base] = owner or Path(root).name
            for relative, data in files.items():
                _FILES[_key(os.path.join(base, relative))] = data
            for relative, digest in members.items():
                _MEMBERS[_key(os.path.join(base, relative))] = digest


def unseal_image(root: str | Path) -> None:
    """Drop every seal under *root*: APM is rewriting or removing that image."""
    with _LOCK:
        for base in _forms(root):
            _ROOTS.pop(base, None)
            prefix = base + os.sep
            for table in (_FILES, _MEMBERS):
                for key in [key for key in table if key.startswith(prefix)]:
                    del table[key]


def sealed(path: str | Path) -> bytes | None:
    """The verified bytes for *path*, or None when it was never sealed."""
    with _LOCK:
        return _FILES.get(_key(path))


def sealed_owner(path: str | Path) -> str:
    """The plugin whose sealed image holds *path* ("" when none does)."""
    key = _key(path)
    with _LOCK:
        for root, owner in _ROOTS.items():
            if key.startswith(root + os.sep):
                return owner
    return ""


def member_digest(path: str | Path) -> str | None:
    """The digest a copy of *path* must have, or None when *path* is not in a sealed image.

    A path under a sealed image root with no bound digest returns ``""``, which
    no copy matches: an unexpected member is refused, never deployed unchecked.
    """
    key = _key(path)
    with _LOCK:
        if key in _MEMBERS:
            return _MEMBERS[key]
        if any(key.startswith(root + os.sep) for root in _ROOTS):
            return ""
        return None
