"""Edit points: a user saves user-owned files at a named journaled phase (Law B, R9).

A kill point stops ``apm`` at a phase; an edit point lets the command go on after
an actor (the user) has written a user-owned file at that phase: right before or
right after the first call of a ``*Journal`` phase, or of the deferred lockfile
commit. The command then succeeds, or faults on the scenario's injected failure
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


@dataclass(frozen=True)
class EditPoint:
    phase: str
    scenario: str


def _edit_points() -> dict[tuple[str, str], EditPoint]:
    points = [EditPoint(phase, kill.scenario) for phase, kill in KILL_POINTS.items()]
    # A deferred commit is a seam too: install and update both end with one.
    points += [
        EditPoint(DEFERRED_COMMIT, "install-package"),
        EditPoint(DEFERRED_COMMIT, "update-revision-pin"),
    ]
    return {(point.phase, point.scenario): point for point in points}


EDIT_POINTS: dict[tuple[str, str], EditPoint] = _edit_points()
SIDES = ("before", "after")
# The scenario's own end: it succeeds, or its lockfile commit fails and it rolls back.
OUTCOMES = ("succeeds", "faults")


def actor_text(point: EditPoint, side: str) -> str:
    """The actor's save, unique per cell so the oracle finds exactly this write."""
    return f"# the user's own save at {point.phase}:{side}\n"
