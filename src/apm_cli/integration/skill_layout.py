"""Effective skill layout owner (#3773).

An install selects where skills land: the converged ``.agents/skills`` root
(default) or each client's own root (``--legacy-skill-paths`` /
``APM_LEGACY_SKILL_PATHS``). Nothing persists that choice except the deployed
paths the lockfile records, so every later flagless rebuild of recorded
deployments (audit drift replay, uninstall survivor re-integration) recovers
the layout from those paths here, and cleanup of recorded paths recognises
both layouts.
"""

from __future__ import annotations

import functools
import logging
import os
import posixpath
import stat
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING

from apm_cli.integration import targets as _targets
from apm_cli.integration.copilot_cowork_paths import COWORK_LOCKFILE_PREFIX

_log = logging.getLogger(__name__)

if TYPE_CHECKING:
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.integration.targets import TargetProfile


def _records_legacy_skill_layout(profile: TargetProfile, recorded: tuple[str, ...]) -> bool:
    """Return whether *recorded* places skills under the profile's per-client root."""
    mapping = profile.primitives.get("skills")
    if mapping is None or mapping.deploy_root is None:
        return False
    legacy = _targets.apply_legacy_skill_paths([profile])[0]
    # A user root equal to HOME scopes to "." while paths record as "skills/...".
    prefix = posixpath.normpath(legacy.skills_rel_root.replace("\\", "/")) + "/"
    return any(path.startswith(prefix) for path in recorded)


def resolve_skill_layout(
    targets: Iterable[TargetProfile],
    *,
    legacy_skill_paths: bool = False,
    recorded_paths: Iterable[str] = (),
) -> list[TargetProfile]:
    """Return *targets* in their effective skill layout.

    Install passes its flag as *legacy_skill_paths*. Flagless rebuilds pass
    the lockfile's deployed paths as *recorded_paths* instead: a target whose
    recorded skills live under its per-client root keeps that layout, every
    other target keeps the converged root.
    """
    profiles = list(targets)
    if legacy_skill_paths:
        return _targets.apply_legacy_skill_paths(profiles)
    recorded = tuple(path.replace("\\", "/") for path in recorded_paths)
    if not recorded:
        return profiles
    return [
        _targets.apply_legacy_skill_paths([profile])[0]
        if _records_legacy_skill_layout(profile, recorded)
        else profile
        for profile in profiles
    ]


@functools.cache
def legacy_skill_roots(*, user_scope: bool) -> tuple[tuple[str, str], ...]:
    """Return ``(legacy root, converged root)`` for every converged skill target (#5830).

    Derived from ``KNOWN_TARGETS``: a target whose skills converge onto a
    shared ``deploy_root`` deployed them under its own root before (and still
    does with ``--legacy-skill-paths``). A root that is any target's current
    skills root at this scope is never a legacy root, and dynamic roots
    (Cowork) are excluded.
    """
    current: set[str] = set()
    pairs: set[tuple[str, str]] = set()
    for profile in _targets.KNOWN_TARGETS.values():
        try:
            scoped = profile.for_scope(user_scope=user_scope)
        except Exception:  # A dynamic root that cannot resolve has no legacy layout.
            _log.debug("No legacy skill root for %s", profile.name, exc_info=True)
            continue
        if scoped is None or "skills" not in scoped.primitives:
            continue
        if scoped.resolved_deploy_root is not None:
            continue
        current.add(scoped.skills_rel_root)
        if scoped.primitives["skills"].deploy_root is None:
            continue
        legacy = _targets.apply_legacy_skill_paths([scoped])[0].skills_rel_root
        pairs.add((legacy, scoped.skills_rel_root))
    return tuple(sorted((old, new) for old, new in pairs if old not in current))


def every_skill_root_prefix() -> tuple[str, ...]:
    """Every lockfile prefix some target writes skills under (#7381), ``/``-terminated.

    Current and ``--legacy-skill-paths`` roots at project and user scope, and Cowork's URI.
    """
    legacy = (old for user in (False, True) for old, _ in legacy_skill_roots(user_scope=user))
    roots = sorted({*_targets.skills_root_prefixes(), *legacy})
    return (COWORK_LOCKFILE_PREFIX, *(f"{root}/" for root in roots))


def legacy_skill_split(rel_path: str, roots: Iterable[tuple[str, str]]) -> tuple[str, str] | None:
    """Return ``(converged root, suffix)`` when *rel_path* lies under a legacy root."""
    path = rel_path.replace("\\", "/").rstrip("/")
    for legacy, converged in roots:
        prefix = f"{legacy}/"
        if path.startswith(prefix) and path[len(prefix) :]:
            return converged, path[len(prefix) :]
    return None


def converged_skill_alias(claim: str, *, user_scope: bool) -> str | None:
    """Return where the converged layout renders a legacy-root skill *claim*, else None."""
    split = legacy_skill_split(claim, legacy_skill_roots(user_scope=user_scope))
    return None if split is None else f"{split[0]}/{split[1]}"


_WINDOWS_JUNCTION = 0xA0000003


def linked_below(scope_root: Path, path: Path) -> bool:
    """Whether a component of *path* below *scope_root* is a link or junction (#5830).

    Strict at both scopes: a link the user owns counts too, because a legacy
    retirement never deletes through a link APM did not create. One ``lstat``
    per component; the walk stops at the first missing one. A path outside
    *scope_root*, or an unreadable component, counts as linked (fail closed).
    """
    try:
        parts = path.relative_to(scope_root).parts
    except ValueError:
        return True
    current = scope_root
    for part in parts:
        if part in {"", ".", ".."}:
            return True
        current = current / part
        try:
            info = os.lstat(current)
        except FileNotFoundError:
            return False
        except OSError:
            return True
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_reparse_tag", 0) == _WINDOWS_JUNCTION:
            return True
    return False


def proves_untracked_skill_member(evidence, claim: str, physical: Path) -> bool:
    """Whether the locked render proves a skill member no lock path names (#5830).

    An APM <= 0.11 lockfile recorded each skill as its directory only. Such a
    member is user content unless its bytes equal what the locked package
    renders at the member's own path or at its converged-layout alias, and
    no component below the scope root (project root or HOME) is a link.
    """
    from apm_cli.integration.cleanup import AUTHORIZED

    if "://" in claim or Path(claim).is_absolute():
        return False
    # Never through a link APM did not create, at either scope (#5830).
    if linked_below(physical.parents[len(Path(claim).parts) - 1], physical):
        return False
    alias = converged_skill_alias(claim, user_scope=evidence.user_scope)
    return evidence.render_verdict(claim, physical, rendered_as=alias) == AUTHORIZED


def with_every_skill_layout(targets: Iterable[TargetProfile]) -> list[TargetProfile]:
    """Return *targets* plus the per-client skill layout of each converged target.

    Cleanup of recorded skill paths must recognise both layouts: a lockfile
    can hold paths from either, while a rebuild picks exactly one.
    """
    profiles = list(targets)
    converged = [
        profile
        for profile in profiles
        if (mapping := profile.primitives.get("skills")) is not None
        and mapping.deploy_root is not None
    ]
    return profiles + _targets.apply_legacy_skill_paths(converged)


def recorded_deployed_paths(lockfile: LockFile | None) -> tuple[str, ...]:
    """Return every deployed path the lockfile records, for layout recovery."""
    if lockfile is None:
        return ()
    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec

    return tuple(DeploymentLedgerCodec.legacy_deployed_file_claims(lockfile))


def resolve_reintegration_targets(
    project_root,
    *,
    user_scope: bool = False,
    explicit_target: str | list[str] | None = None,
    recorded_paths: Iterable[str] = (),
    create_config: bool = True,
) -> list[TargetProfile]:
    """Resolve targets for a flagless rebuild of recorded deployments."""
    return resolve_skill_layout(
        _targets.resolve_targets(
            project_root,
            user_scope=user_scope,
            explicit_target=explicit_target,
            create_config=create_config,
        ),
        recorded_paths=recorded_paths,
    )


__all__ = [
    "recorded_deployed_paths",
    "resolve_reintegration_targets",
    "resolve_skill_layout",
    "with_every_skill_layout",
]
