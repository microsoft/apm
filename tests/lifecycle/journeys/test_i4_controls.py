"""I4 negative controls on the journey cells that credit I4 (#6372).

I4 (gate monotonicity) runs around every apm command of a journey
(``check_cross_cutting`` in ``JourneyRun._checked``), so it needs the
observations of a real step: ``test_negative_controls.py`` scripts the
O-oracles only. Each control here replays a journey up to an I4 cell for real
and seeds the #5453 fault into the cell's step: right after its last mutating
apm command, an MCP config (``.kiro/settings/mcp.json``) holds a server that no
lock row and no ``apm.yml`` declares, the config the unmanaged-files gate
missed. The governed project's gate does not admit it, so I4 must turn the
step red. The cells come from the committed catalog (``index.yaml`` through
``effective_oracles``), so a new I4 cell gets a control without an edit here.

One clean control keeps I4 honest the other way: a failed mutating step that
deploys nothing (E01 step 5, a refused install) must leave I4 green.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.lifecycle import driver
from tests.lifecycle.journeys.effective import effective_oracles
from tests.lifecycle.journeys.test_journeys import (
    JourneyRun,
    _Command,
    journey_by_id,
    load_index,
)
from tests.lifecycle.oracles import MUTATING_COMMANDS, Observation
from tests.lifecycle.world.clone import copy_tree, remove_tree

pytestmark = [pytest.mark.e2e, pytest.mark.integration, pytest.mark.promise("P-INV-I4")]

SEED_FILE = ".kiro/settings/mcp.json"
SEED_SERVER = "seed-5453"
SEED_SURFACE = f"mcp:{SEED_FILE}:{SEED_SERVER}@<unowned>"
# A failed mutating step that deploys nothing: the refused install of E01.
CLEAN_FAILED = ("E01", 5)
# The install right after ``apm deny lifecycle/p-exec`` (E02 step 4) must retire its hook.
AFTER_DENY = ("E02", 5)
DENIED_HOOK = ".github/hooks/p-exec-session.json"


def i4_cells() -> list[tuple[dict, dict]]:
    """(index journey, index step) of every journey step that credits I4."""
    return [
        (journey, step)
        for journey in load_index()["journeys"]
        for step in journey["steps"]
        if "I4" in effective_oracles(journey, step)
    ]


def _params() -> list:
    params = []
    for journey, step in i4_cells():
        marks = [pytest.mark.lifecycle_smoke] if journey.get("golden") else []
        cell = f"{journey['id']}|{step['n']}"
        params.append(pytest.param(journey["id"], step["n"], id=cell, marks=marks))
    return params


def _mutating(line: str) -> bool:
    if line.split()[0] != "apm":
        return False
    args = driver.command_args(line)
    return args[0] in MUTATING_COMMANDS and not {"--help", "--version", "--dry-run"} & set(args)


class _ControlRun(JourneyRun):
    """A journey run that seeds a fault around one step's last mutating command.

    ``fault`` is ``"5453"`` (an ungoverned MCP config appears) or ``"survive"``
    (the command leaves the denied hook and its lock row as they were).
    """

    seed_step: int = 0
    fault: str = "5453"
    current: int = 0
    observations: list[Observation]
    served: dict[Path, Path]

    def _serve(self, slug: str, relative: str, text: str, n: int) -> None:
        # The twins are session-wide: keep the upstream as it was for the next test.
        origin = Path(self.world.services._repositories[slug])
        if origin not in self.served:
            backup = self.world.root / f"served-{len(self.served)}"
            copy_tree(origin, backup)
            self.served[origin] = backup
        super()._serve(slug, relative, text, n)

    def close(self) -> None:
        super().close()
        for origin, backup in self.served.items():
            remove_tree(origin)
            copy_tree(backup, origin)

    def run_step(self, step: dict, oracles: set[str]) -> list[tuple[str, str]]:
        self.current = step["n"]
        self.observations = []
        return super().run_step(step, oracles)

    def _observe(self, step) -> Observation:
        observation = super()._observe(step)
        self.observations.append(observation)
        return observation

    def _execute(self, line: str, world=None, scope: str = "project") -> _Command:
        seeded = self.seed_step and self.current == self.seed_step and line == self._seed_line()
        project = self.world.project
        kept = {
            relative: (project / relative).read_bytes()
            for relative in (DENIED_HOOK, "apm.lock.yaml")
            if seeded and self.fault == "survive" and (project / relative).is_file()
        }
        command = super()._execute(line, world, scope)
        for relative, data in kept.items():
            (project / relative).parent.mkdir(parents=True, exist_ok=True)
            (project / relative).write_bytes(data)
        if seeded and self.fault == "5453":
            path = project / SEED_FILE
            path.parent.mkdir(parents=True, exist_ok=True)
            servers = {SEED_SERVER: {"command": "seed-5453", "args": []}}
            path.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")
        return command

    def _seed_line(self) -> str:
        step = next(s for s in self.journey["steps"] if s["n"] == self.seed_step)
        return [line for line in step["run"] if _mutating(line)][-1]


def _run_to(
    world, journey_id: str, n: int, *, seed: bool, fault: str = "5453"
) -> tuple[_ControlRun, dict, set[str]]:
    """Replay *journey_id* for real up to step *n*; return the run, step n and its oracles."""
    journey = journey_by_id(journey_id)
    entry = next(j for j in load_index()["journeys"] if j["id"] == journey_id)
    run = _ControlRun(world, journey, entry, None)
    run.observations = []
    run.served = {}
    run.seed_step = n if seed else 0
    run.fault = fault
    try:
        run.start()
        for step, spec in zip(journey["steps"], entry["steps"], strict=True):
            oracles = set(effective_oracles(entry, spec))
            if step["n"] == n:
                return run, step, oracles
            run.settle(step["n"], run.run_step(step, oracles))
    except BaseException:
        run.close()
        raise
    run.close()
    raise AssertionError(f"{journey_id} has no step {n}")


@pytest.mark.usefixtures("journey_twins")
@pytest.mark.parametrize(("journey_id", "n"), _params())
def test_the_5453_seed_turns_i4_red(journey_id: str, n: int, lifecycle_world) -> None:
    """The #5453 fault (an ungoverned MCP config stays deployed) is killed on the cell."""
    run, step, oracles = _run_to(lifecycle_world, journey_id, n, seed=True)
    try:
        with pytest.raises(AssertionError, match=r"I4 \(") as raised:
            run.run_step(step, oracles)
        i4 = [line for line in str(raised.value).splitlines() if line.startswith("I4 (")]
        assert any(SEED_SURFACE in line for line in i4), i4
    finally:
        run.close()


@pytest.mark.lifecycle_smoke
@pytest.mark.usefixtures("journey_twins")
def test_a_failed_step_that_deploys_nothing_keeps_i4_green(lifecycle_world) -> None:
    """Negative control: the refused install of E01 deploys nothing; I4 checks it and passes."""
    run, step, oracles = _run_to(lifecycle_world, *CLEAN_FAILED, seed=False)
    try:
        run.settle(step["n"], run.run_step(step, oracles))
        before, after = run.observations[0], run.observations[-1]
        assert [c.result.returncode for c in run.outputs[step["n"]]] == [1]
        assert after.deployed <= before.deployed | run._allowed
        assert SEED_SURFACE not in after.deployed
    finally:
        run.close()


@pytest.mark.usefixtures("journey_twins")
def test_a_denied_hook_that_survives_the_next_install_turns_i4_red(lifecycle_world) -> None:
    """``apm deny`` only records the decision; the next install is held to I4.

    The fault: that install leaves the denied package's hook and its lock row
    in place. Its owner (lifecycle/p-exec) is denied, so I4 must name it.
    """
    run, step, oracles = _run_to(lifecycle_world, *AFTER_DENY, seed=True, fault="survive")
    try:
        assert (run.world.project / DENIED_HOOK).is_file(), "the hook is deployed before step 5"
        with pytest.raises(AssertionError, match=r"I4 \(") as raised:
            run.run_step(step, oracles)
        i4 = [line for line in str(raised.value).splitlines() if line.startswith("I4 (")]
        assert any(f"hook:{DENIED_HOOK}@lifecycle/p-exec" in line for line in i4), i4
    finally:
        run.close()


@pytest.mark.usefixtures("journey_twins")
def test_the_install_after_deny_removes_the_denied_hook(lifecycle_world) -> None:
    """Clean pair of the control above: the real install after ``apm deny`` retires the hook."""
    run, step, oracles = _run_to(lifecycle_world, *AFTER_DENY, seed=False)
    try:
        hook = run.world.project / DENIED_HOOK
        assert hook.is_file(), "the hook is deployed before the install"
        run.settle(step["n"], run.run_step(step, oracles))
        assert [c.result.returncode for c in run.outputs[step["n"]]] == [0]
        assert not hook.exists(), "the install after deny left the denied hook"
        assert not any(DENIED_HOOK in surface for surface in run.observations[-1].deployed)
    finally:
        run.close()
