"""The one owner of where a package's skills are found (#5990).

``discover_skills`` walks a package root the way ``npx skills add`` v1.10.1
does, so ``apm install owner/repo`` finds the same skills:

1. **root** -- a valid root ``SKILL.md`` makes the package one skill; nothing
   else is searched.
2. **containers** -- the root (one level), ``skills/`` and its ``.curated``,
   ``.experimental`` and ``.system`` folders, the agent skill folders in
   ``AGENT_SKILL_CONTAINERS`` and the ``./`` paths a root ``skills.sh.json``
   declares, each walked up to three levels; a skill found at a shallower
   level shadows anything below it. Then the folders a local
   ``.claude-plugin/marketplace.json`` or ``plugin.json`` declares, one level.
3. **fallback** -- only when nothing was found: every folder up to five
   levels, hidden ones included, except ``SKIP_DIRS``.

The walk uses ``lstat`` only and never follows a directory link, stops below
a skill root, visits entries in sorted order, and refuses rather than
truncates when a limit is reached. It reads only ``SKILL.md`` frontmatter
(bounded) and the two plugin manifests and ``skills.sh.json`` (size-capped);
nothing else under a container is read, so a hook or settings file in an
agent folder is never deployed from here.

``replay_skills`` rebuilds the same record from a lockfile's ``{name:
subpath}`` map without walking, so a locked install does no rediscovery.

APM's own ``.apm/skills/`` layout is not part of this walk: an APM package's
sub-skills keep their existing route.
"""

from __future__ import annotations

import json
import os
import stat
import threading
from collections.abc import Collection, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from apm_cli.core.remediation import (
    APM_MANIFEST_MISSING,
    SKILL_ADD_TO_INSTALLED,
    SKILL_DISCOVERY_LIMIT,
    SKILL_FRONTMATTER_MISSING,
    SKILL_NAME_CONFLICT,
)

SKILL_MD = "SKILL.md"

#: Root-level containers searched before the agent folders, in npx order.
SKILLS_CONTAINERS: tuple[str, ...] = (
    "skills",
    "skills/.curated",
    "skills/.experimental",
    "skills/.system",
)

#: ``AGENT_PROJECT_SKILL_DIRS`` of npx skills v1.10.1 (71e158fd,
#: src/agents/definitions.ts:850-858), sorted, ``skills`` excluded.
AGENT_SKILL_CONTAINERS: tuple[str, ...] = (
    ".adal/skills",
    ".agents/skills",
    ".aider-desk/skills",
    ".augment/skills",
    ".autohand/skills",
    ".bob/skills",
    ".claude/skills",
    ".cline/skills",
    ".codeartsdoer/skills",
    ".codebuddy/skills",
    ".codemaker/skills",
    ".codestudio/skills",
    ".codex/skills",
    ".commandcode/skills",
    ".continue/skills",
    ".cortex/skills",
    ".crush/skills",
    ".devin/skills",
    ".factory/skills",
    ".forge/skills",
    ".github/skills",
    ".goose/skills",
    ".grok/skills",
    ".hermes/skills",
    ".iflow/skills",
    ".inferencesh/skills",
    ".jazz/skills",
    ".junie/skills",
    ".kilo/skills",
    ".kilocode/skills",
    ".kimchi/skills",
    ".kiro/skills",
    ".kode/skills",
    ".lingma/skills",
    ".mcpjam/skills",
    ".minimax/skills",
    ".moxby/skills",
    ".mux/skills",
    ".neovate/skills",
    ".ona/skills",
    ".opencode/skills",
    ".openhands/skills",
    ".pi/skills",
    ".pochi/skills",
    ".posit/assistant/skills",
    ".qoder/skills",
    ".qwen/skills",
    ".reasonix/skills",
    ".roo/skills",
    ".rovodev/skills",
    ".tabnine/agent/skills",
    ".terramind/skills",
    ".tinycloud/skills",
    ".trae/skills",
    ".vibe/skills",
    ".windsurf/skills",
    ".zcode/skills",
    ".zencoder/skills",
    "agent/skills",
    "data/skills",
)

#: Never descended into (npx v1.10.1 ``SKIP_DIRS``); hidden folders are walked.
SKIP_DIRS: frozenset[str] = frozenset({".git", "node_modules", "dist", "build", "__pycache__"})

CONTAINER_DEPTH = 3
FALLBACK_DEPTH = 5
SKILLS_SH_CONFIG = "skills.sh.json"
PLUGIN_MANIFESTS: tuple[str, ...] = (
    ".claude-plugin/marketplace.json",
    ".claude-plugin/plugin.json",
)

Tier = Literal["root", "container", "manifest", "fallback", "replay"]

#: Without ``--skill``, a repository that has a root ``SKILL.md`` or
#: ``skills/<name>/`` folders installs exactly those, as 0.40.1 did. This
#: switch decides a repository with neither: ``True`` installs every skill the
#: walk finds; ``False`` installs none and names them for ``--skill``.
INSTALL_ALL_FOUND_WITHOUT_SKILLS_FOLDER = True


@dataclass(frozen=True)
class DiscoveryLimits:
    """Bounds of one walk; reaching one refuses the package by name."""

    max_entries: int = 50_000
    max_skills: int = 1_000
    max_config_bytes: int = 64 * 1024
    max_config_paths: int = 64
    max_frontmatter_bytes: int = 64 * 1024
    max_compare_entries: int = 2_000
    max_compare_bytes: int = 8 * 1024 * 1024


DEFAULT_LIMITS = DiscoveryLimits()


class SkillDiscoveryError(ValueError):
    """The package cannot be discovered within the fixed limits."""


class SkillReplayError(ValueError):
    """A recorded skill path is missing, unsafe or no longer a skill."""


@dataclass(frozen=True)
class DiscoveredSkill:
    """One skill a package provides, as found or as recorded.

    ``name`` is the deployed folder name (``promoted_skill_name`` of
    ``folder_name``); ``subpath`` is the skill folder relative to the package
    root, POSIX, ``"."`` for a root skill; ``container`` is the walk root that
    found it (``"."`` for the root, ``""`` for the fallback and replay).
    ``frontmatter_name`` is ``None`` when not read (replay) or absent.
    """

    name: str
    folder_name: str
    frontmatter_name: str | None
    subpath: str
    container: str
    tier: Tier


@dataclass(frozen=True)
class ShadowedSkill:
    """A later copy of a skill a shallower container already provides.

    The first copy installs; this one installs only when selected by its
    exact path. ``differs`` is ``False`` only when the two trees were proven
    byte-identical within the compare budget.
    """

    kept: DiscoveredSkill
    copy: DiscoveredSkill
    differs: bool


@dataclass(frozen=True)
class SkillDiscovery:
    """Everything one walk found, in discovery order."""

    skills: tuple[DiscoveredSkill, ...]
    internal: tuple[DiscoveredSkill, ...] = ()
    conflicts: tuple[tuple[DiscoveredSkill, ...], ...] = ()
    warnings: tuple[str, ...] = ()
    shadowed: tuple[ShadowedSkill, ...] = ()
    skipped: tuple[tuple[str, str], ...] = ()
    #: What installs without ``--skill`` when it is not every found skill.
    default: tuple[DiscoveredSkill, ...] | None = None

    @property
    def is_root_skill(self) -> bool:
        return len(self.skills) == 1 and self.skills[0].tier == "root"

    @property
    def is_legacy_layout(self) -> bool:
        """Whether the set is what the pre-#5990 lookup finds: a root skill or ``skills/<name>``."""
        return all(skill.subpath == "." or _is_legacy_child(skill.subpath) for skill in self.skills)

    def subpaths(self) -> dict[str, str]:
        """``{deployed name: subpath}``, the map ``replay_skills`` accepts."""
        return {skill.name: skill.subpath for skill in self.skills}

    def by_name(self) -> dict[str, DiscoveredSkill]:
        return {skill.name: skill for skill in self.skills}

    def path_selectable(self) -> tuple[DiscoveredSkill, ...]:
        """Every skill a selection may name by its exact path."""
        return (
            *self.skills,
            *self.internal,
            *(skill for group in self.conflicts for skill in group),
            *(shadow.copy for shadow in self.shadowed),
        )

    def resolve(self, tokens: Collection[str] | None) -> tuple[DiscoveredSkill, ...]:
        """The skills a selection deploys: the default set when *tokens* is ``None``.

        An exact subpath selects any skill, including a conflict member, a
        shadowed copy or an internal one, and wins over a name match; a folder
        or deployed name selects a default-set skill first, then an
        unconflicted or internal one. At most
        one skill per deployed name is returned; internal skills never join
        the implicit set.
        """
        if tokens is None:
            return self.skills if self.default is None else self.default
        wanted = set(tokens)
        chosen: dict[str, DiscoveredSkill] = {}
        for skill in self.path_selectable():
            if _path_selected(skill.subpath, wanted):
                chosen.setdefault(skill.name.lower(), skill)
        for skill in (*(self.default or ()), *self.skills, *self.internal):
            if {skill.folder_name, skill.name} & wanted:
                chosen.setdefault(skill.name.lower(), skill)
        return tuple(chosen.values())

    def selection_ambiguities(self, tokens: Collection[str] | None) -> list[list[str]]:
        """Groups of selected paths that would deploy under one name (refused before writing)."""
        if tokens is None:
            return []
        by_name: dict[str, list[str]] = {}
        for skill in self.path_selectable():
            if _path_selected(skill.subpath, tokens):
                paths = by_name.setdefault(skill.name.lower(), [])
                if skill.subpath not in paths:
                    paths.append(skill.subpath)
        return [paths for paths in by_name.values() if len(paths) > 1]

    def selectable_names(self) -> set[str]:
        """What ``--skill`` may name beyond the implicit set's folder names.

        Only skills a selection alone can install: same-name conflict members
        and shadowed copies by exact path, skills the default set leaves out
        and internal skills by folder name or path. Implicit skills keep their
        folder names only.
        """
        names = {skill.subpath for group in self.conflicts for skill in group}
        names.update(shadow.copy.subpath for shadow in self.shadowed)
        names.update(
            name for skill in self.left_out() for name in (skill.folder_name, skill.subpath)
        )
        names.update(name for skill in self.internal for name in (skill.folder_name, skill.subpath))
        return names

    def conflict_messages(
        self, install_spec: str | None = None, tokens: Collection[str] | None = None
    ) -> list[str]:
        """One line per unresolved same-name conflict, naming every path and a runnable selection.

        A group whose member *tokens* select by path is resolved and not reported.
        With a selection, only a group the selection names is reported (#7728):
        a conflict in a skill nobody selected is not the consumer's noise, and
        removing a skill from the selection never adds a notice.
        """
        messages: list[str] = []
        if tokens is None and self.default is not None:
            return messages  # the default set is chosen before same-name handling
        resolved = self.resolve(tokens) if tokens is not None else ()
        chosen = {skill.subpath for skill in resolved}
        chosen_names = {skill.name.lower() for skill in resolved}
        for group in self.conflicts:
            if tokens is not None:
                named = any(
                    {skill.folder_name, skill.name, skill.subpath} & set(tokens) for skill in group
                )
                if not named or group[0].name.lower() in chosen_names:
                    continue  # unselected, or resolved by the selection
                if any(skill.subpath in chosen for skill in group):
                    continue  # resolved by path, or refused as ambiguous
            paths = _shown(skill.subpath for skill in group)
            hint = self.add_hint(install_spec, tokens, group[0])
            messages.append(
                f"Skill '{_shown([group[0].name])}' appears more than once in "
                f"{_shown([group[0].container])}: {paths}. None of them is installed. {hint}"
            )
        return messages

    def shared_name_messages(self, install_spec: str | None = None) -> list[str]:
        """One line per frontmatter ``name`` two installed skills share: both install by folder."""
        grouped: dict[str, list[DiscoveredSkill]] = {}
        for skill in self.resolve(None):
            if skill.frontmatter_name:
                grouped.setdefault(skill.frontmatter_name.lower(), []).append(skill)
        messages = []
        for skills in grouped.values():
            if len(skills) < 2:
                continue
            hint = _one_skill_hint(install_spec, skills[0].subpath)
            messages.append(
                f"Skills at {_shown(skill.subpath for skill in skills)} share the frontmatter "
                f"name '{_shown([skills[0].frontmatter_name or ''])}'; each installs under its "
                f"folder name. {hint}"
            )
        return messages

    def shadow_messages(
        self, install_spec: str | None = None, tokens: Collection[str] | None = None
    ) -> list[str]:
        """One line per skill whose later copies differ: the first installs, the others are named.

        With a selection, an unselected skill's differing copy is not reported
        either (#7728): the kept copy installs, so this is de-duplication, and
        shrinking the selection must not turn it into a warning.
        """
        selected = set(tokens or ()) | (
            {skill.subpath for skill in self.resolve(tokens)} if tokens is not None else set()
        )
        grouped: dict[str, list[ShadowedSkill]] = {}
        default = {skill.subpath for skill in self.default or ()}
        for shadow in self.shadowed:
            if tokens is None and self.default is not None and shadow.kept.subpath not in default:
                continue  # the default set chose another copy of this name
            if shadow.differs:
                grouped.setdefault(shadow.kept.subpath, []).append(shadow)
        messages = []
        for kept, shadows in grouped.items():
            copies = [shadow.copy.subpath for shadow in shadows]
            if selected & {kept, *copies}:
                continue
            if tokens is not None and not (
                {shadows[0].kept.folder_name, shadows[0].kept.name} & set(tokens)
            ):
                continue  # unselected: de-duplication, not a warning (#7728)
            hint = self.add_hint(install_spec, tokens, shadows[0].copy)
            shown = _shown([kept])
            messages.append(
                f"Skill '{_shown([shadows[0].kept.name])}' at {_shown(copies)} differs from "
                f"the one at {shown}; {shown} is installed. {hint}"
            )
        return messages

    def dedup_messages(
        self,
        install_spec: str | None = None,
        tokens: Collection[str] | None = None,
        *,
        suppress_step: bool = False,
    ) -> list[str]:
        """One ``[i]`` line per extra copy of a selected skill (#7728).

        Normal de-duplication is information, not a warning: an identical
        second copy installs once, and a differing copy still leaves the
        first copy installed. ``[!]`` is only for a selected skill that
        cannot be installed at all. An unselected skill's copies stay
        silent, and without a selection behaviour is unchanged. Under a
        path pin covering the skill the line prints no ``--skill`` step,
        because that step would add to the pin and be refused (#7802).
        While ``--root`` redirects writes, or an explicit ``--target``
        selects the tree, the line likewise prints no command
        (``suppress_step``): the step carries neither flag, so running it
        as printed would write a second tree.
        """
        if tokens is None:
            return []
        resolved = {skill.subpath for skill in self.resolve(tokens)}
        grouped: dict[str, list[ShadowedSkill]] = {}
        for shadow in self.shadowed:
            grouped.setdefault(shadow.kept.subpath, []).append(shadow)
        messages = []
        for kept, shadows in grouped.items():
            first = shadows[0]
            if kept not in resolved:
                continue  # unselected, or the copy itself was selected by path
            identical = [s.copy.subpath for s in shadows if not s.differs]
            differing = [s.copy.subpath for s in shadows if s.differs]
            if identical:
                messages.append(
                    f"Skill '{_shown([first.kept.name])}' at {_shown(identical)} is "
                    f"identical to the one at {_shown([kept])}; installed once."
                )
            if differing:
                # A path pin covering this skill (the kept path or any copy,
                # the shadow_messages test) leaves no runnable --skill step:
                # --skill adds to the pinned selection, so the printed command
                # would be refused (#7802). Keep the line, print no command.
                pinned = any(
                    _path_selected(path, tokens)
                    for path in (kept, *(s.copy.subpath for s in shadows))
                )
                hint = (
                    ""
                    if pinned or suppress_step
                    else " "
                    + self.add_hint(
                        install_spec, tokens, next(s for s in shadows if s.differs).copy
                    )
                )
                messages.append(
                    f"Skill '{_shown([first.kept.name])}' at {_shown(differing)} differs "
                    f"from the one at {_shown([kept])}; {_shown([kept])} is installed.{hint}"
                )
        return messages

    def left_out(self) -> tuple[DiscoveredSkill, ...]:
        """Found skills the default set leaves out, one per name; never an internal one."""
        if self.default is None:
            return ()
        taken = {skill.name.lower() for skill in self.default}
        internal = {id(skill) for skill in self.internal}
        chosen: dict[str, DiscoveredSkill] = {}
        for skill in self.path_selectable():
            if id(skill) not in internal and skill.name.lower() not in taken:
                chosen.setdefault(skill.name.lower(), skill)
        return tuple(chosen.values())

    def left_out_messages(self, install_spec: str | None = None) -> list[str]:
        """One line naming the skills that install only with ``--skill``."""
        left = self.left_out()
        if not left:
            return []
        paths = _shown(skill.subpath for skill in left)
        return [
            f"Found outside the default skill set, installed only with --skill: {paths}. "
            + self.add_hint(install_spec, None, left[0])
        ]

    def add_hint(
        self, install_spec: str | None, tokens: Collection[str] | None, skill: DiscoveredSkill
    ) -> str:
        """The command that installs *skill* and keeps every other skill the selection installs.

        ``--skill`` replaces a package's selection, so the command names each
        kept skill by its folder path, then *skill*; with nothing else
        installed it names *skill* alone. Every path is quoted by one rule.
        """
        key = skill.name.lower()
        kept = [other.subpath for other in self.resolve(tokens) if other.name.lower() != key]
        if not kept:
            return _one_skill_hint(install_spec, skill.subpath)
        selection = " ".join(f"--skill {_skill_arg(path)}" for path in (*kept, skill.subpath))
        return SKILL_ADD_TO_INSTALLED.bind(
            package=install_spec or "<package>", selection=selection
        ).sentence()


def _path_selected(subpath: str, tokens: Collection[str]) -> bool:
    """Whether *tokens* name *subpath* exactly.

    Selection tokens also carry each path's leaf (``skills/foo`` adds
    ``foo``); that leaf never selects a top-level folder of the same name.
    """
    if subpath not in tokens:
        return False
    return "/" in subpath or not any(
        "/" in token and token.rsplit("/", 1)[-1] == subpath for token in tokens
    )


def _shown(values: Iterable[str]) -> str:
    """Package-controlled names and folder paths as one printable ASCII list."""
    from apm_cli.utils.diagnostics import printable_ascii_text

    return ", ".join(printable_ascii_text(value) for value in values)


def _skill_arg(path: str) -> str:
    """One ``--skill`` argument for a printed command: shell-quoted, then printable ASCII."""
    import shlex

    from apm_cli.utils.diagnostics import printable_ascii_text

    return printable_ascii_text(shlex.quote(path))


def _one_skill_hint(install_spec: str | None, path: str) -> str:
    """The command that installs the one skill at *path*."""
    return SKILL_NAME_CONFLICT.bind(
        package=install_spec or "<package>", path=_skill_arg(path)
    ).sentence()


@dataclass
class _RootEntry:
    """What one install knows about a package root: its recorded and walked skills."""

    recorded: dict[str, str] | None = None
    strict: bool = False
    dependency: str | None = None  # named in the remedy of a refused replay
    walked: tuple[tuple, SkillDiscovery] | None = None


#: The one per-install store of package roots (#5990), keyed by
#: :func:`_root_key`. The lockfile phase registers the skill folders a lock
#: records (``lock_package_roots``) so detection and validation read them
#: instead of walking; inside a discovery run each walk is kept, against the
#: root's identity, so a package is walked at most once.
_STORE: dict[str, _RootEntry] = {}
_STORE_LOCK = threading.Lock()
_RUN_DEPTH = 0


def _has_recorded() -> bool:
    with _STORE_LOCK:
        return any(entry.recorded is not None for entry in _STORE.values())


def _root_key(root: Path) -> str:
    return os.path.normcase(os.path.realpath(root))


def _identity(root: Path) -> tuple | None:
    """The root's identity: a package swapped in at the same path is a new walk."""
    try:
        info = os.stat(root)
    except OSError:
        return None
    return (info.st_dev, info.st_ino, info.st_mtime_ns)


def begin_discovery_run() -> None:
    """Start keeping walks: each package root is walked once until the run ends.

    The install lifecycle lock opens a run for as long as it is held, so
    detection, validation, routing and the deploy plan share one walk.
    """
    global _RUN_DEPTH
    with _STORE_LOCK:
        _RUN_DEPTH += 1


def end_discovery_run() -> None:
    """End the run ``begin_discovery_run`` started; the last end forgets every root."""
    global _RUN_DEPTH
    with _STORE_LOCK:
        _RUN_DEPTH = max(0, _RUN_DEPTH - 1)
        if _RUN_DEPTH == 0:
            _STORE.clear()  # walks and recorded folders never outlive the operation


@contextmanager
def discovery_run() -> Iterator[None]:
    """Walk each package root at most once while the block runs."""
    begin_discovery_run()
    try:
        yield
    finally:
        end_discovery_run()


def lock_package_roots(
    entries: Mapping[Path, Mapping[str, str]],
    *,
    strict: bool,
    dependencies: Mapping[Path, str] | None = None,
) -> None:
    """Replace the packages whose skills this install replays from the lock.

    ``strict`` refuses a recorded folder that is missing; *dependencies*
    names each root's dependency in that refusal's remedy.
    """
    with _STORE_LOCK:
        for key in list(_STORE):
            _STORE[key].recorded = None
            if _STORE[key].walked is None:
                del _STORE[key]
        for root, recorded in entries.items():
            if recorded is not None:  # {} registers the legacy lookup's set
                entry = _STORE.setdefault(_root_key(root), _RootEntry())
                entry.recorded, entry.strict = dict(recorded), strict
                entry.dependency = (dependencies or {}).get(root)


def alias_package_root(staged: Path, root: Path) -> None:
    """Let a staged copy of a locked package read its recorded folders too."""
    if not _has_recorded():
        return  # nothing recorded: no path to resolve
    with _STORE_LOCK:
        source = _STORE.get(_root_key(root))
        if source is not None and source.recorded is not None:
            entry = _STORE.setdefault(_root_key(staged), _RootEntry())
            entry.recorded, entry.strict = source.recorded, source.strict
            entry.dependency = source.dependency


def forget_walk(path: Path | None = None) -> None:
    """Drop kept walks at or under *path* (every walk when ``None``).

    Every writer into an install path calls this before the tree changes, so a
    walk never outlives the bytes it read, whatever the write keeps of the
    root's identity.
    """
    if not _STORE:
        return  # nothing kept: no path to resolve
    key = _root_key(path) if path is not None else None
    with _STORE_LOCK:
        for root, entry in _STORE.items():
            if key is None or root == key or root.startswith(key.rstrip(os.sep) + os.sep):
                entry.walked = None


def unlock_package_root(root: Path) -> None:
    """Forget a package whose resolution moved: its skills are found again."""
    if not _has_recorded():
        return  # nothing recorded: no path to resolve
    with _STORE_LOCK:
        _STORE.pop(_root_key(root), None)


def locked_package_root(root: Path) -> tuple[dict[str, str], bool] | None:
    """The recorded ``{name: subpath}`` map and strictness of a locked root, if any."""
    if not _has_recorded():
        return None  # nothing recorded: no path to resolve
    with _STORE_LOCK:
        entry = _STORE.get(_root_key(root))
        if entry is None or entry.recorded is None:
            return None
        return dict(entry.recorded), entry.strict


def _locked_dependency(root: Path) -> str | None:
    with _STORE_LOCK:
        entry = _STORE.get(_root_key(root))
        return entry.dependency if entry is not None else None


def discover_skills(root: Path, *, limits: DiscoveryLimits = DEFAULT_LIMITS) -> SkillDiscovery:
    """Find the skills under *root* in the fixed npx v1.10.1 order."""
    keep = limits == DEFAULT_LIMITS
    identity = _identity(Path(root)) if keep else None
    with _STORE_LOCK:
        entry = _STORE.get(_root_key(root)) if identity is not None else None
        if entry is not None and entry.walked is not None and entry.walked[0] == identity:
            return entry.walked[1]
        keep = keep and identity is not None and _RUN_DEPTH > 0
    found = _Walk(Path(root), limits).run()
    if keep:
        with _STORE_LOCK:
            if _RUN_DEPTH > 0:
                _STORE.setdefault(_root_key(root), _RootEntry()).walked = (identity, found)
    return found


def replay_skills(root: Path, recorded: Mapping[str, str]) -> SkillDiscovery:
    """Rebuild a discovery from recorded ``{name: subpath}`` without walking.

    The map is checked by :func:`check_recorded_skill_paths` first. Each entry
    then costs one ``lstat`` per path component and one of ``SKILL.md``; no
    directory is listed and no frontmatter is read.
    """
    base = Path(root)
    return SkillDiscovery(
        skills=tuple(
            _replayed(base, name, subpath)
            for name, subpath in check_recorded_skill_paths(recorded).items()
        )
    )


def _replayed(base: Path, name: str, subpath: str) -> DiscoveredSkill:
    """One recorded skill, refused unless every segment is a real directory holding SKILL.md."""
    parts = tuple(subpath.split("/"))
    folder = base.joinpath(*parts)
    if not all(_is_real_dir(base.joinpath(*parts[:i])) for i in range(1, len(parts) + 1)):
        raise SkillReplayError(
            f"Recorded skill folder {subpath!r} for {name!r} is missing or a link."
        )
    if not _is_regular_file(folder / SKILL_MD):
        raise SkillReplayError(f"Recorded skill folder {subpath!r} for {name!r} has no SKILL.md.")
    return DiscoveredSkill(name, parts[-1], None, subpath, "", "replay")


def skill_paths_to_record(
    root: Path, discovery: SkillDiscovery, tokens: Collection[str] | None = None
) -> dict[str, str]:
    """The ``skill_paths`` a lock row records for *discovery*: empty for the legacy set.

    The record holds exactly the skills the selection deploys. A set the
    legacy lookup replays (all of it without *tokens*, any part of it with
    them) records nothing, so a lock an earlier APM can install stays free
    of the field.
    """
    found = {skill.name: skill.subpath for skill in discovery.resolve(tokens or None)}
    legacy = legacy_subpaths(root)
    if not found or found == legacy or (tokens and found.items() <= legacy.items()):
        return {}  # nothing selected is refused before any write; nothing to record
    try:
        return check_recorded_skill_paths(found)
    except SkillReplayError as exc:
        raise SkillDiscoveryError(
            f"{exc} A lockfile cannot record it; rename the folder or select "
            "other skills with --skill."
        ) from exc


#: Deepest recorded skill folder: a container up to the fallback depth plus
#: the container walk below it.
MAX_RECORDED_DEPTH = FALLBACK_DEPTH + CONTAINER_DEPTH

_WINDOWS_RESERVED: frozenset[str] = frozenset(
    {"con", "prn", "aux", "nul"}
    | {f"com{i}" for i in range(1, 10)}
    | {f"lpt{i}" for i in range(1, 10)}
)


def recorded_path_parts(subpath: object) -> tuple[str, ...] | None:
    """The segments of a recorded skill folder, or ``None`` outside the grammar.

    A recorded folder is a relative POSIX path of 1 to ``MAX_RECORDED_DEPTH``
    printable-ASCII segments, none of them empty, ``.``, ``..``, ending in a
    dot or space, or a Windows device name; no backslash and no ``:``.
    """
    if not isinstance(subpath, str) or not subpath:
        return None
    if "\\" in subpath or ":" in subpath or any(not " " <= ch <= "~" for ch in subpath):
        return None
    parts = tuple(subpath.split("/"))
    if len(parts) > MAX_RECORDED_DEPTH:
        return None
    for part in parts:
        if part in ("", ".", "..") or part.endswith((" ", ".")):
            return None
        if part.split(".", 1)[0].lower() in _WINDOWS_RESERVED:
            return None
    return parts


def check_recorded_skill_paths(recorded: object) -> dict[str, str]:
    """Validate a recorded ``{name: subpath}`` map without touching the disk.

    Each subpath must fit :func:`recorded_path_parts`, and each name must be
    the promoted name of its folder, so a lock edit cannot deploy one skill's
    folder under another skill's name. Returns the map sorted by name.

    Raises:
        SkillReplayError: The map, a name or a subpath is invalid.
    """
    from apm_cli.integration.skill_bundle_routes import promoted_skill_name

    if not isinstance(recorded, Mapping) or not recorded:
        raise SkillReplayError("Recorded skill paths must map each skill name to its folder.")
    if not all(isinstance(name, str) for name in recorded):
        raise SkillReplayError("Recorded skill names must be strings.")
    checked: dict[str, str] = {}
    for name in sorted(recorded):
        subpath = recorded[name]
        parts = recorded_path_parts(subpath)
        if parts is None:
            raise SkillReplayError(
                f"Recorded skill path {subpath!r} for {name!r} is not a safe relative path."
            )
        if promoted_skill_name(parts[-1]) != name:
            raise SkillReplayError(
                f"Recorded skill {name!r} does not match its folder {subpath!r}."
            )
        checked[name] = subpath
    return checked


def legacy_subpaths(root: Path) -> dict[str, str]:
    """``{deployed name: subpath}`` the pre-#5990 lookup deploys.

    A root ``SKILL.md`` is the one skill; otherwise every
    ``skills/<name>/SKILL.md``, whatever its frontmatter. A lockfile records
    discovered subpaths only when they differ from this map.
    """
    from apm_cli.integration.skill_bundle_routes import promoted_skill_name

    base = Path(root)
    if (base / SKILL_MD).is_file():
        return {promoted_skill_name(base.name): "."}
    skills = base / "skills"
    if not skills.is_dir():
        return {}
    return {
        promoted_skill_name(child.name): f"skills/{child.name}"
        for child in sorted(skills.iterdir())
        if child.is_dir() and (child / SKILL_MD).is_file()
    }


def package_skills(root: Path, package_info: Any = None) -> SkillDiscovery:
    """The skills a walked package deploys in this run (#5990).

    A lock row fixes the set: its recorded ``skill_paths`` are replayed, and
    a row without them replays the legacy lookup, so a locked package never
    widens. Otherwise the package is walked (once per discovery run).
    """
    locked = getattr(package_info, "locked_skill_paths", None)
    if not isinstance(locked, Mapping):
        locked = None  # only a recorded map (or {} for the legacy set) fixes the skills
    registered = locked_package_root(root) if locked is None else None
    if registered is not None:
        locked = registered[0]
        if package_info is not None:
            package_info.locked_skill_paths = dict(locked)
    if locked is None:
        return _with_default(root, discover_skills(root))
    try:
        if locked:
            return replay_skills(root, locked)
        base = Path(root)  # {}: the pre-#5990 set, never through a link
        legacy = legacy_subpaths(root).items()
        return SkillDiscovery(skills=tuple(_replayed(base, name, sub) for name, sub in legacy))
    except SkillReplayError as exc:
        raise _with_update_remedy(exc, root) from exc


def _with_default(root: Path, found: SkillDiscovery) -> SkillDiscovery:
    """*found* with the set that installs without ``--skill`` (0.40.3 rollback of #5990 item 4).

    A repository with ``skills/<name>/`` folders installs exactly the ones
    the walk found there, chosen before same-name handling, so a nested or
    agent-folder copy never adds to or replaces them. As in 0.40.1, a
    ``skills/<name>/`` skill marked internal installs too: this default
    reads no frontmatter. Other repositories follow
    :data:`INSTALL_ALL_FOUND_WITHOUT_SKILLS_FOLDER`.
    """
    from dataclasses import replace

    walked = {skill.subpath: skill for skill in found.path_selectable()}
    legacy = set(legacy_subpaths(Path(root)).values())
    default = tuple(walked[subpath] for subpath in sorted(legacy) if subpath in walked)
    if default:
        return replace(found, default=default)
    return found if INSTALL_ALL_FOUND_WITHOUT_SKILLS_FOLDER else replace(found, default=())


def default_skill_folders(root: Path, found: SkillDiscovery) -> dict[str, str]:
    """``{folder name: subpath}`` of the default set when it is not every found skill.

    Folders that differ only in case stay out: such a name never picks one silently.
    """
    chosen = _with_default(root, found).default or ()
    children = [
        s.folder_name.lower() for s in found.path_selectable() if _is_legacy_child(s.subpath)
    ]
    return {
        skill.folder_name: skill.subpath
        for skill in chosen
        if children.count(skill.folder_name.lower()) <= 1
    }


def _with_update_remedy(exc: SkillReplayError, root: Path) -> SkillReplayError:
    from apm_cli.core.remediation import SKILL_PATHS_REFRESH

    dependency = _locked_dependency(root) or "this package"
    return SkillReplayError(
        f"{exc} Nothing was written for {dependency}. {SKILL_PATHS_REFRESH.sentence()}"
    )


def walks_package(root: Path) -> bool:
    """Whether this walk, not APM's own layout, decides a skill bundle's skills.

    A package with an ``apm.yml`` or an ``.apm/`` folder keeps APM's layout
    (``skills/<name>/`` and ``.apm/skills/``), so committed copies under
    ``.github/skills/`` or ``.agents/skills/`` never become package content, and
    an APM package whose manifest is missing is still not a skill repository;
    a root ``SKILL.md`` is one native skill.
    """
    from apm_cli.core.scope import manifest_file

    return (
        not manifest_file(root).exists()
        and not os.path.lexists(root / ".apm")  # any entry, a link included: no walk
        and not (root / SKILL_MD).exists()
    )


def finds_skills(root: Path) -> bool:
    """Whether the walk finds at least one skill or a same-name conflict to report.

    A package whose lock records its skill folders has skills without a walk.
    """
    registered = locked_package_root(root)
    if registered is not None:  # a locked root replays its recorded (or legacy) set
        return bool(registered[0] or legacy_subpaths(root))
    if not walks_package(Path(root)):
        return False
    found = discover_skills(root)
    return bool(found.skills or found.conflicts or found.internal)


def walks_bundle(package_info: object) -> bool:
    """Whether a materialized package is a skill bundle this owner decides."""
    from apm_cli.models.apm_package import PackageType

    path = getattr(package_info, "install_path", None)
    return (
        path is not None
        and getattr(package_info, "package_type", None) is PackageType.SKILL_BUNDLE
        and walks_package(Path(path))
    )


def resolved_skill_paths(
    root: Path, skill_subset: Collection[str] | None, package_info: Any = None
) -> dict[str, Path]:
    """``{folder name: skill folder}`` a skill selection deploys from *root*."""
    from apm_cli.models.dependency.subsets import skill_subset_filter_tokens

    tokens = skill_subset_filter_tokens(skill_subset)
    return {
        skill.folder_name: Path(root) / skill.subpath
        for skill in package_skills(Path(root), package_info).resolve(tokens)
    }


def selection_ambiguities(
    root: Path, skill_subset: Collection[str] | None, package_info: Any = None
) -> list[list[str]]:
    """Groups of selected skill paths that would deploy under one name; never deployable."""
    from apm_cli.models.dependency.subsets import skill_subset_filter_tokens

    tokens = skill_subset_filter_tokens(skill_subset)
    return package_skills(Path(root), package_info).selection_ambiguities(tokens)


def report_skill_discovery(
    package_info: object,
    skill_subset: Collection[str] | None,
    diagnostics: object,
    *,
    package: str,
    install_spec: str | None = None,
    suppress_step: bool = False,
) -> bool:
    """Put discovery warnings in the install summary; refuse when conflicts leave nothing.

    Returns ``False`` after recording an error when same-name conflicts are
    the reason the selection deploys no skill, so the install fails before
    writing anything.
    """
    from apm_cli.models.dependency.subsets import skill_subset_filter_tokens

    if diagnostics is None or not walks_bundle(package_info):
        return True
    found = package_skills(Path(package_info.install_path), package_info)  # type: ignore[attr-defined]
    tokens = skill_subset_filter_tokens(skill_subset)
    for message in found.warnings:
        diagnostics.warn(message, package=package)
    for message in found.conflict_messages(install_spec, tokens):
        diagnostics.warn_grouped_detail(  # type: ignore[attr-defined]
            f"skill-conflicts:{package}", message, _conflicts_summary, package=package
        )
    for message in (
        *found.shadow_messages(install_spec, tokens),
        *(found.shared_name_messages(install_spec) if tokens is None else ()),
    ):
        diagnostics.warn(message, package=package)
    for message in found.left_out_messages(install_spec) if tokens is None else ():
        diagnostics.info(message, package=package)
    for message in found.dedup_messages(install_spec, tokens, suppress_step=suppress_step):
        diagnostics.info(message, package=package)
    refusal = _selection_refusal(found, tokens, install_spec)
    if refusal is not None:
        diagnostics.error(refusal, package=package)
        return False
    return True


def _conflicts_summary(messages: list[str]) -> tuple[str, str]:
    """One line for a package's same-name skill conflicts (#7075): a single conflict keeps
    its full line and remedy; several are counted, each named under ``--verbose``."""
    if len(messages) == 1:
        return messages[0], ""
    return (
        f"{len(messages)} skill names: each appears more than once in this package, so "
        "none of those skills is installed. Run with --verbose to see each one and the "
        "--skill selection that installs it.",
        # The warning renderer prefixes the first detail line; the rest carry their own.
        "\n    +- ".join(messages),
    )


def _selection_refusal(
    found: SkillDiscovery, tokens: Collection[str] | None, install_spec: str | None
) -> str | None:
    """Why the selection must not install, before any write; ``None`` when it may."""
    spec = install_spec or "<package>"
    for paths in found.selection_ambiguities(tokens):
        hint = _one_skill_hint(spec, paths[0])
        return f"--skill selects more than one skill that installs under one name: {_shown(paths)}. {hint}"
    if found.resolve(tokens):
        return None
    if tokens is None and found.default == () and found.left_out():
        return "No skill installed without --skill. " + found.left_out_messages(install_spec)[0]
    if found.conflicts:
        return (
            "No skill installed: every skill this package provides shares its name with "
            "another one. " + found.conflict_messages(install_spec)[0]
        )
    if found.internal:
        hint = _one_skill_hint(spec, found.internal[0].subpath)
        return f"No skill installed: every skill this package provides is internal. {hint}"
    return None


def no_skills_reason(root: Path, package: str) -> str | None:
    """Why a package without apm.yml yields no skill, naming what was skipped; else ``None``.

    A package :func:`walks_package` refuses keeps APM's layout, so the
    message says so and names the path install. Otherwise each SKILL.md the walk skipped is named with its
    reason (the first ten, then a count), followed by the remedy.
    """
    from apm_cli.core.scope import manifest_file
    from apm_cli.utils.diagnostics import printable_ascii_text

    base = Path(root)
    label = printable_ascii_text(package)
    if manifest_file(base).exists() or (base / SKILL_MD).exists():
        return None
    if not walks_package(base):
        return (
            label + " has an .apm/ entry and no apm.yml, so it keeps APM's layout "
            "(skills/<name>/ and .apm/skills/) and isn't searched npx-style. "
            + APM_MANIFEST_MISSING.bind(package=label).sentence()
        )
    found = discover_skills(base)
    if found.skills or found.conflicts or found.internal or not found.skipped:
        return None
    named = [
        f"{printable_ascii_text(subpath)}/SKILL.md ({printable_ascii_text(reason)})"
        for subpath, reason in found.skipped[:10]
    ]
    if len(found.skipped) > 10:
        named.append(f"and {len(found.skipped) - 10} more")
    return (
        f"Skipped {', '.join(named)}. No valid skills found in {label}. "
        + SKILL_FRONTMATTER_MISSING.bind(package=label).sentence()
    )


def _is_legacy_child(subpath: str) -> bool:
    parts = PurePosixPath(subpath).parts
    return len(parts) == 2 and parts[0] == "skills"


def _safe_parts(subpath: str) -> tuple[str, ...] | None:
    if not isinstance(subpath, str) or "\\" in subpath or "\x00" in subpath:
        return None
    if subpath == ".":
        return ()
    path = PurePosixPath(subpath)
    if path.is_absolute() or any(part in ("", ".", "..") for part in subpath.split("/")):
        return None
    return path.parts


def _lstat(path: Path) -> os.stat_result | None:
    try:
        return path.lstat()
    except OSError:
        return None


def _is_real_dir(path: Path) -> bool:
    info = _lstat(path)
    return info is not None and stat.S_ISDIR(info.st_mode)


def _is_regular_file(path: Path) -> bool:
    info = _lstat(path)
    return info is not None and stat.S_ISREG(info.st_mode)


def _is_internal(metadata: object) -> bool:
    if not isinstance(metadata, dict):
        return False
    value = metadata.get("internal")
    return value is True or value in ("true", "1")


@dataclass
class _Walk:
    root: Path
    limits: DiscoveryLimits
    skills: list[DiscoveredSkill] = field(default_factory=list)
    internal: list[DiscoveredSkill] = field(default_factory=list)
    conflicts: list[tuple[DiscoveredSkill, ...]] = field(default_factory=list)
    shadowed: list[ShadowedSkill] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    entries: int = 0
    _by_key: dict[str, DiscoveredSkill] = field(default_factory=dict)
    _seen_dirs: set[str] = field(default_factory=set)
    _manifests: tuple[str, ...] = ()

    def run(self) -> SkillDiscovery:
        if not _is_real_dir(self.root):
            return SkillDiscovery(skills=())
        if _is_regular_file(self.root / SKILL_MD) and self._add(
            self.root, ".", "root", lenient=True
        ):
            return self._result()
        deep = (*SKILLS_CONTAINERS, *AGENT_SKILL_CONTAINERS, *self._skills_sh_paths())
        self._manifests = tuple(
            container for container in self._manifest_containers() if container not in deep
        )
        self._walk_container(".", depth_limit=1)
        for container in deep:
            self._walk_container(container, depth_limit=CONTAINER_DEPTH)
        for container in self._manifests:
            self._walk_container(container, depth_limit=1)
        if not self.skills and not self.internal and not self.conflicts:
            self._walk_fallback()
        return self._result()

    def _result(self) -> SkillDiscovery:
        conflicted = {id(skill) for group in self.conflicts for skill in group}
        return SkillDiscovery(
            skills=tuple(skill for skill in self.skills if id(skill) not in conflicted),
            internal=tuple(self.internal),
            conflicts=tuple(self.conflicts),
            shadowed=tuple(self.shadowed),
            skipped=tuple(self.skipped),
            warnings=tuple(self.warnings),
        )

    def _relative(self, path: Path) -> str:
        relative = path.relative_to(self.root).as_posix()
        return relative or "."

    def _children(self, directory: Path) -> Iterator[Path]:
        """Sub-folders of *directory* in sorted order; every entry read counts toward the cap.

        Entries are counted as they are read, so a huge directory is refused
        after at most ``max_entries`` entries instead of being buffered whole.
        """
        names: list[str] = []
        try:
            with os.scandir(directory) as scan:
                for entry in scan:
                    self.entries += 1
                    if self.entries > self.limits.max_entries:
                        raise SkillDiscoveryError(
                            f"Skill discovery read more than {self.limits.max_entries} "
                            "directory entries. " + SKILL_DISCOVERY_LIMIT.sentence()
                        )
                    if entry.is_dir(follow_symlinks=False):
                        names.append(entry.name)
        except OSError:
            return
        for name in sorted(names):
            yield directory / name

    def _walk_container(self, container: str, *, depth_limit: int) -> None:
        parts = _safe_parts(container)
        if parts is None:
            return
        base = self.root.joinpath(*parts)
        if not all(_is_real_dir(self.root.joinpath(*parts[:i])) for i in range(1, len(parts) + 1)):
            return
        self._descend(base, container, depth=1, depth_limit=depth_limit)

    def _descend(self, directory: Path, container: str, *, depth: int, depth_limit: int) -> None:
        for child in self._children(directory):
            if child.name in SKIP_DIRS:
                continue
            if _is_regular_file(child / SKILL_MD):
                lenient = container == "skills" and depth == 1
                tier: Tier = "manifest" if container in self._manifests else "container"
                self._add(child, container, tier, lenient=lenient)
                continue
            if depth < depth_limit:
                self._descend(child, container, depth=depth + 1, depth_limit=depth_limit)

    def _walk_fallback(self) -> None:
        def visit(directory: Path, depth: int) -> None:
            for child in self._children(directory):
                if child.name in SKIP_DIRS:
                    continue
                if _is_regular_file(child / SKILL_MD):
                    self._add(child, "", "fallback", lenient=False)
                elif depth < FALLBACK_DEPTH:
                    visit(child, depth + 1)

        visit(self.root, 1)

    def _add(self, folder: Path, container: str, tier: Tier, *, lenient: bool) -> bool:
        from apm_cli.integration.skill_bundle_routes import promoted_skill_name

        subpath = self._relative(folder)
        if subpath in self._seen_dirs:
            return True
        self._seen_dirs.add(subpath)
        metadata = self._frontmatter(folder / SKILL_MD, subpath, lenient=lenient)
        if metadata is None:
            return False
        folder_name = folder.name if subpath != "." else self.root.name
        raw_name = metadata.get("name")
        skill = DiscoveredSkill(
            name=promoted_skill_name(folder_name),
            folder_name=folder_name,
            frontmatter_name=raw_name if isinstance(raw_name, str) and raw_name else None,
            subpath=subpath,
            container=container,
            tier=tier,
        )
        if _is_internal(metadata.get("metadata")):
            self.internal.append(skill)
            return True
        if len(self.skills) >= self.limits.max_skills:
            raise SkillDiscoveryError(
                f"Package has more than {self.limits.max_skills} skills. "
                + SKILL_DISCOVERY_LIMIT.sentence()
            )
        key = skill.name.lower()
        first = self._by_key.get(key)
        if first is None:
            self._by_key[key] = skill
            self.skills.append(skill)
        elif first.container == container:
            self._record_conflict(first, skill)
        else:
            same = _same_tree(self.root / first.subpath, folder, self.limits)
            self.shadowed.append(ShadowedSkill(first, skill, differs=not same))
        return True

    def _record_conflict(self, first: DiscoveredSkill, skill: DiscoveredSkill) -> None:
        for index, group in enumerate(self.conflicts):
            if first in group:
                self.conflicts[index] = (*group, skill)
                return
        self.conflicts.append((first, skill))

    def _frontmatter(self, skill_md: Path, subpath: str, *, lenient: bool) -> dict | None:
        """Parse one SKILL.md's frontmatter; *lenient* relaxes only the required keys.

        Parse safety is the same on every tier: at most ``max_frontmatter_bytes``
        are read, through the bounded loader, and an unreadable, oversized or
        malformed block skips the skill with a warning.
        """
        from apm_cli.utils.yaml_io import loads_frontmatter

        try:
            block = read_frontmatter_prefix(skill_md, self.limits.max_frontmatter_bytes)
            metadata = loads_frontmatter(block).metadata if block else {}
        except Exception as exc:  # any unreadable or malformed SKILL.md is skipped by name
            from apm_cli.utils.sealed_probe import reraise_integrity

            reraise_integrity(exc)  # an edited sealed member is refused, never skipped
            self._skip(subpath, str(exc))
            return None
        if not isinstance(metadata, dict):
            self._skip(subpath, "frontmatter is not a mapping")
            return None
        if lenient:
            return metadata
        missing = [
            key
            for key in ("name", "description")
            if not isinstance(metadata.get(key), str) or not metadata[key].strip()
        ]
        if missing:
            self._skip(subpath, f"missing frontmatter {', '.join(missing)}")
            return None
        return metadata

    def _skip(self, subpath: str, reason: str) -> None:
        self.skipped.append((subpath, reason))
        self.warnings.append(f"Skipped {subpath}/SKILL.md: {reason}.")

    def _read_config(self, relative: str) -> object | None:
        path = self.root.joinpath(*relative.split("/"))
        parts = relative.split("/")
        if not all(_is_real_dir(self.root.joinpath(*parts[:i])) for i in range(1, len(parts))):
            return None
        info = _lstat(path)
        if info is None or not stat.S_ISREG(info.st_mode):
            return None
        from apm_cli.utils.sealed_probe import read_package_text, reraise_integrity, verified_bytes

        sealed = verified_bytes(path)  # an edited sealed member is refused at any size
        if (info.st_size if sealed is None else len(sealed)) > self.limits.max_config_bytes:
            self.warnings.append(
                f"Ignored {relative}: larger than {self.limits.max_config_bytes} bytes."
            )
            return None
        try:
            # Decoded as the plain read decodes, so both accept the same encodings.
            text = read_package_text(path) if sealed is None else sealed.decode("utf-8")
            return json.loads(text)
        except (OSError, UnicodeError, ValueError) as exc:
            reraise_integrity(exc)
            self.warnings.append(f"Ignored {relative}: {exc}")
            return None

    def _skills_sh_paths(self) -> list[str]:
        config = self._read_config(SKILLS_SH_CONFIG)
        if not isinstance(config, dict) or not isinstance(config.get("paths"), list):
            return []
        result: list[str] = []
        for entry in config["paths"]:
            normalized = _relative_entry(entry)
            if normalized is not None and normalized not in result:
                result.append(normalized)
            if len(result) >= self.limits.max_config_paths:
                self.warnings.append(
                    f"{SKILLS_SH_CONFIG} declares more than {self.limits.max_config_paths} paths; the rest are ignored."
                )
                break
        return result

    def _manifest_containers(self) -> list[str]:
        result: list[str] = []

        def plugin(base: str, manifest: object) -> None:
            if not isinstance(manifest, dict):
                return
            skills = manifest.get("skills")
            for skill_path in skills if isinstance(skills, list) else ():
                joined = _relative_entry(skill_path, base=base)
                if joined is None:
                    continue
                parent = str(PurePosixPath(joined).parent)
                if parent not in result:
                    result.append(parent)
            conventional = _join(base, "skills")
            if conventional not in result:
                result.append(conventional)

        marketplace = self._read_config(PLUGIN_MANIFESTS[0])
        if isinstance(marketplace, dict):
            metadata = marketplace.get("metadata")
            plugin_root = metadata.get("pluginRoot") if isinstance(metadata, dict) else None
            root_base = "." if plugin_root is None else _relative_entry(plugin_root)
            plugins = marketplace.get("plugins")
            for entry in plugins if root_base is not None and isinstance(plugins, list) else ():
                if not isinstance(entry, dict):
                    continue
                source = entry.get("source")
                if source is not None and not isinstance(source, str):
                    self.warnings.append(
                        f"Ignored remote plugin {entry.get('name', '?')!s} in {PLUGIN_MANIFESTS[0]}: "
                        "only in-repository plugins are searched."
                    )
                    continue
                base = root_base if source is None else _relative_entry(source, base=root_base)
                if base is not None:
                    plugin(base, entry)
        single = self._read_config(PLUGIN_MANIFESTS[1])
        if single is not None:
            plugin(".", single)
        return result


def _prefix_bytes(path: Path, limit: int) -> bytes:
    """At most *limit* + 1 bytes of a regular file, opened without following a final link.

    Binary on every platform (``O_BINARY``), so Windows reads the same bytes a seal
    verifies: text mode would turn CRLF into LF there and nowhere else.
    """
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_BINARY", 0)
    )
    descriptor = os.open(path, flags)
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise ValueError("SKILL.md is not a regular file")
        chunks: list[bytes] = []
        remaining = limit + 1
        while remaining > 0:
            chunk = os.read(descriptor, min(remaining, 65536))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
    finally:
        os.close(descriptor)
    return b"".join(chunks)


def read_frontmatter_prefix(path: Path, limit: int) -> str:
    """Return *path*'s frontmatter block, reading at most *limit* bytes.

    The file must be a regular file reached without following a final link.
    A file without frontmatter yields ``""``. A block still open after
    *limit* bytes, or open at the end of the file, raises ``ValueError``.
    A sealed member is read from its verified bytes (#6704).
    """
    from apm_cli.utils.sealed_probe import verified_bytes

    sealed = verified_bytes(path)
    data = _prefix_bytes(path, limit) if sealed is None else sealed[: limit + 1]
    truncated = len(data) > limit
    text = data[:limit].decode("utf-8", errors="replace").removeprefix("\ufeff")
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].rstrip() != "---":
        return ""
    consumed = len(lines[0])
    for line in lines[1:]:
        consumed += len(line)
        if line.rstrip() == "---":
            return text[:consumed]
    if truncated:
        raise ValueError(f"frontmatter is larger than {limit} bytes")
    raise ValueError("frontmatter is not closed")


def _join(base: str, relative: str) -> str:
    return relative if base == "." else f"{base}/{relative}"


def _relative_entry(entry: object, *, base: str = ".") -> str | None:
    """Normalize a ``./``-relative manifest path inside the package, else ``None``."""
    if not isinstance(entry, str) or not entry.startswith("./") or "\\" in entry or "\x00" in entry:
        return None
    parts: list[str] = [] if base == "." else base.split("/")
    for part in entry[2:].split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if not parts:
                return None
            parts.pop()
            continue
        parts.append(part)
    return "/".join(parts) if parts else "."


def _same_tree(first: Path, second: Path, limits: DiscoveryLimits) -> bool:
    """Whether two skill folders hold the same regular files with the same bytes.

    Bounded like the walk: at most ``max_compare_entries`` entries per tree,
    ``FALLBACK_DEPTH`` levels and ``max_compare_bytes`` read in 64 KiB
    chunks, links never followed. Anything past a bound is "not proven the
    same", so the first copy installs and the later one is reported.
    """

    def listing(base: Path) -> dict[str, int] | None:
        # Every entry read, folders included, counts toward the cap as it is read.
        found: dict[str, int] = {}
        read = 0
        pending = [(base, 0)]
        while pending:
            directory, depth = pending.pop()
            with os.scandir(directory) as scan:
                for entry in scan:
                    read += 1
                    if read > limits.max_compare_entries:
                        return None
                    info = entry.stat(follow_symlinks=False)
                    relative = Path(entry.path).relative_to(base).as_posix()
                    if stat.S_ISDIR(info.st_mode):
                        if depth >= FALLBACK_DEPTH:
                            return None
                        found[relative + "/"] = -1
                        pending.append((Path(entry.path), depth + 1))
                    elif stat.S_ISREG(info.st_mode):
                        found[relative] = info.st_size
                    else:
                        return None
        return found

    try:
        left, right = listing(first), listing(second)
        if left is None or right is None or left != right:
            return False
        files = {name: size for name, size in left.items() if size >= 0}
        if sum(files.values()) > limits.max_compare_bytes:
            return False
        return all(_same_bytes(first / name, second / name, files[name]) for name in sorted(files))
    except OSError:  # unreadable, or swapped since listing: not proven the same
        return False


def _same_bytes(first: Path, second: Path, size: int) -> bool:
    """Compare two regular files of listed *size* in 64 KiB chunks, reading at most *size* + 1.

    Opened without following a final link and without blocking; a file that is
    no longer regular, or grew since it was listed, is not the same. Sealed
    members compare their verified bytes (#6704); a sealed and an unsealed file
    are not proven the same.
    """
    from apm_cli.utils.sealed_probe import verified_bytes

    sealed = verified_bytes(first), verified_bytes(second)
    if sealed != (None, None):
        return None not in sealed and sealed[0] == sealed[1] and len(sealed[0]) == size
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    descriptors: list[int] = []
    try:
        for path in (first, second):
            listed = os.lstat(path)
            if not stat.S_ISREG(listed.st_mode):
                return False  # a link or special file, where O_NOFOLLOW is missing too
            descriptors.append(os.open(path, flags))
            opened = os.fstat(descriptors[-1])
            if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != (
                listed.st_dev,
                listed.st_ino,
            ):
                return False
        remaining = size + 1
        while remaining > 0:
            chunk = min(65536, remaining)
            a, b = os.read(descriptors[0], chunk), os.read(descriptors[1], chunk)
            if a != b:
                return False
            if not a:
                return True
            remaining -= len(a)
        return False  # longer than listed
    finally:
        for descriptor in descriptors:
            os.close(descriptor)
