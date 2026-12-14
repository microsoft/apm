"""The oracle adequacy gate: every journey oracle kills its seeded faults (#5511).

``controls.CONTROLS`` registers, per oracle, scripted steps in a clean and a
faulted form. Each control runs through the runner's own oracle methods
(``JourneyRun._step_oracles``) in a fresh clone of the lifecycle world: the
clean form must pass and the faulted form must report a violation of that
oracle. The report ``build/oracle-adequacy/report.json`` and the summary lines
give the adequacy rate (killed / registered) per oracle.

The expected oracle set comes from committed sources (``journey_witnesses``
over the catalog and the journey files), so an oracle the journeys credit and
no control covers is red, never skipped.
"""

from __future__ import annotations

import json
import shlex
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

import pytest

from tests.lifecycle.journeys import controls
from tests.lifecycle.journeys.test_journeys import (
    REPO,
    JourneyRun,
    _Command,
    _exits,
    _StepFacts,
    journey_witnesses,
)
from tests.lifecycle.world.clone import clone
from tests.utils.apm_lifecycle_runner import CommandResult

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-INV-I3", "P-INV-I4", "P-INV-I5", "P-INV-I6", "P-INV-I8", "P-INV-I9"),
]

REPORT = REPO / "build" / "oracle-adequacy" / "report.json"
# Step-level checks every journey step runs beside the credited oracles.
_STEP_CHECKS = frozenset({"KEY", "FORBID"})


class _ScriptedRun(JourneyRun):
    """A journey run whose commands answer from the control's script, never from APM."""

    replies: dict[str, list[controls.Scripted]]

    def _execute(self, line: str, world=None, scope: str = "project") -> _Command:
        del scope
        world = world or self.world
        queue = self.replies.get(line)
        assert queue, f"the control ran an unscripted command {line!r}"
        return _command(line, queue.pop(0), world.project, self._normalize)


class _Egress:
    def __init__(self, log: tuple[Mapping[str, object], ...]) -> None:
        self._log = [dict(entry) for entry in log]

    def egress_log(self) -> list[dict]:
        return list(self._log)


def _command(line: str, scripted: controls.Scripted, cwd: Path, normalize) -> _Command:
    result = CommandResult(
        tuple(shlex.split(line)), scripted.exit, scripted.stdout, scripted.stderr, cwd
    )
    return _Command(line, result, normalize(scripted.stdout), normalize(scripted.stderr))


def violations(world, scenario: controls.Scenario, oracle: str) -> list[str]:
    """The *oracle* violations of *scenario* replayed as one journey step in *world*."""
    for relative, text in scenario.seed_files.items():
        path = world.project / relative
        if text is None:
            path.unlink(missing_ok=True)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
    if scenario.egress:
        world = replace(world, services=_Egress(scenario.egress))
    step = json.loads(json.dumps(scenario.step))
    journey = {"id": "NC", "steps": [step], **scenario.journey}
    run = _ScriptedRun(world, journey, {}, None)
    run.replies = {line: list(answers) for line, answers in scenario.replies.items()}
    before = run._roots()
    commands = [
        _command(line, scripted, world.project, run._normalize)
        for line, scripted in zip(step["run"], scenario.outputs, strict=True)
    ]
    for relative, text in scenario.writes.items():
        path = world.project / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    facts = _StepFacts(
        step, commands, list(zip(commands, _exits(step), strict=True)), before, run._roots()
    )
    return [message for law, message in run._step_oracles(facts, {oracle}) if law == oracle]


def expected_oracles() -> frozenset[str]:
    """Every oracle a green journey run credits, from the committed catalog and journeys."""
    required, known = journey_witnesses()
    return frozenset(key.rsplit("|", 1)[1] for key in (*required, *known)) | _STEP_CHECKS


def adequacy(outcomes: Mapping[str, str]) -> dict[str, dict[str, object]]:
    """Per oracle: registered controls, killed controls and the adequacy rate."""
    report: dict[str, dict[str, object]] = {}
    for control in controls.CONTROLS:
        row = report.setdefault(control.oracle, {"controls": 0, "killed": 0, "survivors": []})
        row["controls"] += 1
        if outcomes.get(control.id) == "killed":
            row["killed"] += 1
        else:
            row["survivors"].append(f"{control.id}: {outcomes.get(control.id, 'not run')}")
    for row in report.values():
        row["rate"] = round(row["killed"] / row["controls"], 4)
    return dict(sorted(report.items()))


def test_every_journey_oracle_and_escaped_bug_has_a_control() -> None:
    """Fail closed: an expected oracle or a seed bug with no registered control is red."""
    covered = {control.oracle for control in controls.CONTROLS}
    seeds = {control.seed for control in controls.CONTROLS}
    ids = [control.id for control in controls.CONTROLS]
    assert sorted(expected_oracles() - covered) == []
    assert sorted(set(controls.SEED_CORPUS) - seeds - set(controls.GUARDED_SEEDS)) == []
    assert len(ids) == len(set(ids)), "control ids are unique"
    for seed, node in controls.GUARDED_SEEDS.items():
        assert (REPO / node.split("::", 1)[0]).is_file(), f"{seed}: guard {node} is missing"


def test_every_negative_control_turns_its_oracle_red(lifecycle_world, capsys) -> None:
    outcomes: dict[str, str] = {}
    base = lifecycle_world.root.parent
    for index, control in enumerate(controls.CONTROLS):
        clean = violations(
            clone(lifecycle_world, base / f"nc{index}c"), control.clean, control.oracle
        )
        faulted = violations(
            clone(lifecycle_world, base / f"nc{index}f"), control.faulted, control.oracle
        )
        if clean:
            outcomes[control.id] = f"invalid: the clean step is red: {clean[0]}"
        elif faulted:
            outcomes[control.id] = "killed"
        else:
            outcomes[control.id] = f"survived: {control.fault}"
    report = adequacy(outcomes)
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="ascii")
    with capsys.disabled():
        for oracle, row in report.items():
            print(f"[i] oracle adequacy {oracle}: {row['killed']}/{row['controls']} killed")
    survivors = [s for row in report.values() for s in row["survivors"]]
    assert survivors == []
