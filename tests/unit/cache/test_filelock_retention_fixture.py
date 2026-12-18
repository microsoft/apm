"""The lock-retention fixture breaks loudly when filelock moves its Windows unlink.

filelock 4.3 moved the Windows lock from ``filelock._windows`` to
``filelock._native._windows``. The fixture swallowed the ImportError and
silently stopped retaining lock files, so the Windows cells it supports
failed for a reason nobody could see (#5894).
"""

from __future__ import annotations

import sys
from types import ModuleType

import pytest

from tests.utils.filelock_retention import NATIVE_UNLINK_MODULES, native_unlink_owner

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-user-facing-output-diagnostics")]


def test_a_filelock_without_the_native_unlink_fails_the_fixture() -> None:
    with pytest.raises(pytest.fail.Exception, match="no filelock module binds"):
        native_unlink_owner(("filelock._apm_no_such_module",))


def test_the_fixture_patches_the_module_that_binds_the_unlink(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    moved = ModuleType("filelock._apm_moved_windows")
    moved.unlink_without_oplock_wait = lambda path: None
    monkeypatch.setitem(sys.modules, moved.__name__, moved)

    assert native_unlink_owner(("filelock._apm_no_such_module", moved.__name__)) is moved


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows filelock unlinks on release")
def test_the_installed_filelock_binds_the_native_unlink_on_windows() -> None:
    assert native_unlink_owner().__name__ in NATIVE_UNLINK_MODULES
