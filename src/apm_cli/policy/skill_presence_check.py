"""A deployed skill's missing shipped file is a presence failure (#7760).

The ``deployments`` ledger is the canonical record of what install
deployed. When the ``deployed_files`` mirror rows of a skill are lost
(the state the stale-file removal in #7697 left behind) and the skill's
own files are gone from disk, the mirror-based presence check had
nothing left to judge, so ``apm audit --ci --no-drift`` passed and only
the drift replay noticed the skill was incomplete.

This owner reads the ledger records the lock already holds: a recorded
file inside a deployed skill folder that is absent from disk is a
presence failure, not drift, so it fails under ``--no-drift`` too.
``ci_checks.find_missing_deployed_files`` is the only caller, and only
when audit passes ``include_recorded_skill_files=True``; the frozen
post-deploy caller keeps the default mirror-only read. A skill removed through
``apm uninstall`` has no ledger rows left, so it is not reported.
Gitignored paths keep the fresh-checkout exemption the mirror check
already applies. No new lockfile or manifest field is read or written.

A record is classified relative to its owning target's actual skill
root (the resolved profile's root, its user-scope and legacy-layout
forms), never by the right-most ``skills`` segment: a skill may ship
``references/skills/...`` of its own, and a target such as grok-bot
roots its skills at ``agent-data/workflows``. The recorded value is
preserved verbatim for resolution and reporting; separator
normalisation is for classification only, and only for a value written
entirely with Windows separators, so a POSIX filename containing a
backslash stays the file it names. Before the segment fallback names a
skill, a record under the target's non-skill primitive roots (hooks,
rules, agents, commands, instructions) is not a skill record: a config
dir inside a ``skills`` folder must not rename its intact hook a skill.
"""

from __future__ import annotations

import posixpath
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..core.deployment_state import DeploymentLocator
    from ..deps.lockfile import LockFile
    from ..integration.targets import TargetProfile

_NON_SKILL_PRIMITIVE_FOLDERS = ("hooks", "rules", "agents", "commands", "instructions")


def _is_absolute_recorded(path: str) -> bool:
    """POSIX or Windows-drive absolute, judged the same on either OS."""
    return path.startswith("/") or (
        len(path) > 2 and path[1] == ":" and path[2] == "/" and path[0].isalpha()
    )


def _classification_path(value: str) -> str | None:
    """*value* spelled for classification, or None when it has no local file.

    A value containing ``/`` already uses POSIX separators, so a
    backslash inside it is a filename character and stays. Only a
    value written entirely with Windows separators is respelled.
    """
    if "://" in value:
        return None  # a URI value has no local file to judge
    path = value.replace("\\", "/") if "/" not in value else value
    return path.rstrip("/")


def _has_all_dot_component(path: str) -> bool:
    """True when a ``/`` component of *path* is made only of dots.

    The canonical path-security helper, judged on the classification
    spelling: a Windows-separator value was already respelled, so a
    backslash left in the path is a POSIX filename character and is
    shielded from the helper's either-slash split.
    """
    from ..utils.path_security import has_all_dot_component

    return has_all_dot_component(path.replace("\\", "\x00"))


def _skill_below(path: str, root: str) -> str | None:
    """The skill name when *path* names a file below skill root *root*."""
    if not path.startswith(f"{root}/"):
        return None
    skill, sep, _file = path[len(root) + 1 :].partition("/")
    return skill if sep and skill and skill.strip(". ") else None


def _segment_skill(
    path: str, subdirs: Sequence[str], skip_next: Sequence[str] = ()
) -> tuple[str, str] | None:
    """First plausible ``<subdir>/<skill>/<file>`` run: ``(skill, root)``.

    Fallback for a value whose actual root no profile names (a
    relocated or retained config root). The first run wins, so a
    skill's own ``references/skills/...`` never shadows its name; a
    run whose candidate skill itself directly holds the subdir is a
    relocated root sitting under a ``skills`` folder, not the skill.
    The root is the one matched in the original locator, carried
    into containment: deriving it from the resolved destination
    would let an ancestor symlink to ``outside/skills/<skill>``
    pass outside the recorded root.
    """
    parts = path.split("/")
    for index, part in enumerate(parts):
        if (
            not part
            or part not in subdirs
            or index + 2 >= len(parts)
            or not parts[index + 1].strip(". ")
        ):
            continue
        if parts[index + 2] in subdirs or parts[index + 2] in skip_next:
            continue
        return parts[index + 1], "/".join(parts[: index + 1])
    return None


def _skill_match(
    path: str,
    roots: Sequence[str],
    subdirs: Sequence[str],
    *,
    target_relative: bool,
    segment_fallback: bool = True,
    retained_relative: bool = False,
) -> tuple[str, str | None] | None:
    """``(skill, matched root)`` for *path*, judged against its target's roots.

    The matched root is set only where classification matched a
    historical root in the original locator (a root suffix, a
    segment run, a retained home-relative root); exact and
    target-relative matches are already covered by the run's
    resolved current roots.
    """
    # The owning target's actual skill root first: an exact prefix, or
    # (for an absolute older-lock value) that root as a path suffix,
    # earliest occurrence so a nested look-alike cannot shadow it.
    for root in roots:
        skill = _skill_below(path, root)
        if skill is not None:
            return skill, None
    if _is_absolute_recorded(path):
        # Under the owning target's absolute managed root, only that
        # root's skills folder judges: a ``rules/skills/...`` sibling
        # is not a skill file, and the segment fallback must not
        # rename it one.
        for root in roots:
            if _is_absolute_recorded(root):
                parent = root.rsplit("/", 1)[0]
                if parent and path.startswith(f"{parent}/"):
                    skill = _skill_below(path, root)
                    return (skill, None) if skill is not None else None
        found: list[tuple[int, int, str, str]] = []
        for root in roots:
            if _is_absolute_recorded(root):
                continue
            marker = f"/{root}/"
            index = path.find(marker)
            if index >= 0:
                skill = _skill_below(path[index + 1 :], root)
                if skill is not None:
                    found.append((index, -len(root), skill, path[: index + 1 + len(root)]))
        if found:
            _index, _neg_len, skill, matched_root = min(found)
            return skill, matched_root
        return _segment_skill(path, subdirs) if segment_fallback else None
    if target_relative:
        # Relative to the target's deploy root, a skill file starts
        # with the target's skills subdir (``skills/review/...``, or
        # ``workflows/review/...`` for grok-bot).
        for subdir in subdirs:
            if not subdir:
                # The deploy root itself is the skills directory
                # (Copilot Cowork): ``review/SKILL.md`` names the skill.
                skill, sep, _file = path.partition("/")
                if sep and skill and skill.strip(". "):
                    return skill, None
                continue
            skill = _skill_below(path, subdir)
            if skill is not None:
                return skill, None
    if retained_relative and segment_fallback:
        # A retained user-profile row is home-relative
        # (``profiles/b/skills/review/SKILL.md``): after another
        # config root is selected its prefix matches no current
        # root, but the segment run still names its skill and the
        # historical root it was recorded under.
        return _segment_skill(path, subdirs)
    return None


def _skill_name(
    path: str,
    roots: Sequence[str],
    subdirs: Sequence[str],
    *,
    target_relative: bool,
    segment_fallback: bool = True,
) -> str | None:
    match = _skill_match(
        path, roots, subdirs, target_relative=target_relative, segment_fallback=segment_fallback
    )
    return match[0] if match is not None else None


def _target_roots(
    target_name: str, targets: Sequence[TargetProfile]
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    """Skill roots, skills subdirs, non-skill primitive roots, fallback folders.

    The resolved profile audit was given, the registered profile, its
    user-scope form, and the legacy-layout form of each: a lock may
    record any of them. An unknown target falls back to every
    registered root, so its skill files are still judged; it gives no
    primitive root, so every primitive folder is a fallback folder.
    A primitive folder the profile does give a root for is judged by
    that root alone, never by the segment fallback.
    """
    from ..integration.skill_layout import every_skill_root_prefix, resolve_skill_layout
    from ..integration.targets import (
        KNOWN_TARGETS,
        scoped_profile_or_none,
    )

    profiles = [profile for profile in targets if profile.name == target_name]
    known = KNOWN_TARGETS.get(target_name)
    if known is not None:
        profiles.append(known)
        user = scoped_profile_or_none(known, user_scope=True)
        if user is not None:
            profiles.append(user)
    if not profiles:
        roots = tuple(root.rstrip("/") for root in every_skill_root_prefix() if "://" not in root)
        return roots, ("skills", "workflows"), (), _NON_SKILL_PRIMITIVE_FOLDERS
    profiles = [*profiles, *resolve_skill_layout(profiles, legacy_skill_paths=True)]
    roots: set[str] = set()
    subdirs: set[str] = set()
    primitive_roots: set[str] = set()
    covered_folders: set[str] = set()
    for profile in profiles:
        for primitive, mapping in profile.primitives.items():
            if primitive == "skills":
                continue
            folder = mapping.subdir.replace("\\", "/").strip("/")
            if not folder:
                continue
            if folder in _NON_SKILL_PRIMITIVE_FOLDERS:
                covered_folders.add(folder)
            elif primitive not in _NON_SKILL_PRIMITIVE_FOLDERS:
                continue
            base = (mapping.deploy_root or profile.root_dir).replace("\\", "/")
            primitive_roots.add(posixpath.normpath(f"{base}/{folder}"))
            managed = profile.managed_deploy_root
            if managed is not None:
                primitive_roots.add((managed / folder).as_posix().rstrip("/"))
        if not profile.supports("skills"):
            continue
        roots.add(profile.skills_rel_root.replace("\\", "/").rstrip("/"))
        subdirs.add(profile.skills_subdir)
        if profile.resolved_deploy_root is not None and profile.skills_only:
            # Copilot Cowork: the resolved deploy root already is the
            # skills directory, so skills_deploy_path names it directly
            # and a target-relative record starts with the skill name.
            roots.add(profile.skills_deploy_path(Path(".")).as_posix().rstrip("/"))
            subdirs.add("")
        else:
            managed = profile.managed_deploy_root
            if managed is not None:
                roots.add((managed / profile.skills_subdir).as_posix().rstrip("/"))
    fallback = tuple(
        folder for folder in _NON_SKILL_PRIMITIVE_FOLDERS if folder not in covered_folders
    )
    return (
        tuple(sorted(roots, key=len, reverse=True)),
        tuple(sorted(subdirs)),
        tuple(sorted(primitive_roots, key=len, reverse=True)),
        fallback,
    )


def _resolved_roots(roots: Sequence[str], project_root: Path) -> tuple[Path, ...]:
    """Each root resolved once, for one audit run's containment checks.

    A relative root is read against the project root and against the
    home directory: a user-scope profile stores its root home-relative
    (``CLAUDE_CONFIG_DIR`` inside ``$HOME``), so the same spelling
    names the config dir from either anchor.
    """
    from ..utils.path_security import resolve_for_containment

    resolved_roots: list[Path] = []
    for root in roots:
        if _is_absolute_recorded(root):
            candidates = [Path(root)]
        else:
            candidates = [project_root / root, Path.home() / root]
        for candidate in candidates:
            try:
                resolved = resolve_for_containment(candidate)
            except (OSError, RuntimeError, ValueError):
                continue
            if resolved not in resolved_roots:
                resolved_roots.append(resolved)
    return tuple(resolved_roots)


def _within_skill_root(resolved: Path, resolved_roots: Sequence[Path]) -> bool:
    """True when *resolved* sits below one of the target's skill roots.

    Resolving inside the managed root is not enough: a recorded
    ``skills/review/../../rules/SKILL.md`` resolves to a real file
    outside the skills folder, which is not the shipped file. Both
    sides arrive resolved once (record once, each root once per run),
    so containment is a plain ``is_relative_to`` per root.
    """
    return any(resolved.is_relative_to(root) for root in resolved_roots)


def _under_non_skill_primitive_root(
    resolved: Path, resolved_primitive_roots: Sequence[Path]
) -> bool:
    """True when *resolved* sits under a non-skill primitive root.

    Judged on the already-resolved record against the run's cached
    resolved primitive roots, so a hook under a config dir that sits
    inside a ``skills`` folder is not named a skill by the segment
    fallback.
    """
    return any(resolved.is_relative_to(root) for root in resolved_primitive_roots)


def _at_target_root(
    resolved: Path,
    resolved_roots: Sequence[Path],
    resolved_primitive_roots: Sequence[Path],
) -> bool:
    """True when *resolved* sits directly under a target config root.

    A root-level ``settings.json`` under a config dir inside a
    ``skills`` folder is not a skill file: its parent is the config
    root (the parent of the skills and primitive roots), outside the
    skills root itself.
    """
    if _within_skill_root(resolved, resolved_roots):
        return False
    parents = {root.parent for root in (*resolved_roots, *resolved_primitive_roots)}
    return resolved.parent in parents


def _within_matched_root(
    resolved: Path,
    matched_root: str,
    project_root: Path,
    cache: dict[str, tuple[Path, ...]],
) -> bool:
    """True when *resolved* sits under the root matched in the locator.

    Other-profile ledger rows are deliberately retained after the
    config root moves, so an intact file under the older root's
    ``skills/<skill>/`` is present, including a skill's own
    ``hooks/`` folder. The root comes from the original locator,
    never from the resolved destination, so an ancestor symlink
    escaping it (even to a destination repeating
    ``skills/<skill>``) still fails containment.
    """
    if matched_root not in cache:
        cache[matched_root] = _resolved_roots((matched_root,), project_root)
    return any(resolved.is_relative_to(root) for root in cache[matched_root])


def _resolve_record(
    locator: DeploymentLocator,
    project_root: Path,
    targets: Sequence[TargetProfile],
) -> Path | None:
    """The file a ledger record names, or None when it has no local file."""
    from ..core.deployment_ledger import DeploymentLedgerCodec
    from ..core.deployment_state import LocatorKind
    from ..integration.targets import KNOWN_TARGETS
    from .ci_checks_support import _resolve_deployed_file_path

    if locator.kind == LocatorKind.PROJECT_RELATIVE:
        resolved = _resolve_deployed_file_path(locator.value, project_root, targets)
        if resolved is None and _is_absolute_recorded(_classification_path(locator.value) or ""):
            # An absolute value under this target's actual skill root
            # as rooted at the audit root (grok-bot's
            # ``agent-data/workflows`` at user scope) resolves to
            # itself; containment below still judges it.
            from ..utils.path_security import resolve_for_containment

            try:
                resolved = resolve_for_containment(Path(locator.value))
            except (OSError, RuntimeError, ValueError):
                resolved = None
        return resolved
    target = next(
        (candidate for candidate in targets if candidate.name == locator.target),
        KNOWN_TARGETS.get(locator.target),
    )
    if target is None:
        return None
    try:
        resolved_or_uri = DeploymentLedgerCodec.resolve_locator(
            locator, project_root=project_root, target=target
        )
    except (OSError, RuntimeError, ValueError):
        return None
    return resolved_or_uri if isinstance(resolved_or_uri, Path) else None


def missing_skill_files(
    project_root: Path,
    lock: LockFile,
    targets: Sequence[TargetProfile] = (),
) -> list[tuple[str, str]]:
    """Ledger-recorded skill files absent from disk, as ``(skill, path)``.

    Every missing skill file is returned, including one the mirror check
    already reports, so the caller can name the skill either way; the
    caller deduplicates its detail list. Sorted for a stable report.
    Paths are the recorded values verbatim.
    """
    from ..core.deployment_ledger import DeploymentLedgerCodec
    from ..core.deployment_state import LocatorKind
    from ..integration.targets import KNOWN_TARGETS
    from .ci_checks_support import _filter_gitignored

    ledger = DeploymentLedgerCodec.from_lockfile(lock)
    # Computed once per owning target: resolving every target's skill
    # and primitive roots per record dominated this check on a
    # many-file lock.
    roots_by_target: dict[
        str,
        tuple[
            tuple[str, ...], tuple[str, ...], tuple[Path, ...], tuple[Path, ...], tuple[str, ...]
        ],
    ] = {}
    # Keyed by (target, value), not value alone: the same value
    # under two targets resolves under two roots, and deduplicating
    # by value before gitignore filtering hid the external missing
    # file behind an in-repo gitignored one. Display pairs are
    # deduplicated only after filtering.
    missing: dict[tuple[str, str], str] = {}
    resolved_by_key: dict[tuple[str, str], Path | None] = {}
    matched_root_cache: dict[str, tuple[Path, ...]] = {}
    for record in ledger.records.values():
        locator = record.locator
        if locator.kind == LocatorKind.URI:
            continue
        path = _classification_path(locator.value)
        if path is None:
            continue
        if locator.target not in roots_by_target:
            target_roots, target_subdirs, primitive_roots, fallback = _target_roots(
                locator.target, targets
            )
            roots_by_target[locator.target] = (
                target_roots,
                target_subdirs,
                _resolved_roots(target_roots, project_root),
                _resolved_roots(primitive_roots, project_root),
                fallback,
            )
        roots, subdirs, resolved_roots, resolved_primitive_roots, fallback = roots_by_target[
            locator.target
        ]
        if (
            locator.kind != LocatorKind.PROJECT_RELATIVE
            and not any(candidate.name == locator.target for candidate in targets)
            and locator.target not in KNOWN_TARGETS
        ):
            continue
        retained_relative = (
            locator.kind == LocatorKind.PROJECT_RELATIVE
            and locator.scope == "user"
            and not _is_absolute_recorded(path)
        )
        match = _skill_match(
            path,
            roots,
            subdirs,
            target_relative=locator.kind == LocatorKind.TARGET_RELATIVE,
            segment_fallback=False,
        )
        skill = match[0] if match is not None else None
        matched_root = match[1] if match is not None else None
        resolved: Path | None = None
        resolved_done = False
        if skill is None and (_is_absolute_recorded(path) or retained_relative):
            # Before the segment fallback names a skill, a record
            # under the target's non-skill primitive roots is not a
            # skill record. Only a primitive folder the profile
            # gives no root for is skipped by name instead.
            candidate = _segment_skill(path, subdirs, skip_next=fallback)
            if candidate is not None:
                candidate_skill, candidate_root = candidate
                resolved = _resolve_record(locator, project_root, targets)
                if resolved is None and retained_relative:
                    resolved = Path.home() / path
                resolved_done = True
                if resolved is not None:
                    from ..utils.path_security import resolve_for_containment

                    try:
                        resolved = resolve_for_containment(resolved)
                    except (OSError, RuntimeError, ValueError):
                        resolved = None
                if resolved is None or not (
                    _under_non_skill_primitive_root(resolved, resolved_primitive_roots)
                    or _at_target_root(resolved, resolved_roots, resolved_primitive_roots)
                ):
                    skill = candidate_skill
                    matched_root = candidate_root
        if skill is None or (locator.target, locator.value) in missing:
            continue
        if not resolved_done:
            resolved = _resolve_record(locator, project_root, targets)
            if resolved is None and retained_relative:
                # Recorded relative to the home directory, not the
                # project: resolve the retained row at its own root.
                resolved = Path.home() / path
            if resolved is not None:
                # Resolve the record once; containment compares that
                # one resolution against the run's cached roots.
                from ..utils.path_security import resolve_for_containment

                try:
                    resolved = resolve_for_containment(resolved)
                except (OSError, RuntimeError, ValueError):
                    resolved = None
        if (
            resolved is not None
            and not _within_skill_root(resolved, resolved_roots)
            and not (
                matched_root is not None
                and _within_matched_root(resolved, matched_root, project_root, matched_root_cache)
            )
        ):
            resolved = None
        if _has_all_dot_component(path):
            # ``workflows/review/../other/SKILL.md`` resolves inside
            # the skill root, but another skill's file is not the
            # recorded shipped file; all-dot components are rejected
            # as in validate_deploy_path.
            resolved = None
        if (
            resolved is None
            or not resolved.exists()
            # As in the mirror check: an absolute recorded path replaced
            # by a symlink is not present; relative links are followed.
            or (_is_absolute_recorded(path) and Path(locator.value).is_symlink())
        ):
            missing[(locator.target, locator.value)] = skill
            resolved_by_key[(locator.target, locator.value)] = resolved
    if not missing:
        return []
    # The gitignore exemption judges the resolved location, and only
    # inside this repository: a target-relative value naming an
    # external file must not be suppressed by a repo ignore rule that
    # happens to match its recorded spelling.
    from ..utils.path_security import resolve_for_containment

    try:
        resolved_project = resolve_for_containment(project_root)
    except (OSError, RuntimeError, ValueError):
        resolved_project = None
    repo_relative: dict[tuple[str, str], str] = {}
    for key in missing:
        resolved = resolved_by_key.get(key)
        if resolved is None or resolved_project is None:
            continue
        if not resolved.is_relative_to(resolved_project):
            continue
        repo_relative[key] = resolved.relative_to(resolved_project).as_posix()
    kept_relative = set(_filter_gitignored(project_root, sorted(set(repo_relative.values()))))
    pairs: list[tuple[str, str]] = []
    for target, value in sorted(missing, key=lambda item: (item[1], item[0])):
        if (target, value) in repo_relative and repo_relative[(target, value)] not in kept_relative:
            continue
        pair = (missing[(target, value)], value)
        if pair not in pairs:
            pairs.append(pair)
    return pairs


def first_missing_skill_file(
    missing: Sequence[str],
    recorded_pairs: Sequence[tuple[str, str]] = (),
    targets: Sequence[TargetProfile] = (),
) -> tuple[str, str] | None:
    """Name the skill of the first missing shipped file, if any (#7760).

    The ledger classification is authoritative: a target-relative or
    relocated-root value carries its skill name only with its owning
    target's context, which the bare missing-path list has lost, so
    the pairs the verifier's first sweep already classified are
    carried into reporting rather than re-derived. Mirror-only paths
    fall back to the registered skill roots.
    """
    recorded = {path: skill for skill, path in recorded_pairs}
    for path in missing:
        if path in recorded:
            return recorded[path], path
    roots, subdirs, _primitive_roots, _fallback = _target_roots("", targets)
    for value in missing:
        path = _classification_path(value)
        if path is None:
            continue
        skill = _skill_name(path, roots, subdirs, target_relative=True)
        if skill is not None:
            return skill, value
    return None
