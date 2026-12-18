"""Designed partial progress: when a failed command may leave state moved (QL ruling on #6966).

A failed command must preserve state (I7, P-LAW-transaction.failed_command_preserves_state)
unless its partial state is designed progress toward the user's requested end state.
``designed_partial_progress`` accepts that only when all three hold:

(i)   no byte outside the command's own writes changed, and no user-edited file changed;
(ii)  the failure output names a remedy command (``Run 'apm ...'``);
(iii) running exactly that remedy once converges: exit 0, and a second run is a no-op.

The I7 and Law C oracles call it; it never runs a command itself except through
``run_remedy``, which the caller hands its own runner and snapshot functions, so
the remedy rerun is an asserted cell of the calling test.

    remedy = named_remedy(failed.stdout + failed.stderr)
    rerun = run_remedy(remedy, run=lambda argv: dev.apm(*argv), snapshot=dev.snapshot)
    problems = designed_partial_progress(
        before, after, own_writes=owned, edited=(), failure_output=output, remedy=rerun
    )
    assert not problems, problems
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass

Snapshot = Mapping[str, str]  # {relative path: digest}, e.g. team_world.Dev.snapshot()
Argv = tuple[str, ...]
# "Run 'apm prune' to ...", "run `apm install` to ...": a quoted apm command.
_REMEDY = re.compile(r"\b[Rr]un\s+(?P<q>[`'\"])(?P<cmd>apm(?:\s[^`'\"\n]*)?)(?P=q)")
# A status line opens a block; a failure block is opened by [!], [x] or "Error:" and
# runs over the unprefixed continuation lines that follow it.
_STATUS = re.compile(r"^\s*(?:\[[^\]\s]\]|[|]--|Error:)")
_FAILURE = re.compile(r"^\s*(?:\[[!x]\]|Error:)")


@dataclass(frozen=True)
class RemedyRun:
    """The named remedy, run once, then once more to prove it converged."""

    argv: Argv  # without the leading "apm"
    exit_code: int
    second_exit_code: int
    second_changed: tuple[str, ...]  # paths the second run changed


def changed(before: Snapshot, after: Snapshot) -> list[str]:
    return sorted(path for path in {*before, *after} if before.get(path) != after.get(path))


def _failure_text(output: str) -> str:
    """The lines that report a failure: each [!], [x] or Error: line and its unprefixed
    continuation lines. An [i] hint or any other status line is never one of them."""
    kept, failing = [], False
    for line in output.splitlines():
        if _STATUS.match(line):
            failing = bool(_FAILURE.match(line))
        if failing:
            kept.append(line)
    return "\n".join(kept)


def named_remedy(output: str) -> Argv | None:
    """The first ``Run '<apm command>'`` a failure line names, as argv without ``apm``.

    Only a remedy the failure report itself names counts: an unrelated hint (an ``[i]``
    line suggesting ``apm compile``) converges trivially and would credit a rerun that
    never followed the real remedy.
    """
    match = _REMEDY.search(_failure_text(output))
    if match is None:
        return None
    return tuple(shlex.split(match["cmd"])[1:])


def run_remedy(
    remedy: Argv | None,
    *,
    run: Callable[[Argv], object],
    snapshot: Callable[[], Snapshot],
) -> RemedyRun | None:
    """Run *remedy* once, then again; ``run`` returns an object with ``returncode``."""
    if remedy is None:
        return None
    first = run(remedy)
    settled = snapshot()
    second = run(remedy)
    return RemedyRun(
        remedy,
        first.returncode,
        second.returncode,
        tuple(changed(settled, snapshot())),
    )


def _under(path: str, roots: Iterable[str]) -> bool:
    return any(path == root or path.startswith(root.rstrip("/") + "/") for root in roots)


def designed_partial_progress(
    before: Snapshot,
    after: Snapshot,
    *,
    own_writes: Iterable[str],
    edited: Iterable[str],
    failure_output: str,
    remedy: RemedyRun | None,
) -> list[str]:
    """Violations of the designed-partial-progress predicate; empty means it holds.

    *own_writes* are the paths (files or folders) the command was asked to change
    or owns (its manifest, lockfile, and the outputs its lockfile records for what
    it removes); *edited* are files the user changed before the command.
    """
    owned, user = tuple(own_writes), set(edited)
    moved = changed(before, after)
    problems = [
        f"(i) changed {path}, not a write it owns" for path in moved if not _under(path, owned)
    ]
    problems += [f"(i) changed the user-edited {path}" for path in moved if path in user]
    expected = named_remedy(failure_output)
    if expected is None:
        problems.append("(ii) the failure output names no remedy command (Run 'apm ...')")
        return problems
    if remedy is None or remedy.argv != expected:
        ran = None if remedy is None else " ".join(remedy.argv)
        problems.append(
            f"(iii) the named remedy 'apm {' '.join(expected)}' was not run (ran {ran})"
        )
        return problems
    if remedy.exit_code != 0:
        problems.append(f"(iii) 'apm {' '.join(expected)}' exited {remedy.exit_code}, not 0")
    if remedy.second_exit_code != 0 or remedy.second_changed:
        problems.append(
            f"(iii) a second 'apm {' '.join(expected)}' exited {remedy.second_exit_code} "
            f"and changed {list(remedy.second_changed)[:10]}: the remedy did not converge"
        )
    return problems
