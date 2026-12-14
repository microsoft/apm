"""Package-content routing helpers for skill integration."""

from collections.abc import Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from apm_cli.models.apm_package import PackageContentType


def get_effective_type(package_info) -> "PackageContentType":
    """Return the effective content type based on package structure."""
    from apm_cli.models.apm_package import PackageContentType, PackageType

    if package_info.package_type in (
        PackageType.CLAUDE_SKILL,
        PackageType.HYBRID,
        PackageType.SKILL_BUNDLE,
        PackageType.MARKETPLACE_PLUGIN,
    ):
        return PackageContentType.SKILL
    return PackageContentType.INSTRUCTIONS


def should_install_skill(
    package_info,
    *,
    resolve_effective_type: Callable = get_effective_type,
) -> bool:
    """Return whether the package should be installed as a native skill."""
    from apm_cli.models.apm_package import PackageContentType

    return resolve_effective_type(package_info) in (
        PackageContentType.SKILL,
        PackageContentType.HYBRID,
    )


def should_compile_instructions(
    package_info,
    *,
    resolve_effective_type: Callable = get_effective_type,
) -> bool:
    """Return whether package instructions should be included in compiled output."""
    from apm_cli.models.apm_package import PackageContentType

    return resolve_effective_type(package_info) in (
        PackageContentType.INSTRUCTIONS,
        PackageContentType.HYBRID,
    )


SHADOWED_DECLARED_SKILL = "root skills/ takes precedence on install; pack publishes .apm/skills"


def _deployed_skill_names(deployed_files) -> set[str]:
    """Skill folder names this integration recorded writing (``.../skills/<name>/...``)."""
    names: set[str] = set()
    for value in deployed_files or ():
        parts = str(value).replace("\\", "/").rstrip("/").split("/")
        names.update(parts[i + 1] for i, part in enumerate(parts[:-1]) if part == "skills")
    return names


def shadowed_declared_skills(package_info, deployed_files) -> list[str]:
    """Declared ``.apm/skills`` skills a dependency's root ``skills/`` set keeps out (#5990).

    Install keeps the root ``skills/`` set 0.40.1 deployed while pack publishes
    ``.apm/skills``. A name in both trees deploys the root copy, so only a name
    the root set lacks is returned, whatever form root ``skills/`` takes. A
    linked declared folder, or one without a regular ``SKILL.md``, is no skill. Only
    when *deployed_files* (this integration's writes) hold a root set skill did the
    root set deploy; otherwise nothing is kept out by it and nothing is named.
    """
    from pathlib import Path

    from apm_cli.integration.skill_discovery import walks_package
    from apm_cli.integration.skill_integrator import SkillIntegrator
    from apm_cli.models.apm_package import PackageType

    install_path = getattr(package_info, "install_path", None)
    if install_path is None or package_info.package_type is not PackageType.SKILL_BUNDLE:
        return []
    root = Path(install_path)
    bundle, declared = root / "skills", root / ".apm" / "skills"
    try:
        if (
            walks_package(root)
            or declared.is_symlink()
            or not declared.is_dir()
            or SkillIntegrator._skill_source_dir(root) != bundle
        ):
            return []
        deployed = SkillIntegrator._skill_names_in_directory(bundle)
        if not deployed & _deployed_skill_names(deployed_files):
            return []
        return sorted(
            child.name
            for child in declared.iterdir()
            if child.name not in deployed
            and child.is_dir()
            and not child.is_symlink()
            and (child / "SKILL.md").is_file()
            and not (child / "SKILL.md").is_symlink()
        )
    except OSError:  # A diagnostic never fails the install (I7).
        return []


def report_shadowed_declared_skills(
    package_info, diagnostics, *, package: str, deployed_files
) -> None:
    """Name, once per package, each declared skill the deployed root ``skills/`` set keeps out."""
    if diagnostics is None:
        return
    from apm_cli.utils.diagnostics import printable_ascii_text

    for skill in shadowed_declared_skills(package_info, deployed_files):
        diagnostics.warn_once(
            f"{printable_ascii_text(skill)}: {SHADOWED_DECLARED_SKILL}",
            package=package,
            key=f"shadowed-declared-skill:{skill}",
        )
