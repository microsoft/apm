"""The ``apm audit --ci`` gates of the locked fast path (install/diff_apply.py).

Owner: install/diff_apply.py's try_apply is the only caller. audit_gate decides
before any write (only checks APPLY fills may fail); audit_passes re-verifies the
applied state. Both run the baseline owner, policy/ci_checks.run_baseline_checks,
and decline (diff_apply.Decline) on any other failing or warned check.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any


def audit_passes(project_root: Path, fetch: Any, *, content_integrity: bool) -> bool:
    """The ``apm audit --ci`` baseline owner on the applied state.

    Every deployed byte was just re-hashed against the lockfile and is ASCII
    (anything else declined), so the content scan cannot find anything: the
    scanner flags only non-ASCII codepoints. It is skipped as proven.
    """
    from apm_cli.install.exec_gate import exec_policy_from_discovery
    from apm_cli.policy.ci_checks import run_baseline_checks

    result = run_baseline_checks(
        project_root,
        fail_fast=True,
        ci_mode=True,
        policy_provider=lambda: exec_policy_from_discovery(lambda: fetch),
        content_integrity=content_integrity,
        # The audit's MCP view ignores personal (user-scope) approvals so CI and
        # laptops agree; install honors them. The fast run's output runs the
        # install's own MCP phase (fast_output.run_services), which reconciles,
        # parks, records and reports exactly as the full run does.
        mcp_config_consistency=False,
    )
    failing = [
        c.name
        for c in result.checks
        if c.name not in _RENDERED_BY_THE_INSTALL_OWNER
        and (not c.passed or getattr(c, "warned", False))
    ]
    if failing:
        from apm_cli.install.diff_apply import Decline

        raise Decline(f"post-apply audit: {failing[0]}")
    return True


# Audit checks the fast run hands to the install's own phase instead: the MCP
# config view of ``apm audit`` deliberately ignores personal (user-scope)
# approvals so CI and laptops agree, while ``apm install`` honors them. The
# fast run's output runs the install's MCP phase itself
# (fast_output.run_services), which reconciles, parks and reports exactly as
# the full run does.
_RENDERED_BY_THE_INSTALL_OWNER = frozenset({"config-consistency"})


# Baseline checks that fail before APPLY only because of what APPLY is about to write.
_FILLED_BY_APPLY = frozenset(
    {"deployed-files-present", "skill-subset-consistency", "config-consistency"}
)


def audit_gate(project_root: Path, fetch: Any, *, writes: bool) -> bool:
    """Decide before any write: every baseline check passes, except ones APPLY fills.

    Returns whether a filled check failed (the applied state is then re-verified).
    """
    from apm_cli.install.exec_gate import exec_policy_from_discovery
    from apm_cli.policy.ci_checks import run_baseline_checks

    result = run_baseline_checks(
        project_root,
        fail_fast=False,
        ci_mode=True,
        policy_provider=lambda: exec_policy_from_discovery(lambda: fetch),
        content_integrity=False,
        mcp_config_consistency=False,
    )
    failing = {
        c.name
        for c in result.checks
        if c.name not in _RENDERED_BY_THE_INSTALL_OWNER
        and (not c.passed or getattr(c, "warned", False))
    }
    tolerated = _FILLED_BY_APPLY if writes else frozenset()
    if failing - tolerated:
        from apm_cli.install.diff_apply import Decline

        raise Decline(f"audit: {sorted(failing - tolerated)[0]}")
    return bool(failing)
