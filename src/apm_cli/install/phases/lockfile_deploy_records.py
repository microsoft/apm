"""Deploy-store staging at the lockfile phase.

The lockfile phase stages each deployed file's bytes and one
package-bound render record per verified dependency; the deploy store
commits them only once the install commits.

Exposes:

- ``stage_deployed_file()`` -- stage one deployed file's bytes and
  return its canonical digest.
- ``stage_package_records()`` -- stage the render records for the
  dependencies verified and deployed this run.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import TYPE_CHECKING, Any

from apm_cli.cache.deploy_store import stage as stage_deployed_bytes
from apm_cli.utils.content_hash import canonical_digest

if TYPE_CHECKING:
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.install.context import InstallContext


def stage_deployed_file(full: Path, data: bytes) -> str:
    """Stage *data* deployed at *full* and return its canonical digest."""
    digest = canonical_digest(data)
    # Stored by the deploy store only once the install commits.
    stage_deployed_bytes(full, digest, hashlib.sha256(data).hexdigest(), data.isascii())
    return digest


def _package_bodies() -> dict:
    """Per-package output lines the integrators captured this run (lane C renderer)."""
    try:
        from apm_cli.install.diff_apply import _BODIES
    except ImportError:
        return {}
    return _BODIES


def stage_package_records(ctx: InstallContext, lockfile: LockFile) -> None:
    """Stage one package-bound render record per dependency verified and deployed this run.

    A record binds the exact bytes this run deployed to the package's
    verified content hash, so a later command can replay them without
    trusting the lockfile alone. Only a dependency whose content hash was
    verified this run, and whose every recorded file the integrators
    produced or claimed and this run hashed, gets one.
    """
    from apm_cli.cache.deploy_store import (
        package_record_key,
        recordable_file_mode,
        stage_record,
        staged_file,
    )
    from apm_cli.policy.outcome_routing import effective_policy_fingerprint
    from apm_cli.version import get_version

    fetch = getattr(ctx, "policy_fetch", None)
    policy = effective_policy_fingerprint(
        fetch, disabled=fetch is None and bool(getattr(ctx, "no_policy", False))
    )
    bodies = _package_bodies()
    previous = getattr(ctx, "existing_lockfile", None)
    version = get_version()
    root = ctx.project_root
    stores: dict = {}  # the deploy store, opened on the first lookup this run only
    for dep_key, dep in lockfile.dependencies.items():
        verified = ctx.package_hashes.get(dep_key)
        lock_hashes = dict(getattr(dep, "deployed_file_hashes", None) or {})
        produced = set(ctx.package_deployed_files.get(dep_key) or ())
        if not verified or dep.content_hash != verified or not lock_hashes:
            continue
        files: dict[str, list[str]] = {}
        modes: dict[str, int] = {}
        ascii_only = True
        for rel, value in lock_hashes.items():
            staged = staged_file(root / rel) if rel in produced else None
            if staged is None or f"sha256:{staged[0]}" != value or staged[1] is None:
                break
            mode = _file_mode(root / rel)
            kind = recordable_file_mode(mode)
            if kind is None:
                # A mode a replay cannot reproduce: the package takes the full run.
                break
            if kind == "exec":
                modes[rel] = mode
            files[rel] = [staged[0], staged[1]]
            ascii_only = ascii_only and staged[2]
        else:
            prior = previous.dependencies.get(dep_key) if previous is not None else None
            fresh = prior is None or not getattr(prior, "deployed_files", None)
            body = bodies.get(dep_key) if fresh else None
            key = package_record_key(
                dep.repo_url,
                dep.resolved_commit,
                dep.content_hash,
                ctx.targets,
                version,
                ctx.scope,
            )
            # Read when a converged re-run needs its body, or when a run without this lock
            # row kept a deployed file it did not write (it adopts the files and renders a
            # body, keeping a user's mode as well); never on a run that wrote every file.
            earlier = (
                _earlier_record(dep, ctx, version, stores)
                if body is None or _kept_a_file(ctx, root, files)
                else None
            )
            if earlier is not None and (set(earlier.get("modes") or ()) & set(files)) - set(modes):
                # A kept mode change: an earlier full run copied a file this run deploys
                # executable from its source, and it is plain now. Keep that record, never one
                # restoring the file plain (the source's mode is the one a full run gives it).
                # A file this run does not deploy (another skills: selection) never counts.
                continue
            if body is None and earlier is not None and earlier.get("files") == files:
                # A converged re-run prints no render body; keep the one the
                # first render of these exact files recorded under this key.
                body = earlier.get("body")
            record = {"v": 2 if modes else 1, "files": files, "ascii_only": ascii_only}
            record["body"] = body
            if modes:  # only a package with an executable file needs the v2 record (#7352)
                record["modes"] = modes
            if policy is not None:
                # The effective policy this install gated with (#4940 drift replay binding).
                record["policy"] = policy
            stage_record(key, record)


def _file_mode(path: Path) -> int | None:
    try:
        return path.stat().st_mode & 0o7777
    except OSError:
        return None


def _kept_a_file(ctx: Any, root: Path, files: dict) -> bool:
    """Whether this run left a deployed file of the package as it found it (a write
    journal lookup, no file system call); True when there is no journal to ask."""
    transaction = getattr(ctx, "transaction", None)
    wrote = getattr(transaction, "wrote", None)
    if wrote is None:
        return True
    return any(wrote(root / rel) is not True for rel in files)


def _earlier_record(dep: Any, ctx: Any, version: str, stores: dict) -> dict | None:
    """The record an earlier run of this exact package and setup staged, if any; the
    store is opened (its root resolved) once per run, on the first lookup only."""
    from apm_cli.cache.deploy_store import DeployStore

    try:
        if "store" not in stores:
            stores["store"] = DeployStore.open_default()
        store = stores["store"]
        record = (
            store.package_record(
                dep.repo_url,
                dep.resolved_commit,
                dep.content_hash,
                ctx.targets,
                version,
                ctx.scope,
            )
            if store is not None
            else None
        )
    except Exception:
        return None
    return record or None


def stage_instruction_records(ctx: InstallContext, lockfile: LockFile) -> None:
    """Record each user-scope package's instructions for the ``install -g`` hint (#5838).

    A package verified this run gets its ``[[name, is_global], ...]`` list
    from this run's discovery and a staged hint record keyed by its content
    hash; any other locked package (this lockfile's or one the previous
    lockfile retains) is looked up in the store by finalize. The
    record is advisory: it only decides whether one hint line prints.
    """
    import os

    from apm_cli.cache.deploy_store import instruction_record_key, stage_instruction_record
    from apm_cli.compilation.user_root_context import package_instruction_list
    from apm_cli.core.scope import InstallScope

    modules = ctx.apm_modules_dir
    if ctx.scope is not InstallScope.USER or modules is None:
        return
    previous = getattr(ctx, "existing_lockfile", None)
    retained = previous.dependencies.items() if previous is not None else ()
    rows = [*lockfile.dependencies.items()]
    rows += [(k, d) for k, d in retained if k not in lockfile.dependencies]
    for dep_key, dep in rows:
        if dep_key == "." or not dep.content_hash:
            continue
        try:
            root = dep.to_dependency_ref().get_install_path(modules)
        except (ValueError, OSError):
            continue  # a row without an install path: finalize walks whatever is on disk
        key = instruction_record_key(dep_key, dep.content_hash)
        entries = None
        if dep_key in getattr(ctx, "package_verified_hashes", {}):
            # A replayed package (#5838 8b) skipped discovery: finalize reads its record
            # under the hash the seal verified this run; a miss or bad record walks it.
            verified = ctx.package_hashes.get(dep_key)
            if not verified:
                continue
            key = instruction_record_key(dep_key, verified)
        elif ctx.package_hashes.get(dep_key) == dep.content_hash and root.is_dir():
            entries = package_instruction_list(root)
            stage_instruction_record(key, {"v": 1, "kind": "instructions", "instructions": entries})
        ctx.root_context_lists[os.path.normpath(str(root))] = (key, entries)
