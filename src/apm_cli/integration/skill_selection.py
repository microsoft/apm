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
    """Folder names, paths and frontmatter names a package's skills answer to."""

    folders: frozenset[str]
    subpaths: frozenset[str]
    shared_folders: dict[str, tuple[str, ...]]
    by_frontmatter: dict[str, tuple[DiscoveredSkill, ...]]

    @property
    def names(self) -> frozenset[str]:
        """Every selectable name: folders, paths and unambiguous frontmatter names."""
        unique = {name for name, skills in self.by_frontmatter.items() if len(skills) == 1}
        return self.folders | self.subpaths | unique

    def ambiguous(self, selectors: Iterable[str]) -> dict[str, tuple[str, ...]]:
        """Selectors that name more than one skill, with those skills' subpaths.

        A folder name a same-container conflict shares, or a frontmatter name
        two skills share, picks no skill; only a path picks one.
        """
        found: dict[str, tuple[str, ...]] = {}
        for selector in selectors:
            if selector in self.subpaths:
                continue
            if selector in self.shared_folders:
                found[selector] = self.shared_folders[selector]
            elif selector not in self.folders and len(self.by_frontmatter.get(selector, ())) > 1:
                found[selector] = tuple(skill.subpath for skill in self.by_frontmatter[selector])
        return found

    def resolve(self, selector: str) -> str:
        """The token a selector deploys by: a frontmatter name becomes its skill's folder
        (its path when the folder is shared); folders, paths and unknowns pass through."""
        if selector in self.folders or selector in self.subpaths:
            return selector
        skills = self.by_frontmatter.get(selector, ())
        if len(skills) != 1:
            return selector
        skill = skills[0]
        return skill.subpath if skill.folder_name in self.shared_folders else skill.folder_name


def selector_index(package_root: Path) -> SkillSelectorIndex | None:
    """Index *package_root*'s skills, or ``None`` when it cannot be read."""
    try:
        found = discover_skills(Path(package_root))
    except (OSError, SkillDiscoveryError):
        return None
    members = tuple(skill for group in found.conflicts for skill in group)
    skills = (*found.skills, *found.internal, *members)
    by_frontmatter: dict[str, list[DiscoveredSkill]] = {}
    for skill in skills:
        if skill.frontmatter_name and skill.frontmatter_name != skill.folder_name:
            by_frontmatter.setdefault(skill.frontmatter_name, []).append(skill)
    return SkillSelectorIndex(
        folders=frozenset(skill.folder_name for skill in (*found.skills, *found.internal)),
        subpaths=frozenset(skill.subpath for skill in skills if skill.subpath != "."),
        shared_folders={
            group[0].folder_name: tuple(skill.subpath for skill in group)
            for group in found.conflicts
        },
        by_frontmatter={name: tuple(group) for name, group in by_frontmatter.items()},
    )


def resolve_skill_selectors(
    package_root: Path | None, selectors: Iterable[str] | None
) -> tuple[str, ...] | None:
    """Translate frontmatter-name selectors to the tokens deployment selects by."""
    if selectors is None:
        return None
    values = tuple(selectors)
    if package_root is None or not values:
        return values
    index = selector_index(package_root)
    if index is None:
        return values
    return tuple(dict.fromkeys(index.resolve(str(value)) for value in values))
