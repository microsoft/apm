"""The one report of a failed install replay (RA-005), and what it left unexamined."""

from __future__ import annotations

from .models import CheckResult, NotRun


def replay_failure_check(
    name: str, error: str, *, owner: str | None = None, label: str = "replay failed"
) -> CheckResult:
    """Report one failed install replay once: in full under *owner*, else a pointer.

    The replay error is a single finding; every check that needed the replay
    fails closed, but only the owning check carries its text (RA-005).
    """
    not_run = (NotRun(f"{name} comparison", "the install replay it compares against failed"),)
    if owner is not None and owner != name:
        return CheckResult(
            name=name,
            passed=False,
            message=f"not verified: the install replay failed (reported under {owner})",
            not_run=not_run,
        )
    return CheckResult(
        name=name, passed=False, message=f"{label}; see details", details=[error], not_run=not_run
    )
