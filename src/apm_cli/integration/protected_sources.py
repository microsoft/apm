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
from contextvars import ContextVar, Token
from pathlib import Path

from apm_cli.core.invocation_memo import invocation_memo

# The resolved graph's local sources for the running cleanup, keyed by (root, scope);
# held apart from the optional memo, so a direct InstallService.run() keeps them (#6553).
_RESOLVED: ContextVar[tuple[str, bool, Path, tuple] | None] = ContextVar(
    "apm_resolved_local_sources", default=None
)
# Memo entries a filesystem write can stale: dropped when a cleanup starts and ends.
_PATH_STATE = frozenset({"merged", "resolved", "canonical", "is-link", "link-target", "real-root"})


def _key(path: str) -> str:
    from apm_cli.utils.paths import spelling_key

    return spelling_key(posixpath.normpath(path.replace("\\", "/")))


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
    """A manifest-local source through the local-source owner: one realpath per source
    per command (memoized), links resolved."""
    anchored = getattr(reference, "anchored_local_path", None)
    memo = invocation_memo("protected_sources")
    key = ("canonical", str(anchor), anchored, getattr(reference, "local_path", None))
    cached = None if memo is None else memo.get(key)
    if cached is None:
        cached = _resolve_canonical(reference, anchor, anchored)
        if memo is not None:
            memo[key] = cached
    return cached


def _resolve_canonical(reference, anchor: Path, anchored: str | None) -> str:
    from apm_cli.deps.lockfile import LockedDependency
    from apm_cli.deps.path_anchoring import resolve_local_dep_dir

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


def _locked_source_keys(lockfile, anchor: Path, keys: set[str], unresolved: set[str]) -> None:
    """Add each locked local source, resolved one entry at a time.

    An entry that does not resolve keeps its lexical path when it has one and is
    named in *unresolved*: without its canonical folder no path is provably
    outside it, so cleanup fails closed.
    """
    from apm_cli.deps.path_anchoring import build_local_parent_index, resolve_local_dep_dir

    parent_index = build_local_parent_index(lockfile)
    resolved_cache: dict = {}
    for row in lockfile.get_package_dependencies():
        if not row.is_local_source:
            continue
        anchored = bool(row.local_path) and (
            not row.resolved_by or os.path.isabs(os.path.expanduser(row.local_path))
        )
        if anchored and row.source == "local":
            keys.add(_lexical(anchor, row.local_path))
        try:
            source = resolve_local_dep_dir(
                row, lockfile, anchor, parent_index=parent_index, resolved_cache=resolved_cache
            )
            keys.add(_key(str(source)))
        except Exception:  # this entry alone is unresolvable; the others still count
            # Its lexical spelling may be a link alias, not the physical folder: fail closed.
            unresolved.add(row.local_path or row.get_unique_key())


def _declared_source_keys(
    anchor: Path, manifest_anchor: Path | None = None
) -> tuple[set[str], set[str]]:
    """Each local source the lockfile or manifest at *anchor* declares, as compare keys,
    plus the locked entries whose source cannot be located.

    The manifest is read at *manifest_anchor* (the source root, which ``install --root``
    keeps apart from the deploy root holding the lock), else at *anchor*. Locked
    sources come canonical from the resolver (one realpath each); every declared
    spelling is also kept lexically, so no extra filesystem call is made.
    """
    manifest_anchor = manifest_anchor or anchor
    from apm_cli.core.scope import manifest_file
    from apm_cli.deps.lockfile import get_lockfile_path
    from apm_cli.models.apm_package import APMPackage
    from apm_cli.models.dependency.replacement import project_manifest_dependencies

    keys: set[str] = set()
    unresolved: set[str] = set()
    lock_path = get_lockfile_path(anchor)
    try:
        views = _lock_views(lock_path)
    except Exception:  # an unreadable lock protects nothing it cannot name
        views = []
    for lockfile in views:
        if lockfile is not None:
            # Lock rows are spelled from the source root (install --root keeps it apart).
            _locked_source_keys(lockfile, manifest_anchor, keys, unresolved)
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
    return keys, unresolved


def _protected(project_root: Path, user_scope: bool) -> tuple[frozenset[str], str, tuple[str, ...]]:
    """The declared sources, the real root and the unlocatable entries, once per command,
    plus the running cleanup's resolved sources (merged once per distinct graph)."""
    memo = invocation_memo("protected_sources")
    cache_key = (str(project_root), user_scope)
    base = None if memo is None else memo.get(cache_key)
    if base is None:
        from apm_cli.core.scope import InstallScope, get_apm_dir, get_source_root_override

        anchor = get_apm_dir(InstallScope.USER) if user_scope else project_root
        # install --root DIR: the lock is under DIR, apm.yml stays at the source root.
        override = None if user_scope else get_source_root_override()
        keys, unresolved = _declared_source_keys(anchor, override)
        base = (frozenset(keys), tuple(sorted(unresolved)))
        if memo is not None:
            memo[cache_key] = base
    extra = _resolved_keys(cache_key, memo)
    merged_key = ("merged", cache_key, extra)
    cached = None if memo is None else memo.get(merged_key)
    if cached is not None:
        return cached
    keys = base[0] | extra
    cached = (keys, _real_root(project_root, memo) if keys else "", base[1])
    if memo is not None:
        memo[merged_key] = cached
    return cached


def _real_root(project_root: Path, memo) -> str:
    key = ("real-root", str(project_root))
    real = None if memo is None else memo.get(key)
    if real is None:
        real = _key(os.path.realpath(project_root))
        if memo is not None:
            memo[key] = real
    return real


def _resolved_keys(cache_key: tuple[str, bool], memo) -> frozenset[str]:
    """The noted graph's local sources as compare keys, resolved on the first query.

    Resolved after the declared sources, so a package the manifest already names
    reuses its memoized canonical spelling; a cleanup that judges no path pays nothing.
    """
    resolved = _RESOLVED.get()
    if resolved is None or resolved[:2] != cache_key or not resolved[3]:
        return frozenset()
    memo_key = ("resolved", cache_key)
    seen = None if memo is None else memo.get(memo_key)
    if seen is not None and seen[0] is resolved:
        return seen[1]
    anchor = resolved[2]
    keys: set[str] = set()
    for reference in resolved[3]:
        spelling = getattr(reference, "anchored_local_path", None) or reference.local_path
        keys.update((_lexical(anchor, spelling), _canonical(reference, anchor)))
    keys.discard("")
    frozen = frozenset(keys)
    if memo is not None:
        memo[memo_key] = (resolved, frozen)
    return frozen


def note_resolved_sources(ctx) -> Token:
    """Count the resolved graph's local sources as declared for this cleanup (#6553).

    A new transitive local dependency may adopt an earlier deployment as its source,
    and cleanup runs before the new lock is staged: neither the manifest nor a lock
    names it yet. At most one canonical resolution per local package in the graph,
    on the first query. Pass the returned token to :func:`forget_resolved_sources`
    when the cleanup ends.
    """
    from apm_cli.core.scope import (
        InstallScope,
        get_apm_dir,
        get_source_root_override,
        is_user_scope,
    )

    user_scope = is_user_scope(getattr(ctx, "scope", None))
    anchor = get_apm_dir(InstallScope.USER) if user_scope else ctx.project_root
    anchor = anchor if user_scope else (get_source_root_override() or anchor)
    references = tuple(
        reference
        for reference in getattr(ctx, "deps_to_install", None) or ()
        if getattr(reference, "is_local", False)
        and (
            getattr(reference, "anchored_local_path", None)
            or getattr(reference, "local_path", None)
        )
    )
    _forget_path_state()  # judged against the tree this cleanup sees, not an earlier one
    return _RESOLVED.set((str(ctx.project_root), user_scope, Path(anchor), references))


def forget_resolved_sources(token: Token) -> None:
    """End the cleanup's view of the resolved graph (see :func:`note_resolved_sources`).

    A later query in the same command (the receipt-orphan pass, after services and
    plugin writes) resolves every source again, so a link or folder those writes
    re-point is judged as it now is.
    """
    _RESOLVED.reset(token)
    _forget_path_state()


def _forget_path_state() -> None:
    """Drop the declared sources and every resolved spelling from the command's memo."""
    memo = invocation_memo("protected_sources")
    if memo is None:
        return
    for key in [k for k in memo if _is_path_state(k)]:
        del memo[key]


def _is_path_state(key: object) -> bool:
    if not isinstance(key, tuple) or not key:
        return False
    if len(key) == 2 and isinstance(key[0], str) and isinstance(key[1], bool):
        return True  # the declared sources of one (root, scope)
    return key[0] in _PATH_STATE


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
        cowork_skills_dir,
    )

    if not rel_path.startswith(COWORK_URI_SCHEME):
        return None
    try:
        root = cowork_skills_dir()  # the owner's: once per command, unavailable included
        return None if root is None else cowork_locator(rel_path, root)
    except Exception:  # an undecodable claim names no source; the cleanup gate rejects it
        return None


def _is_link(path_text: str, memo) -> bool:
    """One lstat per directory per command, shared by every claim below it; a symlink or
    a Windows junction, through the path-security owner's rule."""
    key = ("is-link", path_text)
    seen = None if memo is None else memo.get(key)
    if seen is None:
        from apm_cli.utils.path_security import is_link_stat

        try:
            seen = is_link_stat(os.lstat(path_text))
        except OSError:
            seen = False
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


def _match(project_root: Path, rel_path: str, user_scope: bool) -> str | None:
    """``"source"`` at or below a declared source; ``"unproven"`` when a locked entry
    cannot be located, so no path is provably outside it; else ``None``."""
    sources, real_root, unresolved = _protected(project_root, user_scope)
    if not sources and not unresolved:
        return None
    candidates = _candidates(project_root, rel_path, user_scope, real_root)
    if candidates is None:
        return None
    if any(_at_or_below(candidate, sources) for candidate in candidates):
        return "source"
    return "unproven" if unresolved else None


def _candidates(
    project_root: Path, rel_path: str, user_scope: bool, real_root: str
) -> set[str] | None:
    """Every compare-key spelling of *rel_path*: lexical, real-root and physical."""
    if "://" in rel_path:
        target = _cowork_target(rel_path)
        if target is None:
            return None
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
    return candidates


def protected_source(project_root: Path, rel_path: str, user_scope: bool = False) -> bool:
    """Whether *rel_path* is, or may lie inside, a local source the project declares."""
    return _match(project_root, rel_path, user_scope) is not None


def guards_removal(project_root: Path, rel_path: str, user_scope: bool = False) -> bool:
    """Whether removing *rel_path* as a whole (a file, or a folder with everything below
    it) could delete a declared local source: it lies at or below one, one lies below
    it, or a locked entry cannot be located (fail closed).

    For a caller that removes a folder in one call (``safe_rmtree``) rather than member
    by member: :func:`protected_source` alone checks only the root.
    """
    if _match(project_root, rel_path, user_scope) is not None:
        return True
    sources, real_root, _unresolved = _protected(project_root, user_scope)
    candidates = _candidates(project_root, rel_path, user_scope, real_root) or set()
    return any(source.startswith(f"{c}/") for c in candidates for source in sources)


def held_sources(project_root: Path, rel_path: str, user_scope: bool = False) -> list[Path]:
    """The physical declared-source paths a whole removal of *rel_path* would reach.

    *rel_path* itself when it lies at or below a source; otherwise each source folder
    below it, from one walk of *rel_path* that never descends into a source or a link.
    """
    if _match(project_root, rel_path, user_scope) == "source":
        return [project_root / rel_path.rstrip("/")]
    top = project_root / rel_path.rstrip("/")
    held: list[Path] = []
    for folder, children, _files in os.walk(top, followlinks=False):
        kept = []
        for child in children:
            rel = (Path(folder) / child).relative_to(project_root).as_posix()
            if _match(project_root, rel, user_scope) == "source":
                held.append(Path(folder) / child)
            else:
                kept.append(child)
        children[:] = kept
    return held


def retire_held_source_receipts(
    project_root: Path, rel_paths: list[str], user_scope: bool = False
) -> None:
    """Retire the deployment receipts of the declared sources *rel_paths* hold, never
    their bytes: a folder kept for a source inside it keeps its own receipts, but the
    source's go, so once undeclared nothing can prove it APM's and delete it (#6553)."""
    held = [path for rel in rel_paths for path in held_sources(project_root, rel, user_scope)]
    if held:
        from apm_cli.integration.cleanup import retire_source_receipts

        retire_source_receipts(project_root, held, user_scope=user_scope)


def keeps(project_root: Path, rel_path: str, user_scope: bool, noted: list[Path]) -> bool:
    """:func:`protected_source`, noting a kept source in *noted* (receipts to retire).

    A stale parent directory keeps a declared source nested in it without listing
    its files; noting the source retires its deployment receipts in the same
    batch, so a later prune cannot delete it once it is undeclared.
    """
    match = _match(project_root, rel_path, user_scope)
    if match is None:
        return False
    if match != "source":
        return True  # kept, unproven: no receipt is retired for it
    # The receipt retirement folds the batch into a set, so a repeat is harmless.
    noted.append(_cowork_target(rel_path) or project_root / rel_path.rstrip("/"))
    return True


def release_sources(
    stale_paths, project_root: Path, evidence, result, diagnostics=None
) -> list[str]:
    """The stale paths left to judge once each declared source among them is released.

    A path the install keeps (``evidence.kept``) stays for the cleanup's kept gate.
    A path only an unlocatable locked entry might own is retained with its claim
    (``skipped_unmanaged``), never released; that entry is named once per command.
    """
    stale_paths = list(stale_paths)
    unresolved = _protected(project_root, result.user_scope)[2] if stale_paths else ()
    if unresolved and diagnostics is not None:
        _warn_unresolved(diagnostics, project_root, result.user_scope, unresolved)
    remaining = []
    for rel_path in stale_paths:
        match = (
            None if evidence.kept(rel_path) else _match(project_root, rel_path, result.user_scope)
        )
        if match == "source":
            result.released.append(rel_path)
        elif match == "unproven":
            # Refused, not released: the caller keeps the claim (and an orphan's lock
            # row), so the next command still sees the unlocatable entry.
            result.skipped_unmanaged.append(rel_path)
        else:
            remaining.append(rel_path)
    return remaining


def unproven_paths(project_root: Path, rel_paths, user_scope: bool, diagnostics=None) -> list[str]:
    """The paths :func:`release_sources` would keep as unproven, asked before a removal.

    Cleanup keeps any path an unlocatable locked entry might own; a command that
    would remove them refuses first, while nothing has changed (I7). The entry is
    named once per command, as cleanup names it.
    """
    unresolved = _protected(project_root, user_scope)[2]
    if not unresolved:
        return []
    unproven = [path for path in rel_paths if _match(project_root, path, user_scope) == "unproven"]
    if unproven and diagnostics is not None:
        _warn_unresolved(diagnostics, project_root, user_scope, unresolved)
    return unproven


def _warn_unresolved(diagnostics, project_root: Path, user_scope: bool, names) -> None:
    memo = invocation_memo("protected_sources")
    seen_key = ("warned", str(project_root), user_scope)
    if memo is not None and memo.get(seen_key):
        return
    if memo is not None:
        memo[seen_key] = True
    from apm_cli.core.remediation import LOCKFILE_LOCAL_UNRESOLVED

    remedy = LOCKFILE_LOCAL_UNRESOLVED
    if user_scope:
        remedy = remedy.with_command(f"{remedy.command} -g")
    diagnostics.warn(
        f"Lockfile entry {', '.join(names)} has no resolvable source folder (its parent "
        "is missing or inconsistent), so cleanup keeps any path it cannot prove lies "
        f"outside a local source. {remedy.sentence()}"
    )


def source_receipts(project_root: Path, result) -> list[Path]:
    """The declared sources a cleanup released, as paths whose receipts to retire.

    Their files stay; only the deployment receipts that could authorize deleting
    them later (a prune or receipt-orphan sweep once the source is undeclared) go.
    """
    return [
        _cowork_target(rel_path) or project_root / rel_path
        for rel_path in result.released
        if _match(project_root, rel_path, result.user_scope) == "source"
    ]
