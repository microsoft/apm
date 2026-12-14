"""Resolve ``--skill`` selectors the way ``npx skills add`` matches them (#5990).

A selector names a skill by its folder name, its path in the package, or the
``name`` in its SKILL.md frontmatter. A frontmatter name matches without regard
to ASCII case, as npx does; a non-ASCII name matches only exactly, and folder
names and paths always match exactly. Deployment and the lockfile select by
folder name, so a frontmatter name is translated to its folder here, once,
against the package's discovered skills (``skill_discovery``). Internal
skills (``metadata.internal``) are selectable only by naming them.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from apm_cli.integration.skill_bundle_routes import promoted_skill_name
from apm_cli.integration.skill_discovery import (
    DiscoveredSkill,
    SkillDiscoveryError,
    discover_skills,
)


def _name_key(name: str) -> str:
    """How a frontmatter name is matched: ASCII case-folded, anything else exact."""
    return name.lower() if name.isascii() and name.isprintable() else name


@dataclass(frozen=True)
class SkillSelectorIndex:
    """Folder names, paths and frontmatter names a package's skills answer to."""

    folders: frozenset[str]
    subpaths: frozenset[str]
    shared_folders: dict[str, tuple[str, ...]]
    by_frontmatter: dict[str, tuple[DiscoveredSkill, ...]]
    by_key: dict[str, tuple[DiscoveredSkill, ...]]
    by_folder: dict[str, tuple[DiscoveredSkill, ...]]
    #: ``{folder name: subpath}`` of the skills a ``skills/`` repository installs
    #: without ``--skill``; such a folder name picks that skill over a copy that
    #: deploys under the same name.
    default_folders: dict[str, str] = field(default_factory=dict)

    def match(self, selector: str) -> tuple[DiscoveredSkill, ...]:
        """The skills a selector names by frontmatter name; none when it is a folder or path."""
        if selector in self.folders or selector in self.subpaths:
            return ()
        return self.by_key.get(_name_key(selector), ())

    def offered_aliases(self, selectors: Iterable[str], offered: frozenset[str]) -> frozenset[str]:
        """The selectors that name exactly one skill in *offered* by its frontmatter name."""
        return frozenset(
            selector
            for selector in selectors
            if len(skills := self.match(selector)) == 1
            and {skills[0].folder_name, skills[0].subpath} & offered
        )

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
            default = self.default_folders.get(selector)
            if default is not None:
                # Same-name copies lose to the default skill; other skills still compete.
                from apm_cli.integration.skill_discovery import _mutant

                key = selector.lower() if _mutant("t5-self") else promoted_skill_name(selector).lower()
                others = [
                    s.subpath
                    for s in self._named(selector)
                    if (_mutant("t5-self") or s.subpath != default) and s.name.lower() != key
                ]
                if others:
                    found[selector] = (default, *dict.fromkeys(others))
            elif shared := self._shared(selector):
                found[selector] = shared
            elif len(skills := self._named(selector)) > 1:
                found[selector] = tuple(skill.subpath for skill in skills)
        return found

    def _shared(self, selector: str) -> tuple[str, ...]:
        """The paths of a same-name group *selector* names by folder, in any ASCII case."""
        if selector in self.shared_folders:
            return self.shared_folders[selector]
        from apm_cli.integration.skill_discovery import _mutant

        if _mutant("t4-case"):
            return ()
        key = selector.lower()
        return next((v for k, v in self.shared_folders.items() if k.lower() == key), ())

    def _named(self, selector: str) -> tuple[DiscoveredSkill, ...]:
        """Every skill a selector names: by its exact folder or by its frontmatter name.

        A folder of one skill that case-folds to another's frontmatter name names
        both, so it is ambiguous rather than a silent pick.
        """
        named = (*self.by_folder.get(selector, ()), *self.by_key.get(_name_key(selector), ()))
        return tuple({skill.subpath: skill for skill in named}.values())

    def resolve(self, selector: str) -> str:
        """The token a selector deploys by: a frontmatter name becomes its skill's folder
        (its path when the folder is shared); folders, paths and unknowns pass through."""
        skills = self.match(selector)
        if len(skills) != 1:
            return selector
        skill = skills[0]
        return skill.subpath if skill.folder_name in self.shared_folders else skill.folder_name


def _apm_layout_skills(root: Path) -> tuple[DiscoveredSkill, ...]:
    """The skills an APM-layout package deploys, from its own routes, with frontmatter names."""
    from apm_cli.integration.skill_discovery import DEFAULT_LIMITS, read_frontmatter_prefix
    from apm_cli.integration.skill_integrator import SkillIntegrator
    from apm_cli.utils.paths import portable_relpath
    from apm_cli.utils.yaml_io import loads_frontmatter

    found = []
    for name, folder in sorted(SkillIntegrator.skill_source_paths(root).items()):
        try:
            block = read_frontmatter_prefix(
                folder / "SKILL.md", DEFAULT_LIMITS.max_frontmatter_bytes
            )
            metadata = loads_frontmatter(block).metadata if block else {}
        except Exception:  # an unreadable SKILL.md answers only to its folder name
            metadata = {}
        title = metadata.get("name") if isinstance(metadata, dict) else None
        found.append(
            DiscoveredSkill(
                name,
                folder.name,
                title if isinstance(title, str) else None,
                portable_relpath(folder, root),
                "",
                "replay",
            )
        )
    return tuple(found)


def selector_index(package_root: Path) -> SkillSelectorIndex | None:
    """Index *package_root*'s skills, or ``None`` when it cannot be read.

    A package with its own layout (``apm.yml``) answers through the routes its
    deployment takes; a skills repository through the npx discovery walk.
    """
    from apm_cli.integration.skill_discovery import (
        SkillDiscovery,
        default_skill_folders,
        walks_package,
    )

    root = Path(package_root)
    try:
        walked = walks_package(root)
        found = discover_skills(root) if walked else SkillDiscovery(skills=_apm_layout_skills(root))
        default = default_skill_folders(root, found) if walked else {}
    except (OSError, SkillDiscoveryError):
        return None
    members = tuple(skill for group in found.conflicts for skill in group)
    skills = (*found.skills, *found.internal, *members)
    by_frontmatter: dict[str, list[DiscoveredSkill]] = {}
    by_key: dict[str, list[DiscoveredSkill]] = {}
    for skill in skills:
        if skill.frontmatter_name:
            by_key.setdefault(_name_key(skill.frontmatter_name), []).append(skill)
        if skill.frontmatter_name and skill.frontmatter_name != skill.folder_name:
            by_frontmatter.setdefault(skill.frontmatter_name, []).append(skill)
    return SkillSelectorIndex(
        folders=frozenset(skill.folder_name for skill in (*found.skills, *found.internal))
        | frozenset(default),
        subpaths=frozenset(skill.subpath for skill in skills if skill.subpath != "."),
        shared_folders={
            group[0].folder_name: tuple(skill.subpath for skill in group)
            for group in found.conflicts
        },
        by_frontmatter={name: tuple(group) for name, group in by_frontmatter.items()},
        by_key={key: tuple(group) for key, group in by_key.items()},
        by_folder={
            name: tuple(s for s in (*found.skills, *found.internal) if s.folder_name == name)
            for name in {s.folder_name for s in (*found.skills, *found.internal)}
        },
        default_folders=default,
    )


class SelectorFolders(dict):
    """``frontmatter name -> folder or path``, looked up the way the index matches a
    selector: folders and paths pass through, names match by ``_name_key``."""

    def __init__(self, entries: dict[str, str], exact: frozenset[str]) -> None:
        super().__init__(entries)
        self._exact = exact

    def _key(self, token: object) -> str | None:
        token = str(token)
        return None if token in self._exact else _name_key(token)

    def __contains__(self, token: object) -> bool:
        key = self._key(token)
        return key is not None and dict.__contains__(self, key)

    def __getitem__(self, token: object) -> str:
        if token not in self:
            raise KeyError(token)
        return dict.__getitem__(self, self._key(token))

    def get(self, token: object, default: object = None) -> object:
        key = self._key(token)
        return dict.get(self, key, default) if key is not None else default


def selector_folders(package_root: Path) -> SelectorFolders:
    """The folder (or path) each frontmatter name that picks exactly one skill deploys by."""
    index = selector_index(package_root)
    if index is None:
        return SelectorFolders({}, frozenset())
    entries = {}
    for key, skills in index.by_key.items():
        if len(skills) == 1:
            skill = skills[0]
            shared = skill.folder_name in index.shared_folders
            entries[key] = skill.subpath if shared else skill.folder_name
    return SelectorFolders(entries, index.folders | index.subpaths)
