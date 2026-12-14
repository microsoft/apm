"""A converged install writes nothing, not even byte-identical bytes (#4790).

PROMISE: P-LAW-idempotency.byte_stable -- repeating a converged operation leaves
durable bytes unchanged; P-INV-I2 -- idempotence (source: CHANGELOG 0.38.0
"Fixed": a converged ``apm install`` no longer rewrites identical
``apm_modules/*/.apm-pin`` cache markers, so a no-op install writes nothing).

Every digest-based no-write oracle is blind to a rewrite of identical bytes, so
this cell compares identity stamps (inode, mtime_ns, ctime_ns; ``snapshot.capture_stamps``)
of the cache markers, the lock and every deployed file across a repeated install;
tests/quality/test_oracle_compile_record.py holds the stamp oracle's own controls.

PROMISE: P-OWN-test-harness-launch -- the PR-time driver starts the shipped
``apm`` entrypoint, so a converged install replays its verified-state record
as it does for users (source: .apm/architecture/owners/contracts-tooling.json,
src/apm_cli/entrypoint.py; #6295). ``python -m apm_cli.cli`` never records nor
replays, so the replay cell fails on that driver.
"""

from __future__ import annotations

import pytest

from tests.lifecycle import driver
from tests.lifecycle.scenarios._kit import Scenario
from tests.lifecycle.snapshot import capture_stamps, touched
from tests.lifecycle.world import World

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-LAW-idempotency.byte_stable", "P-INV-I2", "P-OWN-test-harness-launch"),
]

_PINS = ("apm_modules/**/.apm-pin",)
_HIT = "[i] verdict record: hit"
_DURABLE = ("apm.lock.yaml", ".github/**/*", ".agents/**/*", ".claude/**/*", "AGENTS.md")


def _ok(world: World, *argv: str) -> str:
    result = driver.run(world, argv)
    assert result.returncode == 0, f"{argv}: {result.stdout}{result.stderr}"
    return result.stdout + result.stderr


@pytest.mark.parametrize("scope", ["cache-markers", "lock-and-deployed"])
def test_a_converged_install_touches_no_file(lifecycle_world: World, scope: str) -> None:
    world = lifecycle_world
    _ok(world, "install", world.packages["p-skill:git"].spec)
    _ok(world, "install")
    patterns = _PINS if scope == "cache-markers" else _DURABLE
    before = capture_stamps(world.project, patterns)
    assert before, f"precondition: nothing matched {patterns}"

    result = driver.run(world, ("install",))

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    rewritten = touched(before, capture_stamps(world.project, patterns))
    assert not rewritten, "a converged install wrote:\n" + "\n".join(rewritten) + f"\n{output}"


def test_a_converged_install_replays_its_record_and_still_touches_nothing(
    lifecycle_world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = lifecycle_world
    scenario = Scenario(world, ("p-skill:git",))
    scenario.run("install p-skill:git", exit=0)
    scenario.assert_deployed()

    # Only plain install can record this checkout. The next plain install must replay it.
    verdicts = world.apm_home / "verdicts"
    assert not list(verdicts.glob("*.json"))
    before = capture_stamps(world.project, (*_PINS, *_DURABLE))
    assert "apm.lock.yaml" in before and any(path.endswith("/.apm-pin") for path in before)
    _ok(world, "install")
    records = list(verdicts.glob("*.json"))
    assert len(records) == 1, f"expected one verdict record after convergence: {records}"
    assert not touched(before, capture_stamps(world.project, (*_PINS, *_DURABLE)))
    monkeypatch.setitem(world.env, "APM_INSTALL_FAST_PATH", "verdict")

    replay = scenario.run("install", exit=0)

    assert replay.result.stderr.splitlines().count(_HIT) == 1, replay.output
    assert not replay.changed, replay.changed
    rewritten = touched(before, capture_stamps(world.project, (*_PINS, *_DURABLE)))
    assert not rewritten, "a replayed install wrote:\n" + "\n".join(rewritten)
    scenario.finish()
