"""The ``apm audit --ci`` report checks that run beside the baseline checks.

Moved out of commands/audit.py (#6981) with ``agents-md-current``: the
generated-marking advisory (#3207 GA14) and the AGENTS.md currency check.
"""

from __future__ import annotations

from pathlib import Path


def add_ci_report_checks(
    ci_result, project_root: Path, *, agents_md: bool, policy: object | None = None
) -> None:
    """Append the --ci report's extra checks. *agents_md* runs ``agents-md-current``
    (one dry-run compile); ``apm audit --ci`` passes it unless fail-fast already failed.
    *policy* is the org policy the audit enforced, if any (it shapes that remedy)."""
    if agents_md:
        from ..compilation.agents_md_check import append_agents_md_check

        append_agents_md_check(ci_result, project_root, policy=policy)
    add_generated_marking_check(ci_result, project_root)


def add_generated_marking_check(ci_result, project_root: Path) -> None:
    """The --ci report's one advisory check for .gitattributes block drift (#3207 GA14)."""
    from ..core.scope import is_user_workspace
    from ..install.helpers.gitattributes import GENERATED_MARKING_CHECK, marking_drift
    from ..policy.models import CheckResult

    reason = None if is_user_workspace(project_root) else marking_drift(project_root)
    if reason:
        ci_result.checks.append(
            CheckResult(
                name=GENERATED_MARKING_CHECK,
                passed=True,
                warned=True,
                advisory=True,
                message=reason,
            )
        )


def warn_generated_marking_drift(project_root: Path) -> None:
    """One WARN-level check (#3207 GA14): the .gitattributes block vs the lock.

    Warn only: it never changes the exit code, and stderr keeps --ci reports clean.
    """
    from ..install.helpers.gitattributes import GENERATED_MARKING_CHECK, marking_drift
    from ..utils.console import _rich_warning

    reason = marking_drift(project_root)
    if reason:
        _rich_warning(f"{GENERATED_MARKING_CHECK}: {reason}", symbol="warning", err=True)
