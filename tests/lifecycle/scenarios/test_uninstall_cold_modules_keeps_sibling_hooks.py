"""Uninstalling one package with apm_modules/ missing keeps every other package's hooks.

PROMISE: P-LAW-hooks.translatable_guard_kept -- a hook guard with a documented
native rendering runs on the target; it is never dropped (source:
tests/fixtures/lifecycle_bug_ledger/property_catalog/hooks.translatable_guard_kept.json).
P-INV-I7 -- nothing is skipped silently: an uninstall that cannot rebuild a kept
package's hooks refuses or names them, never exits 0 without them.
CELL: OP=uninstall SRC=local PRIM=hook SCOPE=project LOCK=present
DEPLOYED=hooked-sibling APM_MODULES=absent (a fresh clone; apm_modules/ is gitignored)
The cold twin of the G path security/gate_paths/uninstall_prune_rebuild.py, which
runs with apm_modules/ present.
"""

from __future__ import annotations

import shutil

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.known import KnownFailure
from tests.lifecycle.scenarios._kit import identity
from tests.lifecycle.world import World

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise("P-LAW-hooks.translatable_guard_kept", "P-INV-I7"),
]

_HOOK_COMMAND = "echo p-exec"  # tests/lifecycle/world/packages.py _SESSION_HOOK

_DROPPED = KnownFailure(
    "#7628",
    "a cold uninstall drops the merged hooks of packages that stay installed",
    r"hooks of p-exec are gone",
)


def _ok(world: World, *argv: str) -> str:
    result = driver.run(world, argv)
    assert result.returncode == 0, f"{argv}: {result.stdout}{result.stderr}"
    return result.stdout + result.stderr


def _hook_files(world: World) -> dict[str, str]:
    """Every project file under a target root that wires p-exec's session hook."""
    found = {}
    for root in (".claude", ".github"):
        for path in sorted((world.project / root).rglob("*.json")):
            text = path.read_text(encoding="utf-8")
            if _HOOK_COMMAND in text:
                found[path.relative_to(world.project).as_posix()] = text
    return found


@pytest.mark.parametrize(
    "target",
    [pytest.param("claude", marks=_DROPPED.mark()), "copilot"],
)
def test_a_cold_uninstall_of_a_sibling_keeps_the_hooked_package_wired(
    lifecycle_world: World, target: str
) -> None:
    world = lifecycle_world
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["targets"] = [target]
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    _ok(world, "install", world.packages["p-exec"].spec)
    _ok(world, "approve", identity(world, "p-exec"))
    _ok(world, "install")
    _ok(world, "install", world.packages["p-skill"].spec)
    wired = _hook_files(world)
    assert wired, f"precondition: p-exec's hook is not wired for {target}"
    shutil.rmtree(world.project / "apm_modules")

    result = driver.run(world, ("uninstall", world.packages["p-skill"].spec))

    kept = _hook_files(world)
    if result.returncode == 0:
        assert kept == wired, (
            f"hooks of p-exec are gone after a cold uninstall that exited 0: "
            f"before {sorted(wired)}, after {sorted(kept)}\n{result.stdout}{result.stderr}"
        )
    else:
        # A refusal must change nothing and name the package it cannot rebuild.
        assert kept == wired, f"a refused uninstall changed hooks: {sorted(kept)}"
        assert "p-exec" in result.stdout + result.stderr, result.stdout + result.stderr
