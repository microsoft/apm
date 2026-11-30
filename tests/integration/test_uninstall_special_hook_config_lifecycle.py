"""Uninstall refuses a non-regular merged hook config before any change (R81/R101, R93).

PROMISE: P-LAW-filesystem.regular_files_only -- a FIFO (or socket, device)
at a merged hook config is never read or waited on; uninstall names it in its
preflight, within bounded time.
PROMISE: P-LAW-transaction.failed_command_preserves_state -- the refusal comes
before any removal: apm.yml, the lockfile, apm_modules, deployment receipts
and every deployed file are byte-identical afterwards (GEN row ax-453e1853e9:
uninstall -g removed the packages first, then failed hook cleanup unnamed).
CELL: OP=uninstall SCOPE=user PRIM=hook(merged) FTYPE=fifo TGT=_USER_TARGETS
"""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

import pytest

from tests.integration.test_hook_config_special_file_lifecycle import (
    _USER_TARGETS,
    _config_rel,
    _full_state,
    _hook_package,
    _manifest,
    _world,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.skipif(sys.platform == "win32", reason="needs mkfifo"),
    pytest.mark.promise(
        "P-LAW-filesystem.regular_files_only",
        "P-LAW-transaction.failed_command_preserves_state",
        "P-INV-I7",
        "P-INV-I8",
    ),
]

_REFUSAL = "Refusing to clean hooks from a config that is not a regular file"


def _state(world) -> dict[str, dict]:
    roots = {"home": world.isolated.home, "apm-home": world.isolated.config_root}
    return {label: _full_state(root) for label, root in roots.items() if root.exists()}


@pytest.mark.parametrize("target", _USER_TARGETS)
def test_user_uninstall_refuses_a_fifo_merged_hook_config_before_any_change(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    world = _world(tmp_path, apm_binary_path)
    home = world.isolated.home
    package = world.isolated.package_root / "p"
    _hook_package(package)
    _manifest(world.isolated.config_root / "apm.yml", str(package), target)
    config = home / _config_rel(target, user=True)
    config.parent.mkdir(parents=True, exist_ok=True)
    world.apm("install", "-g", cwd=home)
    if os.path.lexists(config):
        config.unlink()
    os.mkfifo(config)
    before = _state(world)

    result = world.apm("uninstall", str(package), "-g", cwd=home, expect=None)

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, text
    assert text.count(_REFUSAL) == 1 and config.name in text, text
    assert stat.S_ISFIFO(config.lstat().st_mode)
    assert _state(world) == before, "uninstall changed state before refusing"
