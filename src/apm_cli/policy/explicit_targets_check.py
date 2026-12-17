"""Owner of the ``manifest.require_explicit_targets`` audit check (#1882).

Audit-time compliance only: ``apm audit --ci`` judges whether the consumer
``apm.yml`` itself declares its targets. Install and compile never call this
check, and their target selection is unchanged.
"""

from __future__ import annotations

from collections.abc import Mapping

import click

from ..models.manifest_targets import ManifestTargetDeclaration
from .attribution import value_hit
from .models import CheckResult
from .schema import ManifestPolicy

CHECK_NAME = "explicit-targets"
_RULE = "manifest.require_explicit_targets"
_HEADLINE = "Policy requires explicit targets, but apm.yml does not declare them"
_REMEDY = "add 'targets: [<target>, ...]' to apm.yml with the harnesses this project deploys to"


def _declaration_problem(raw_yml: Mapping | None) -> str | None:
    """Why *raw_yml* does not declare explicit targets, or ``None`` when it does.

    The declaration owner decides (``ManifestTargetDeclaration.explicit``). Only
    the consumer manifest counts: harness markers, saved defaults, dependency
    targets and recorded lockfile targets are never consulted.
    """
    if not isinstance(raw_yml, Mapping):
        return "apm.yml: <unreadable>"
    declaration = ManifestTargetDeclaration.from_mapping(raw_yml)
    if declaration.spelling is None:
        return "targets: <absent>"
    try:
        if declaration.explicit:
            return None
    except (ValueError, TypeError, click.UsageError) as exc:
        return f"{declaration.spelling}: invalid ({str(exc).splitlines()[0]})"
    if declaration.legacy_all:
        return f"{declaration.spelling}: 'all' (falls back to autodetection)"
    return f"{declaration.spelling}: <empty>"


def check_explicit_targets(raw_yml: Mapping | None, policy: ManifestPolicy) -> CheckResult:
    """Check: the consumer apm.yml declares valid targets (the empty team counts) when required."""
    if not policy.require_explicit_targets:
        return CheckResult(
            name=CHECK_NAME,
            passed=True,
            message="Explicit targets not required by policy",
        )
    problem = _declaration_problem(raw_yml)
    if problem is None:
        return CheckResult(
            name=CHECK_NAME,
            passed=True,
            message="apm.yml declares its targets",
        )
    return CheckResult(
        name=CHECK_NAME,
        passed=False,
        message=_HEADLINE,
        # SARIF and JSON readers take the detail, so it carries the remedy.
        details=[f"{problem}, require_explicit_targets: true -- {_REMEDY}"],
        rule_hits=(value_hit(0, _RULE, True),),
    )
