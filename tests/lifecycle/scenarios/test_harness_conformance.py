"""Harness conformance witnesses, parametrized only from the contract.

PROMISE: HC-DEPLOY-01.skills -- each skill deploys to the target's skills path at
the scope and is recorded in the lock (source: docs/src/content/docs/reference/cli/install.md;
tests/lifecycle/harness_contract.py).

Targets come from ``harness_contract.applicable``, never from a literal list. Only
cells the ratchet (``tests/quality/harness_conformance.json``) lists as
``required`` run here; a ``baseline`` cell joins once it gets a witness, which
moves it to ``required`` and shrinks the baseline.
"""

from __future__ import annotations

import pytest

from apm_cli.integration.targets import KNOWN_TARGETS
from tests.lifecycle import driver, harness_contract
from tests.lifecycle.harness_ratchet import load_ratchet
from tests.lifecycle.oracles import Evidence, check_obligation
from tests.lifecycle.world import World
from tests.utils.artifact_snapshot import ArtifactSnapshotSet

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-COMPAT-harness-conformance", "P-INV-I1"),
]

_SKILL = "p-skill"


def _cells(promise_id: str, scope: str) -> list:
    required = load_ratchet().required
    return [
        pytest.param(target, id=target)
        for target, cell_scope in harness_contract.applicable(promise_id, scope=scope)
        if harness_contract.cell_id(promise_id, target, cell_scope) in required
    ]


def _enable_flag(world: World, profile) -> None:
    flag = profile.capability.experimental_flag
    if flag:
        result = driver.run(world, ("experimental", "enable", flag.replace("_", "-")))
        assert result.returncode == 0, result.stdout + result.stderr


def _skill_path(profile) -> str:
    mapping = profile.primitives["skills"]
    return f"{mapping.deploy_root or profile.root_dir}/{mapping.subdir}/{_SKILL}/SKILL.md"


@pytest.mark.parametrize("target", _cells("HC-DEPLOY-01.skills", harness_contract.PROJECT))
def test_a_skill_deploys_to_the_target_skills_root(lifecycle_world: World, target: str) -> None:
    world = lifecycle_world
    profile = KNOWN_TARGETS[target]
    _enable_flag(world, profile)
    expected = _skill_path(profile)
    roots = {"project": world.project}
    before = ArtifactSnapshotSet.capture(roots)

    result = driver.run(
        world, ("install", world.packages[f"{_SKILL}:git"].spec, "--target", target)
    )

    after = ArtifactSnapshotSet.capture(roots)
    lock = (world.project / "apm.lock.yaml").read_text(encoding="utf-8")
    assert expected in lock, (
        f"I1: {expected} not recorded in the lock\n{result.stdout}{result.stderr}"
    )
    check_obligation(
        harness_contract.cell_id("HC-DEPLOY-01.skills", target, harness_contract.PROJECT),
        strength=harness_contract.STRENGTH,
        before=before,
        after=after,
        result=result,
        evidence=Evidence(present={"project": [expected]}, exit=0),
    )
