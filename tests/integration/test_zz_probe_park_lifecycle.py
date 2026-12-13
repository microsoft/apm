"""Throwaway probe (never merged): the on-disk state around a parked Claude bundle hook update."""

from __future__ import annotations

import pytest

from tests.integration.test_install_unmanaged_bundle_roots_lifecycle import (
    _apm,
    _approve_parked,
    _bundle,
    _ok,
    use_policy,
)
from tests.lifecycle.world import World
from tests.lifecycle.world.fixtures import (  # noqa: F401
    _world_dir,
    lifecycle_template,
    lifecycle_world,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I7"),
]


def _dump(world: World, label: str) -> str:
    out = [f"##### {label}"]
    for rel in ("apm.yml", "apm.lock.yaml", ".claude/settings.json", ".claude/apm-hooks.json"):
        path = world.project / rel
        out.append(f"=== {rel} exists={path.exists()}")
        if path.exists():
            out.append(path.read_text(encoding="utf-8"))
    return "\n".join(out)


@pytest.mark.parametrize("variant", ["allow", "unmanaged-deny"])
def test_probe_park(lifecycle_world: World, variant: str) -> None:  # noqa: F811
    world = lifecycle_world
    use_policy(world, variant)
    _ok(world, "install", world.packages["p-child"].spec)
    v1 = _bundle(world, "p-parkhook")
    _approve_parked(world, v1, "claude")
    _ok(world, "install", "--target", "claude", v1)
    report = [_dump(world, "after v1")]
    v2 = _bundle(world, "p-parkhook", version="1.0.1")
    r = _apm(world, "install", "--target", "claude", v2)
    report.append(f"##### v2 rc={r.returncode}\n{r.stdout}\n{r.stderr}")
    report.append(_dump(world, "after v2"))
    a = _apm(world, "audit", "--ci")
    report.append(f"##### audit rc={a.returncode}\n{a.stdout[-2500:]}\n{a.stderr[-800:]}")
    pytest.fail("\n".join(report), pytrace=False)
