"""Org policy ``registry_source``: dependencies must come from the required registries."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .attribution import RuleHit, allow_hit, entry_hit, value_hit
from .models import CheckResult, PolicySubject

if TYPE_CHECKING:
    from ..models.dependency.reference import DependencyReference
    from .schema import RegistrySourcePolicy


def _locked_registry_name(dep, registries_map: dict[str, str] | None, lockfile) -> str | None:
    """A replayed row (for example a registry-routed catalog entry, #4009) names
    no registry; judge it by the configured registry that owns its locked URL,
    as its download does."""
    from ..deps.registry.auth import dependency_ref_with_registry_name_from_lockfile

    return dependency_ref_with_registry_name_from_lockfile(
        dep, registries_map or {}, existing_lockfile=lockfile
    ).registry_name


def check_registry_source(
    deps: list[DependencyReference],
    policy: RegistrySourcePolicy,
    registries_map: dict[str, str] | None,
    lockfile=None,
) -> CheckResult:
    """Check registry source policy (require / allow_non_registry).

    Fail-closed when a required registry name has no URL configured in
    *registries_map* -- that means the registry source is unreachable by
    definition and the install must not proceed.
    """
    check_name = "registry-source"
    no_op = not policy.require and policy.allow_non_registry
    if no_op:
        return CheckResult(name=check_name, passed=True, message="No registry source policy")

    violations: list[str] = []
    subjects: list[PolicySubject] = []
    hits: list[RuleHit] = []

    # Fail-closed: required registry names must be configured.
    for req_name in policy.require:
        if not registries_map or req_name not in registries_map:
            hits.append(entry_hit(len(violations), "registry_source.require", req_name))
            violations.append(
                f"required registry '{req_name}' is not configured -- "
                "add it to the 'registries:' block or via 'apm config set registry."
                f"{req_name}.url <url>'"
            )

    for dep in deps:
        key = dep.get_canonical_dependency_string()
        is_registry = getattr(dep, "source", None) == "registry"
        registry_name = getattr(dep, "registry_name", None)
        if is_registry and registry_name is None and lockfile is not None:
            registry_name = _locked_registry_name(dep, registries_map, lockfile)

        reason = None
        if not policy.allow_non_registry and not is_registry:
            reason = "non-registry source not permitted (policy requires registry sources only)"
            hit = value_hit(len(violations), "registry_source.allow_non_registry", False)
        elif policy.require and is_registry and registry_name not in policy.require:
            reason = (
                f"sourced from registry '{registry_name}' "
                f"but policy requires one of {sorted(policy.require)}"
            )
            hit = allow_hit(
                len(violations),
                "registry_source.require",
                # An empty list requires nothing, so it never rejects alone.
                lambda required, name=registry_name: bool(required) and name not in required,
            )
        if reason is not None:
            hits.append(hit)
            violations.append(f"{key}: {reason}")
            subjects.append(PolicySubject(key, reason, remedy=None))

    if violations:
        # A missing registry is a configuration gap with no dependency to
        # name: leave ``subjects`` empty so the whole check is reported.
        return CheckResult(
            name=check_name,
            passed=False,
            message=f"{len(violations)} registry source violation(s)",
            details=violations,
            subjects=tuple(subjects) if len(subjects) == len(violations) else (),
            rule_hits=tuple(hits),
        )
    return CheckResult(
        name=check_name,
        passed=True,
        message="All dependencies satisfy registry source policy",
    )
