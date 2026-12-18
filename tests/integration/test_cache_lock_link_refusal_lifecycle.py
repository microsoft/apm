"""A link planted at a cache lock path fails install closed (AUD L3, filelock 4.3).

``apm install`` reads dependencies through the persistent Git cache and falls
back to a fresh clone on any cache failure. A link planted at a cache lock
path is tampering, not a cache miss: install refuses it in one line naming
the path, leaves the link's target untouched and commits nothing.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from tests.integration._install_audit_replay_kit import (
    NO_POLICY,
    ReplayWorld,
    Shape,
    apm_package,
    lock_bytes,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.windows_compat,
    pytest.mark.promise("P-OWN-user-facing-output-diagnostics", "P-INV-I7"),
]


def test_a_link_at_a_cache_lock_path_fails_install_in_one_line(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    dependency = world.publish("pkg", apm_package)
    world.manifest(Shape(deps=[dependency], uninstall=dependency))
    world.apm("install", NO_POLICY)
    locked = lock_bytes(world.project)
    checkout_locks = sorted((world.isolated.cache_root / "git" / "checkouts_v1").rglob("*.lock"))
    assert len(checkout_locks) == 1, checkout_locks
    lock_path = checkout_locks[0]
    shutil.rmtree(lock_path.with_suffix(""))
    shutil.rmtree(world.project / "apm_modules")
    lock_path.unlink()
    victim = world.sources / "victim.txt"
    victim.write_bytes(b"precious\n")
    try:
        lock_path.symlink_to(victim)
    except OSError as exc:  # Windows without the symlink privilege
        pytest.skip(f"cannot create a symlink here: {exc}")

    result = world.apm("install", NO_POLICY, expect=1)

    refusals = [line for line in result.stderr.splitlines() if "Refusing to lock through" in line]
    assert len(refusals) == 1, result.stderr
    assert str(lock_path) in refusals[0]
    assert "Traceback" not in result.stdout + result.stderr
    assert "No install transaction changes were committed" in result.stderr
    assert victim.read_bytes() == b"precious\n"
    assert lock_path.is_symlink()
    assert lock_bytes(world.project) == locked
