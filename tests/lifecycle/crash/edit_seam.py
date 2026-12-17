"""One edit cell: an actor saves user-owned files at a named phase (Law B, R9).

Built on the kill-point seam (:mod:`tests.lifecycle.crash.seam`): the same
hermetic world and ``sitecustomize`` preamble, armed with ``APM_TEST_EDIT_PHASE``
instead of a kill. The command runs to its end (success, or the scenario's
injected lockfile-commit failure and rollback).

cost: one world, its setup and one command per cell; no control world and no rerun.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

from tests.lifecycle.crash.edit_points import EditPoint, actor_text
from tests.lifecycle.crash.seam import (
    _FAILURE,
    _PREAMBLE,
    _env,
    _run,
    build,
    candidate_command,
    differences,
    require_setup,
    snapshot,
)
from tests.utils.apm_lifecycle_runner import CommandResult

# The user-owned file the actor saves, relative to the project (step 1: apm.yml).
ACTOR_PATHS = ("apm.yml",)


@dataclass
class EditCell:
    point: EditPoint
    side: str
    outcome: str
    pre: dict[str, bytes]
    result: CommandResult
    after: dict[str, bytes]
    reached: bool
    text: str
    root: str


def run_edit_cell(tmp: Path, point: EditPoint, side: str, outcome: str) -> EditCell:
    """Arm the edit at *point* on *side*, run the scenario to its *outcome*, snapshot."""
    command = candidate_command()
    hook = tmp / "hook"
    hook.mkdir(parents=True)
    (hook / "sitecustomize.py").write_text(_PREAMBLE, encoding="utf-8")
    log = tmp / "hits.log"
    text = actor_text(point, side)
    world = build(tmp / "edited", point.scenario)
    with world.sel.serve() as served:
        env = _env(world, served)
        require_setup(world.setup, [_run(command, world, args, env) for args in world.setup])
        pre = snapshot(world.roots)
        armed = {
            **env,
            **world.faults,
            **({"APM_TEST_FAIL_PHASE": _FAILURE} if outcome == "faults" else {}),
            "PYTHONPATH": os.pathsep.join([str(hook), env.get("PYTHONPATH", "")]),
            "APM_TEST_EDIT_PHASE": f"{point.phase}:{side}",
            "APM_TEST_EDIT_WRITES": json.dumps([[path, text] for path in ACTOR_PATHS]),
            "APM_TEST_KILL_LOG": str(log),
        }
        result = _run(command, world, world.command, armed)
        after = snapshot(world.roots)
    reached = log.is_file() and f"edit {point.phase}:{side}" in log.read_text(encoding="ascii")
    return EditCell(point, side, outcome, pre, result, after, reached, text, world.root)


def edit_law_problems(cell: EditCell) -> list[str]:
    """Law B: the actor's save is durable; a failed command leaves the rest as before."""
    problems: list[str] = []
    if not cell.reached:
        return [
            f"edit point not reached (exit {cell.result.returncode}): {cell.result.stderr[-600:]}"
        ]
    actor = {f"project/{path}" for path in ACTOR_PATHS}
    for key in sorted(actor):
        saved = cell.after.get(key, b"").decode("utf-8", "replace").count(cell.text)
        if saved != 1:
            problems.append(f"the user's save to {key} was overwritten or lost (found {saved}x)")
    if cell.result.returncode != 0:
        # The I7 reference: the state before the command plus the actor's writes.
        rest = [d for d in differences(cell.pre, cell.root, cell.after, cell.root)]
        rest = [d for d in rest if d.split(": ", 1)[1].split("@", 1)[0] not in actor]
        if rest:
            problems.append(f"a failed command left paths changed: {rest[:6]}")
    return problems
