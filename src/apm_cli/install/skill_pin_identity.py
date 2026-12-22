"""Which apm.yml entry a ``--skill`` request names when a registry serves it."""

from __future__ import annotations

import builtins
import copy
from typing import Any

from apm_cli.install import registry_wiring
from apm_cli.install.package_resolution import (
    get_existing_dep_ref_for_identity,
    parsed_dependency_entries,
)
from apm_cli.models.apm_package import routes_unscoped_to_registry


def _registry_identity(dep_ref: Any) -> str:
    """Return the identity *dep_ref* has once a registry serves it."""
    routed = copy.copy(dep_ref)
    routed.source = "registry"
    return routed.get_identity()


def skill_pin_identity(
    dep_ref: Any,
    current_deps: builtins.list,
    default_registry: str | None,
    *,
    dependency_reference_cls: Any,
) -> str:
    """Return the identity under which apm.yml declares *dep_ref*, else its own.

    A registry folds the case of ``owner/repo``; an enterprise default host may
    not. A shorthand request therefore also matches a registry-served entry
    that differs from it only in that casing.
    """
    identity = dep_ref.get_identity()
    if not routes_unscoped_to_registry(dep_ref):
        return identity
    match = get_existing_dep_ref_for_identity(
        current_deps, identity, dependency_reference_cls=dependency_reference_cls
    )
    if match is not None:
        return identity
    wanted = _registry_identity(dep_ref)
    for existing_ref in parsed_dependency_entries(current_deps, dependency_reference_cls):
        served = existing_ref.source == "registry" or (
            registry_wiring.should_skip_github_probe_for_dep(existing_ref, default_registry)
        )
        if served and _registry_identity(existing_ref) == wanted:
            return existing_ref.get_identity()
    return identity
