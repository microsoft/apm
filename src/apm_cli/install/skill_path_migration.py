"""Lockfile-aware auto-migration of legacy per-client skill paths.

When a skill's deploy target changes from a per-client directory (e.g.
``.github/skills/``, ``.cursor/skills/``) to the converged ``.agents/skills/``
directory, the lockfile still records the old paths.  This module detects those
stale legacy entries, checks for collisions with the new converged location,
and deletes the old files after the integrate phase has written the new ones.

**Write-order safety** (crash-recovery friendly):

1. Integrate phase writes new files to ``.agents/skills/…``.
2. This module deletes old per-client files.
3. Lockfile phase persists the updated ``deployed_files``.

If a crash occurs between steps 1 and 2, the next install re-detects the
legacy paths (still in the lockfile) and retries deletion.  If a crash occurs
between steps 2 and 3, the lockfile still has the old paths but the files are
gone -- the next install sees them missing and the cleanup is a no-op.

**Security model**:

- Plan creation (:func:`detect_legacy_skill_deployments`) rejects lockfile
  entries containing path-traversal segments (``..``) via
  :func:`~apm_cli.utils.path_security.validate_path_segments`.
- File deletion (:func:`execute_migration`) guards ``unlink()`` with
  :func:`~apm_cli.utils.path_security.ensure_path_within` so that even a
  poisoned plan entry cannot delete outside the project root.
- Directory deletion is routed through :func:`~apm_cli.utils.path_security.safe_rmtree`
  which also calls ``ensure_path_within``.
- Parent-directory cleanup (:func:`_cleanup_empty_parents`) is
  containment-checked at every iteration step.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from apm_cli.core.remediation import (
    SKILL_PATH_MIGRATION_CONFLICT,
    SKILL_PATH_MIGRATION_LEGACY,
    either_sentence,
)
from apm_cli.integration.skill_layout import (
    legacy_skill_roots,
    legacy_skill_split,
    linked_below,
)
from apm_cli.integration.write_seam import record_after_write, record_before_write
from apm_cli.utils.path_security import (
    PathTraversalError,
    ensure_path_within,
    safe_rmtree,
    strip_extended_prefix_text,
    validate_path_segments,
)

if TYPE_CHECKING:
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.integration.cleanup import DeploymentEvidence

_log = logging.getLogger(__name__)


# ------------------------------------------------------------------
# Shared message templates (single source of truth — H6)
# ------------------------------------------------------------------
MIGRATION_SUMMARY_TEMPLATE = (
    "Migrated {count} skill file(s) from legacy per-client paths to .agents/skills/"
)
COLLISION_HEADER_TEMPLATE = (
    "Skill path migration skipped: {count} file(s) at .agents/skills/ "
    "already exist with different content."
)
COLLISION_DETAIL_TEMPLATE = "  {dst_path} conflicts with {src_path} (from {dep_name})"
COLLISION_HINT = either_sentence(SKILL_PATH_MIGRATION_CONFLICT, SKILL_PATH_MIGRATION_LEGACY)
LINKED_REASON = "a folder on its path is a link APM did not create"
# The user-scope reach of legacy retirement keeps a folder for these (#6254).
EXTRA_FILES_REASON = "it holds files APM did not write there"
OUTSIDE_ROOT_REASON = "it is not inside its legacy skill folder"
UNVERIFIED_REASON = "it is not byte-identical to the copy APM wrote to {dst}"
SOURCE_KEPT_REASON = "it holds a local source apm.yml declares"


def _warn_kept_user_folder(path: str, reason: str) -> None:
    """Name a user-scope legacy folder kept by :func:`gate_user_legacy_plans` (#6254)."""
    from apm_cli.core.remediation import KEPT_LINK_REMOVE_YOURSELF, kept_note
    from apm_cli.utils.console import _rich_warning
    from apm_cli.utils.diagnostics import printable_ascii_text

    linked = " is a link to " in reason
    next_step = KEPT_LINK_REMOVE_YOURSELF if linked else None
    if next_step is None:
        _warn_kept(path, reason)
        return
    _rich_warning(kept_note(printable_ascii_text(path), reason, next_step), symbol="warning")


def _warn_kept(path: str, reason: str) -> None:
    from apm_cli.core.remediation import KEPT_DELETE_MANUALLY, kept_note
    from apm_cli.utils.console import _rich_warning
    from apm_cli.utils.diagnostics import printable_ascii_text

    subject = printable_ascii_text(path)
    _rich_warning(kept_note(subject, reason, KEPT_DELETE_MANUALLY), symbol="warning")


@dataclass(frozen=True)
class MigrationPlan:
    """A single file that needs to be migrated (old path deleted)."""

    src_path: str
    """Workspace-relative POSIX path of the legacy deployed file."""

    dst_path: str
    """Expected workspace-relative POSIX path under ``.agents/skills/``."""

    dep_name: str
    """Dependency key from the lockfile that owns this file."""

    recorded: bool = True
    """False for an on-disk legacy folder the lockfile no longer records (#5830)."""


@dataclass
class MigrationResult:
    """Outcome of executing a migration plan."""

    deleted: list[str] = field(default_factory=list)
    """Legacy paths successfully removed from disk."""

    failed: list[str] = field(default_factory=list)
    """Legacy paths that raised during deletion (retained for retry)."""

    kept: list[str] = field(default_factory=list)
    """Unrecorded legacy folders kept because evidence did not prove them (#5830)."""

    skipped_no_file: list[str] = field(default_factory=list)
    """Legacy paths already absent from disk (no-op)."""

    updated_deps: set[str] = field(default_factory=set)
    """Dependency keys whose ``deployed_files`` were mutated."""


def detect_legacy_skill_deployments(
    lockfile: LockFile,
    project_root: Path,
    roots: Iterable[tuple[str, str]] | None = None,
) -> list[MigrationPlan]:
    """Scan the lockfile for deployed_files under a legacy per-client skill root.

    Returns a list of :class:`MigrationPlan` entries, one per recorded file or
    skill directory (APM <= 0.11 recorded skills as directories) that should be
    migrated. The caller decides whether to act on the plan. *roots* defaults
    to the project-scope legacy roots (:func:`legacy_skill_roots`).
    """
    plans: list[MigrationPlan] = []
    roots = tuple(legacy_skill_roots(user_scope=False) if roots is None else roots)

    for dep_key, dep in lockfile.dependencies.items():
        for rel_path in dep.deployed_files:
            split = legacy_skill_split(rel_path, roots)
            if split is None:
                continue
            converged, suffix = split

            # B1: reject path-traversal in lockfile-recorded paths.
            try:
                validate_path_segments(rel_path, context="legacy skill path")
                validate_path_segments(suffix, context="migrated skill suffix")
            except PathTraversalError:
                _log.warning("Skipping legacy path with traversal segments: %s", rel_path)
                continue

            # e.g. ".github/skills/my-skill/SKILL.md" -> ".agents/skills/my-skill/SKILL.md"
            dst = f"{converged}/{suffix}"
            plans.append(
                MigrationPlan(src_path=rel_path.rstrip("/"), dst_path=dst, dep_name=dep_key)
            )

    return plans


def _reported_messages(diagnostics: Any) -> tuple[str, ...]:
    """Messages this install already reported, so a kept folder is named once."""
    if diagnostics is None:
        return ()
    groups = diagnostics.by_category().values()
    return tuple(item.message for items in groups for item in items)


def _legacy_folder(path: str, roots: Iterable[tuple[str, str]]) -> str:
    """Return ``<legacy root>/<name>`` for a legacy path (a skill folder or a member)."""
    split = legacy_skill_split(path, roots)
    if split is None:
        return path.rstrip("/")
    value = path.replace("\\", "/").rstrip("/")
    return value[: len(value) - len(split[1])] + split[1].split("/", 1)[0]


def detect_unrecorded_legacy_skill_dirs(
    deploy_root: Path,
    roots: Iterable[tuple[str, str]],
    deployed: Mapping[str, Iterable[str]],
    recorded: Iterable[str],
) -> list[MigrationPlan]:
    """Plan legacy copies of skills this install deploys that no lockfile row names (#5830).

    Only ``<legacy root>/<name>`` is examined, for each skill *name* this
    install deployed under the matching converged root (*deployed* maps
    package keys to their deployed paths). Each legacy root costs one
    ``scandir`` (a missing root ends there) and no per-name ``stat``; a
    symlink or anything that is not a directory is never planned. Deletion
    stays gated by the deployment evidence in :func:`execute_migration`.
    """
    roots = tuple(roots)
    claimed: set[str] = set()
    for path in recorded:
        split = legacy_skill_split(path, roots)
        if split is not None:
            folder = path.replace("\\", "/").rstrip("/")
            claimed.add(folder[: len(folder) - len(split[1])] + split[1].split("/", 1)[0])
    owners: dict[str, dict[str, str]] = {}
    for dep_key, paths in sorted(deployed.items()):
        for path in paths:
            value = path.replace("\\", "/")
            for _legacy, converged in roots:
                prefix = f"{converged}/"
                if value.startswith(prefix) and (name := value[len(prefix) :].split("/", 1)[0]):
                    owners.setdefault(converged, {}).setdefault(name, dep_key)
    plans: list[MigrationPlan] = []
    for legacy, converged in roots:
        names = owners.get(converged)
        if not names:
            continue
        try:
            with os.scandir(deploy_root / legacy) as entries:
                present = {
                    entry.name
                    for entry in entries
                    if entry.name in names and entry.is_dir(follow_symlinks=False)
                }
        except OSError:
            continue
        for name in sorted(present):
            src = f"{legacy}/{name}"
            if src in claimed:
                continue
            try:
                validate_path_segments(src, context="legacy skill path")
            except PathTraversalError:
                continue
            plans.append(
                MigrationPlan(
                    src_path=src,
                    dst_path=f"{converged}/{name}",
                    dep_name=names[name],
                    recorded=False,
                )
            )
    return plans


def check_collisions(
    plans: list[MigrationPlan],
    project_root: Path,
) -> list[str]:
    """Check whether any migration destination already exists AND differs.

    Returns a list of human-readable collision descriptions.  An empty list
    means no collisions -- safe to proceed.

    If the destination file already exists with identical content, that is NOT
    a collision (the integrate phase already wrote it).
    """
    collisions: list[str] = []
    for plan in plans:
        src_abs = project_root / plan.src_path
        dst_abs = project_root / plan.dst_path
        if not dst_abs.exists():
            # Destination doesn't exist yet -- the integrate phase will create
            # it, or the file has already been cleaned up.  Not a collision.
            continue
        if not src_abs.exists():
            # Source is already gone -- nothing to collide with.
            continue
        # Both exist -- compare content.
        try:
            if src_abs.read_bytes() == dst_abs.read_bytes():
                continue  # Identical content: not a real collision.
        except OSError:
            pass  # Fall through to report collision on I/O error.
        collisions.append(f"{plan.src_path} -> {plan.dst_path} (dep: {plan.dep_name})")
    return collisions


def _canonical_verified(project_root: Path, plan: MigrationPlan) -> bool:
    """The new copy exists, is no link, and every legacy file hash-equals its twin."""

    try:
        return _canonical_matches(project_root, plan)
    except OSError:
        return False


def _canonical_matches(project_root: Path, plan: MigrationPlan) -> bool:
    from apm_cli.utils.content_hash import compute_file_hash

    src, dst = project_root / plan.src_path, project_root / plan.dst_path
    if linked_below(project_root, dst) or not os.path.lexists(dst):
        return False
    if src.is_file():
        return dst.is_file() and compute_file_hash(src) == compute_file_hash(dst)
    pairs = [
        (Path(current, name), dst / Path(current, name).relative_to(src))
        for current, _dirs, files in os.walk(src, followlinks=False)
        for name in files
    ]
    return dst.is_dir() and all(
        not twin.is_symlink()
        and twin.is_file()
        and compute_file_hash(old) == compute_file_hash(twin)
        for old, twin in pairs
    )


def execute_migration(
    plans: list[MigrationPlan],
    lockfile: LockFile,
    project_root: Path,
    *,
    evidence: DeploymentEvidence,
    verify_canonical: bool = False,
    user_scope: bool = False,
) -> MigrationResult:
    """Delete legacy files and update lockfile ``deployed_files`` in place.

    For each plan entry:

    1. Delete the legacy file from disk via :func:`safe_rmtree`, only when
       *evidence* proves APM deployed every byte of it (#3701); otherwise the
       path is kept, reported in ``failed`` and its lockfile row retained.
    2. Remove the old path from ``deployed_files`` on the owning dependency.
    3. Add the new ``.agents/skills/`` path if not already present.
    4. Mirror changes in ``local_deployed_files`` / ``local_deployed_file_hashes``
       when the path originates from the synthesized self-entry (local bundles).

    The lockfile object is mutated in place; the caller is responsible for
    persisting it to disk afterwards.

    Returns a :class:`MigrationResult` summarizing what happened.
    """
    result = MigrationResult()
    plans = _release_declared_sources(plans, project_root, user_scope, result)

    for plan in plans:
        abs_path = project_root / plan.src_path

        if not abs_path.exists():
            result.skipped_no_file.append(plan.src_path)
            # Still update lockfile even if file is gone -- the path entry
            # is stale and should point to the new location.
            if plan.recorded:
                _update_lockfile_entry(lockfile, plan, result)
            continue

        try:
            # B1: containment guard before any disk mutation.
            ensure_path_within(abs_path, project_root)
            if not evidence.authorizes(plan.src_path, abs_path, rendered_as=plan.dst_path):
                from apm_cli.core.remediation import (
                    KEPT_DELETE_MANUALLY,
                    KEPT_UNPROVEN_REASON,
                    kept_note,
                )
                from apm_cli.utils.console import _rich_warning

                _rich_warning(
                    kept_note(plan.src_path, KEPT_UNPROVEN_REASON, KEPT_DELETE_MANUALLY),
                    symbol="warning",
                )
                # An unrecorded folder is re-examined each install, not retried.
                (result.failed if plan.recorded else result.kept).append(plan.src_path)
                continue
            if verify_canonical and not _canonical_verified(project_root, plan):
                # Immediately before removal (#6254): the new copy, not the plan, decides.
                _warn_kept(
                    str(abs_path),
                    UNVERIFIED_REASON.format(dst=project_root / plan.dst_path),
                )
                result.kept.append(plan.src_path)
                continue
            record_before_write(abs_path, expected="absent")
            if abs_path.is_file():
                abs_path.unlink()
            else:
                safe_rmtree(abs_path, project_root)
            record_after_write(abs_path)
            result.deleted.append(plan.src_path)
            _cleanup_empty_parents(abs_path, project_root)
        except (OSError, PathTraversalError) as exc:
            if not plan.recorded:
                # Outside the project through a link: user content. Any other
                # failure names its own error; the folder is re-examined next run.
                linked = isinstance(exc, PathTraversalError)
                _warn_kept(
                    plan.src_path,
                    LINKED_REASON
                    if linked
                    else f"could not remove it ({exc.strerror or type(exc).__name__})",
                )
                result.kept.append(plan.src_path)
                continue
            result.failed.append(plan.src_path)
            continue  # Don't update lockfile for failed deletions.

        if plan.recorded:
            _update_lockfile_entry(lockfile, plan, result)

    if result.updated_deps:
        from apm_cli.core.deployment_ledger import DeploymentLedgerCodec

        DeploymentLedgerCodec.refresh_from_legacy(lockfile)
    return result


def _update_lockfile_entry(
    lockfile: LockFile,
    plan: MigrationPlan,
    result: MigrationResult,
) -> None:
    """Swap src_path -> dst_path in the dependency's deployed_files.

    Also mirrors the change into ``lockfile.local_deployed_files`` /
    ``local_deployed_file_hashes`` when the path appears there (local
    bundles use the flat fields as source of truth for serialization).
    """
    dep = lockfile.dependencies.get(plan.dep_name)
    if dep is None:
        return

    files = dep.deployed_files
    if plan.src_path in files:
        files.remove(plan.src_path)
    if plan.dst_path not in files:
        files.append(plan.dst_path)

    # Mirror the swap in deployed_file_hashes if present.
    hashes = dep.deployed_file_hashes
    if plan.src_path in hashes:
        hash_val = hashes.pop(plan.src_path)
        if plan.dst_path not in hashes:
            hashes[plan.dst_path] = hash_val

    # Keep the flat local ownership view in sync through its canonical owner.
    lockfile.rename_local_deployed_path(plan.src_path, plan.dst_path)

    result.updated_deps.add(plan.dep_name)


def _cleanup_empty_parents(deleted_path: Path, base_dir: Path) -> None:
    """Remove empty parent directories up to but not including *base_dir*."""
    parent = deleted_path.parent
    base_resolved = base_dir.resolve()
    while parent.resolve() != base_resolved:
        try:
            # H8: containment guard before rmdir.
            ensure_path_within(parent, base_dir)
            if parent.is_dir() and not any(parent.iterdir()):
                record_before_write(parent, expected="absent")
                parent.rmdir()
                record_after_write(parent)
            else:
                break
        except (OSError, PathTraversalError):
            break
        parent = parent.parent


def run_skill_path_migration(ctx: Any) -> None:
    """Migrate legacy skill deployments recorded in the existing lockfile (#737), and
    proven legacy copies of deployed skills that no lockfile row names (#5830)."""
    from apm_cli.utils.console import _rich_error, _rich_info, _rich_warning

    if ctx.dry_run:
        return
    from apm_cli.core.scope import is_user_scope

    # A loose file a parked native replacement keeps stays where it was (#5092).
    kept = getattr(ctx, "parked_native_kept_values", frozenset())
    user_scope = is_user_scope(getattr(ctx, "scope", None))
    roots = legacy_skill_roots(user_scope=user_scope)
    detected = [
        plan
        for plan in detect_legacy_skill_deployments(ctx.existing_lockfile, ctx.project_root, roots)
        if plan.src_path not in kept
    ]
    # Legacy copies an older install left without a lockfile row (#5830).
    unrecorded = detect_unrecorded_legacy_skill_dirs(
        ctx.project_root,
        roots,
        getattr(ctx, "package_deployed_files", {}) or {},
        (
            path
            for dep in ctx.existing_lockfile.dependencies.values()
            for path in dep.deployed_files
        ),
    )
    unrecorded = [plan for plan in unrecorded if plan.src_path not in kept]
    # Never through a link APM did not create, at either scope (#5830): at most
    # one lstat per path component below the scope root, per candidate folder.
    linked: set[str] = set()
    if user_scope:
        # The user-scope reach's one link owner (#6453): same check, same kept line.
        paths = (plan.src_path for plan in (*detected, *unrecorded))
        linked.update(linked_user_legacy_folders(ctx.project_root, paths))
    reported = _reported_messages(getattr(ctx, "diagnostics", None))
    for plan in () if user_scope else (*detected, *unrecorded):
        folder = _legacy_folder(plan.src_path, roots)
        if folder not in linked and linked_below(ctx.project_root, ctx.project_root / folder):
            linked.add(folder)
            # The cleanup phase may already have named a recorded folder it kept.
            if not any(folder in message for message in reported):
                _warn_kept(folder, LINKED_REASON)
    detected = [p for p in detected if _legacy_folder(p.src_path, roots) not in linked]
    unrecorded = [p for p in unrecorded if _legacy_folder(p.src_path, roots) not in linked]
    if user_scope:
        # A folder holding a user's file stays whole on every install route (#6254).
        linked.update(
            keep_user_legacy_folders(
                (plan.src_path for plan in (*detected, *unrecorded)), ctx.project_root
            )
        )
        detected = [p for p in detected if _legacy_folder(p.src_path, roots) not in linked]
        unrecorded = [p for p in unrecorded if _legacy_folder(p.src_path, roots) not in linked]
    # A recorded legacy directory still on disk is stale for the cleanup phase,
    # which already removed or kept it member by member: never decide it twice.
    # A recorded file the cleanup phase kept (edited, or not proven APM's) was
    # already named there, so it is not a migration collision either (#5831).
    retained = getattr(ctx, "package_cleanup_retained", None) or {}
    recorded_plans = [
        p
        for p in detected
        if not (ctx.project_root / p.src_path).is_dir()
        and p.src_path not in retained.get(p.dep_name, {})
    ]
    plans = recorded_plans + unrecorded
    if not plans:
        return
    collisions = check_collisions(recorded_plans, ctx.project_root)
    if collisions:
        # H2: collision is an error, not a warning.
        _rich_error(COLLISION_HEADER_TEMPLATE.format(count=len(collisions)), symbol="error")
        for collision in collisions:
            _rich_error(f"  {collision}", symbol="error")
        # H5: actionable next-step hint.
        _rich_info(COLLISION_HINT, symbol="info")
        # H2: surface via DiagnosticCollector.
        if ctx.diagnostics:
            for collision in collisions:
                ctx.diagnostics.error(
                    f"Skill migration collision: {collision}",
                    package="skill-path-migration",
                )
        return
    from apm_cli.install.phases.cleanup import deployment_evidence
    from apm_cli.integration.protected_sources import (
        forget_resolved_sources,
        note_resolved_sources,
    )

    token = note_resolved_sources(ctx)  # a new transitive local source counts (#6553)
    try:
        result = execute_migration(
            plans,
            ctx.existing_lockfile,
            ctx.project_root,
            evidence=deployment_evidence(ctx),
            user_scope=user_scope,
        )
    finally:
        forget_resolved_sources(token)
    total = len(result.deleted) + len(result.skipped_no_file)
    if total > 0:
        # H3: suppress info when quiet.
        if not (ctx.logger and getattr(ctx.logger, "_quiet", False)):
            _rich_info(MIGRATION_SUMMARY_TEMPLATE.format(count=total), symbol="info")
        # H4: enumerate deleted paths when verbose.
        if ctx.verbose and result.deleted:
            for deleted in result.deleted:
                _rich_info(f"  removed {deleted}", symbol="info")
    if result.failed:
        _rich_warning(
            f"  {len(result.failed)} file(s) could not be deleted (will retry next install)",
            symbol="warning",
        )


def _release_declared_sources(
    plans: list[MigrationPlan], project_root: Path, user_scope: bool, result: MigrationResult
) -> list[MigrationPlan]:
    """The plans left once every plan whose removal could delete a declared local source
    is kept, named once per legacy folder, with that source's receipts retired (#6553).

    The one deletion owner (:func:`execute_migration`) calls this before any delete, so
    every migration entrypoint (install, bundle install) is covered by construction:
    a ``--legacy-skill-paths`` source deployed onto itself, and an unrecorded legacy
    folder holding a declared source below it, are never removed.
    """
    from apm_cli.integration.protected_sources import (
        guards_removal,
        retire_held_source_receipts,
    )

    held = {p.src_path for p in plans if guards_removal(project_root, p.src_path, user_scope)}
    if not held:
        return plans
    retire_held_source_receipts(project_root, sorted(held), user_scope)
    roots = legacy_skill_roots(user_scope=user_scope)
    named: set[str] = set()
    for plan in plans:
        folder = _legacy_folder(plan.src_path, roots)
        if plan.src_path in held and folder not in named:
            named.add(folder)
            _warn_kept(folder, SOURCE_KEPT_REASON)
    result.kept.extend(sorted(held))
    return [p for p in plans if p.src_path not in held]


def _link_target(path: Path) -> str:
    try:
        target = os.readlink(path)
    except OSError:
        return "a target APM cannot read"
    # Shown to the user: Windows reports links and junctions with the \\?\ prefix.
    return strip_extended_prefix_text(target)


def _raise(error: OSError) -> None:
    raise error


def _link_in(home: Path, folder: Path) -> tuple[Path, str] | None:
    """The first link on the way to or inside *folder*, and its target.

    Each component, above and below *folder*, is judged by the path-security
    owner's ``is_link_stat`` (a symlink or a name-surrogate reparse point such
    as a Windows junction), one ``lstat`` each; the walk never follows one.
    Unlike #5830's path, the user-scope reach never deletes through it (#6254).
    """
    from itertools import chain

    from apm_cli.utils.path_security import is_link_stat

    ancestors = [
        home.joinpath(*folder.relative_to(home).parts[: n + 1])
        for n in range(len(folder.relative_to(home).parts))
    ]
    below = (
        Path(here, name)
        for here, dirs, files in os.walk(folder, followlinks=False, onerror=_raise)
        for name in (*dirs, *files)
    )
    for path in chain(ancestors, below):
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            continue
        if is_link_stat(info):
            return path, _link_target(path)
    return None


def _link_reason(home: Path, folder_abs: Path) -> str | None:
    """The kept reason for a user-scope legacy folder reached through a link, else None.

    The one link verdict of the user-scope reach (#6254): every path that retires
    a legacy skill folder under ``$HOME`` keeps and names it this way (#6453).
    """
    link = _link_in(home, folder_abs)
    if link is None:
        return None
    where = "it" if link[0] == folder_abs else str(link[0])
    return f"{where} is a link to {link[1]}"


def _name_linked_user_folder(home: Path, folder: str, reason: str) -> None:
    """Name a kept linked legacy folder once per command, whichever path met it first."""
    from apm_cli.core.invocation_memo import invocation_memo

    named = invocation_memo("user-legacy-links-kept")
    if named is not None:
        if folder in named:
            return
        named[folder] = True
    _warn_kept_user_folder(str(home / folder), reason)


def linked_user_legacy_folders(home: Path, paths: Iterable[str]) -> dict[str, str]:
    """User-scope legacy skill folders holding *paths* that a link reaches (#6453).

    Each is kept and named once with its link target: neither the stale-file
    cleanup nor the migration ever deletes through it. Returns ``folder -> reason``.
    """
    from apm_cli.core.invocation_memo import invocation_memo

    roots = legacy_skill_roots(user_scope=True)
    # One walk per folder per command: the cleanup phase and the migration both ask.
    memo = invocation_memo("user-legacy-link-verdicts")
    verdicts: dict[str, str | None] = {} if memo is None else memo
    asked: set[str] = set()
    for path in paths:
        if legacy_skill_split(path, roots) is None:
            continue
        folder = _legacy_folder(path, roots)
        asked.add(folder)
        if folder in verdicts:
            continue
        try:
            reason = _link_reason(home, home / folder)
        except FileNotFoundError:
            reason = None  # nothing on disk to delete through
        except OSError as exc:  # unreadable: keep and name it, never fail the install
            reason = f"APM could not read it ({exc.strerror or type(exc).__name__})"
        verdicts[folder] = reason
        if reason is not None:
            _name_linked_user_folder(home, folder, reason)
    return {folder: verdicts[folder] for folder in asked if verdicts[folder] is not None}


def _files_below(folder: Path, home: Path) -> set[str]:
    return {
        Path(current, name).relative_to(home).as_posix()
        for current, _dirs, files in os.walk(folder, followlinks=False, onerror=_raise)
        for name in files
    }


def _folder_kept_reason(
    folder: str,
    members: list[MigrationPlan],
    home: Path,
    roots: tuple[tuple[str, str], ...],
    rendered: Mapping[str, str],
    *,
    written: bool,
) -> str | None:
    """Why the legacy *folder* must stay, or None when every condition holds."""
    from apm_cli.utils.content_hash import compute_file_hash

    if not os.path.lexists(home / folder):
        return None  # nothing on disk: only the lockfile row moves
    shape = _folder_shape_reason(folder, {plan.src_path for plan in members}, home, roots)
    if shape is not None:
        return shape
    for plan in members:
        src = home / plan.src_path
        pairs = (
            [(src, plan.dst_path)]
            if src.is_file()
            else [
                (home / path, f"{plan.dst_path}/{path[len(plan.src_path) + 1 :]}")
                for path in sorted(_files_below(src, home))
            ]
        )
        for legacy, dst in pairs:
            digest = compute_file_hash(legacy)
            canonical = home / dst
            if rendered.get(dst) != digest or (
                written
                and (
                    canonical.is_symlink()
                    or not canonical.is_file()
                    or compute_file_hash(canonical) != digest
                )
            ):
                return UNVERIFIED_REASON.format(dst=canonical)
    return None


def _folder_shape_reason(
    folder: str, recorded: set[str], home: Path, roots: tuple[tuple[str, str], ...]
) -> str | None:
    """Why an existing legacy *folder* must stay whole whatever replaces it: a link
    on its path, a place outside its legacy root, or a file APM did not write."""
    folder_abs = home / folder
    linked = _link_reason(home, folder_abs)
    if linked is not None:
        return linked
    legacy_root = next((old for old, _new in roots if folder.startswith(f"{old}/")), None)
    try:
        if legacy_root is None:
            raise PathTraversalError(folder)
        ensure_path_within(folder_abs, home / legacy_root)
    except PathTraversalError:
        return OUTSIDE_ROOT_REASON
    if any(
        path not in recorded and not any(path.startswith(f"{r}/") for r in recorded)
        for path in _files_below(folder_abs, home)
    ):
        return EXTRA_FILES_REASON
    return None


def keep_user_legacy_folders(paths: Iterable[str], home: Path) -> set[str]:
    """The user-scope legacy skill folders holding *paths* (relative to *home*) that
    stay whole, each named once: one outside its legacy root or holding a file APM
    did not write there (#6254). The declared install route asks this before its
    per-file migration, so both install routes keep the same folders."""
    roots = legacy_skill_roots(user_scope=True)
    by_folder: dict[str, set[str]] = {}
    for path in paths:
        if legacy_skill_split(path, roots) is not None:
            by_folder.setdefault(_legacy_folder(path, roots), set()).add(path)
    kept: set[str] = set()
    for folder, recorded in sorted(by_folder.items()):
        if not os.path.lexists(home / folder):
            continue
        try:
            reason = _folder_shape_reason(folder, recorded, home, roots)
        except OSError as exc:  # unreadable: keep and name it, never fail the install
            reason = f"APM could not read it ({exc.strerror or type(exc).__name__})"
        if reason is not None:
            _warn_kept_user_folder(str(home / folder), reason)
            kept.add(folder)
    return kept


def gate_user_legacy_plans(
    plans: list[MigrationPlan],
    home: Path,
    rendered: Mapping[str, str],
    *,
    written: bool,
) -> tuple[list[MigrationPlan], dict[str, str]]:
    """The user-scope reach of legacy skill retirement (#6254), folder by folder.

    A legacy folder (``<legacy root>/<skill>`` under *home*) may go only when it
    is no link and holds none, sits inside its legacy root, holds only files
    the lockfile records, and each one is byte-identical to its canonical copy:
    the *rendered* hash this run writes (``claim -> sha256:``) and, once
    *written*, the file on disk. Returns the plans that may proceed to the
    evidence-gated :func:`execute_migration`, and each kept folder with its reason.
    """
    roots = legacy_skill_roots(user_scope=True)
    by_folder: dict[str, list[MigrationPlan]] = {}
    for plan in plans:
        by_folder.setdefault(_legacy_folder(plan.src_path, roots), []).append(plan)
    allowed: list[MigrationPlan] = []
    kept: dict[str, str] = {}
    for folder, members in by_folder.items():
        try:
            reason = _folder_kept_reason(folder, members, home, roots, rendered, written=written)
        except OSError as exc:  # unreadable: keep and name it, never fail the install
            reason = f"APM could not read it ({exc.strerror or type(exc).__name__})"
        if reason is None:
            allowed.extend(members)
        else:
            kept[folder] = reason
    return allowed, kept


def preview_bundle_legacy_skills(
    home: Path, rendered: Mapping[str, str], logger: Any, *, enabled: bool
) -> None:
    """``apm install -g <bundle> --dry-run``: name each legacy path the real run removes."""
    from apm_cli.core.remediation import KEPT_DELETE_MANUALLY, would_keep_note
    from apm_cli.core.scope import InstallScope, get_apm_dir
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path

    lockfile = LockFile.read(get_lockfile_path(get_apm_dir(InstallScope.USER))) if enabled else None
    if lockfile is None:
        return
    plans = detect_legacy_skill_deployments(lockfile, home, legacy_skill_roots(user_scope=True))
    allowed, kept = gate_user_legacy_plans(plans, home, rendered, written=False)
    for plan in allowed:
        if (home / plan.src_path).exists():
            logger.dry_run_notice(f"Would remove {home / plan.src_path}")
    for folder, reason in sorted(kept.items()):
        logger.dry_run_notice(would_keep_note(str(home / folder), reason, KEPT_DELETE_MANUALLY))


def migrate_bundle_legacy_skills(
    lockfile,
    project_root: Path,
    migration_evidence,
    migration_diagnostics,
    logger,
    *,
    user_scope: bool,
    rendered: Mapping[str, str] | None = None,
) -> list[str]:
    """Auto-migrate legacy per-client skill paths (#737); return the kept ones (#4360).

    After deploying new .agents/skills/ files, detect and clean up any legacy
    paths (e.g. .github/skills/, or ~/.config/opencode/skills/ at user scope,
    #6254) still recorded in the lockfile from a previous --legacy-skill-paths
    install, through the scope's legacy roots.
    """
    from apm_cli.utils.console import _rich_error, _rich_info

    _plans = detect_legacy_skill_deployments(
        lockfile, project_root, legacy_skill_roots(user_scope=user_scope)
    )
    if user_scope:
        # The user-scope reach runs only under -g, folder by folder (#6254).
        _plans, _kept = gate_user_legacy_plans(_plans, project_root, rendered or {}, written=True)
        for _folder, _reason in sorted(_kept.items()):
            _warn_kept_user_folder(str(project_root / _folder), _reason)
    if _plans:
        _colls = check_collisions(_plans, project_root)
        if _colls:
            # H2: collision is an error.
            _rich_error(
                COLLISION_HEADER_TEMPLATE.format(count=len(_colls)),
                symbol="error",
            )
            # M2: enumerate each collision (parity with pipeline).
            for _plan in _plans:
                for _cd in _colls:
                    if _plan.dst_path in _cd:
                        _rich_error(
                            COLLISION_DETAIL_TEMPLATE.format(
                                dst_path=_plan.dst_path,
                                src_path=_plan.src_path,
                                dep_name=_plan.dep_name,
                            ),
                            symbol="error",
                        )
                        break
            _rich_info(COLLISION_HINT, symbol="info")
            # A legacy copy unlike this bundle's render may hold edits (#4360).
            return [
                _plan.src_path
                for _plan in _plans
                if any(_plan.dst_path in _cd for _cd in _colls)
                and not migration_evidence.authorizes(_plan.src_path, project_root / _plan.src_path)
            ]
        else:
            _mig_result = execute_migration(
                _plans,
                lockfile,
                project_root,
                evidence=migration_evidence,
                verify_canonical=user_scope,
                user_scope=user_scope,
            )
            migration_diagnostics.render_summary()
            _total = len(_mig_result.deleted) + len(_mig_result.skipped_no_file)
            if _total:
                _rich_info(
                    MIGRATION_SUMMARY_TEMPLATE.format(count=_total),
                    symbol="info",
                )
            if (user_scope or getattr(logger, "verbose", False)) and _mig_result.deleted:
                for _dp in _mig_result.deleted:
                    # A removal under $HOME is always named, by absolute path (#6254).
                    _rich_info(
                        f"  removed {project_root / _dp if user_scope else _dp}", symbol="info"
                    )
            return _mig_result.failed

    return []
