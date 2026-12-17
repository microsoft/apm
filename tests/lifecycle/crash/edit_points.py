"""Edit points: a user saves user-owned files at a named journaled phase (Law B, R9).

A kill point stops ``apm`` at a phase; an edit point lets the command go on after
an actor (the user) has written user-owned files at that phase: right before or
right after the first call of a ``*Journal`` phase, of the deferred lockfile
commit, or of a command's own apm.yml writer (the team set, the consent store).
The actor saves apm.yml, a file APM deployed (a kept file) and an MCP server entry
of its own. The command then succeeds, or faults on the scenario's injected failure
and rolls back. The law (``P-LAW-transaction.failed_command_keeps_concurrent_user_edit``):
the actor's save is durable whatever the command does, and a failed command
leaves every other path as it was before the command (the I7 reference is the
state before the command plus the actor's writes).

cost: one wrapped call per cell (the phase's first call); no timers, no polling.
"""

from __future__ import annotations

from dataclasses import dataclass

from tests.lifecycle.crash.kill_points import KILL_POINTS

# The deferred commit every lockfile writer ends with: apm.yml publishes with it.
DEFERRED_COMMIT = "apm_cli.deps.lockfile_write_authority:_commit"
# apm targets add/remove: the one team-set writer of apm.yml.
TEAM_SET_WRITE = "apm_cli.core.team_targets:_write"
# apm approve: the project consent store is apm.yml's executables block.
CONSENT_WRITE = "apm_cli.security.executables:write_project_executables"
# Scenarios that commit no lockfile: no injected commit failure reaches them.
NO_LOCKFILE_COMMIT = frozenset({"approve"})


@dataclass(frozen=True)
class EditPoint:
    phase: str
    scenario: str


def _edit_points() -> dict[tuple[str, str], EditPoint]:
    points = [EditPoint(phase, kill.scenario) for phase, kill in KILL_POINTS.items()]
    # A deferred commit is a seam too: every lockfile writer ends with one.
    points += [
        EditPoint(DEFERRED_COMMIT, scenario)
        for scenario in ("install-package", "update-revision-pin", "uninstall", "targets-remove")
    ]
    # The writes of the commands without a journal phase of their own.
    points += [
        EditPoint(TEAM_SET_WRITE, "targets-remove"),
        EditPoint(CONSENT_WRITE, "approve"),
    ]
    return {(point.phase, point.scenario): point for point in points}


EDIT_POINTS: dict[tuple[str, str], EditPoint] = _edit_points()
SIDES = ("before", "after")
# The scenario's own end: it succeeds, or its lockfile commit fails and it rolls back.
OUTCOMES = ("succeeds", "faults")


def actor_text(point: EditPoint, side: str) -> str:
    """The actor's save, unique per cell so the oracle finds exactly this write."""
    return f"# the user's own save at {point.phase}:{side}\n"
