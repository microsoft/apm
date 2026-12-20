"""Uninstall a local plugin bundle's hooks (#3700).

A local bundle (``apm install <bundle>``) is not declared in ``apm.yml``. Its
hooks carry per-bundle ownership (merged-entry source markers, per-file
approval records and ``hooks/<slug>/`` scripts), so ``apm uninstall`` selects
a bundle by its path or name and retires those hooks through the hook trust
owner, :func:`~apm_cli.install.local_bundle_hook_trust.retire_bundle_hooks`.
Other files a bundle deployed share one lockfile owner and are kept.
"""

from __future__ import annotations

import os
import shutil
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ...bundle.local_bundle import detect_local_bundle, looks_like_local_bundle
from ...models.apm_package import DependencyReference
from ...models.dependency.selection import DependencySelectionStatus, select_manifest_dependency


@dataclass(frozen=True)
class _BundleScope:
    root: Path
    targets: Any
    lock_dir: Path
    apm_package: Any


def _bundle_identity(path: Path) -> tuple[str, str] | None:
    """Return ``(package_id, approval_key)`` for the bundle at *path*, as install computes them."""
    from ...security.executables import local_bundle_approval_key

    info = detect_local_bundle(path)
    if info is None:
        return None
    try:
        version = str(info.plugin_json.get("version") or "")
        key = local_bundle_approval_key(info.package_id, version, info.source_dir, info.lockfile)
        return info.package_id, key
    finally:
        if info.temp_dir is not None:
            shutil.rmtree(info.temp_dir, ignore_errors=True)


def _is_bundle_path(package: str) -> bool:
    """Any existing bundle-shaped path, with or without ``./``, as install probes it."""
    path = Path(package)
    return path.exists() and looks_like_local_bundle(path)


def _is_bare_name(package: str) -> bool:
    return not DependencyReference.is_local_path(package) and not any(
        sep in package for sep in ("/", "@", ":")
    )


def _deployed(bundle_scope: _BundleScope) -> dict[str, Any]:
    from ...install.local_bundle_hook_trust import deployed_bundle_hook_keys, local_bundle_paths

    return deployed_bundle_hook_keys(
        bundle_scope.root, bundle_scope.targets, local_bundle_paths(bundle_scope.lock_dir)
    )


def _owned(bundle_scope: _BundleScope) -> dict[str, tuple[str, ...]]:
    """Every slug with hook ownership left, including partial-retirement leftovers."""
    from ...install.local_bundle_hook_trust import bundle_hook_leftovers, local_bundle_paths

    owned = {
        slug: tuple(sorted(state.hook_files)) for slug, state in _deployed(bundle_scope).items()
    }
    leftovers = bundle_hook_leftovers(
        bundle_scope.root, bundle_scope.targets, local_bundle_paths(bundle_scope.lock_dir)
    )
    for slug, evidence in leftovers.items():
        owned[slug] = tuple(sorted({*owned.get(slug, ()), *evidence}))
    return owned


def _installed_slugs(bundle_scope: _BundleScope) -> set[str]:
    from ...install.local_bundle_pending import recorded_bundle_slugs

    return set(_owned(bundle_scope)) | set(recorded_bundle_slugs(bundle_scope.lock_dir))


def _identities(bundle_scope: _BundleScope) -> dict[str, set[str | None]]:
    from ...install.local_bundle_hook_trust import bundle_hook_identities, local_bundle_paths

    return bundle_hook_identities(
        bundle_scope.root, bundle_scope.targets, local_bundle_paths(bundle_scope.lock_dir)
    )


def _by_name_remedy(scope: Any):
    from ...core.remediation import LOCAL_BUNDLE_UNINSTALL_BY_NAME
    from ...core.scope import is_user_scope

    if is_user_scope(scope):
        return LOCAL_BUNDLE_UNINSTALL_BY_NAME.with_command("apm uninstall -g <installed-name>")
    return LOCAL_BUNDLE_UNINSTALL_BY_NAME


def _path_slug(package: str, bundle_scope: _BundleScope, *, scope: Any, logger: Any) -> str:
    """Map a bundle path to the name its hooks were installed under (``--as`` aware)."""
    identity = _bundle_identity(Path(package))
    if identity is None:
        logger.error(f"'{Path(package).name}' could not be read as a local bundle.")
        sys.exit(1)
    from ...install.local_bundle_pending import retiring_bundle_keys

    package_id, key = identity
    identities = _identities(bundle_scope)
    # A retry after a failed record update: the hooks are gone, the note keeps the key (#5003).
    retiring = retiring_bundle_keys(bundle_scope.lock_dir, "hooks")
    matches = sorted(
        {slug for slug, keys in identities.items() if key in keys}
        | {slug for slug, recorded in retiring.items() if recorded == key}
    )
    # Any hooks installed while the executables gate admitted everything recorded
    # no content identity, so such a copy could be this bundle under an alias.
    keyless = sorted(
        slug
        for slug, keys in identities.items()
        if (None in keys or not keys) and slug not in matches
    )
    name = Path(package).name
    if not matches and keyless and keyless != [package_id]:
        logger.error(
            f"'{name}' cannot be matched to an installed local bundle: "
            f"{', '.join(keyless)} recorded no content identity (installed while the "
            "executables gate admitted every bundle); no changes were made. "
            f"{_by_name_remedy(scope).sentence()}"
        )
        sys.exit(1)
    if len(matches) > 1 or (matches and keyless):
        candidates = sorted({*matches, *keyless})
        logger.error(
            f"'{name}' matches {len(candidates)} installed local bundles "
            f"({', '.join(candidates)}); no changes were made. {_by_name_remedy(scope).sentence()}"
        )
        sys.exit(1)
    return matches[0] if matches else package_id


def _resolve_scope(scope: Any, manifest_path: Path, logger: Any) -> _BundleScope | str:
    """Return the scope's bundle hook inputs, or the reason they cannot be resolved."""
    from ...core.scope import get_apm_dir, is_user_scope
    from ...install.local_bundle_hook_trust import (
        BundleHookTargetsUnresolved,
        bundle_hook_cleanup_targets,
        scope_bundle_hook_inputs,
    )
    from ...models.apm_package import APMPackage

    try:
        apm_package = APMPackage.from_apm_yml(manifest_path)
        root, targets, _allow = scope_bundle_hook_inputs(
            scope, apm_package, no_policy=True, logger=logger
        )
    except (BundleHookTargetsUnresolved, ValueError, OSError) as exc:
        return str(exc)
    # Hooks installed with --target may sit outside the manifest's targets.
    cleanup = bundle_hook_cleanup_targets(targets, user_scope=is_user_scope(scope))
    return _BundleScope(root, cleanup, get_apm_dir(scope), apm_package)


def select_local_bundles(
    packages: tuple[str, ...] | list[str],
    current_deps: list,
    lockfile: Any,
    *,
    scope: Any,
    manifest_path: Path,
    logger: Any,
) -> tuple[list[str], _BundleScope | None]:
    """Return the bundle slugs *packages* name, or ``([], None)`` when they name none.

    A path is a bundle when it has a bundle's shape and is not declared in
    ``apm.yml``; a bare name is a bundle when a local bundle of that name is
    installed. Mixing bundles with packages, or naming a bundle path that is
    not a readable bundle, exits 1 before any write.
    """
    bundle_paths: list[str] = []
    names: list[str] = []
    for package in packages:
        if _is_bundle_path(package):
            selection = select_manifest_dependency(package, current_deps, lockfile)
            if selection.status is DependencySelectionStatus.NOT_FOUND:
                bundle_paths.append(package)
        elif _is_bare_name(package):
            names.append(package)
    if not bundle_paths and not names:
        return [], None

    bundle_scope = _resolve_scope(scope, manifest_path, logger)
    if isinstance(bundle_scope, str):
        if bundle_paths:
            logger.error(f"Local bundle hooks could not be located: {bundle_scope}")
            sys.exit(1)
        return [], None
    installed = _installed_slugs(bundle_scope) if names else set()
    slugs = [name for name in names if name in installed]
    for package in bundle_paths:
        slugs.append(_path_slug(package, bundle_scope, scope=scope, logger=logger))
    if not slugs:
        return [], None
    if len(slugs) != len(packages):
        others = [p for p in packages if p not in names or p not in installed]
        others = [p for p in others if p not in bundle_paths]
        from ...core.remediation import LOCAL_BUNDLE_UNINSTALL_APART
        from ...core.scope import is_user_scope

        remedy = LOCAL_BUNDLE_UNINSTALL_APART
        if is_user_scope(scope):
            remedy = remedy.with_command("apm uninstall -g <bundle>")
        logger.error(
            f"Local bundles cannot be uninstalled with other packages ({', '.join(others)}); "
            f"no changes were made. {remedy.sentence()}"
        )
        sys.exit(1)
    return list(dict.fromkeys(slugs)), bundle_scope


def _refuse_unsafe_cleanup(bundle_scope: _BundleScope, *, logger: Any, dry_run: bool) -> None:
    """Refuse before any write when hook configs or the lockfile cannot be safely rewritten."""
    from ...deps.lockfile import LockFile, get_lockfile_path, refuse_lockfile_before_mutation
    from ...install.local_bundle_hook_trust import bundle_hook_cleanup_blockers, local_bundle_paths
    from ...install.local_bundle_pending import pending_record_blocker

    blockers = bundle_hook_cleanup_blockers(bundle_scope.root, bundle_scope.targets)
    if pending := pending_record_blocker(bundle_scope.lock_dir):
        blockers.append(pending)
    if blockers:
        logger.error(
            f"Local bundle hooks were not removed: {', '.join(blockers)} cannot be safely "
            "read or rewritten; no changes were made. Replace a linked path with a regular "
            "file or directory, or repair the file, then retry."
        )
        sys.exit(1)
    lock_path = get_lockfile_path(bundle_scope.lock_dir)
    _refuse_corrupt_bundle_hash(LockFile.read(lock_path), lock_path, logger)
    if dry_run:
        return
    refuse_lockfile_before_mutation(
        LockFile.read(lock_path),
        lock_path,
        would_mutate=bool(local_bundle_paths(bundle_scope.lock_dir)),
    )


def _refuse_corrupt_bundle_hash(lockfile: Any, lock_path: Path, logger: Any) -> None:
    """A malformed recorded bundle hash refuses before any change, as on install (R140)."""
    from ...core.deployment_ledger import DeploymentLedgerCodec
    from ...core.deployment_state import MalformedBundleHashError

    try:
        if lockfile is not None:
            DeploymentLedgerCodec.local_bundle_paths(lockfile)
    except MalformedBundleHashError as exc:
        logger.error(exc.at(lock_path))
        sys.exit(1)


def _unproven_bundle_hooks(root: Path, targets: Any, slug: str, lock_dir: Path) -> list[str]:
    """Refusal lines for *slug*'s hooks APM cannot prove it wrote (R94b).

    Merged entries follow the one identity rule; a hook file or script whose
    bytes no longer match its lock hash, that has no lock hash, or that is
    no longer a regular file is refused. A file the user deleted is not named.
    """
    from ...deps.lockfile import LockFile, get_lockfile_path
    from ...install.local_bundle_hook_trust import (
        _bundle_hook_inputs,
        _relative_value,
        _script_path,
        local_bundle_paths,
    )
    from ...integration.hook_ownership import (
        LocalBundleMarkers,
        _refusal_note,
        edited_entry_notice,
    )
    from ...utils.content_hash import compute_file_hash

    lines = [
        line
        for target in targets or ()
        for line in edited_entry_notice(root, target, LocalBundleMarkers(slug), slug, refusing=True)
    ]
    lockfile = LockFile.read(get_lockfile_path(lock_dir))
    recorded = dict(lockfile.local_deployed_file_hashes) if lockfile is not None else {}
    lock_paths = local_bundle_paths(lock_dir)
    _state, hook_files, scripts = _bundle_hook_inputs(root, targets, slug, lock_paths)
    configs = {v for v in lock_paths if _relative_value(v, root) in hook_files} - scripts
    for value in sorted(configs | scripts):
        found = _script_path(root, value, targets) if value in scripts else None
        path = found[0] if found else root / _relative_value(value, root)
        shown = f"hook file {_relative_value(value, root)}"
        if not os.path.lexists(path):
            continue
        if path.is_symlink() or not path.is_file():
            lines.append(_refusal_note(shown, "it is no longer a regular file"))
        elif value not in recorded:
            lines.append(_refusal_note(shown, "APM has no record of its content"))
        elif compute_file_hash(path) != recorded[value]:
            lines.append(_refusal_note(shown, "it changed since APM deployed it"))
    return list(dict.fromkeys(lines))


def _refuse_unreachable_user_links(
    bundle_scope: _BundleScope, slugs: list[str], scope: Any, logger: Any
) -> None:
    """At -g, judge every link on the bundle's recorded hook paths before any change (#7279).

    The same preflight a package uninstall runs (``pin_user_links_before_changes``): a
    user-owned link is pinned, so the removal goes through it; a link that resolves
    nowhere, or that is not the user's, refuses here, naming it, with nothing changed.
    """
    from ...core.scope import is_user_scope
    from ...install.local_bundle_hook_trust import _relative_value
    from ...utils.path_security import pin_user_links_before_changes

    if not slugs or not is_user_scope(scope):
        return
    # A link into a package's folder, on a row's route or as its relocated root (#7259,
    # #7355): name what APM placed there and the way out.
    for slug in slugs:
        _refuse_files_placed_in_a_package(bundle_scope, slug, scope, logger)
    root, owned = bundle_scope.root, _owned(bundle_scope)
    paths = [root / _relative_value(value, root) for slug in slugs for value in owned[slug]]
    if refusal := pin_user_links_before_changes(paths):
        logger.error(f"Uninstall stopped: {refusal} No APM writes were made.")
        sys.exit(1)


def _refuse_unproven_bundle_hooks(
    bundle_scope: _BundleScope, slugs: list, logger: Any, *, user_scope: bool = False
) -> None:
    """Refuse, before any write and in a dry run too, a bundle hook APM cannot prove (R94b)."""
    from ...core.remediation import UNINSTALL_HOOK_ENTRY_UNPROVEN
    from .recorded_targets import scoped_uninstall_remedy, stop_refused_uninstall

    root, targets, lock_dir = bundle_scope.root, bundle_scope.targets, bundle_scope.lock_dir
    lines = [
        line for slug in slugs for line in _unproven_bundle_hooks(root, targets, slug, lock_dir)
    ]
    if lines:
        stop_refused_uninstall(
            logger,
            lines,
            scoped_uninstall_remedy(
                UNINSTALL_HOOK_ENTRY_UNPROVEN, " ".join(slugs), user_scope=user_scope
            ),
        )


_PENDING_RECORD = "apm_modules/.local-bundle-pending.json"


def _finish_records(slugs: list[str], lock_dir: Path, *, scope: Any, logger: Any) -> bool:
    """Drop the hooks entry of each bundle whose hooks are gone; ``True`` when one failed.

    A failed update keeps the retiring note, so the same uninstall finishes it (#4987).
    """
    from ...core.scope import is_user_scope
    from ...install.local_bundle_pending import drop_bundle_exec_type

    command = "apm uninstall -g" if is_user_scope(scope) else "apm uninstall"
    failed = False
    for slug in slugs:
        try:
            drop_bundle_exec_type(lock_dir, slug, "hooks")
        except (OSError, ValueError) as exc:
            failed = True
            logger.error(
                f"Removed hooks from local bundle '{slug}', but {_PENDING_RECORD} could not "
                f"be updated ({exc}). Fix access to that file, then run '{command} {slug}' "
                "again to finish."
            )
    return failed


def _report_kept_hooks(logger: Any, slug: str, files: str) -> None:
    logger.error(
        f"Hooks from local bundle '{slug}' could not all be removed ({files}); "
        "they stay recorded. Remove or repair those files, then retry."
    )


def _refuse_files_placed_in_a_package(bundle_scope: Any, slug: str, scope: Any, logger: Any):
    """Refuse when a -g install wrote through a harness link into a package's own folder
    (1.0.0 did; #7259). It names only the files APM placed there, as the lock records them
    and with their recorded bytes, never the package's own files."""
    from ...deps.lockfile import LockFile, get_lockfile_path
    from ...install.local_bundle_hook_trust import bundle_hook_paths
    from ...utils.content_hash import compute_file_hash

    lock = LockFile.read(get_lockfile_path(bundle_scope.lock_dir))
    hashes = (lock.local_deployed_file_hashes if lock else None) or {}
    placed, link, package, variable = [], None, None, None
    for rel in bundle_hook_paths(
        bundle_scope.root, bundle_scope.targets, slug, lock_dir=bundle_scope.lock_dir
    ):
        reached = _package_link_reached(bundle_scope.root / rel, bundle_scope.targets)
        if reached is None:
            continue
        link, package, variable = reached
        spelled = bundle_scope.root / rel
        # The folder resolved, never the file: a link in its place is not APM's file.
        real = Path(os.path.realpath(spelled.parent)) / spelled.name
        if not real.is_symlink() and real.is_file() and compute_file_hash(real) == hashes.get(rel):
            placed.append(str(real))
    if link is None:
        return
    top, merged = Path(os.path.realpath(link)), []
    if variable is not None:
        # The configured root itself (#7355): every APM write there is named.
        placed, merged = _root_link_items(top, placed, lock)
    files = f": {', '.join(placed)}. Delete those files" if placed else ""
    if folders := _left_empty(placed, top, None if variable else slug):
        files += f", then the folders they leave empty: {', '.join(folders)}"
    for config, scripts in merged:
        files += f". Remove the hook entries that run {', '.join(scripts)} from {config}"
    if variable is not None:
        # No command converges there yet (#7366), so only the true steps are named.
        way_out = f"Point {variable} at a regular folder outside the package."
    else:
        remedy = _by_name_remedy(scope)
        remedy = remedy.with_command(remedy.command.replace("<installed-name>", slug))
        way_out = f"Replace {link} with a regular directory, then {remedy.clause()}."
    logger.error(
        f"Local bundle '{slug}' placed files inside the package at {package} through "
        f"the link {link}{files}. {way_out} No APM writes were made."
    )
    sys.exit(1)


def _package_link_reached(path: Path, targets: Any = ()) -> tuple[Path, Path, str | None] | None:
    """``(link, package file, root variable)`` when a ``-g`` link on *path* resolves into a
    package (#7259); the variable is set when the link is the configured relocated root a
    row was recorded under (#7355)."""
    from ...utils.path_security import foreign_user_link, package_source_reached

    link, variable = foreign_user_link(path), None
    if link is None:
        link, variable = _relocated_root_link(path, targets) or (None, None)
    found = package_source_reached(str(link)) if link is not None else None
    if found is None or found.name == "apm_modules":
        return None
    return link, found, variable


def _relocated_root_link(path: Path, targets: Any) -> tuple[Path, str] | None:
    """``(root, variable)`` for the configured relocated root (``CLAUDE_CONFIG_DIR``,
    ``CODEX_HOME``, ``COPILOT_HOME``) that is a link the ``-g`` policy refuses and that
    *path* was recorded below (#7355)."""
    from ...integration.user_root_paths import USER_ROOT_VARIABLES, configured_user_root
    from ...utils.path_security import PathTraversalError, owned_link_target

    real = os.path.realpath(path)
    for target in targets or ():
        try:
            configured = configured_user_root(target.name)
        except PathTraversalError:
            continue
        if configured is None or not configured.is_symlink():
            continue
        below = real.startswith(os.path.realpath(configured) + os.sep)
        if below and owned_link_target(configured) is None:
            return configured, USER_ROOT_VARIABLES[target.name].env_var
    return None


def _root_link_items(
    root: Path, placed: list[str], lock: Any
) -> tuple[list[str], list[tuple[str, list[str]]]]:
    """What APM wrote in a relocated root that is a package (#7355): ``(files to delete,
    [(package file, scripts its APM hook entries run)])``.

    Created files are the bundle's hook files, every local-bundle row the lock records
    there, APM's ``apm-hooks.json`` and a harness config holding only APM's entries; a
    config with anything else is the package's, so only its APM entries are named.
    """
    created = list(placed)
    for value in (getattr(lock, "local_deployed_files", None) or ()) if lock else ():
        path = Path(value)
        real = Path(os.path.realpath(path.parent)) / path.name
        if path.is_absolute() and root in real.parents and str(real) not in created:
            if real.is_file() and not real.is_symlink():
                created.append(str(real))
    if (root / "apm-hooks.json").is_file():
        created.append(str(root / "apm-hooks.json"))
    merged: list[tuple[str, list[str]]] = []
    for name in ("settings.json", "hooks.json"):
        config = root / name
        verdict = _apm_hook_entries(config, placed)
        if verdict is True:
            created.append(str(config))
        elif verdict:
            merged.append((str(config), verdict))
    return created, merged


def _apm_hook_entries(config: Path, scripts: list[str]) -> bool | list[str] | None:
    """``True`` when *config* holds only hook entries running *scripts*, the scripts it runs
    when it holds anything else too, or ``None`` when it runs none of them."""
    import json

    try:
        data = json.loads(config.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    hooks = data.get("hooks") if isinstance(data, dict) else None
    if not isinstance(hooks, dict):
        return None
    ran = sorted(script for script in scripts if _runs(hooks, script))
    if not ran:
        return None
    kept = {
        event: [entry for entry in entries if not any(_runs(entry, s) for s in ran)]
        for event, entries in hooks.items()
        if isinstance(entries, list)
    }
    others = {key: value for key, value in data.items() if key != "hooks"}
    return True if not any(kept.values()) and not others else ran


def _runs(node: Any, script: str) -> bool:
    """Whether any string in a parsed hook config *node* names *script*."""
    if isinstance(node, str):
        return script in node
    if isinstance(node, dict):
        return any(_runs(value, script) for value in node.values())
    if isinstance(node, list):
        return any(_runs(value, script) for value in node)
    return False


def _left_empty(placed: list[str], top: Path, slug: str | None) -> list[str]:
    """Folders APM made below *top* for *slug* (at or below its slug segment; anywhere below
    *top* without one) that hold only *placed* files and such folders, deepest first;
    never one the package ships."""
    gone = set(placed)
    folders = {
        parent
        for file in placed
        for parent in Path(file).parents
        if top in parent.parents and (slug is None or slug in parent.relative_to(top).parts)
    }
    emptied: list[Path] = []
    for folder in sorted(folders, key=lambda d: len(d.parts), reverse=True):
        if all(str(entry) in gone or entry in emptied for entry in folder.iterdir()):
            emptied.append(folder)
    return [str(folder) for folder in emptied]


def uninstall_local_bundles(
    slugs: list[str], bundle_scope: _BundleScope, *, scope: Any, logger: Any, dry_run: bool
) -> None:
    """Retire each selected bundle's hooks through the hook trust owner; exit 1 on failure."""
    from ...install.local_bundle_hook_trust import (
        bundle_hooks_in_use,
        installed_local_bundles,
        retire_bundle_hooks,
    )
    from ...install.local_bundle_pending import mark_bundle_retiring, retiring_bundle_slugs

    root, targets, lock_dir = bundle_scope.root, bundle_scope.targets, bundle_scope.lock_dir
    deployed = _owned(bundle_scope)
    # An earlier uninstall removed these hooks but could not update the record (#4987).
    resuming = retiring_bundle_slugs(lock_dir, "hooks")
    missing = [slug for slug in slugs if slug not in deployed and slug not in resuming]
    for slug in missing:
        logger.error(
            f"Local bundle '{slug}' has no hooks deployed. 'apm uninstall' removes a "
            "local bundle's deployed hooks only; no changes were made."
        )
    if missing:
        if others := sorted(deployed):
            logger.error(
                f"Local bundles with deployed hooks: {', '.join(others)}. "
                f"{_by_name_remedy(scope).sentence()}"
            )
        sys.exit(1)
    _refuse_unsafe_cleanup(bundle_scope, logger=logger, dry_run=dry_run)
    _refuse_unreachable_user_links(bundle_scope, [s for s in slugs if s in deployed], scope, logger)
    # An entry or file APM cannot prove it wrote refuses first, naming it (R94b).
    from ...core.scope import is_user_scope

    _refuse_unproven_bundle_hooks(
        bundle_scope, [s for s in slugs if s in deployed], logger, user_scope=is_user_scope(scope)
    )
    # A hook still running a bundle's script refuses before the resume note is
    # written, so a refused uninstall leaves every file as it was (#5291);
    # read-only, so a dry run refuses the same way.
    in_use = {
        slug: paths
        for slug in slugs
        if slug in deployed
        and (paths := bundle_hooks_in_use(root, targets, slug, lock_dir=lock_dir))
    }
    for slug, paths in in_use.items():
        _report_kept_hooks(logger, slug, ", ".join(paths))
    if in_use:
        sys.exit(1)
    if dry_run:
        for slug in slugs:
            logger.dry_run_notice(f"Would remove hooks from local bundle '{slug}'")
        return
    try:
        for slug in slugs:
            mark_bundle_retiring(lock_dir, slug, "hooks")
    except (OSError, ValueError) as exc:
        logger.error(
            f"Local bundle hooks were not removed: {_PENDING_RECORD} could not be updated "
            f"({exc}); no hooks were removed. Fix access to that file, then retry."
        )
        sys.exit(1)
    unconfirmed: dict[str, tuple[str, ...]] = {}
    for slug in slugs:
        if slug not in deployed:
            continue
        retired = retire_bundle_hooks(
            root, targets, slug, lock_dir=lock_dir, reason=None, logger=logger
        )
        if retired.failed_paths:
            unconfirmed[slug] = retired.failed_paths
    left = _owned(bundle_scope)
    for slug, paths in unconfirmed.items():
        left[slug] = tuple(sorted({*left.get(slug, ()), *paths}))
    # Pending state goes only for a bundle whose hooks are confirmed gone.
    record_failed = _finish_records(
        [slug for slug in slugs if slug not in left], lock_dir, scope=scope, logger=logger
    )
    # Every failure is reported, each with its own recovery step, before exiting.
    failed = [slug for slug in slugs if slug in left]
    for slug in failed:
        _report_kept_hooks(logger, slug, ", ".join(left[slug]) or "merged hook configuration")
    if failed or record_failed:
        sys.exit(1)
    for slug in slugs:
        logger.success(f"Removed hooks from local bundle '{slug}'", symbol="check")
    _names, kept = installed_local_bundles(scope, bundle_scope.apm_package)
    if kept:
        # Out of uninstall's reach by design (#3700, R132a): context, not a kept item.
        logger.info(
            f"{kept} other file(s) from local bundles stay installed: 'apm uninstall' "
            "removes a local bundle's hooks only. See "
            "https://microsoft.github.io/apm/reference/cli/uninstall/#local-bundles"
        )


def uninstall_selected_local_bundles(
    packages: tuple[str, ...] | list[str],
    current_deps: list,
    lockfile: Any,
    *,
    scope: Any,
    manifest_path: Path,
    logger: Any,
    dry_run: bool,
    preflight: Callable[[], None] | None = None,
) -> bool:
    """Uninstall the local bundles *packages* name; ``False`` when they name none.

    *preflight* is the caller's policy check a plain uninstall runs before its
    first write (a dry run skips it, as there); it exits when the policy refuses.
    """
    slugs, bundle_scope = select_local_bundles(
        packages, current_deps, lockfile, scope=scope, manifest_path=manifest_path, logger=logger
    )
    if bundle_scope is None:
        return False
    if preflight is not None and not dry_run:
        preflight()
    uninstall_local_bundles(slugs, bundle_scope, scope=scope, logger=logger, dry_run=dry_run)
    return True
