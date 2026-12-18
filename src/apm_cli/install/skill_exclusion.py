"""Resolution of ``skills: {exclude: [...]}`` into the effective skill selection (#3203).

The one place an exclusion meets a package's real skills; everything downstream
(preflight, deployment, lock, cleanup, audit, pack) reads the positive selection
this produces, while ``skill_exclude`` stays on the reference as recorded intent.
"""

from __future__ import annotations

from typing import Any

from apm_cli.models.dependency.subsets import SKILL_SELECT_NONE


class SkillExclusionError(ValueError):
    """``skills: {exclude: [...]}`` cannot be resolved against the package's skills."""


def resolve_skill_exclusion(dep_ref: Any, package_info: Any) -> None:
    """Resolve *dep_ref*'s ``skills: {exclude}`` to its positive ``skill_subset`` (#3203).

    The one place an exclusion meets the package's real skills. Afterwards every
    consumer (preflight, deployment, lock, cleanup, audit, pack) reads the same
    positive selection; ``skill_exclude`` stays on *dep_ref* as the recorded intent.
    Excluding every skill resolves to the explicit-zero selection.
    """
    exclude = getattr(dep_ref, "skill_exclude", None)
    if exclude is None or getattr(dep_ref, "skill_exclusion_resolved", False):
        return
    from apm_cli.integration.skill_integrator import SkillIntegrator

    folders = SkillIntegrator.exclusion_candidates(package_info)
    if folders is None:
        raise SkillExclusionError(
            f"{dep_ref.get_unique_key()}: skills: {{exclude: {sorted(exclude)}}} cannot apply to a "
            "package that is a single skill or an intact native plugin; remove 'exclude' "
            "to install it whole."
        )
    unknown = sorted(name for name in exclude if not any(name in keys for keys in folders.values()))
    if unknown:
        available = ", ".join(sorted(folders)) or "(none)"
        raise SkillExclusionError(
            f"{dep_ref.get_unique_key()}: skills: exclude names {unknown} match no skill of the "
            f"package. Available: {available}. Fix or remove the name in apm.yml."
        )
    kept = sorted(f for f, keys in folders.items() if not set(exclude) & keys)
    dep_ref.skill_subset = kept or [SKILL_SELECT_NONE]
    dep_ref.skill_exclusion_resolved = True


def reject_cli_skill_over_exclusion(
    current_deps: list, identity: str, *, dependency_reference_cls: Any
) -> None:
    """``--skill`` never silently clears or widens a manifest ``skills: {exclude}`` (#3203)."""
    from apm_cli.install.package_resolution import get_existing_dep_ref_for_identity

    existing = get_existing_dep_ref_for_identity(
        current_deps, identity, dependency_reference_cls=dependency_reference_cls
    )
    if existing is not None and getattr(existing, "skill_exclude", None) is not None:
        raise ValueError(
            f"{identity} declares skills: {{exclude: {sorted(existing.skill_exclude)}}} in "
            "apm.yml; --skill would change it to a positive selection. Change the mode "
            "explicitly in apm.yml (skills: [name, ...] or edit the exclude list) and retry."
        )
