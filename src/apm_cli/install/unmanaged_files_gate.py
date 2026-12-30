"""The install's ``unmanaged_files`` gate, split from :mod:`apm_cli.install.commit_gate`.

``commit_gate`` re-exports :func:`refuse_unmanaged_files` and
:func:`judges_unmanaged_files`; it projects the config writes the gate judges.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from apm_cli.deps.lockfile import LockFile


def refuse_unmanaged_files(
    logger: Any,
    policy: Any,
    project_root: Path,
    lockfile: LockFile | None,
    *,
    dry_run: bool,
    source: str | None = None,
    projected_writes: Sequence[str] = (),
    personal_files: Sequence[str] = (),
    attribution: tuple = (None, ()),
) -> Any:
    """Refuse a governed file no row of *lockfile* claims under ``unmanaged_files: deny``.

    Under ``warn`` the same check reports the files without blocking.
    *projected_writes* are the config files the install is about to write through
    server ownership; they are judged with the files already on disk (#4956).
    *attribution* is the discovery's ``(rule_origins, chain_sources)`` pair, so
    a multi-level chain names the policy that authored the action (#8109).
    Returns the check, or ``None`` when the policy does not judge them.
    """
    if not judges_unmanaged_files(policy):
        return
    from apm_cli.policy.policy_checks import _check_unmanaged_files

    check = _check_unmanaged_files(
        project_root,
        lockfile,
        policy.unmanaged_files,
        projected_writes=projected_writes,
        personal_files=personal_files,
    )
    from .commit_gate import _report_install_policy_checks

    _report_install_policy_checks(
        logger, policy, [check], dry_run=dry_run, source=source, attribution=attribution
    )
    warn_unmanaged_files(logger, policy, check, source=source, attribution=attribution)
    return check


def judges_unmanaged_files(policy: Any) -> bool:
    """Whether *policy* has the install judge ``unmanaged_files`` (``deny`` or ``warn``)."""
    return policy is not None and policy.unmanaged_files.effective_action in ("deny", "warn")


def warn_unmanaged_files(
    logger: Any,
    policy: Any,
    check: Any,
    *,
    source: str | None = None,
    attribution: tuple = (None, ()),
) -> None:
    """Report a passing ``unmanaged_files: warn`` result, which blocks nothing."""
    # Routed by the result (#7084): a deny chain whose parent floor warns still warns.
    hits = getattr(check, "rule_hits", ()) or ()
    if logger is None or not check.passed or not any(h.entry == "warn" for h in hits):
        return
    from apm_cli.policy.install_preflight import emit_passed_check_warnings

    emit_passed_check_warnings(logger, [check], source=source, attribution=attribution)
