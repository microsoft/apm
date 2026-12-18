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
from pathlib import Path, PurePosixPath

import yaml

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
from tests.lifecycle.partial_progress import (
    RemedyRun,
    designed_partial_progress,
    named_remedy,
    run_remedy,
)
from tests.utils.apm_lifecycle_runner import CommandResult

# The user's own MCP server: an entry APM never wrote, in a config APM may rewrite.
USER_MCP = ".vscode/mcp.json", {"servers": {"users-own-server": {"command": "true"}}}


def actor_writes(pre: dict[str, bytes], text: str) -> list[tuple[str, object]]:
    """What the actor saves: apm.yml, the first file APM deployed (a kept file), and
    an MCP server entry of its own. Paths are project-relative."""
    writes: list[tuple[str, object]] = [("apm.yml", text)]
    deployed = sorted(
        key.removeprefix("project/")
        for key in pre
        if key.startswith("project/.github/instructions/") and key.endswith(".md")
    )
    if deployed:
        writes.append((deployed[0], text))
    writes.append(USER_MCP)
    return writes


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
    writes: list[tuple[str, object]]
    # A failed command's named remedy, run twice without the fault (QL 21:42).
    remedy: RemedyRun | None = None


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
        writes = actor_writes(pre, text)
        armed = {
            **env,
            **world.faults,
            **({"APM_TEST_FAIL_PHASE": _FAILURE} if outcome == "faults" else {}),
            "PYTHONPATH": os.pathsep.join([str(hook), env.get("PYTHONPATH", "")]),
            "APM_TEST_EDIT_PHASE": f"{point.phase}:{side}",
            "APM_TEST_EDIT_WRITES": json.dumps([list(write) for write in writes]),
            "APM_TEST_KILL_LOG": str(log),
        }
        result = _run(command, world, world.command, armed)
        after = snapshot(world.roots)
        remedy = None
        if result.returncode != 0:
            remedy = run_remedy(
                named_remedy(failure_lines(result)),
                run=lambda argv: _run(command, world, argv, env),
                snapshot=lambda: snapshot(world.roots),
            )
    hits = log.read_text(encoding="ascii").splitlines() if log.is_file() else []
    reached = f"edit {point.phase}:{side}" in hits
    wrote = {line.removeprefix("wrote ") for line in hits if line.startswith("wrote ")}
    done = [(path, change) for path, change in writes if path in wrote]
    return EditCell(
        point, side, outcome, pre, result, after, reached, text, world.root, done, remedy
    )


def edit_law_problems(cell: EditCell) -> list[str]:
    """Law B: the actor's save is durable; a failed command leaves the rest as before."""
    problems: list[str] = []
    if not cell.reached:
        return [
            f"edit point not reached (exit {cell.result.returncode}): {cell.result.stderr[-600:]}"
        ]
    actor = {f"project/{path}" for path, _change in cell.writes}
    for path, change in cell.writes:
        key = f"project/{path}"
        body = cell.after.get(key, b"").decode("utf-8", "replace")
        if isinstance(change, str):
            if body.count(change) != 1:
                problems.append(f"the user's save to {key} was overwritten or lost")
            continue
        try:
            document = json.loads(body) if body else {}
        except ValueError:
            document = {}
        for section, entries in change.items():
            if any(document.get(section, {}).get(name) != value for name, value in entries.items()):
                problems.append(
                    f"the user's own entry in {key} ({section}) was overwritten or lost"
                )
    if cell.result.returncode != 0:
        # The I7 reference: the state before the command plus the actor's writes.
        # The actor's paths and the folders its saves created are the actor's, not APM's.
        # Snapshot keys are POSIX on every OS: never str(Path) (backslashes on Windows).
        owned = actor | {
            parent.as_posix()
            for key in actor
            for parent in PurePosixPath(key).parents
            if parent.as_posix() != "."
        }
        rest = [d for d in differences(cell.pre, cell.root, cell.after, cell.root)]
        rest = [d for d in rest if d.split(": ", 1)[1].split("@", 1)[0] not in owned]
        if rest and _not_designed_progress(cell, owned):
            problems.append(f"a failed command left paths changed: {rest[:6]}")
    return problems


def failure_lines(result: CommandResult) -> str:
    """The lines that report the failure ([!], [x], Error): a remedy counts only where the
    failure is named, never an unrelated hint ("[i] ... Run 'apm compile'")."""
    return "\n".join(
        line
        for line in (result.stdout + result.stderr).splitlines()
        if line.lstrip().startswith(("[!]", "[x]", "Error"))
    )


def _owned_by_apm(pre: dict[str, bytes]) -> set[str]:
    """What the command may move: the manifest, the lockfile, apm_modules and every file
    the lockfile before it records as deployed."""
    owned = {"project/apm.yml", "project/apm.lock.yaml", "project/apm_modules"}
    lock = yaml.safe_load(pre.get("project/apm.lock.yaml", b"") or b"{}") or {}
    for dependency in lock.get("dependencies") or []:
        for path in (dependency or {}).get("deployed_files") or []:
            owned.add("project/" + str(path).rstrip("/"))
    return owned


def _keyed(snapshot_: dict[str, bytes]) -> dict[str, bytes]:
    """Snapshot keys as paths: ``a@dir`` / ``a@mode`` become children of ``a``."""
    return {key.replace("@", "/@", 1): value for key, value in snapshot_.items()}


def _not_designed_progress(cell: EditCell, actor_owned: set[str]) -> bool:
    """True unless the failed command's moves are designed partial progress (QL 21:42,
    tests/lifecycle/partial_progress.py): only APM-owned bytes moved, the output names a
    remedy, and that remedy, run twice, converges."""
    owned = _owned_by_apm(cell.pre)
    # A folder above an owned path is judged by the files under it (QL 23:45, #6970):
    # its own @dir/@mode entries are not a move of their own.
    above = {str(parent) for path in owned for parent in PurePosixPath(path).parents}

    def judged(key: str) -> bool:
        path, _, tag = key.partition("/@")
        return path not in actor_owned and not (tag and path in above)

    before = {k: v for k, v in _keyed(cell.pre).items() if judged(k)}
    after = {k: v for k, v in _keyed(cell.after).items() if judged(k)}
    return bool(
        designed_partial_progress(
            before,
            after,
            own_writes=owned,
            edited=(),
            failure_output=failure_lines(cell.result),
            remedy=cell.remedy,
        )
    )
