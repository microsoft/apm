"""The local sources a project declares, which cleanup never deletes (#6553).

A local dependency (or a replacement with a local source) may live where a
harness reads it, for example ``path: ./.claude/skills/review``. Its folder is
then both the package source and its own deployment, so no cleanup caller
(stale-file cleanup, receipt orphans, prune) may delete a path at or below it,
whatever dependency key the caller passes. The set is built once per command
(an invocation memo) and scope from the canonical local-source resolver
(:func:`~apm_cli.deps.path_anchoring.resolve_local_dep_dirs`) over the
lockfile (its staged view and the committed run-start bytes, so an
uninstalled dependency's source still counts) plus the manifest's effective
local sources (replacements included, before any lock records them), so each
source is canonicalized once. Every per-path check is then lexical and
case-folded: one set lookup per ancestor of the path, with no filesystem call.
A false match only releases a claim and never deletes.
"""

from __future__ import annotations

import os
import posixpath
from pathlib import Path

from apm_cli.core.invocation_memo import invocation_memo

_COWORK_ROOT = ("cowork-root",)
_RESOLVED = ("resolved-sources",)
_UNSEEN = object()


def _key(path: str) -> str:
    return posixpath.normpath(path.replace("\\", "/")).casefold()


def _lexical(anchor: Path, local_path: str) -> str:
    expanded = os.path.expanduser(local_path)
    joined = expanded if os.path.isabs(expanded) else os.path.join(anchor, expanded)
    return _key(joined)


def _lock_views(path: Path) -> list:
    """The lockfile this command started with, plus its current view once it changed.

    The run-start view reuses the pipeline's own first read (no filesystem call);
    a lockfile the command never read is read once. It still names a dependency
    the command removed, whether the removal is staged (uninstall) or already
    flushed (prune). The current view is read only when the command staged or
    wrote the lockfile.
    """
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.deps.lockfile_read_memo import run_start_read, written_this_command
    from apm_cli.deps.lockfile_regular import read_lockfile_text
    from apm_cli.deps.lockfile_write_authority import has_staged_lockfile

    staged = has_staged_lockfile(path) is not None
    views = [LockFile.read(path)] if staged or written_this_command(path) else []
    run_start = run_start_read(path)
    if run_start is None and staged:
        try:
            text = read_lockfile_text(path)
            run_start = LockFile.from_yaml(text) if text else None
        except FileNotFoundError:
            run_start = None
    elif run_start is None and not views:
        run_start = LockFile.read(path)
    return [*views, run_start]


def _canonical(reference, anchor: Path) -> str:
    """A manifest-local source through the local-source owner: one realpath, links resolved."""
    from apm_cli.deps.lockfile import LockedDependency
    from apm_cli.deps.path_anchoring import resolve_local_dep_dir

    anchored = getattr(reference, "anchored_local_path", None)
    try:
        if anchored:  # a transitive edge: anchored at its declaring package, root-relative
            expanded = os.path.expanduser(anchored)
            return _key(os.path.realpath(os.path.join(anchor, expanded)))
        locked = LockedDependency.from_dependency_ref(
            reference, resolved_commit=None, depth=1, resolved_by=None
        )
        return _key(str(resolve_local_dep_dir(locked, None, anchor)))
    except Exception:  # unresolvable: the lexical spelling still applies
        return ""


def _declared_source_keys(anchor: Path, manifest_anchor: Path | None = None) -> set[str]:
    """Each local source the lockfile at *anchor* or the manifest declares, as compare keys.

    The manifest is read at *manifest_anchor* (the source root, which ``install --root``
    keeps apart from the deploy root holding the lock), else at *anchor*. Locked
    sources come canonical from the resolver (one realpath each); every declared
    spelling is also kept lexically, so no extra filesystem call is made.
    """
    manifest_anchor = manifest_anchor or anchor
    from apm_cli.core.scope import manifest_file
    from apm_cli.deps.lockfile import get_lockfile_path
    from apm_cli.deps.path_anchoring import resolve_local_dep_dirs
    from apm_cli.models.apm_package import APMPackage
    from apm_cli.models.dependency.replacement import project_manifest_dependencies

    keys: set[str] = set()
    lock_path = get_lockfile_path(anchor)
    try:
        views = _lock_views(lock_path)
    except Exception:  # an unreadable lock protects nothing it cannot name
        views = []
    for lockfile in views:
        try:
            if lockfile is not None:
                # Lock rows are spelled from the source root (install --root keeps it apart).
                resolved = resolve_local_dep_dirs(lockfile, manifest_anchor).values()
                keys.update(_key(str(path)) for path in resolved)
                keys.update(
                    _lexical(manifest_anchor, row.local_path)
                    for row in lockfile.get_package_dependencies()
                    if row.source == "local" and row.local_path and not row.resolved_by
                )
        except Exception:  # an unreadable lock protects nothing it cannot name
            pass
    try:
        package = APMPackage.from_apm_yml(manifest_file(manifest_anchor), create_config=False)
        for reference in project_manifest_dependencies(package):
            spelling = reference.anchored_local_path or reference.local_path
            if reference.is_local and spelling:
                keys.add(_lexical(manifest_anchor, spelling))
                keys.add(_canonical(reference, manifest_anchor))
    except Exception:  # no or unparsable manifest: the lockfile still applies
        pass
    keys.discard("")  # an unresolvable canonical spelling names nothing
    return keys


def _protected(project_root: Path, user_scope: bool) -> tuple[frozenset[str], str]:
    """The declared sources and the real root, once per command (none outside one)."""
    memo = invocation_memo("protected_sources")
    cache_key = (str(project_root), user_scope)
    cached = None if memo is None else memo.get(cache_key)
    if cached is None:
        from apm_cli.core.scope import InstallScope, get_apm_dir, get_source_root_override

        anchor = get_apm_dir(InstallScope.USER) if user_scope else project_root
        # install --root DIR: the lock is under DIR, apm.yml stays at the source root.
        keys = _declared_source_keys(anchor, None if user_scope else get_source_root_override())
        keys |= memo.get(_RESOLVED, frozenset()) if memo is not None else frozenset()
        real_root = _key(os.path.realpath(project_root)) if keys else ""
        cached = (frozenset(keys), real_root)
        if memo is not None:
            memo[cache_key] = cached
    return cached


def note_resolved_sources(ctx) -> None:
    """Count the resolved graph's local sources as declared for this command (#6553).

    A new transitive local dependency may adopt an earlier deployment as its source,
    and cleanup runs before the new lock is staged: neither the manifest nor a lock
    names it yet. One canonical resolution per local package in the graph.
    """
    memo = invocation_memo("protected_sources")
    if memo is None:
        return
    from apm_cli.core.scope import (
        InstallScope,
        get_apm_dir,
        get_source_root_override,
        is_user_scope,
    )

    user_scope = is_user_scope(getattr(ctx, "scope", None))
    anchor = get_apm_dir(InstallScope.USER) if user_scope else ctx.project_root
    anchor = anchor if user_scope else (get_source_root_override() or anchor)
    keys: set[str] = set()
    for reference in getattr(ctx, "deps_to_install", None) or ():
        spelling = getattr(reference, "anchored_local_path", None) or getattr(
            reference, "local_path", None
        )
        if getattr(reference, "is_local", False) and spelling:
            keys.update((_lexical(anchor, spelling), _canonical(reference, anchor)))
    keys.discard("")
    memo[_RESOLVED] = frozenset(keys)
    memo.pop((str(ctx.project_root), user_scope), None)  # rebuilt with them on first use


def _at_or_below(candidate: str, sources: frozenset[str]) -> bool:
    """Whether *candidate* or one of its ancestors is a source: path depth lookups."""
    while candidate not in sources:
        parent = posixpath.dirname(candidate)
        if parent == candidate:
            return False
        candidate = parent
    return True


def _cowork_target(rel_path: str) -> Path | None:
    """The physical entry a ``cowork://`` claim names, through the cowork locator."""
    from apm_cli.integration.copilot_cowork_paths import (
        COWORK_URI_SCHEME,
        cowork_locator,
        resolve_copilot_cowork_skills_dir,
    )

    if not rel_path.startswith(COWORK_URI_SCHEME):
        return None
    try:
        memo = invocation_memo("protected_sources")
        if memo is None or (root := memo.get(_COWORK_ROOT, _UNSEEN)) is _UNSEEN:
            root = resolve_copilot_cowork_skills_dir()  # once per command, unavailable included
            if memo is not None:
                memo[_COWORK_ROOT] = root
        return None if root is None else cowork_locator(rel_path, root)
    except Exception:  # an undecodable claim names no source; the cleanup gate rejects it
        return None


def _is_link(path_text: str, memo) -> bool:
    """One lstat per directory per command, shared by every claim below it."""
    key = ("is-link", path_text)
    seen = None if memo is None else memo.get(key)
    if seen is None:
        seen = os.path.islink(path_text)
        if memo is not None:
            memo[key] = seen
    return seen


def _physical(root: Path, rel: str) -> str | None:
    """*rel* (under the user deploy root) spelled through any user-owned link on its path.

    A harness folder such as ``~/.agents/skills`` may link to ``~/.claude/skills``, or a
    folder deeper inside a deployed skill may link into a source (#5578), so a claim
    names a source through that alias. The walk follows the physical path: each
    ancestor costs one lstat per command (memoized, shared across claims) and each
    distinct link one realpath (memoized). ``None`` when no link lies on the path.
    A false match only releases a claim.
    """
    parts = [part for part in rel.split("/") if part]
    memo = invocation_memo("protected_sources")
    prefix, linked = str(root), False
    for part in parts[:-1]:
        prefix = os.path.join(prefix, part)
        if _is_link(prefix, memo):
            linked = True
            key = ("link-target", prefix)
            target = None if memo is None else memo.get(key)
            if target is None:
                target = os.path.realpath(prefix)
                if memo is not None:
                    memo[key] = target
            prefix = target
    return _key(os.path.join(prefix, parts[-1])) if linked and parts else None


def protected_source(project_root: Path, rel_path: str, user_scope: bool = False) -> bool:
    """Whether *rel_path* is, or lies inside, a local source the project declares."""
    sources, real_root = _protected(project_root, user_scope)
    if not sources:
        return False
    if "://" in rel_path:
        target = _cowork_target(rel_path)
        if target is None:
            return False
        rel_path = target.as_posix()
    rel = rel_path.replace("\\", "/").rstrip("/")
    if Path(rel).is_absolute():
        candidates = {_key(rel)}
        anchor_text = Path(rel).anchor  # a configured root outside HOME (CLAUDE_CONFIG_DIR)
        if user_scope and (physical := _physical(Path(anchor_text), rel[len(anchor_text) :])):
            candidates.add(physical)
    else:
        candidates = {_key(str(project_root / rel)), _key(f"{real_root}/{rel}")}
        if user_scope and (physical := _physical(project_root, rel)):
            candidates.add(physical)  # a user-owned harness link may alias the source
    return any(_at_or_below(candidate, sources) for candidate in candidates)


def keeps(project_root: Path, rel_path: str, user_scope: bool, noted: list[Path]) -> bool:
    """:func:`protected_source`, noting a kept source in *noted* (receipts to retire).

    A stale parent directory keeps a declared source nested in it without listing
    its files; noting the source retires its deployment receipts in the same
    batch, so a later prune cannot delete it once it is undeclared.
    """
    if not protected_source(project_root, rel_path, user_scope):
        return False
    target = _cowork_target(rel_path) or project_root / rel_path.rstrip("/")
    if target not in noted:
        noted.append(target)
    return True


def release_sources(stale_paths, project_root: Path, evidence, result) -> list[str]:
    """The stale paths left to judge once each declared source among them is released.

    A path the install keeps (``evidence.kept``) stays for the cleanup's kept gate.
    """
    remaining = []
    for rel_path in stale_paths:
        if not evidence.kept(rel_path) and protected_source(
            project_root, rel_path, result.user_scope
        ):
            result.released.append(rel_path)
        else:
            remaining.append(rel_path)
    return remaining


def source_receipts(project_root: Path, result) -> list[Path]:
    """The declared sources a cleanup released, as paths whose receipts to retire.

    Their files stay; only the deployment receipts that could authorize deleting
    them later (a prune or receipt-orphan sweep once the source is undeclared) go.
    """
    return [
        _cowork_target(rel_path) or project_root / rel_path
        for rel_path in result.released
        if protected_source(project_root, rel_path, result.user_scope)
    ]
