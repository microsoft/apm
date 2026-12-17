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

import ast
import json
import shlex
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

import pytest

from tests.lifecycle import oracles
from tests.lifecycle.journeys import controls
from tests.lifecycle.journeys import test_journeys as runner
from tests.lifecycle.journeys.test_journeys import (
    REPO,
    JourneyRun,
    _Command,
    _exits,
    _StepFacts,
    journey_witnesses,
)
from tests.lifecycle.journeys.twins import TWINS, publish_twin
from tests.lifecycle.world.clone import clone
from tests.utils.apm_lifecycle_runner import CommandResult
from tests.utils.local_git_repository import LocalGitRepositoryFactory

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
    """A journey run whose commands answer from the control's script, never from APM.

    The first command of the step lands the scenario's writes, as APM would.
    """

    replies: dict[str, list[controls.Scripted]]
    pending_writes: dict[str, str]

    def _execute(self, line: str, world=None, scope: str = "project") -> _Command:
        del scope
        world = world or self.world
        queue = self.replies.get(line)
        assert queue, f"the control ran an unscripted command {line!r}"
        command = _command(line, queue.pop(0), world.project, self._stream)
        _write(world, self.pending_writes)
        self.pending_writes = {}
        return command


class _Egress:
    def __init__(self, log: tuple[Mapping[str, object], ...]) -> None:
        self._log = [dict(entry) for entry in log]

    def egress_log(self) -> list[dict]:
        return list(self._log)


def _command(line: str, scripted: controls.Scripted, cwd: Path, stream) -> _Command:
    """One scripted command, its streams built as the journey runner builds them.

    ``<PROJECT>`` in scripted text stands for the world's project path, so the
    runner's path masking and unwrapping apply exactly as on a real run.
    """
    stdout, stderr = (
        text.replace("<PROJECT>", str(cwd)) for text in (scripted.stdout, scripted.stderr)
    )
    result = CommandResult(tuple(shlex.split(line)), scripted.exit, stdout, stderr, cwd)
    return _Command(line, result, stream(stdout), stream(stderr))


def _write(world, files: Mapping[str, str | None]) -> None:
    """Write (or, for None, remove) *files*: project-relative, or HOME-relative under ``~/``."""
    for relative, text in files.items():
        path = world.home / relative[2:] if relative.startswith("~/") else world.project / relative
        if text is None:
            path.unlink(missing_ok=True)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")


def _serve_twins(world, edits: Mapping[str, Mapping[str, str | None]]) -> dict[str, Path]:
    """Publish each named content twin, its authored files edited, as the world would serve it."""
    if not edits:
        return {}
    root = world.root / "control-twins"
    factory = LocalGitRepositoryFactory(root / "repositories", env=world.env)
    served = {}
    for slug, changes in edits.items():
        twin = TWINS[slug]
        files = {**twin.files, **changes}
        files = {path: text for path, text in files.items() if text is not None}
        served[slug] = publish_twin(factory, replace(twin, files=files), root)
    return served


def violations(world, scenario: controls.Scenario, oracle: str) -> list[str]:
    """The *oracle* violations of *scenario* replayed as one journey step in *world*."""
    _write(world, scenario.seed_files)
    if oracle in oracles.ORACLE_LAWS:
        return _invariant_violations(world, scenario, oracle)
    if scenario.egress:
        world = replace(world, services=_Egress(scenario.egress))
    step = json.loads(json.dumps(scenario.step))
    journey = {"id": "NC", "steps": [step], **scenario.journey}
    run = _ScriptedRun(world, journey, {}, None)
    run.replies = {line: list(answers) for line, answers in scenario.replies.items()}
    run.pending_writes = {}
    run.twin_origins = _serve_twins(world, scenario.twins)
    before = run._roots()
    commands = [
        _command(line, scripted, world.project, run._stream)
        for line, scripted in zip(step["run"], scenario.outputs, strict=True)
    ]
    _write(world, scenario.writes)
    facts = _StepFacts(
        step, commands, list(zip(commands, _exits(step), strict=True)), before, run._roots()
    )
    return [message for law, message in run._step_oracles(facts, {oracle}) if law == oracle]


def _invariant_violations(world, scenario: controls.Scenario, oracle: str) -> list[str]:
    """An I-law through the runner's own ``_checked`` (its Operation and Observations).

    The capture stands in for ``check_cross_cutting`` so a control never writes a receipt.
    """
    step = json.loads(json.dumps(scenario.step))
    run = _ScriptedRun(world, {"id": "NC", "steps": [step], **scenario.journey}, {}, None)
    run.replies = {line: list(answers) for line, answers in scenario.replies.items()}
    run.pending_writes = dict(scenario.writes)
    found: list[str] = []

    def capture(before, after, result, model, op) -> None:
        found.extend(
            v.message for v in oracles._CHECKS[oracle](before, after, result, model, op) or ()
        )

    original = runner.check_cross_cutting
    runner.check_cross_cutting = capture
    try:
        run.run_step(step, {oracle})
    finally:
        runner.check_cross_cutting = original
    return found


def expected_oracles() -> frozenset[str]:
    """Every oracle a green journey run credits, from the committed catalog and journeys."""
    required, known = journey_witnesses()
    return frozenset(key.rsplit("|", 1)[1] for key in (*required, *known)) | _STEP_CHECKS


def adequacy(outcomes: Mapping[str, str]) -> dict[str, dict[str, object]]:
    """Per oracle: registered controls, killed controls, survivors and the adequacy rate.

    A known survivor (``Control.survivor``) is reported apart and never counted as
    killed; one the oracle now kills is a survivor of the record (remove it).
    """
    report: dict[str, dict[str, object]] = {}
    for control in controls.CONTROLS:
        row = report.setdefault(
            control.oracle,
            {"controls": 0, "killed": 0, "survivors": [], "known_survivors": []},
        )
        row["controls"] += 1
        outcome = outcomes.get(control.id, "not run")
        if outcome == "killed" and control.survivor:
            row["survivors"].append(f"{control.id}: now killed; remove its survivor record")
        elif outcome == "killed":
            row["killed"] += 1
        elif control.survivor and outcome.startswith("survived"):
            row["known_survivors"].append(f"{control.id}: {control.survivor}")
        else:
            row["survivors"].append(f"{control.id}: {outcome}")
    for row in report.values():
        row["rate"] = round(row["killed"] / row["controls"], 4)
    return dict(sorted(report.items()))


def coverage_gaps() -> list[str]:
    """Fail closed: expected oracles and seed bugs no registered control covers."""
    covered = {control.oracle for control in controls.CONTROLS if not control.survivor}
    seeds = {control.seed for control in controls.CONTROLS} | set(controls.GUARDED_SEEDS)
    ids = [control.id for control in controls.CONTROLS]
    gaps = [f"oracle {law} has no control" for law in sorted(expected_oracles() - covered)]
    gaps += [f"seed {seed} has no control" for seed in sorted(set(controls.SEED_CORPUS) - seeds)]
    gaps += [
        f"control id {i} is registered twice" for i in sorted({i for i in ids if ids.count(i) > 1})
    ]
    gaps += [
        f"seed {seed}: guard {node} {problem}"
        for seed, node in controls.GUARDED_SEEDS.items()
        if (problem := _guard_problem(node))
    ]
    return gaps


# The PR-tier ratchet contract job runs these modules (.github/workflows/ci.yml).
_PR_TIER_MODULES = frozenset({"tests/quality/test_promise_obligations.py"})


def _guard_problem(node: str) -> str:
    """Why *node* does not kill its seed on the PR tier ('' when it does)."""
    path, _, name = node.partition("::")
    file = REPO / path
    if not file.is_file():
        return "is missing"
    tree = ast.parse(file.read_text(encoding="utf-8"))
    test = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name), None)
    if test is None:
        return "is missing"
    marks = {ast.unparse(d) for d in test.decorator_list}
    if path in _PR_TIER_MODULES or "pytest.mark.lifecycle_smoke" in marks:
        return ""
    return "does not run on the PR tier (no lifecycle_smoke mark)"


def test_every_journey_oracle_kills_its_seeded_faults(lifecycle_world, capsys) -> None:
    """The adequacy gate: every expected oracle and seed bug is covered, no control survives."""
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
    report = {"per_oracle": adequacy(outcomes), "gaps": coverage_gaps()}
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="ascii")
    with capsys.disabled():
        for oracle, row in report["per_oracle"].items():
            known = (
                f", {len(row['known_survivors'])} known survivor" if row["known_survivors"] else ""
            )
            print(f"[i] oracle adequacy {oracle}: {row['killed']}/{row['controls']} killed{known}")

    with open(REPORT, encoding="ascii") as handle:
        written = json.load(handle)
    assert written["gaps"] == []
    assert [s for row in written["per_oracle"].values() for s in row["survivors"]] == []


_STATUS_JSON = '{\n  "layers": [\n    {\n      "source": "x"\n    }\n  ],\n  "source": "x"\n}\n'


@pytest.mark.parametrize(
    ("stdout", "exempt"),
    [
        (_STATUS_JSON, True),
        ("[i] Using policy file\n" + _STATUS_JSON, False),
        ("[+] Installed review\n[+] Installed review\n", False),
    ],
    ids=["one-json-document", "human-line-before-json", "human-duplicate"],
)
def test_o4_exempts_only_a_whole_json_stdout(stdout: str, exempt: bool) -> None:
    """O4 scope (#6734 ruling A): only a stdout that is exactly one JSON document skips
    the duplicate-line law; a human line before the JSON, or human output, is checked."""
    from tests.lifecycle.journeys import normalize as norm

    duplicates = norm.duplicate_lines(stdout.splitlines())

    assert norm.is_json_document(stdout) is exempt
    assert duplicates, "precondition: the stream repeats a line"
