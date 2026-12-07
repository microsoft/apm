"""Which targets and inputs a scope's local-bundle hook re-check covers.

Split from :mod:`apm_cli.install.local_bundle_hook_trust` (its owner seam:
target selection and the scope's trust inputs), which re-exports every name.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any


def bundle_hook_cleanup_targets(targets: Any, *, user_scope: bool) -> list[Any]:
    """Return *targets* plus every hook-capable target, for removing a bundle's hooks.

    A bundle installed with ``--target`` may have registered hooks outside the
    manifest's targets; retirement only touches what the bundle owns, so the
    cleanup set covers every target that can hold hooks in this scope.
    """
    from apm_cli.integration.copilot_cowork_paths import CoworkResolutionError
    from apm_cli.integration.targets import KNOWN_TARGETS, scoped_profile_or_none
    from apm_cli.utils.path_security import PathTraversalError

    found = {target.name: target for target in targets or ()}
    for profile in KNOWN_TARGETS.values():
        if profile.name in found or not profile.supports("hooks"):
            continue
        # An unresolvable user root (relative CODEX_HOME, two OneDrive mounts)
        # never received a deploy, so it only drops that target.
        try:
            scoped = scoped_profile_or_none(profile, user_scope=user_scope)
        except (CoworkResolutionError, PathTraversalError, OSError, ValueError):
            continue
        if scoped is not None and scoped.supports("hooks"):
            found[scoped.name] = scoped
    return list(found.values())


def bundle_hook_recheck_targets(targets: Any, *, root: Path, user_scope: bool) -> list[Any]:
    """Return every hook target of the scope the bundle hook re-check covers.

    The manifest's *targets* plus every hook-capable target (see
    :func:`bundle_hook_cleanup_targets`). At project scope an added target
    whose root under *root* is reached through a link is left out: the
    manifest did not choose it, and it may name another project's config.
    """
    from apm_cli.utils.path_security import has_symlink_component

    found = bundle_hook_cleanup_targets(targets, user_scope=user_scope)
    if user_scope:
        return found
    named = {target.name for target in targets or ()}
    base = Path(root)
    return [
        target
        for target in found
        if target.name in named or not has_symlink_component(base, base / target.root_dir)
    ]


class BundleHookTargetsUnresolved(RuntimeError):
    """The scope's targets could not be resolved, so no hook was re-checked."""


def scope_bundle_hook_inputs(
    scope: Any, apm_package: Any, *, no_policy: bool, logger: Any, trust_root: Path | None = None
):
    """Return ``(deploy_root, targets, allow_provider)``; grants are read at *trust_root* if set."""
    from apm_cli.core.scope import get_deploy_root, is_user_scope
    from apm_cli.integration.targets import resolve_targets
    from apm_cli.security.executables import resolve_project_exec_allow_map

    root = get_deploy_root(scope)
    user_scope = is_user_scope(scope)
    explicit = list(getattr(apm_package, "canonical_targets", None) or ()) or None
    try:
        targets = resolve_targets(root, user_scope=user_scope, explicit_target=explicit)
    except Exception as exc:
        raise BundleHookTargetsUnresolved(str(exc)) from exc

    def allow_provider() -> dict[str, dict[str, bool]]:
        grants = trust_root or root
        return resolve_project_exec_allow_map(
            grants, apm_package, user_scope=user_scope, no_policy=no_policy, logger=logger
        )

    return root, targets, allow_provider
