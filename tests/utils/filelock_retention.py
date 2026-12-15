"""Simulate filelock retaining a released lock file across filelock versions."""

from __future__ import annotations

import importlib
import os
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import pytest

# The modules that bind filelock's native Windows unlink, newest layout first:
# 4.3 moved the Windows lock into ``filelock._native._windows``.
NATIVE_UNLINK_MODULES = ("filelock._native._windows", "filelock._windows")
_NATIVE_UNLINK = "unlink_without_oplock_wait"


def _same_path(left: str | os.PathLike[str], right: str | os.PathLike[str]) -> bool:
    return os.path.normcase(os.path.abspath(left)) == os.path.normcase(os.path.abspath(right))


def native_unlink_owner(modules: tuple[str, ...] = NATIVE_UNLINK_MODULES) -> ModuleType:
    """The filelock module whose Windows release calls the native unlink.

    Fails the test when none binds it: a filelock that moves the helper again
    must break this fixture loudly, never turn it into a silent no-op.
    """
    for name in modules:
        try:
            module = importlib.import_module(name)
        except ImportError:
            continue
        if callable(getattr(module, _NATIVE_UNLINK, None)):
            return module
    pytest.fail(
        f"no filelock module binds {_NATIVE_UNLINK} (tried {', '.join(modules)}); "
        "update tests/utils/filelock_retention.py for this filelock version"
    )


def retain_native_lock_unlink(monkeypatch: pytest.MonkeyPatch, lock_path: Path) -> None:
    """Make filelock's native Windows post-release unlink of *lock_path* fail.

    filelock's Windows lock removes a released lock file through a native
    helper and suppresses ``OSError``, so failing the helper leaves the file
    in place exactly as a contending handle would. POSIX filelock never
    removes a released lock file, so this is a no-op there.
    """
    if sys.platform != "win32":
        return
    owner = native_unlink_owner()
    native_unlink: Callable[[str], None] = getattr(owner, _NATIVE_UNLINK)

    def retain(path: str) -> None:
        if _same_path(path, lock_path):
            raise PermissionError("Fixture retains the lock file")
        native_unlink(path)

    monkeypatch.setattr(owner, _NATIVE_UNLINK, retain)
