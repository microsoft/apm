"""Uninstall a local plugin bundle's hooks (#3700).

A local bundle (``apm install <bundle>``) is not declared in ``apm.yml``. Its
hooks carry per-bundle ownership (merged-entry source markers, per-file
approval records and ``hooks/<slug>/`` scripts), so ``apm uninstall`` selects
a bundle by its path or name and retires those hooks through the hook trust
owner, :func:`~apm_cli.install.local_bundle_hook_trust.retire_bundle_hooks`.
Other files a bundle deployed share one lockfile owner and are kept.

A refusal at a package root keeps every file the bundle placed there while any
hook there may run one and no record proves whose it is (#7372). A hook that
reaches a bundle script only through the user's own wrapper (a script or binary
whose command names no path into the bundle), an encoded PowerShell command
(``pwsh -EncodedCommand``) or a Python module (``python3 -m``) is not detected,
so review the printed delete list.
"""

from __future__ import annotations

import os
import shutil
import sys
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, NoReturn

from ...bundle.local_bundle import detect_local_bundle
from ...install.local_bundle_selection import is_bare_name as _is_bare_name
from ...install.local_bundle_selection import is_bundle_path as _is_bundle_path
from ...install.local_bundle_selection import name_selects, name_step, selects_once_moved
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


def _identities(bundle_scope: _BundleScope, *, by_path: bool = False) -> dict[str, set[str | None]]:
    from ...install.local_bundle_hook_trust import bundle_hook_identities, local_bundle_paths

    return bundle_hook_identities(
        bundle_scope.root,
        bundle_scope.targets,
        local_bundle_paths(bundle_scope.lock_dir),
        by_path=by_path,
    )


def _mcp_owner_tokens(slugs: list[str], bundle_scope: _BundleScope) -> set[str]:
    """Return the owners the lockfile records the MCP servers of the bundles *slugs* under.

    That owner is the bundle's package id, which ``--as`` hides; its approval key names the
    id before ``#``. The hook records hold the key while the hooks are deployed, the pending
    record until a failed update is finished (#4987). A bundle installed without a key is
    looked up by its installed name (#7495).
    """
    from ...install.local_bundle_pending import recorded_bundles
    from ...integration.mcp_config_view import bundle_mcp_owner_token

    keys = _identities(bundle_scope)
    for bundle in recorded_bundles(bundle_scope.lock_dir):
        keys.setdefault(bundle.slug, set()).add(bundle.approval_key)
    owners: set[str] = set()
    for slug in slugs:
        owners |= {key.split("#", 1)[0] for key in keys.get(slug, ()) if key} or {slug}
    return {bundle_mcp_owner_token(owner) for owner in owners}


def _recorded_mcp_servers(owner_tokens: set[str], lock_dir: Path) -> list[str]:
    from ...deps.lockfile import LockFile, get_lockfile_path

    lockfile = LockFile.read(get_lockfile_path(lock_dir))
    if lockfile is None:
        return []
    return sorted(
        name
        for name, owner in lockfile.mcp_config_provenance.items()
        if isinstance(owner, str) and owner in owner_tokens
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
    package_id, key = identity
    identities = _identities(bundle_scope)
    matches, keyless = _candidates(package, package_id, key, identities, bundle_scope)
    name = Path(package).name
    if not matches:
        _refuse_replaced_slot(package, package_id, key, identities, bundle_scope, scope, logger)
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


def _candidates(
    package: str,
    package_id: str,
    key: str,
    identities: dict[str, set[str | None]],
    bundle_scope: _BundleScope,
) -> tuple[list[str], list[str]]:
    """``(matches, keyless)`` for the bundle at *package* with content *key*.

    *matches* are the slots holding *key*; with none, the slots recorded as
    installed from *package* (repacked in place under any name, #7261).
    *keyless* are the other slots that recorded no content identity, less, on a
    source match, those recorded from another source.
    """
    from ...install.local_bundle_handler import bundle_source
    from ...install.local_bundle_pending import recorded_sources, retiring_bundle_keys

    # A retry after a failed record update: the hooks are gone, the note keeps the key (#5003).
    retiring = retiring_bundle_keys(bundle_scope.lock_dir, "hooks")
    matches = sorted(
        {slug for slug, keys in identities.items() if key in keys}
        | {slug for slug, recorded in retiring.items() if recorded == key}
    )
    elsewhere: set[str] = set()
    sources = recorded_sources(bundle_scope.lock_dir, bundle_scope.root)
    resolved = bundle_source(package)
    from_here = sorted(slug for slug, source in sources.items() if source == resolved)
    if not matches:
        matches = from_here
        elsewhere = set(sources) - set(matches) if matches else set()
    elif from_here and not set(from_here) & set(matches):
        # The content names one slot, the recorded source another: both are candidates,
        # so the path is refused rather than taken for either.
        matches = sorted({*matches, *from_here})

    # Any hooks installed while the executables gate admitted everything recorded
    # no content identity, so such a copy could be this bundle under an alias.
    def keyless_copies(owners):
        return sorted(
            slug
            for slug, keys in owners.items()
            if (None in keys or not keys) and slug not in matches and slug not in elsewhere
        )

    keyless = keyless_copies(identities)
    if keyless and any(t.name == "kiro" for t in bundle_scope.targets):
        from ...install.local_bundle_hook_trust import bundle_hooks_in_use

        recorded = keyless_copies(_identities(bundle_scope, by_path=True))
        slug = matches[0] if matches else package_id
        # Dropping a filename must never turn a refusal into a removal.
        if (
            len(matches) > 1
            or any(other != slug for other in recorded)
            or bundle_hooks_in_use(
                bundle_scope.root, bundle_scope.targets, slug, lock_dir=bundle_scope.lock_dir
            )
        ):
            keyless = recorded
    return matches, keyless


def _refuse_replaced_slot(
    package: str,
    slug: str,
    key: str,
    identities: dict[str, set[str | None]],
    bundle_scope: _BundleScope,
    scope: Any,
    logger: Any,
) -> None:
    """Exit 1, changing nothing, when bundle path *package* no longer holds slot *slug*.

    Another bundle installed under the same name replaced it (#7243): naming the
    slot would act on that bundle's hooks (#7261). The slot's record names its
    source, resolved and as typed at install (1.0.1 recorded only the resolved
    path, shown as is); a 1.0.0 record has none, so its content
    key decides, and with no key either the path is refused rather than guessed.
    A slot with no hooks deployed or parked keeps the default refusal. The step it
    prints is a name step, only where uninstall's own bare-name rule selects that
    slot in *bundle_scope* (the selector's scope); never a path (#7277).
    """
    from ...core.remediation import (
        LOCAL_BUNDLE_UNINSTALL_SLOT,
        LOCAL_BUNDLE_UNINSTALL_SLOT_FROM,
        LOCAL_BUNDLE_UNINSTALL_SLOT_MOVE,
    )
    from ...core.scope import is_user_scope
    from ...install.local_bundle_handler import bundle_source
    from ...install.local_bundle_pending import slot_record

    record = slot_record(bundle_scope.lock_dir, slug, bundle_scope.root)
    if slug not in _owned(bundle_scope) and not (record and record.exec_types):
        return
    user = is_user_scope(scope)
    source = None
    if record is not None and record.source is not None:
        if bundle_source(package) == record.source.resolved:
            return  # the slot's own source, e.g. repacked in place
        why = (
            f"is no longer installed: local bundle '{slug}' now holds the bundle "
            f"installed from {record.source.typed}"
        )
        source = record.source.resolved
    else:
        keys = {k for k in identities.get(slug, ()) if k}
        keys |= {record.approval_key} if record and record.approval_key else set()
        if key in keys:
            return
        why = (
            f"is no longer installed: local bundle '{slug}' now holds a different bundle"
            if keys
            else f"cannot be matched to local bundle '{slug}': its install recorded neither "
            "its source nor its content"
        )
    installed = _installed_slugs(bundle_scope)
    if name_selects(slug, installed):
        step = (
            _slot_remedy(LOCAL_BUNDLE_UNINSTALL_SLOT_FROM, user, name=slug, source=source)
            if source
            else _slot_remedy(LOCAL_BUNDLE_UNINSTALL_SLOT, user, name=slug)
        ).sentence()
    elif selects_once_moved(slug, installed):
        # ./<slug> is taken as a path first; once it moves, the name selects the slot.
        step = _slot_remedy(LOCAL_BUNDLE_UNINSTALL_SLOT_MOVE, user, name=slug).sentence()
    else:
        step = f"Local bundle '{slug}' cannot be selected by name here, so no step is printed."
    logger.error(f"'{package}' {why}; no changes were made. {step}")
    sys.exit(1)


def _refuse_two_readings(name: str, slug: str, scope: Any, logger: Any) -> None:
    """*name* is both a bundle-shaped ./<name> (installed as *slug*) and the installed
    name of another bundle: refuse before any change rather than pick one (#7277)."""
    from ...core.remediation import LOCAL_BUNDLE_UNINSTALL_SLOT_MOVE
    from ...core.scope import is_user_scope

    step = _slot_remedy(LOCAL_BUNDLE_UNINSTALL_SLOT_MOVE, is_user_scope(scope), name=name)
    logger.error(
        f"'{name}' names both the bundle at ./{name}, installed as '{slug}', and the local "
        f"bundle installed as '{name}'; no changes were made. {step.sentence()}"
    )
    sys.exit(1)


def _slot_remedy(entry: Any, user_scope: bool, **values: str):
    """*entry* bound to *values*, run as the name step for slot ``name`` in its scope."""
    bound = entry.for_scope(user_scope=user_scope).bind(**values)
    return bound.with_command(name_step([values["name"]], user_scope=user_scope))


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


_TRACKED_BY_HOOKS = (
    "Bundles installed from a path are tracked only by their hooks; their other files are "
    "listed under local_deployed_files in apm.lock.yaml and stay until removed by hand."
)


def local_bundle_truth(package: str) -> str | None:
    """The line for *package*, a bare name or ``_local/`` key no dependency answers to,
    while local bundles are deployed in the project; None when none are (#7534).

    It never says "not installed": a bundle from a path is tracked only by its hooks,
    so ``apm uninstall <name>`` is the step only for a bundle with hooks of that name.
    """
    from ...core.remediation import bound_user_scope
    from ...core.scope import InstallScope, get_apm_dir, get_manifest_path
    from ...install.local_bundle_hook_trust import local_bundle_paths
    from ...install.local_bundle_pending import retiring_bundle_slugs

    # Project scope only; user scope keeps its lines (#7830).
    scope = InstallScope.PROJECT
    if bound_user_scope():
        return None
    lock_dir = get_apm_dir(scope)
    deployed = bool(local_bundle_paths(lock_dir))
    # The hooks ``apm uninstall <name>`` removes, as uninstall_local_bundles finds them.
    hooked = retiring_bundle_slugs(lock_dir, "hooks")
    bundle_scope = _resolve_scope(scope, get_manifest_path(scope), None)
    if isinstance(bundle_scope, str):  # hook targets unresolved: hooks cannot be ruled out
        if not (deployed or hooked):
            return None
        return f"{package} is not an APM dependency. {_TRACKED_BY_HOOKS}"
    hooked |= set(_owned(bundle_scope))
    if not (deployed or hooked):
        return None
    # A bare name is the bundle name; ``_local/<name>-<version>`` is a name, then a
    # version starting with a digit.
    rest = package.removeprefix("_local/")
    names = [
        n
        for n in hooked
        if rest == n
        or (
            package.startswith("_local/")
            and rest.startswith(f"{n}-")
            and rest[len(n) + 1 :][:1].isdigit()
        )
    ]
    if not names:
        return (
            f"{package} is not an APM dependency, and no local bundle with hooks has that "
            f"name. {_TRACKED_BY_HOOKS}"
        )
    # The by-name remedy (local-bundle-uninstall-by-name), naming this bundle only where
    # uninstall's one bare-name rule selects it (#7944); a bundle-shaped ./<name> is taken
    # as a path first, so it is moved aside first. name_step renders either step.
    from ...core.remediation import LOCAL_BUNDLE_UNINSTALL_SLOT_MOVE

    name = max(names, key=len)
    installed = _installed_slugs(bundle_scope)
    if name_selects(name, installed):
        step = _by_name_remedy(scope).with_command(name_step([name], user_scope=False))
    elif selects_once_moved(name, installed):
        step = _slot_remedy(LOCAL_BUNDLE_UNINSTALL_SLOT_MOVE, False, name=name)
    else:
        return (
            f"{package} is not an APM dependency. {_TRACKED_BY_HOOKS} Local bundle "
            f"'{name}' cannot be selected by name here, so no step is printed."
        )
    return f"{package} is not an APM dependency. {_TRACKED_BY_HOOKS} {step.sentence()}"


def absent_package_line(package: str) -> str:
    """The line for *package* nothing in the bound scope answers to: not installed, or,
    while local bundles are deployed there, :func:`local_bundle_truth` (#7534)."""
    from ...core.remediation import bound_user_scope

    where = "in the user scope" if bound_user_scope() else "in this project"
    return local_bundle_truth(package) or f"{package} is not installed {where}."


def _local_keys_only(packages) -> bool:
    """Every argument is a ``_local/`` key, not a path on disk (a bundle path such as
    ``_local/demo`` goes to the bundle selector)."""
    return bool(packages) and all(
        str(p).startswith("_local/") and not Path(p).exists() for p in packages
    )


def announce_uninstall(logger, scope, manifest_path: Path, packages):
    """Print the uninstall progress lines now, or return a callable printing them later.

    A request naming only ``_local/`` keys is announced after
    :func:`refuse_absent_local_keys` passes it, so a refused absent key prints
    one line (#7534); every other request is announced at once, as before.
    """
    from ...core.scope import InstallScope
    from .engine_support import _count_noun

    def announce() -> None:
        if scope is InstallScope.USER:
            logger.progress(f"Uninstalling from user scope ({manifest_path.parent}/)")
        logger.start(f"Uninstalling {_count_noun(len(packages), 'package')}...")

    if _local_keys_only(packages):
        return announce
    announce()
    return lambda: None


def refuse_absent_local_keys(packages, current_deps: list, lockfile, logger, announce) -> None:
    """Exit 1 with one line per key when every *package* is a ``_local/`` key nothing knows.

    Judged on the command's own parsed manifest, inside its host and contract
    scopes, and its lockfile: neither apm.yml (selection or local alias) nor the
    lockfile (any row) answers to it, so there is nothing to map, retry or repair
    and no progress line, remedy or retry summary is printed (#7534). Any other
    request is *announce*d (:func:`announce_uninstall`) and falls through to the
    normal selection.
    """
    from ...models.dependency.selection import local_key_known

    if not _local_keys_only(packages) or any(
        local_key_known(package, current_deps, lockfile) for package in packages
    ):
        announce()
        return
    for package in dict.fromkeys(packages):
        logger.error(absent_package_line(package))
    raise SystemExit(1)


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
    # A target whose root -g cannot search has unreadable hook records: it is left out of
    # the lookup only, and a bundle refuses, naming it. Files behind a hooks folder that
    # cannot be searched, under a readable root, are the link preflight's (#7279, #7326).
    blocked = _unreadable_hook_records(bundle_scope, _unsearchable_hook_roots(bundle_scope, scope))
    discovery = bundle_scope
    if blocked:
        discovery = replace(
            bundle_scope, targets=[t for t in bundle_scope.targets if t.name not in blocked]
        )
    bare_paths = any(_is_bare_name(package) for package in bundle_paths)
    installed = _installed_slugs(discovery) if names or blocked or bare_paths else set()
    # One slug per argument: a repeated path is deduplicated below, never a mixed call.
    path_slugs = [
        _path_slug(package, discovery, scope=scope, logger=logger) for package in bundle_paths
    ]
    for package, slug in zip(bundle_paths, path_slugs, strict=True):
        if slug != package and selects_once_moved(package, installed):
            _refuse_two_readings(package, slug, scope, logger)
    slugs = [name for name in names if name_selects(name, installed)] + path_slugs
    if blocked:
        # The target's hook records cannot be read, so its hooks cannot be ruled out:
        # refuse rather than remove the rest and leave those behind (I7).
        selected = list(bundle_paths) + [
            name
            for name in names
            if name in installed
            or select_manifest_dependency(name, current_deps, lockfile).status
            is DependencySelectionStatus.NOT_FOUND
        ]
        if selected:
            refusal = next(iter(blocked.values()))
            logger.error(
                f"Uninstall stopped: '{selected[0]}' may be a local bundle with hooks behind a "
                f"folder APM cannot search. {refusal} No APM writes were made."
            )
            sys.exit(1)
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


def _unproven_bundle_hooks(
    root: Path, targets: Any, slug: str, lock_dir: Path, kept: list | None = None
) -> list[str]:
    """Refusal lines for *slug*'s hooks APM cannot prove it wrote (R94b).

    Merged entries follow the one identity rule; a hook file or script whose
    bytes no longer match its lock hash, that has no lock hash, or that is
    no longer a regular file is refused. A file the user deleted is not named.
    A moved entry is never refused: its kept line goes to *kept* (#7744).
    """
    from ...deps.lockfile import LockFile, get_lockfile_path
    from ...install.local_bundle_hook_trust import (
        _bundle_hook_inputs,
        _relative_value,
        _script_path,
        local_bundle_paths,
    )
    from ...integration.hook_edited_notice import edited_entry_notice
    from ...integration.hook_ownership import LocalBundleMarkers, _refusal_note
    from ...utils.content_hash import compute_file_hash

    lines = [
        line
        for target in targets or ()
        for line in edited_entry_notice(
            root, target, LocalBundleMarkers(slug), slug, refusing=True, kept_lines=kept
        )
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


def _hook_root(target: Any, home: Path) -> Path:
    """Where *target*'s user hooks live: its relocated root, else HOME's harness folder."""
    from ...integration.hook_bundle import hook_containment_root

    root = hook_containment_root(target, home)
    return home / target.root_dir if root == home else root


def _unsearchable_hook_roots(bundle_scope: _BundleScope, scope: Any) -> dict[str, str]:
    """At -g, each hook target whose ``hooks`` folder cannot be searched, with its refusal.

    One ``stat`` per target, before any hook ownership is read: a folder without search
    permission must not read as holding no bundle (#7279). A missing folder holds none.
    """
    from ...core.scope import is_user_scope
    from ...utils.user_link_policy import _NOWHERE_ERRNOS, unresolved_link_refusal

    if not is_user_scope(scope):
        return {}
    blocked: dict[str, str] = {}
    for target in bundle_scope.targets or ():
        if not (callable(getattr(target, "supports", None)) and target.supports("hooks")):
            continue
        hooks = _hook_root(target, bundle_scope.root) / "hooks"
        try:
            os.stat(hooks)
        except OSError as exc:
            if exc.errno not in _NOWHERE_ERRNOS:
                blocked[target.name] = unresolved_link_refusal(hooks) or str(exc)
    return blocked


def _unreadable_hook_records(bundle_scope: _BundleScope, blocked: dict[str, str]) -> dict:
    """The *blocked* targets whose root -g cannot search, so their hook records are unread.

    A target whose root is searchable keeps its hook config and sidecar readable: a
    bundle is judged there by the link preflight, on the paths it recorded (#7326).
    """
    unreadable = {}
    for target in bundle_scope.targets or ():
        if target.name in blocked:
            try:
                os.lstat(_hook_root(target, bundle_scope.root) / "hooks")
            except OSError:
                unreadable[target.name] = blocked[target.name]
    return unreadable


def _refuse_unreachable_user_links(
    bundle_scope: _BundleScope, slugs: list[str], scope: Any, logger: Any
) -> None:
    """At -g, judge every link on the selected bundles' paths before any change (#7279).

    The same preflight a package uninstall runs (``pin_user_links_before_changes``), on
    each selected bundle's recorded hook files and scripts, resolved as the removal
    resolves them, and on the ``hooks`` folder of every target where the bundle has hook
    entries (its commands run through it, even when the lockfile records the script at
    the folder's resolved path): a user-owned link is pinned, so the removal goes through
    it; a link that resolves nowhere, cannot be followed, or is not the user's refuses
    here, naming it, with nothing changed. A bundle with nothing behind a link never
    reads it.
    """
    from ...core.scope import is_user_scope
    from ...install.local_bundle_hook_trust import (
        _bundle_hook_inputs,
        _relative_value,
        _script_path,
        deployed_bundle_hook_keys,
        local_bundle_paths,
    )
    from ...utils.path_security import pin_user_links_before_changes

    if not slugs or not is_user_scope(scope):
        return
    # A link into a package's folder, on a row's route or as its relocated root (#7259,
    # #7355): name what APM placed there and the way out.
    for slug in slugs:
        _refuse_files_placed_in_a_package(bundle_scope, slug, scope, logger)
    root, targets, owned = bundle_scope.root, bundle_scope.targets, _owned(bundle_scope)
    lock_paths = local_bundle_paths(bundle_scope.lock_dir)
    hooked = [t for t in targets or () if callable(getattr(t, "supports", None))]
    hooked = [t for t in hooked if t.supports("hooks")]
    paths = [root / _relative_value(value, root) for slug in slugs for value in owned[slug]]
    for slug in slugs:
        _state, hook_files, scripts = _bundle_hook_inputs(root, targets, slug, lock_paths)
        for value in sorted({*hook_files, *scripts}):
            found = _script_path(root, value, targets) if value in scripts else None
            paths.append(found[0] if found else root / _relative_value(value, root))
        if not any(f"/{slug}/" in f"/{value}" for value in lock_paths):
            continue  # no file in a per-bundle hooks folder: bare commands, a link is off-path
        for target in hooked:
            if slug in deployed_bundle_hook_keys(root, [target], lock_paths):
                paths.append(_hook_root(target, root) / "hooks" / slug / "scripts")
    paths = list(dict.fromkeys(paths))
    if refusal := pin_user_links_before_changes(paths):
        logger.error(f"Uninstall stopped: {refusal} No APM writes were made.")
        sys.exit(1)


def _refuse_unproven_bundle_hooks(
    bundle_scope: _BundleScope, slugs: list, logger: Any, *, user_scope: bool = False
) -> None:
    """Refuse, before any write and in a dry run too, a bundle hook APM cannot prove (R94b)."""
    from ...core.remediation import UNINSTALL_HOOK_ENTRY_UNPROVEN
    from .recorded_targets import stop_refused_uninstall

    root, targets, lock_dir = bundle_scope.root, bundle_scope.targets, bundle_scope.lock_dir
    kept: list[str] = []
    lines = [
        line
        for slug in slugs
        for line in _unproven_bundle_hooks(root, targets, slug, lock_dir, kept)
    ]
    for line in dict.fromkeys(kept):  # named, then cleanup keeps it: exit 0 (#7744)
        logger.warning(line)
    if lines:
        then = _retry(slugs, bundle_scope, user_scope, restored=True)
        remedy = (
            UNINSTALL_HOOK_ENTRY_UNPROVEN.bind(packages=" ".join(slugs))
            .with_command(name_step(slugs, user_scope=user_scope))
            .sentence()
            if all(name_selects(slug, _installed_slugs(bundle_scope)) for slug in slugs)
            else f"Restore or delete each hook entry or file named above{then}"
        )
        stop_refused_uninstall(logger, lines, remedy)


_PENDING_RECORD = "apm_modules/.local-bundle-pending.json"
_SOURCES_RECORD = ".apm-local/local-bundle-sources.json"


def _rerun_by_name(
    slugs: list[str], bundle_scope: _BundleScope, user: bool, installed: set[str] | None = None
) -> str | None:
    """``then run '<uninstall> <slugs>' again``, selecting exactly *slugs* by name through
    the one bare-name rule, first moving aside each bundle-shaped ``./<slug>`` a path
    reading would take; ``None`` when a name cannot select one of them (#7277).
    *installed* is the slugs the retry will find, when not those installed now."""
    installed = _installed_slugs(bundle_scope) if installed is None else installed
    moves = [slug for slug in slugs if not name_selects(slug, installed)]
    if not all(selects_once_moved(slug, installed) for slug in moves):
        return None
    step = f"then run '{name_step(slugs, user_scope=user)}' again"
    return f"rename or move {', '.join('./' + slug for slug in moves)}, {step}" if moves else step


def _retry(
    slugs: list[str],
    bundle_scope: _BundleScope,
    user: bool,
    *,
    restored: bool,
    installed: set[str] | None = None,
) -> str:
    """The step after a failed update, ending a sentence: the name step where the one
    rule selects every slug; else, with their kept sources in place, the same command,
    which selects them again; else the name step after a move, or none (#7277)."""
    by_name = _rerun_by_name(slugs, bundle_scope, user, installed)
    if by_name and by_name.startswith("then "):
        return f", {by_name}."
    if restored:
        return ", then run the same command again."
    if by_name:
        return f", {by_name}."
    return "; no step is printed, as neither the path nor the name selects it here."


def _finish_records(
    slugs: list[str], bundle_scope: _BundleScope, *, scope: Any, logger: Any
) -> bool:
    """Drop the hooks entry of each bundle whose hooks are gone; ``True`` when one failed.

    A failed update keeps the retiring note, so the same uninstall finishes it (#4987);
    the step selects that bundle by name (its kept source is already gone).
    """
    from ...core.scope import is_user_scope
    from ...install.local_bundle_pending import drop_bundle_exec_type

    failed = False
    for slug in slugs:
        try:
            drop_bundle_exec_type(bundle_scope.lock_dir, slug, "hooks")
        except (OSError, ValueError) as exc:
            failed = True
            then = _retry([slug], bundle_scope, is_user_scope(scope), restored=False)
            logger.error(
                f"Removed hooks from local bundle '{slug}', but {_PENDING_RECORD} could not "
                f"be updated ({exc}). Fix access to that file{then}"
            )
    return failed


def _shown_state_path(path: Path, bundle_scope: _BundleScope, user: bool) -> str:
    """*path* as the user finds it: home-relative at user scope, else project-relative."""
    base = Path.home() if user else bundle_scope.root
    try:
        shown = path.relative_to(base).as_posix()
    except ValueError:
        return path.as_posix()
    return f"~/{shown}" if user else shown


def _report_shared_scripts(bundle_scope: _BundleScope, slugs: list, known, logger: Any) -> list:
    """Name each hook script a selected bundle leaves because no one bundle owns it (#7373),
    and return the lock rows of those no installed bundle runs: the uninstall releases them
    (the file becomes the user's, as the printed step says), so the lockfile never claims a
    file the user is told to delete (#7387, I1).

    Only a script is named: one the hooks of two or more bundles run, or an executable
    file. Another bundle's other files under the shared folder (a manifest, a skill) are
    never named, never released: that bundle still owns them.
    """
    from ...core.remediation import kept_note
    from ...install.local_bundle_hook_configs import shared_script_rows
    from ...install.local_bundle_hook_entries import bundle_script_runner
    from ...install.local_bundle_hook_trust import _relative_value, local_bundle_paths, script_bases

    root, targets = bundle_scope.root, bundle_scope.targets
    lock_paths = local_bundle_paths(bundle_scope.lock_dir)
    runs, bases = bundle_script_runner(root, targets, lock_paths), script_bases(targets)
    released: list = []
    for slug in slugs:
        for value, running in shared_script_rows(root, lock_paths, bases, set(known), runs, slug):
            path = root / _relative_value(value, root)
            if not running and not _executable(path):
                continue  # not a script: another installed bundle's file stays its own
            if not running:
                released.append(value)
            logger.warning(
                kept_note(
                    f"hook script {path}",
                    f"another installed local bundle's hooks may run it, so removing '{slug}' "
                    "leaves it",
                    # Run by two or more: the last uninstall takes it. Run by none: by hand.
                    "It goes when the last bundle that runs it is uninstalled."
                    if running
                    else "Delete it by hand once no installed bundle's hooks run it.",
                )
            )
    return list(dict.fromkeys(released))


def _executable(path: Path) -> bool:
    """Whether *path* is a regular file with an execute bit (a script), never following a link."""
    import stat

    try:
        info = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and bool(info.st_mode & 0o111)


def _report_kept_hooks(logger: Any, slug: str, files: str) -> None:
    logger.error(
        f"Hooks from local bundle '{slug}' could not all be removed ({files}); "
        "they stay recorded. Remove or repair those files, then retry."
    )


def _refuse_files_placed_in_a_package(bundle_scope: Any, slug: str, scope: Any, logger: Any):
    """Refuse when a -g install wrote through a harness link into a package's own folder
    (1.0.0 did; #7259). It names only the files APM placed there, as the lock records them
    and with their recorded bytes, never the package's own files. A configured harness root
    that is itself such a link is judged first, whatever rows the bundle has (#7355)."""
    from ...deps.lockfile import LockFile, get_lockfile_path
    from ...install.local_bundle_hook_trust import bundle_hook_paths

    lock = LockFile.read(get_lockfile_path(bundle_scope.lock_dir))
    hashes = (lock.local_deployed_file_hashes if lock else None) or {}
    rels = bundle_hook_paths(
        bundle_scope.root, bundle_scope.targets, slug, lock_dir=bundle_scope.lock_dir
    )
    rows = {rel: bundle_scope.root / rel for rel in rels}
    if root := _configured_root_into_package(bundle_scope.targets, slug, rows.values()):
        _refuse_root_link(root, slug, rows, hashes, logger, home=bundle_scope.root)
    placed, link, package = [], None, None
    for rel, spelled in rows.items():
        reached = _package_link_reached(spelled)
        if reached is None:
            continue
        link, package = reached
        if (real := _placed_copy(spelled, hashes.get(rel))) is not None:
            placed.append(real)
    if link is None:
        return
    files = f": {', '.join(placed)}. Delete those files" if placed else ""
    if folders := _left_empty(placed, Path(os.path.realpath(link)), slug):
        files += f", then the folders they leave empty: {', '.join(folders)}"
    from ...core.scope import is_user_scope

    remedy = _by_name_remedy(scope).with_command(name_step([slug], user_scope=is_user_scope(scope)))
    logger.error(
        f"Local bundle '{slug}' placed files inside the package at {package} through "
        f"the link {link}{files}. Replace {link} with a regular directory, then "
        f"{remedy.clause()}. No APM writes were made."
    )
    sys.exit(1)


def _placed_copy(spelled: Path, recorded: str | None) -> str | None:
    """The real path of APM's copy at *spelled* when its bytes are the recorded ones.

    The folder is resolved, never the file: a link in its place is not APM's file."""
    from ...utils.content_hash import compute_file_hash

    real = Path(os.path.realpath(spelled.parent)) / spelled.name
    if not real.is_symlink() and real.is_file() and compute_file_hash(real) == recorded:
        return str(real)
    return None


def _refuse_root_link(root: tuple, slug: str, rows: dict, hashes: dict, logger: Any, *, home: Path):
    """Refuse a configured root that is a link into a package (#7355), naming every APM
    write there for *slug* alone: its files to delete and its entries to take out of
    shared files. No command converges there yet (#7366), so only these true steps are
    named; another installed bundle's files are never on the list."""
    link, package, variables, configs = root
    top = Path(os.path.realpath(link))
    placed, merged, changed, recorded, unproven = _root_link_items(
        top, rows, hashes, slug, home, configs
    )
    if unproven:
        # Fail closed (#7372): an entry no record proves is never named for removal, and
        # neither is any record it may belong to, so no kept hook loses its record.
        records = f", and the records in {recorded} stay with it" if recorded else ""
        logger.warning(
            f"APM cannot prove which local bundle owns {', '.join(unproven)}: it is kept and "
            f"no handler in it is named for local bundle '{slug}'{records}."
        )
        recorded = None
    steps = f": {', '.join(placed)}. Delete those files" if placed else ""
    if folders := _left_empty(placed, top, None):
        steps += f", then the folders they leave empty: {', '.join(folders)}"
    if changed:
        steps += f". Keep {', '.join(changed)}: changed since APM installed it"
    if recorded:
        steps += (
            f". Remove the entries recorded for local bundle '{slug}' from {recorded}, then "
            "any event they leave empty"
        )
    if (top / "skills").is_dir():
        logger.warning(
            f"Skills local bundle '{slug}' deployed stay under {top / 'skills'}: uninstall "
            "removes a local bundle's hooks only, and APM cannot tell which bundle placed a "
            "skill there."
        )
    for config, handlers in merged:
        steps += (
            f". Remove APM's hook handlers from {config}, then any entry or event they leave "
            f"empty: {'; '.join(handlers)}"
        )
    logger.error(
        f"Local bundle '{slug}' placed files inside the package at {package} through "
        f"the link {link}{steps}. Point {' and '.join(variables)} at a regular folder outside "
        "the package. No APM writes were made."
    )
    sys.exit(1)


def _package_link_reached(path: Path) -> tuple[Path, Path] | None:
    """``(link, package file)`` when a ``-g`` link on *path* resolves into a package (#7259)."""
    from ...utils.path_security import foreign_user_link, package_source_reached

    link = foreign_user_link(path)
    found = package_source_reached(str(link)) if link is not None else None
    return (link, found) if found is not None and found.name != "apm_modules" else None


def _configured_root_into_package(targets: Any, slug: str, rows: Any) -> tuple | None:
    """``(root, package file, variables)`` for a configured relocated root (``CLAUDE_CONFIG_DIR``,
    ``CODEX_HOME``, ``COPILOT_HOME``) that is a link the ``-g`` policy refuses because it
    reaches a package, when *slug* wrote there (a recorded row or its ``apm-hooks.json``
    entries). Judged on the root itself, so a bundle without script rows and a root that
    became a link after install are both caught (#7355)."""
    from ...integration.user_root_paths import USER_ROOT_VARIABLES, configured_user_root
    from ...utils.path_security import (
        PathTraversalError,
        is_user_link,
        owned_link_target,
        package_source_reached,
    )

    for target in targets or ():
        try:
            configured = configured_user_root(target.name)
        except PathTraversalError:
            continue
        if configured is None or not is_user_link(configured):
            continue
        if owned_link_target(configured) is not None:
            continue
        found = package_source_reached(str(configured))
        if found is None or found.name == "apm_modules":
            continue
        top = Path(os.path.realpath(configured))
        identities: dict = {}  # one stat per configured root this refusal compares
        sharing = [
            other.name
            for other in targets
            if other.name in USER_ROOT_VARIABLES
            and _same_configured_root(other.name, configured, identities)
        ]
        configs = _merged_configs(sharing)
        written = any(top in Path(os.path.realpath(row)).parents for row in rows)
        # The variable lines: only a harness whose root a variable relocates (#7372).
        relocated = [name for name in sharing if _relocated(name)]
        # Any entry of its own, a prompt or agent hook too, or a legacy inline marker (#7372).
        if (
            written
            or _sidecar_entries(top / "apm-hooks.json", slug)[0]
            or any(_marked_for(top / name, slug) for name in configs)
        ):
            variables = [USER_ROOT_VARIABLES[name].env_var for name in relocated]
            return configured, found, list(dict.fromkeys(variables)), configs
    return None


def _merged_configs(names: list[str]) -> list[str]:
    """The merged hook config file names the targets *names* write in their root (#7372):
    a root's other harness files are never read as APM's."""
    from ...integration.hook_integrator import _MERGE_HOOK_TARGETS

    found = [
        _MERGE_HOOK_TARGETS[name].config_filename for name in names if name in _MERGE_HOOK_TARGETS
    ]
    return list(dict.fromkeys(found))


def _read_hook(path: Path, *, sidecar: bool = False) -> dict | None:
    """A hook document read as install reads it (#7372): BOM-aware, and a FIFO, device or
    folder refused without blocking (read_hook_object); ``None`` when unreadable."""
    from ...integration.hook_ownership import read_hook_object

    try:
        return read_hook_object(path, regular_only=sidecar)
    except (OSError, ValueError):
        return None


def _marked_for(config: Path, slug: str) -> bool:
    """Whether a merged hook config holds an entry with *slug*'s inline ``_apm_source``
    marker (a legacy install without an ``apm-hooks.json`` record)."""
    from ...integration.hook_ownership import parse_local_bundle_hook_source

    hooks = (_read_hook(config) or {}).get("hooks")
    return isinstance(hooks, dict) and any(
        (parse_local_bundle_hook_source(entry.get("_apm_source")) or (None,))[0] == slug
        for entries in hooks.values()
        if isinstance(entries, list)
        for entry in entries
        if isinstance(entry, dict)
    )


def _relocated(target: str) -> bool:
    """Whether a variable relocates *target*'s user root (else its default applies)."""
    from ...integration.user_root_paths import configured_user_root
    from ...utils.path_security import PathTraversalError

    try:
        return configured_user_root(target) is not None
    except PathTraversalError:
        return False


def _same_configured_root(target: str, link: Path, identities: dict) -> bool:
    """Whether *target*'s effective user root (its configured root, else its default) is
    the directory *link* reaches, by directory identity (device and inode), so two
    spellings of one root share it, a default root too (#7372); *identities* caches one
    stat per root."""
    from ...integration.user_root_paths import resolve_user_root
    from ...utils.path_security import PathTraversalError
    from .._helpers import _directory_identity

    try:
        other = resolve_user_root(target)
    except PathTraversalError:
        return False
    if other == link:
        return True
    for root in (link, other):
        if str(root) not in identities:
            identities[str(root)] = _directory_identity(root)
    mine = identities[str(link)]
    return mine is not None and identities[str(other)] == mine


def _root_link_items(
    root: Path, rows: dict, hashes: dict, slug: str, home: Path, configs: list[str]
) -> tuple[list[str], list[tuple[str, list[str]]], list[str], str | None, list[str]]:
    """What *slug* wrote in a relocated root that is a package (#7355): ``(files to delete,
    [(package file, its hook handlers in it)], files changed since install, the shared
    apm-hooks.json holding its entries)``.

    Its files are *rows*, the hook files and scripts uninstall attributes to *slug*
    (bundle_hook_paths), never another installed bundle's and never a skill: each with
    its recorded bytes, looked up by the row as the lock spells it (a changed one is named
    and kept). A shared-format file (``apm-hooks.json``, ``settings.json``,
    ``hooks.json``) is never listed for deletion (#7355 v6): its ``apm-hooks.json``
    entries are named for removal, and in a harness config only *slug*'s handlers, by
    place and redacted command, as those entries identify them (event and entry, never
    command text alone).
    """
    from ...install.local_bundle_hook_trust import _relative_value

    spelled = {_relative_value(value, home): value for value in hashes}
    created: list[str] = []
    changed: list[str] = []
    for rel, path in rows.items():
        real = Path(os.path.realpath(path.parent)) / path.name
        if root not in real.parents or not real.is_file() or real.is_symlink():
            continue
        recorded = hashes.get(rel, hashes.get(spelled.get(rel, rel)))
        ours = _placed_copy(path, recorded) is not None
        (created if ours else changed).append(str(real))
    created, changed = list(dict.fromkeys(created)), list(dict.fromkeys(changed))
    sidecar = root / "apm-hooks.json"
    has_ours, only_ours = _sidecar_entries(sidecar, slug)
    merged, unproven = [], []
    # An entry no record attributes that runs one of these files may be the bundle's (the
    # canonical owner's S4 candidate): it is unproven too, so it and its files stay.
    runs_placed = _placed_runner(created, root)
    held: list[Path] = []
    retained: list[dict] = []
    for name in configs:
        doubtful: list[str] = []
        named = _apm_hook_handlers(root / name, sidecar, slug, doubtful, runs_placed, retained)
        if handlers := named[1]:
            merged.append((str(root / name), handlers))
        unproven += [f"{root / name} {place}" for place in doubtful]
        # Held: APM recorded writing it (its receipt), or it holds the bundle's entries.
        if handlers or doubtful or _apm_wrote(root / name):
            held.append(root / name)
    # A record of the bundle no entry on disk is (edited, respelled or removed) leaves the
    # root unproven, however a live hook spells its script (#7372); so does one that a
    # config holding the bundle's entries lacks, though another config has it.
    hook_docs = [root / name for name in configs] + [
        Path(path) for path in created + changed if path.endswith(".json")
    ]
    unproven += _unmatched_records(hook_docs, sidecar, slug)
    # Every hook the steps keep, in a merged config or a hook file of its own under hooks/
    # (a user's, another bundle's, or the bundle's edited one), keeps the files it runs.
    kept_doc = {"hooks": {"Stop": [{"hooks": retained}]}}
    if _kept_hooks_run(kept_doc, root, created, runs_placed):
        unproven.append(f"a hook kept in {root} that runs a file local bundle '{slug}' placed")
    for doc in sorted((root / "hooks").glob("*.json")) if (root / "hooks").is_dir() else ():
        if str(Path(os.path.realpath(doc))) in created:
            continue
        if _kept_hooks_run(_read_hook(doc) or {}, doc.parent, created, runs_placed, root):
            unproven.append(f"{doc} (it runs a file local bundle '{slug}' placed)")
    for config in held:
        unproven += _unmatched_records([config], sidecar, slug, where=config)
    # Fail closed (#7372): while any entry here is unproven, every file the bundle placed
    # here stays and is listed with it, however a live hook spells its script.
    kept = created if unproven else []
    created = [] if unproven else created
    sidecar_step = str(sidecar) if has_ours or only_ours else None
    return created, merged, changed, sidecar_step, unproven + kept


def _kept_hooks_run(
    document: dict, folder: Path, placed: list[str], runs_placed: Any, root: Path | None = None
) -> bool:
    """Whether a hook *document* the steps keep runs a *placed* file (#7372): its commands,
    read by the hook grammar owner (``command``, ``bash``, ``powershell``), by exact path,
    folder or root-relative text; a handler's ``cwd`` is judged by the cwd owner."""
    from ...install.hook_script_refs import hook_commands
    from ...install.local_bundle_hook_cwd import runs_through_cwd

    if not placed:
        return False
    base = root or folder
    if runs_placed(hook_commands(document), folder, by_name=False):
        return True
    scripts = [Path(path).relative_to(base).as_posix() for path in placed]
    return runs_through_cwd(document, base, scripts)


def _unmatched_records(
    docs: list[Path], sidecar: Path, slug: str, *, where: Path | None = None
) -> list[str]:
    """*slug*'s ``apm-hooks.json`` records that no entry of the hook *docs* (the merged
    configs sharing the root and the bundle's own hook files) is, as written, by *slug*'s
    inline marker, or holding the record's handlers beside others: each by event and place."""
    from ...integration.hook_ownership import (
        PER_FILE_BUNDLE_RECORDS,
        parse_local_bundle_hook_source,
    )

    def slug_of(entry: Any) -> str | None:
        marker = entry.get("_apm_source") if isinstance(entry, dict) else None
        return (parse_local_bundle_hook_source(marker) or (None,))[0]

    def plain(entry: dict) -> dict:
        return {key: value for key, value in entry.items() if key != "_apm_source"}

    disk: dict[str, list] = {}
    for doc in docs:
        hooks = (_read_hook(doc) or {}).get("hooks")
        for event, entries in hooks.items() if isinstance(hooks, dict) else ():
            if isinstance(entries, list):  # a malformed event is skipped, never walked
                disk.setdefault(event, []).extend(e for e in entries if isinstance(e, dict))
    data = _read_hook(sidecar, sidecar=True) or {}
    missing = []
    for event, records in data.items() if isinstance(data, dict) else ():
        if event == PER_FILE_BUNDLE_RECORDS:
            continue  # the per-file hook configs a bundle placed, not a hook entry
        for k, record in enumerate(records if isinstance(records, list) else (), 1):
            if not isinstance(record, dict) or slug_of(record) != slug:
                continue
            if not any(
                slug_of(entry) == slug or plain(entry) == plain(record) or _fits(entry, record)
                for entry in disk.get(event, ())
            ):
                missing.append(f"{sidecar} {event} record {k}" + (f" in {where}" if where else ""))
    return missing


def _apm_wrote(config: Path) -> bool:
    """Whether a config-file receipt records APM writing *config* (#7372)."""
    from ...integration.config_file_provenance import config_file_origin

    return config.is_file() and config_file_origin(config) is not None


_WRAPPERS = frozenset(
    {"sh", "bash", "dash", "ksh", "zsh", "env", "exec", "nice", "nohup", "command", "time"}
    | {"eval", "source", ".", "sudo", "xargs", "busybox", "cd", "pushd", "popd"}
)


def _moves_or_hides(commands: list[str]) -> bool:
    """Whether a hook command may run a file APM cannot read from it (#7372): fail closed,
    an allow-list. A command is read only when it is one executable, spelled as an
    absolute, ``~/``, ``$HOME/``, ``${HOME}/`` or config-relative (``./``, ``hooks/``) path
    or a bare command name, that is no shell, wrapper or loader, followed by plain words
    (no quote, expansion, glob or shell metacharacter). Any other shape may run anything.
    The shell is never emulated."""
    import re

    for command in commands:
        if "\n" in command or "\r" in command:
            return True
        words = command.split()
        if not words:
            return True
        first = re.sub(r"^(?:\$HOME|\$\{HOME\})/", "~/", words[0])
        if re.search(r"""[;&|`<>()\\'"*?\[\]{}$]""", " ".join([first, *words[1:]])):
            return True
        if first.rsplit("/", 1)[-1] in _WRAPPERS:
            return True
        if "/" not in first:
            if not re.fullmatch(r"[A-Za-z0-9_+-]+", first):
                return True  # a file name or an assignment, not a command name
        elif not first.startswith(("/", "~/", "./", "hooks/")):
            return True
    return False


def _placed_runner(placed: list[str], root: Path):
    """``runs(commands, config folder)``: whether a hook command names one of the *placed*
    files: a path word read as the harness would (``~``, ``$HOME``, relative to the config)
    and resolved to the same file, the file's root-relative path in its text, or any word
    (or ``--opt=`` value) whose last path component is a placed file's name, as
    ``find -execdir`` or a ``--chdir`` runner reaches it, or that resolves to a folder
    holding one at or below *root*, as ``run-parts`` or ``make -C`` reaches it; a word
    without a separator is read from the config folder and from *root* too (#7372).
    Every comparison is caseless (a case-insensitive volume runs ``START.SH`` as
    ``start.sh``), and on Windows a backslash or a drive anchor makes a word a path."""
    import re
    import shlex

    def key(path: str) -> str:
        return os.path.normcase(os.path.realpath(path)).casefold()

    real = [os.path.realpath(path) for path in placed]
    top = os.path.realpath(root)
    # Each folder at or below the root that holds a placed file, computed once.
    reached = {key(path) for path in real} | {
        key(str(parent))
        for path in real
        for parent in Path(path).parents
        if str(parent) == top or str(parent).startswith(top + os.sep)
    }
    tails = [Path(path).relative_to(root).as_posix().casefold() for path in placed]
    names = {Path(path).name.casefold() for path in placed}
    home = str(Path.home())
    windows = os.name == "nt"

    def words(command: str) -> list[str]:
        try:
            split = shlex.split(command, posix=not windows)
        except ValueError:
            split = command.split()
        return [word.strip("\"'") for word in split]

    def is_path(word: str) -> bool:
        return "/" in word or (windows and ("\\" in word or bool(re.match(r"[A-Za-z]:", word))))

    def runs(commands: list[str], folder: Path, *, by_name: bool = True) -> bool:
        """With *by_name* off, a bare file name is not enough: another bundle's hook
        running its own ``start.sh`` never keeps this bundle's."""
        for command in commands:
            text = command.replace("\\", "/").casefold()
            if any(tail in text for tail in tails):
                return True
            for word in words(command):
                for part in (word, word.split("=", 1)[-1]):
                    base_name = part.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
                    if by_name and base_name.casefold() in names:
                        return True
                    spelled = part.replace("${HOME}", home).replace("$HOME", home)
                    spelled = home + spelled[1:] if spelled.startswith("~/") else spelled
                    bases = (folder,) if is_path(spelled) else (folder, Path(top))
                    if spelled and any(key(str(base / spelled)) in reached for base in bases):
                        return True
        return False

    return runs


def _sidecar_entries(sidecar: Path, slug: str) -> tuple[bool, bool]:
    """Whether an ``apm-hooks.json`` holds an entry of *slug*'s (a command, prompt or agent
    hook), and whether every entry there is *slug*'s (the file is then APM's alone)."""
    from ...integration.hook_ownership import parse_local_bundle_hook_source

    data = _read_hook(sidecar, sidecar=True) or {}
    entries = [
        entry
        for value in (data.values() if isinstance(data, dict) else ())
        if isinstance(value, list)
        for entry in value
        if isinstance(entry, dict)
    ]
    ours = [
        entry
        for entry in entries
        if (parse_local_bundle_hook_source(entry.get("_apm_source")) or (None,))[0] == slug
    ]
    return bool(ours), bool(ours) and len(ours) == len(entries)


def _apm_hook_handlers(
    config: Path,
    sidecar: Path,
    slug: str,
    unproven: list[str] | None = None,
    runs_placed: Any = None,
    retained: list[dict] | None = None,
) -> tuple[bool, list[str]]:
    """``(every handler in *config* is APM's and it holds nothing else, APM's handlers)``;
    *unproven* receives each entry that may be *slug*'s but whose owner no record proves
    uniquely (#7372): it is kept and none of its handlers is named. With *runs_placed*
    (:func:`_placed_runner`), an entry no owner holds that runs one of *slug*'s placed
    files is unproven too.

    Every disk entry is attributed with the whole ``apm-hooks.json``, every owner's
    records, before *slug*'s are picked (#7372): an entry equal to a recorded one goes to
    its owner through the canonical owner (``reinject_apm_source_from_sidecar``), and only
    then does a record left over claim the handlers of an entry holding them beside
    others (a user's). A legacy entry's inline marker names its owner. A handler with the
    same command under another event or entry is never APM's (#7355). Each is named by
    place with its command redacted.
    """
    from ...hook_contract import display_hook_command
    from ...install.hook_script_refs import every_hook_command_field

    unproven = [] if unproven is None else unproven
    data = _read_hook(config)
    if not data:
        return False, []
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        return False, []
    owners = _entry_owners(hooks, _read_hook(sidecar, sidecar=True) or {})
    ours, theirs = [], any(key != "hooks" for key in data)
    for event, entries in hooks.items():
        for i, entry in enumerate(entries if isinstance(entries, list) else (), 1):
            owner, places = owners.get((event, i), (None, set()))
            if (isinstance(owner, frozenset) and slug in owner) or (
                owner is None
                and runs_placed is not None
                and (
                    runs_placed(list(every_hook_command_field(entry)), config.parent)
                    or _moves_or_hides(list(every_hook_command_field(entry)))
                )
            ):
                unproven.append(f"{event} entry {i}")
            nested = isinstance(entry, dict) and isinstance(entry.get("hooks"), list)
            for j, handler in enumerate(entry["hooks"] if nested else [entry], 1):
                if owner != slug or j not in places:
                    theirs = True
                    if retained is not None and isinstance(handler, dict):
                        retained.append(handler)  # a handler the steps keep, whoever owns it
                    continue
                place = f"{event} entry {i}" + (f" handler {j}" if nested else "")
                commands = list(every_hook_command_field(handler))
                kind = handler.get("type", "hook") if isinstance(handler, dict) else "hook"
                shown = display_hook_command("; ".join(commands)) if commands else None
                ours.append(f"{place} (runs {shown})" if shown else f"{place} (a {kind} hook)")
    return bool(ours) and not theirs, ours


def _entry_owners(
    hooks: dict, recorded: dict
) -> dict[tuple[str, int], tuple[str | frozenset[str], set[int]]]:
    """``{(event, 1-based entry): (owner slug, its 1-based handler places)}`` for every disk
    entry an owner provably holds: inline markers, then exact records through the canonical
    owner, then a left-over record's handlers inside a mixed entry. An entry that may be
    several bundles' (or one's, unproven) maps to the frozenset of them and no place."""
    import copy

    from ...integration.hook_event_validation import reinject_apm_source_from_sidecar
    from ...integration.hook_ownership import parse_local_bundle_hook_source

    def slug_of(marker: Any) -> str | None:
        return (parse_local_bundle_hook_source(marker) or (None,))[0]

    def plain(entry: dict) -> dict:
        return {key: value for key, value in entry.items() if key != "_apm_source"}

    marked = copy.deepcopy(hooks)
    reinject_apm_source_from_sidecar(marked, recorded)
    found: dict[tuple[str, int], tuple[str, set[int]]] = {}
    for event, entries in marked.items():
        if not isinstance(entries, list):
            continue
        left = _left_records(recorded.get(event), slug_of, plain)
        loose = []
        for i, entry in enumerate(entries, 1):
            marker = entry.get("_apm_source") if isinstance(entry, dict) else None
            if not isinstance(marker, str):
                loose.append((i, entry))  # only an unmarked entry may hold a record's handlers
                continue
            # A dependency's or _local marker keeps its owner too: never this bundle's.
            owner = slug_of(marker) or marker
            size = len(entry["hooks"]) if isinstance(entry.get("hooks"), list) else 1
            found[(event, i)] = (owner, set(range(1, size + 1)))
            # The record this entry consumed is no longer free for a mixed entry.
            hit = next(
                (
                    r
                    for r in left
                    if slug_of(r.get("_apm_source")) == owner and plain(r) == plain(entry)
                ),
                None,
            )
            if hit is not None:
                left.remove(hit)
        # Across the whole event (#7372): an entry is a record's only when that record is
        # the one fitting it and fits no other entry. Anything else proves no owner, so no
        # handler of it is named (fail closed: under-naming keeps the user's bytes).
        fits = {
            i: [(n, places) for n, record in enumerate(left) if (places := _fits(entry, record))]
            for i, entry in loose
        }
        for i, entry in loose:
            candidates = fits[i]
            if not candidates:
                # Holding a record's handlers only once matchers are spelled alike (a shared
                # root keeps one harness's shape, #7372): unproven, so kept and never named.
                maybe = frozenset(
                    slug_of(record.get("_apm_source"))
                    for record in left
                    if _respelled(entry, record)
                )
                if maybe:
                    found[(event, i)] = (maybe, set())
                continue
            # A record's handlers beside others prove no owner (#7372): a user's handler
            # added to the bundle's entry and a package's own entry holding the same handler
            # are the same bytes, so the entry is kept and none of its handlers is named.
            found[(event, i)] = (
                frozenset(slug_of(left[m].get("_apm_source")) for m, _p in candidates),
                set(),
            )
    return found


def _left_records(records: Any, slug_of: Any, plain: Any) -> list[dict]:
    """An event's local-bundle records, one per (bundle, content) in sidecar order: the
    canonical owner's copy limit, so a duplicate record or a keyed and an unkeyed marker of
    one bundle (#7372) proves one entry, never a second identical one."""
    import json

    seen: set = set()
    left = []
    for record in records if isinstance(records, list) else ():  # a malformed event: none
        owner = slug_of(record.get("_apm_source")) if isinstance(record, dict) else None
        if owner is None:
            continue
        key = (owner, json.dumps(plain(record), sort_keys=True))
        if key not in seen:
            seen.add(key)
            left.append(record)
    return left


def _respelled(entry: Any, record: dict) -> bool:
    """Whether *entry* holds *record*'s handlers (all of them, maybe beside others) once
    matchers are spelled alike (absent, empty and ``*`` match every tool): it may be the
    record's, but nothing proves it (#7372)."""
    from ...integration.hook_shared_scope import _matcher_key

    if not isinstance(entry, dict) or not isinstance(entry.get("hooks"), list):
        return False
    wanted = record.get("hooks")
    if not isinstance(wanted, list):
        return False

    def shape(node: dict) -> dict:
        kept = {k: v for k, v in node.items() if k not in ("hooks", "_apm_source")}
        return {**kept, "matcher": _matcher_key(kept.get("matcher"))}

    if shape(entry) != shape(record):
        return False
    free = list(entry["hooks"])
    for handler in wanted:
        if handler not in free:
            return False
        free.remove(handler)
    return True


def _fits(entry: Any, record: dict) -> set[int]:
    """The 1-based places of *record*'s handlers inside *entry* when it holds them beside
    others (a user's), else an empty set; an entry equal to a record is the canonical
    owner's to prove, never this fallback's."""
    if not isinstance(entry, dict) or not isinstance(entry.get("hooks"), list):
        return set()
    handlers = entry["hooks"]
    wanted = record.get("hooks")
    shape = {k: v for k, v in entry.items() if k not in ("hooks", "_apm_source")}
    if not isinstance(wanted, list) or len(wanted) >= len(handlers):
        return set()
    if {k: v for k, v in record.items() if k not in ("hooks", "_apm_source")} != shape:
        return set()
    places, free = set(), list(enumerate(handlers, 1))
    for handler in wanted:
        hit = next((j for j, h in free if h == handler), None)
        if hit is None:
            return set()
        places.add(hit)
        free = [(j, h) for j, h in free if j != hit]
    return places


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
    from ...install.local_bundle_hook_trust import bundle_hooks_in_use, retire_bundle_hooks
    from ...install.local_bundle_pending import (
        forget_bundle_source,
        mark_bundles_retiring,
        restore_bundle_sources,
        retiring_bundle_slugs,
    )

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
    released = _report_shared_scripts(
        bundle_scope, [s for s in slugs if s in deployed], deployed, logger
    )
    if dry_run:
        for slug in slugs:
            logger.dry_run_notice(f"Would remove hooks from local bundle '{slug}'")
        return
    # Read first: the hook records that name a bundle's package id leave with its hooks.
    mcp_owners = _mcp_owner_tokens(slugs, bundle_scope)
    # A keyless bundle's kept source goes before its hooks: a failed update removes
    # nothing, and the retry is the same command. A later failure keeps it again (#7277).
    user = is_user_scope(scope)
    # What a retry selects by name if the staged lockfile never lands: as it is now.
    installed = _installed_slugs(bundle_scope)
    forgotten: dict[str, dict] = {}
    try:
        for slug in slugs:
            if (entry := forget_bundle_source(root, lock_dir, slug)) is not None:
                forgotten[slug] = entry
    except (OSError, ValueError) as exc:
        restored = restore_bundle_sources(root, lock_dir, forgotten)
        shown = _shown_state_path(root / _SOURCES_RECORD, bundle_scope, user)
        logger.error(
            f"Local bundle hooks were not removed: {shown} could not be updated ({exc}). "
            f"Fix that{_retry(slugs, bundle_scope, user, restored=restored)}"
        )
        sys.exit(1)
    try:
        mark_bundles_retiring(lock_dir, slugs, "hooks")
    except (OSError, ValueError) as exc:
        restored = restore_bundle_sources(root, lock_dir, forgotten)
        logger.error(
            f"Local bundle hooks were not removed: {_PENDING_RECORD} could not be updated "
            f"({exc}); no hooks were removed. Fix access to that file"
            f"{_retry(slugs, bundle_scope, user, restored=restored)}"
        )
        sys.exit(1)
    unconfirmed: dict[str, tuple[str, ...]] = {}
    gone: list[str] = []
    try:
        for slug in slugs:
            if slug not in deployed:
                continue
            retired = retire_bundle_hooks(
                root, targets, slug, lock_dir=lock_dir, reason=None, logger=logger
            )
            if retired.failed_paths:
                unconfirmed[slug] = retired.failed_paths
            elif not retired.held:  # a held bundle keeps its hooks, record and source
                gone.append(slug)
        if released and not unconfirmed:
            # The kept scripts no bundle runs become the user's (#7387): no lock row claims them.
            from ...install.local_bundle_hook_trust import _drop_lock_rows

            _drop_lock_rows(lock_dir, released)
    except (OSError, ValueError) as exc:
        _stop_after_failed_retirement(
            exc,
            slugs,
            gone,
            forgotten,
            bundle_scope,
            installed=installed,
            scope=scope,
            logger=logger,
        )
    left = _owned(bundle_scope)
    for slug, paths in unconfirmed.items():
        left[slug] = tuple(sorted({*left.get(slug, ()), *paths}))
    failed = [slug for slug in slugs if slug in left]
    # Pending state goes only for a bundle whose hooks are confirmed gone, and only once
    # the staged lockfile lands; a failed commit keeps the sources it forgot (#7277).
    _complete_once_committed(
        slugs,
        failed,
        forgotten,
        bundle_scope,
        installed=installed,
        mcp_owners=mcp_owners,
        scope=scope,
        logger=logger,
        hooks_only="'apm uninstall' removes a local bundle's hooks only.",
    )
    # Every failure is reported, each with its own recovery step, before exiting.
    for slug in failed:
        _report_kept_hooks(logger, slug, ", ".join(left[slug]) or "merged hook configuration")
    _restore_or_report(failed, forgotten, bundle_scope, user, logger, "their files are repaired")
    if failed:
        sys.exit(1)


def _stop_after_failed_retirement(
    exc: Exception,
    slugs: list[str],
    gone: list[str],
    forgotten: dict[str, dict],
    bundle_scope: _BundleScope,
    *,
    installed: set[str],
    scope: Any,
    logger: Any,
) -> NoReturn:
    """Exit 1 after a retirement step raised before the lockfile write staged (#7277).

    The bundles in *gone* are removed, their lockfile rows staged, so their records
    finish once that lockfile is on disk; a failed commit keeps their sources and
    notes. Every other forgotten source is kept again. The step is printed once the
    lockfile write settles: on disk, it selects only the bundles left, as the removed
    ones' paths now refuse; not written, it selects them all again.
    """
    from ...core.scope import is_user_scope
    from ...deps.lockfile_write_authority import after_lockfile_commit, unless_lockfile_commits

    user = is_user_scope(scope)
    left = [slug for slug in slugs if slug not in gone]
    cause = f"Local bundle hooks were not all removed ({exc})."
    if left and not _restore_or_report(
        left, forgotten, bundle_scope, user, logger, "it is fixed", installed, cause=cause
    ):
        cause = ""  # reported, with the file that keeps the retry from selecting them

    def uncommitted() -> None:
        restored = _restore_or_report(
            gone, forgotten, bundle_scope, user, logger, "apm.lock.yaml can be written", installed
        )
        if cause and left and restored:
            then = _retry(slugs, bundle_scope, user, restored=restored, installed=installed)
            logger.error(f"{cause} Fix that{then}")

    def committed() -> None:
        _finish_records(gone, bundle_scope, scope=scope, logger=logger)
        if cause and left:
            logger.error(
                f"{cause} Fix that{_retry_left(left, gone, bundle_scope, user, installed)}"
            )

    if cause and not left:
        logger.error(cause)
    unless_lockfile_commits(uncommitted)
    after_lockfile_commit(committed)
    sys.exit(1)


def _retry_left(
    left: list[str], gone: list[str], bundle_scope: _BundleScope, user: bool, installed: set[str]
) -> str:
    """The step for *left* once *gone* left the lockfile: the same command would now
    refuse *gone*'s path, so it is never printed; the name step, else each path (#7277)."""
    if not gone:
        return _retry(left, bundle_scope, user, restored=True, installed=installed)
    if by_name := _rerun_by_name(left, bundle_scope, user, installed - set(gone)):
        return f", {by_name}."
    shown = ", ".join(f"'{slug}'" for slug in left)
    return f", then run it again with only the path {shown} was installed from."


def _complete_once_committed(
    slugs: list[str],
    failed: list[str],
    forgotten: dict[str, dict],
    bundle_scope: _BundleScope,
    *,
    installed: set[str],
    mcp_owners: Any,
    scope: Any,
    logger: Any,
    hooks_only: str,
) -> None:
    """Finish the uninstall of *slugs* once the lockfile the command staged is on disk.

    A failed commit keeps the kept sources of the bundles whose hooks went, and their
    retiring note, and claims no removal: the same command by path finishes (#7277).
    With nothing staged it finishes now. *failed* bundles are reported by the caller.
    """
    from ...core.scope import is_user_scope
    from ...deps.lockfile_write_authority import after_lockfile_commit, unless_lockfile_commits

    done = [slug for slug in slugs if slug not in failed]
    user = is_user_scope(scope)
    unless_lockfile_commits(
        lambda: _restore_or_report(
            done, forgotten, bundle_scope, user, logger, "apm.lock.yaml can be written", installed
        )
    )

    def finish() -> None:
        if _finish_records(done, bundle_scope, scope=scope, logger=logger) and not failed:
            sys.exit(1)
        if not failed:
            _report_removed(slugs, bundle_scope, mcp_owners, scope, logger, hooks_only)

    after_lockfile_commit(finish)


def _restore_or_report(
    slugs: list[str],
    forgotten: dict[str, dict],
    bundle_scope: _BundleScope,
    user: bool,
    logger: Any,
    once: str,
    installed: set[str] | None = None,
    *,
    cause: str = "",
) -> bool:
    """Keep again the forgotten sources of *slugs*; when that fails too, name the file
    and the step that still selects them, *once* the first failure (*cause*, said
    first) is fixed, and return False (#7277). *installed* is what the retry finds
    when the staged lockfile never lands."""
    from ...install.local_bundle_pending import restore_bundle_sources

    root = bundle_scope.root
    kept = {slug: forgotten[slug] for slug in slugs if slug in forgotten}
    if restore_bundle_sources(root, bundle_scope.lock_dir, kept):
        return True
    logger.error(
        f"{cause + ' ' if cause else ''}"
        f"{_shown_state_path(root / _SOURCES_RECORD, bundle_scope, user)} could not be "
        "updated either, so the same path no longer selects those bundles; once "
        f"{once}{_retry(slugs, bundle_scope, user, restored=False, installed=installed)}"
    )
    return False


def _report_removed(
    slugs: list[str],
    bundle_scope: _BundleScope,
    mcp_owners: Any,
    scope: Any,
    logger: Any,
    hooks_only: str,
) -> None:
    """Print each removed bundle and what stays installed out of uninstall's reach;
    *hooks_only* is uninstall_local_bundles' line on what uninstall removes."""
    from ...install.local_bundle_hook_trust import installed_local_bundles

    for slug in slugs:
        logger.success(f"Removed hooks from local bundle '{slug}'", symbol="check")
    stays = []
    if servers := _recorded_mcp_servers(mcp_owners, bundle_scope.lock_dir):
        whose = "This bundle's" if len(slugs) == 1 else "These bundles'"
        stays.append(f"{whose} MCP server(s) stay installed: {', '.join(servers)}.")
    _names, kept = installed_local_bundles(scope, bundle_scope.apm_package)
    if kept:
        # Every local bundle's files share one lockfile owner (#7464): never count per bundle.
        stays.append(f"{kept} file(s) from local bundles stay installed (not tracked per bundle).")
    if stays:
        # Out of uninstall's reach by design (#3700, R132a): context, not a kept item.
        logger.info(
            f"{' '.join(stays)} {hooks_only} See "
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
