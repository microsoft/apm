"""The one owner of which oracles apply to a journey step (#5510).

``index.yaml`` states, per oracle, where it ``applies``. This module turns the
predicates behind those words into code, so the oracle set of a step is derived
instead of hand-listed: an ``apm`` step gets O3 and O4, a step that runs a
command gets O5. A step's hand-listed ``oracles:`` field is additive only.

Both the obligation generator (``tests/lifecycle/obligation_space.py``) and
the runner (``tests/lifecycle/journeys/test_journeys.py``) call
:func:`effective_oracles`; the architecture rule
``contracts-tests-journey-oracle-owner`` refuses any other reader of a step's
``oracles`` field.

Derived oracles grow in waves. A ``PENDING`` oracle's predicate already adds
its ids to the obligation universe, where they stay in the baseline under the
reviewed ceiling (``tests/quality/obligation_baseline_ceiling.json``) until a
later wave moves the oracle to ``DERIVED`` and the runner starts checking it.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping

Step = Mapping[str, object]
Journey = Mapping[str, object]
Predicate = Callable[[Journey, Step], bool]

# Steps that run commands. Their ``argv`` is optional in the catalogue: a step
# without one states its command line only in ``cmd`` (pipelines, env prefixes,
# placeholders), so ``apm`` invocations are read from that text instead.
_COMMAND_KINDS = frozenset({"apm", "shell"})
_SEGMENT = re.compile(r"&&|\|\||[;|]")
_APM_CALL = re.compile(r"(?:^|\s)apm\s+(\S+)(.*)$")


def apm_calls(text: str) -> list[list[str]]:
    """The ``apm`` argv of each command in the command line *text*."""
    calls = []
    for segment in _SEGMENT.split(text):
        match = _APM_CALL.search(segment)
        if match:
            calls.append(["apm", match.group(1), *match.group(2).split()])
    return calls


def _argvs(step: Step) -> list[list[str]]:
    """Each command line of *step*: its ``argv``, else the ``apm`` calls in ``cmd``."""
    argvs = [list(argv) for argv in step.get("argv") or () if argv]
    return argvs or apm_calls(str(step.get("cmd") or ""))


def omitted_commands(journey: Journey, step: Step, run: list[str]) -> list[str]:
    """Commands an executable step runs that *step* (its catalogue entry) derives no oracle for.

    An executable step must never be silently omitted: each ``apm`` subcommand it
    runs needs an ``apm`` argv in the catalogue, and a step that runs anything
    needs a command step there.
    """
    derived = {argv[1] for argv in _argvs(step) if argv[0] == "apm" and len(argv) > 1}
    omitted = [
        line
        for line in run
        if any(call[1] not in derived for call in apm_calls(line) if len(call) > 1)
    ]
    if run and not omitted and not command_step(journey, step):
        omitted = list(run)
    return omitted


def apm_step(journey: Journey, step: Step) -> bool:
    """The step runs at least one ``apm`` command."""
    del journey
    return any(argv[0] == "apm" for argv in _argvs(step))


def command_step(journey: Journey, step: Step) -> bool:
    """The step runs at least one command (``apm`` or a plain process)."""
    del journey
    return step.get("kind") in _COMMAND_KINDS or bool(_argvs(step))


def mutating_step(journey: Journey, step: Step) -> bool:
    """A project-scope step that runs an ``apm`` command that may write (``oracles.mutates``).

    O6 and O9 compare the project snapshots only, so a user-scope step (``-g``)
    earns neither: its writes land under HOME, where neither oracle looks.
    """
    from tests.lifecycle.oracles import mutates, user_scope

    del journey
    return any(
        argv[0] == "apm" and mutates(argv[1:]) and not user_scope(argv[1:]) for argv in _argvs(step)
    )


def golden_step(journey: Journey, step: Step) -> bool:
    """A command step of a golden journey (its transcript is a reviewed golden)."""
    return bool(journey.get("golden")) and command_step(journey, step)


def _killed_step(step: Step) -> bool:
    """A step whose commands a killing seam ends (exit 137): no output contract (#6668)."""
    return step.get("exit") == 137


def _apm_output_step(journey: Journey, step: Step) -> bool:
    return apm_step(journey, step) and not _killed_step(step)


def _command_output_step(journey: Journey, step: Step) -> bool:
    return command_step(journey, step) and not _killed_step(step)


# Oracles the runner checks on every step it applies to: derived and credited.
DERIVED: dict[str, Predicate] = {
    "O3": _apm_output_step,
    "O4": _apm_output_step,
    "O5": _command_output_step,
    "O1": golden_step,
    "O6": mutating_step,
    "O9": mutating_step,
}
# The next wave: the ids exist (baseline, under the ceiling); the runner does
# not check them until the wave moves them to DERIVED.
PENDING: dict[str, Predicate] = {}


def listed_oracles(step: Step) -> frozenset[str]:
    """The step's hand-listed ``oracles:`` field (additive to the derived set)."""
    return frozenset(step.get("oracles") or ())


def effective_oracles(journey: Journey, step: Step) -> frozenset[str]:
    """Every oracle the runner checks and credits on *step* of *journey*."""
    derived = {law for law, applies in DERIVED.items() if applies(journey, step)}
    return listed_oracles(step) | derived


def pending_oracles(journey: Journey, step: Step) -> frozenset[str]:
    """Oracles of the next wave that apply to *step* and are not yet effective."""
    pending = {law for law, applies in PENDING.items() if applies(journey, step)}
    return frozenset(pending) - effective_oracles(journey, step)


def obligation_oracles(journey: Journey, step: Step) -> frozenset[str]:
    """Every oracle id the obligation universe holds for *step*: effective and pending."""
    return effective_oracles(journey, step) | pending_oracles(journey, step)
