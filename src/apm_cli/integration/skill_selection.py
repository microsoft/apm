"""Resolve ``--skill`` selectors the way ``npx skills add`` matches them (#5990).

A selector names a skill by its folder name, its path in the package, or the
``name`` in its SKILL.md frontmatter. Deployment and the lockfile select by
folder name, so a frontmatter name is translated to its folder here, once,
against the package's discovered skills (``skill_discovery``). Internal
skills (``metadata.internal``) are selectable only by naming them.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from apm_cli.integration.skill_discovery import (
    DiscoveredSkill,
    SkillDiscoveryError,
    discover_skills,
)


@dataclass(frozen=True)
class SkillSelectorIndex:
    """Folder names and frontmatter names a package's skills answer to."""

    folders: frozenset[str]
    by_frontmatter: dict[str, tuple[DiscoveredSkill, ...]]
    by_subpath: dict[str, DiscoveredSkill]

    @property
    def names(self) -> frozenset[str]:
        """Every selectable name: folders and unambiguous frontmatter names."""
        unique = {name for name, skills in self.by_frontmatter.items() if len(skills) == 1}
        return self.folders | unique | frozenset(self.by_subpath)

    def ambiguous(self, selectors: Iterable[str]) -> dict[str, tuple[str, ...]]:
        """Selectors that name more than one skill, with those skills' subpaths."""
        return {
            selector: tuple(skill.subpath for skill in self.by_frontmatter[selector])
            for selector in selectors
            if selector not in self.folders
            and selector not in self.by_subpath
            and len(self.by_frontmatter.get(selector, ())) > 1
        }

    def resolve(self, selector: str) -> str:
        """The folder a selector names; unknown or ambiguous selectors pass through."""
        if selector in self.folders:
            return selector
        if selector in self.by_subpath:
            return self.by_subpath[selector].folder_name
        skills = self.by_frontmatter.get(selector, ())
        return skills[0].folder_name if len(skills) == 1 else selector


def selector_index(package_root: Path) -> SkillSelectorIndex | None:
    """Index *package_root*'s skills, or ``None`` when it cannot be read."""
    try:
        found = discover_skills(Path(package_root))
    except (OSError, SkillDiscoveryError):
        return None
    skills = (*found.skills, *found.internal, *(s for group in found.conflicts for s in group))
    by_frontmatter: dict[str, list[DiscoveredSkill]] = {}
    for skill in skills:
        if skill.frontmatter_name and skill.frontmatter_name != skill.folder_name:
            by_frontmatter.setdefault(skill.frontmatter_name, []).append(skill)
    return SkillSelectorIndex(
        folders=frozenset(skill.folder_name for skill in skills),
        by_frontmatter={name: tuple(group) for name, group in by_frontmatter.items()},
        by_subpath={skill.subpath: skill for skill in skills if skill.subpath != "."},
    )


def resolve_skill_selectors(
    package_root: Path | None, selectors: Iterable[str] | None
) -> tuple[str, ...] | None:
    """Translate frontmatter-name selectors to folder names for one package."""
    if selectors is None:
        return None
    values = tuple(selectors)
    if package_root is None or not values:
        return values
    index = selector_index(package_root)
    if index is None:
        return values
    return tuple(dict.fromkeys(index.resolve(str(value)) for value in values))
