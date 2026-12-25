"""Resolution of ``skills: {exclude: [...]}`` into the effective skill selection (#3203).

The one place an exclusion meets a package's real skills; everything downstream
(preflight, deployment, lock, cleanup, audit, pack) reads the positive selection
this produces, while ``skill_exclude`` stays on the reference as recorded intent.
"""

from __future__ import annotations

import contextlib
from typing import Any

from apm_cli.models.dependency.subsets import SKILL_SELECT_NONE


class SkillExclusionError(ValueError):
    """``skills: {exclude: [...]}`` cannot be resolved against the package's skills."""


def exclusion_candidates(
    package_info: Any, *, enforce_boundary: bool = True
) -> dict[str, frozenset[str]] | None:
    """``{deployed folder: names that identify it}`` for ``skills: {exclude}``.

    ``None`` when the package is one native skill or a Codex compatibility bundle,
    which an exclusion cannot filter. *enforce_boundary* is off for a package no
    selected target receives, whose kept skills the lock still records.
    """
    from apm_cli.install.services import enforce_agent_plugin_deployment_boundary

    if enforce_boundary:
        enforce_agent_plugin_deployment_boundary(package_info)
        from apm_cli.copilot_plugins.capability import admits_native_plugin

        if admits_native_plugin(package_info):
            return None  # native registration takes the plugin whole; it cannot be filtered
    package_path = package_info.install_path
    if (package_path / "SKILL.md").is_file():
        return None
    if getattr(getattr(package_info, "package", None), "codex_plugin", None) is not None:
        return None
    found: dict[str, frozenset[str]] = {}
    for folder, path in _package_skill_sources(package_info, package_path).items():
        keys = {folder}
        with contextlib.suppress(ValueError):
            keys.add(path.relative_to(package_path).as_posix())
        found[folder] = frozenset(keys)
    return found


def _package_skill_sources(package_info: Any, package_path: Any) -> dict[str, Any]:
    """Every skill the package ships, whatever a lock row already narrowed to.

    A lock row of a walked bundle records only the kept skills; an exclusion is
    validated against the complete membership of the pinned package, which a
    read-only walk reports, so a frozen replay never reads an unchanged excluded
    name as unknown. The deployment itself still follows the lock.
    """
    from pathlib import Path

    from apm_cli.integration.skill_discovery import (
        default_skill_folders,
        discover_skills,
        walks_bundle,
    )
    from apm_cli.integration.skill_integrator import SkillIntegrator

    if walks_bundle(package_info):
        root = Path(package_path)
        found = discover_skills(root)  # a full walk, never the set a lock narrowed to
        # What a plain install deploys: the default folders when it has them, else every found skill.
        chosen = default_skill_folders(root, found) or {
            skill.folder_name: skill.subpath for skill in found.skills
        }
        return {folder: root / subpath for folder, subpath in chosen.items()}
    return SkillIntegrator.skill_source_paths(package_path, package_info.package_type, package_info)


def kept_skills(
    identity: str, exclude: Any, package_info: Any, *, enforce_boundary: bool = True
) -> list[str]:
    """The skills left after *exclude*, validated against the package's real skills.

    The one computation behind install, ``--frozen`` replay and ``apm audit --ci``: an
    exclusion that cannot apply, or names a skill the package does not ship, raises
    :class:`SkillExclusionError`. Excluding every skill returns an empty list.
    """
    folders = exclusion_candidates(package_info, enforce_boundary=enforce_boundary)
    if folders is None:
        raise SkillExclusionError(
            f"{identity}: skills: {{exclude: {sorted(exclude)}}} cannot apply to a "
            "package that is a single skill or an intact native plugin; remove 'exclude' "
            "to install it whole."
        )
    unknown = sorted(name for name in exclude if not any(name in keys for keys in folders.values()))
    if unknown:
        available = ", ".join(sorted(folders)) or "(none)"
        raise SkillExclusionError(
            f"{identity}: skills: exclude names {unknown} match no skill of the "
            f"package. Available: {available}. Fix or remove the name in apm.yml."
        )
    return sorted(f for f, keys in folders.items() if not set(exclude) & keys)


def resolve_skill_exclusion(
    dep_ref: Any, package_info: Any, *, enforce_boundary: bool = True
) -> None:
    """Resolve *dep_ref*'s ``skills: {exclude}`` to its positive ``skill_subset`` (#3203).

    The one place an exclusion meets the package's real skills. Afterwards every
    consumer (preflight, deployment, lock, cleanup, audit, pack) reads the same
    positive selection; ``skill_exclude`` stays on *dep_ref* as the recorded intent.
    Excluding every skill resolves to the explicit-zero selection.
    """
    exclude = getattr(dep_ref, "skill_exclude", None)
    if exclude is None or getattr(dep_ref, "skill_exclusion_resolved", False):
        return
    kept = kept_skills(
        dep_ref.get_unique_key(), exclude, package_info, enforce_boundary=enforce_boundary
    )
    dep_ref.skill_subset = kept or [SKILL_SELECT_NONE]
    dep_ref.skill_exclusion_resolved = True


def skills_entry(dep_ref: Any) -> dict[str, Any]:
    """The ``skills:`` key ``apm.yml`` stores for *dep_ref*: an exclusion object or the list."""
    exclude = getattr(dep_ref, "skill_exclude", None)
    if exclude is not None:
        return {"skills": {"exclude": sorted(exclude)}}
    subset = getattr(dep_ref, "skill_subset", None)
    return {"skills": sorted(subset)} if subset else {}


def settle_exclusion(dep_ref: Any, ctx: Any, package_info: Any) -> None:
    """Refuse the CLI overlay on an exclusion, then resolve it once the package is known."""
    if getattr(dep_ref, "skill_exclude", None) is None:
        return
    refuse_cli_overlay(dep_ref, ctx)
    if package_info is not None:
        resolve_skill_exclusion(dep_ref, package_info)


def reject_cli_pin(cli_subset: Any, from_cli: bool, deps: list, identity: str, cls: Any) -> None:
    """The ``--skill`` pin never silently rewrites a declared exclusion; a no-op without a pin."""
    if cli_subset or from_cli:
        reject_cli_skill_over_exclusion(deps, identity, dependency_reference_cls=cls)


def refuse_cli_overlay(dep_ref: Any, ctx: Any) -> None:
    """Refuse the CLI ``--skill`` overlay on an exclusion, wherever the install started."""
    if ctx is not None and getattr(ctx, "skill_subset_from_cli", False):
        raise ValueError(_overlay_message(dep_ref.get_identity(), dep_ref.skill_exclude))


def _overlay_message(identity: str, exclude: list[str]) -> str:
    return (
        f"{identity} declares skills: {{exclude: {sorted(exclude)}}} in apm.yml; --skill "
        "would change it to a positive selection. Change the mode explicitly in apm.yml "
        "(skills: [name, ...] or edit the exclude list) and retry."
    )


def reject_cli_skill_over_exclusion(
    current_deps: list, identity: str, *, dependency_reference_cls: Any
) -> None:
    """``--skill`` never silently clears or widens a manifest ``skills: {exclude}`` (#3203)."""
    from apm_cli.install.package_resolution import get_existing_dep_ref_for_identity

    existing = get_existing_dep_ref_for_identity(
        current_deps, identity, dependency_reference_cls=dependency_reference_cls
    )
    if existing is not None and getattr(existing, "skill_exclude", None) is not None:
        raise ValueError(_overlay_message(identity, existing.skill_exclude))
