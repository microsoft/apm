"""The local sources a project declares, which cleanup never deletes (#6553).

A local dependency (or a replacement with a local source) may live where a
harness reads it, for example ``path: ./.claude/skills/review``. Its folder is
then both the package source and its own deployment, so no cleanup caller
(stale-file cleanup, receipt orphans, prune) may delete a path at or below it,
whatever dependency key the caller passes. The set is built once per project
root and scope from the canonical local-source resolver
(:func:`~apm_cli.deps.path_anchoring.resolve_local_dep_dirs`) over the
lockfile (its staged view and the committed run-start bytes, so an
uninstalled dependency's source still counts) plus the manifest's local
paths, so each source is canonicalized once; every per-path check is then
lexical and case-folded, with no filesystem call. A false match only
releases a claim and never deletes.
"""

from __future__ import annotations

import os
import posixpath
from pathlib import Path

_SOURCES: dict[tuple[str, bool], tuple[frozenset[str], str]] = {}


def _key(path: str) -> str:
    return posixpath.normpath(path.replace("\\", "/")).casefold()


def _lexical(anchor: Path, local_path: str) -> str:
    expanded = os.path.expanduser(local_path)
    joined = expanded if os.path.isabs(expanded) else os.path.join(anchor, expanded)
    return _key(joined)


def _committed_lock(path: Path):
    """The lockfile as committed on disk, before this command staged any change.

    A command stages its lockfile writes until it completes, so these are the
    bytes the run started with: an uninstalled dependency is still named.
    """
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.deps.lockfile_regular import read_lockfile_text

    try:
        text = read_lockfile_text(path)
    except FileNotFoundError:
        return None
    return LockFile.from_yaml(text) if text else None


def _declared_source_keys(anchor: Path) -> set[str]:
    """Each local source the lockfile or manifest at *anchor* declares, as compare keys.

    Locked sources come canonical from the resolver (one realpath each); every
    declared spelling is also kept lexically, so no extra filesystem call is made.
    """
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path
    from apm_cli.deps.path_anchoring import resolve_local_dep_dirs
    from apm_cli.models.apm_package import APMPackage

    keys: set[str] = set()
    lock_path = get_lockfile_path(anchor)
    for read in (LockFile.read, _committed_lock):  # staged view and the run-start bytes
        try:
            lockfile = read(lock_path)
            if lockfile is not None:
                resolved = resolve_local_dep_dirs(lockfile, anchor).values()
                keys.update(_key(str(path)) for path in resolved)
                keys.update(
                    _lexical(anchor, row.local_path)
                    for row in lockfile.get_package_dependencies()
                    if row.source == "local" and row.local_path and not row.resolved_by
                )
        except Exception:  # an unreadable lock protects nothing it cannot name
            pass
    try:
        package = APMPackage.from_apm_yml(anchor / "apm.yml", create_config=False)
        keys.update(
            _lexical(anchor, reference.local_path)
            for reference in package.get_all_apm_dependencies()
            if reference.is_local and reference.local_path
        )
    except Exception:  # no or unparsable manifest: the lockfile still applies
        pass
    return keys


def _protected(project_root: Path, user_scope: bool) -> tuple[frozenset[str], str]:
    cache_key = (str(project_root), user_scope)
    cached = _SOURCES.get(cache_key)
    if cached is None:
        from apm_cli.core.scope import InstallScope, get_apm_dir

        anchor = get_apm_dir(InstallScope.USER) if user_scope else project_root
        keys = _declared_source_keys(anchor)
        real_root = _key(os.path.realpath(project_root)) if keys else ""
        cached = (frozenset(keys), real_root)
        _SOURCES[cache_key] = cached
    return cached


def protected_source(project_root: Path, rel_path: str, user_scope: bool = False) -> bool:
    """Whether *rel_path* is, or lies inside, a local source the project declares."""
    if "://" in rel_path:
        return False
    sources, real_root = _protected(project_root, user_scope)
    if not sources:
        return False
    rel = rel_path.replace("\\", "/").rstrip("/")
    if Path(rel).is_absolute():
        candidates = {_key(rel)}
    else:
        candidates = {_key(str(project_root / rel)), _key(f"{real_root}/{rel}")}
    return any(
        candidate == source or candidate.startswith(source + "/")
        for candidate in candidates
        for source in sources
    )


def forget_protected_sources() -> None:
    """Drop the per-process cache (tests that rewrite one project's declarations)."""
    _SOURCES.clear()
