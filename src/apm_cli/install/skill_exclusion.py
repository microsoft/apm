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


def exclusion_candidates(package_info: Any) -> dict[str, frozenset[str]] | None:
    """``{deployed folder: names that identify it}`` for ``skills: {exclude}``.

    ``None`` when the package is one native skill or a Codex compatibility bundle,
    which an exclusion cannot filter.
    """
    from apm_cli.install.services import enforce_agent_plugin_deployment_boundary

    enforce_agent_plugin_deployment_boundary(package_info)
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

    from apm_cli.integration.skill_discovery import discover_skills, walks_bundle
    from apm_cli.integration.skill_integrator import SkillIntegrator

    if walks_bundle(package_info):
        root = Path(package_path)
        return {skill.folder_name: root / skill.subpath for skill in discover_skills(root).skills}
    return SkillIntegrator.skill_source_paths(package_path, package_info.package_type, package_info)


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
    folders = exclusion_candidates(package_info)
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
