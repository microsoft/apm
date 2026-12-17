"""Receipt-bound cleanup of deployed files no lock entry claims (#3188).

The lockfile stays the declarative contract. When a teammate's commit drops
a package from both ``apm.yml`` and ``apm.lock.yaml``, no lock entry names
the files it deployed here any more, but this installation's own deployment
receipts still do. Under req-lk-024 (amendment 0.1.77) such a file may be
deleted only when the receipt binds to this project root and installation,
the file still holds the receipted bytes, no current or freshly deployed
owner claims the path, and a complete, successful, non-narrowed install or
prune runs. An edited file is kept and named. Audit reports the same
selection read-only.

This module is the single selector for install, prune and audit; deletion
routes through ``remove_stale_deployed_files`` and receipt retirement
through ``DeploymentMaterializationSession``.
"""

from __future__ import annotations

import contextlib
import json
import os
import stat
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from apm_cli.core.deployment_ledger import DeploymentLedgerCodec, DeploymentMaterializationSession
from apm_cli.core.deployment_state import LocatorKind
from apm_cli.utils.paths import relative_posix

if TYPE_CHECKING:
    from apm_cli.core.scope import InstallScope
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.integration.cleanup import CleanupResult
    from apm_cli.integration.targets import TargetProfile


@dataclass(frozen=True)
class ReceiptOrphan:
    """A receipted file no current lock entry or fresh deployment claims."""

    path: str
    """Deployment-root-relative POSIX path."""

    held: bool
    """Whether the file still holds exactly the receipted bytes."""


def _spelling(path: Path) -> str:
    # Case- and normalization-insensitive filesystems spell one entry many
    # ways; any spelling of a claimed path keeps the file.
    return unicodedata.normalize("NFC", path.as_posix()).casefold()


def _claimed_values(lockfiles: Iterable[LockFile | None], deployed: Iterable[str]) -> set[str]:
    values = set(deployed)
    for lockfile in lockfiles:
        if lockfile is None:
            continue
        values.update(DeploymentLedgerCodec.legacy_deployed_file_claims(lockfile))
        values.update(
            DeploymentLedgerCodec.legacy_value(record.locator)
            for record in DeploymentLedgerCodec.from_lockfile(lockfile).records.values()
            if record.locator.kind != LocatorKind.URI
        )
    return {value.replace("\\", "/").rstrip("/") for value in values if "://" not in value}


def _claimed_spellings(root: Path, values: Iterable[str], *, resolved: bool) -> frozenset[str]:
    """Spellings of every claimed path: lexical (no syscalls) or ``resolved``.

    A lexical match keeps the file; only a lexical miss pays for the resolved set,
    so a claim reached through a linked folder still keeps it.
    """
    spellings: set[str] = set()
    for value in values:
        path = Path(value)
        path = path if path.is_absolute() else root / path
        spellings.add(_spelling(path.resolve() if resolved else Path(os.path.normpath(path))))
    return frozenset(spellings)


def _is_claimed(path: Path, claimed: frozenset[str]) -> bool:
    return any(_spelling(entry) in claimed for entry in (path, *path.parents))


def _native_input_prefixes(
    root: Path, targets: Iterable[TargetProfile]
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Spellings of every folder *targets*' adapters deploy into, and of the executable ones.

    Derived from each target's primitive mappings, with and without the
    shared skills root, so legacy per-client skill folders count too. A
    receipted file outside these is never a candidate: there is no
    hardcoded directory and no recursive sweep, and a harness this operation
    does not deploy keeps its files. The second tuple holds the folders of
    gated executable kinds (hooks, canvas extensions).
    """
    from apm_cli.integration.skill_layout import with_every_skill_layout
    from apm_cli.security.executables import ENFORCED_EXEC_TYPES

    prefixes: set[str] = set()
    executables: set[str] = set()
    for profile in with_every_skill_layout(targets):
        if Path(profile.root_dir).is_absolute():
            continue
        for kind, mapping in profile.primitives.items():
            if not mapping.subdir:
                continue  # a merged config at the target root: shared, never a candidate
            base = mapping.deploy_root or profile.root_dir
            spelled = _spelling((root / base / mapping.subdir).resolve())
            prefixes.add(spelled)
            if kind in ENFORCED_EXEC_TYPES:
                executables.add(spelled)
    return tuple(sorted(prefixes)), tuple(sorted(executables))


def _shared_configs(root: Path) -> tuple[frozenset[str], str, bool]:
    """Merged hook and settings files and their sidecars, never deleted whole (#3188).

    Also returns their joined text, decoded so an escaped non-ASCII name still
    matches: a file a kept config still runs is claimed by that config, so its
    hook never dangles. The flag is set when a config exists but cannot be read.
    """
    from apm_cli.integration.hook_ownership import _merged_hook_configs
    from apm_cli.integration.targets import KNOWN_TARGETS

    shared: set[str] = set()
    texts: list[str] = []
    unreadable = False
    for _target, config, sidecar, _cleanup in _merged_hook_configs(root, KNOWN_TARGETS.values()):
        shared.update(_spelling(path.resolve()) for path in (config, sidecar))
        text = _regular_file_text(config)
        if text is None:
            unreadable = unreadable or os.path.lexists(config)
            continue
        texts.append(text)
        with contextlib.suppress(ValueError):  # a non-JSON config keeps its raw text
            texts.append(json.dumps(json.loads(text), ensure_ascii=False))
    return frozenset(shared), "\n".join(texts), unreadable


def _regular_file_text(path: Path) -> str | None:
    """*path*'s text when it is a regular file; never blocks on a FIFO or device."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        return None
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            return None
        try:
            return handle.read().decode("utf-8")
        except (OSError, UnicodeDecodeError):
            return None


def _is_native_input(path: Path, prefixes: tuple[str, ...], shared: frozenset[str]) -> bool:
    spelled = _spelling(path)
    if spelled in shared:
        return False
    return any(spelled.startswith(prefix + "/") for prefix in prefixes)


def _bound_session(
    deploy_root: Path, scope: InstallScope
) -> DeploymentMaterializationSession | None:
    """This installation's receipts, or ``None`` when none bind (moved or invalid)."""
    try:
        return DeploymentMaterializationSession(deploy_root, scope, None)
    except (OSError, ValueError):
        return None


def _select(
    session: DeploymentMaterializationSession,
    lockfiles: Iterable[LockFile | None],
    deployed: Iterable[str],
    targets: Iterable[TargetProfile],
    *,
    held_only: bool = False,
    missing: list[Path] | None = None,
    retires_personal: bool = True,
) -> tuple[ReceiptOrphan, ...]:
    """Unclaimed receipted candidates; *missing* collects unclaimed ones already gone.

    Only a deploying command retires personal outputs: *retires_personal* is True
    for an install alone, which re-derives the personal set (its *deployed* claims
    every live one) and retires the rest. A command that deploys nothing (prune,
    audit --ci, install --frozen) passes False and keeps this clone's proven
    personal files, as it cannot tell a live personal output from a retired one.
    """
    receipts = session.receipt_hashes()
    if not receipts:
        return ()
    root = session.root
    lockfiles = [lockfile for lockfile in lockfiles if lockfile is not None]
    from apm_cli.deps.lockfile import _SELF_KEY

    # The lock's self entry is the project, never a locked package.
    locked = frozenset(
        key for lockfile in lockfiles for key in lockfile.dependencies if key != _SELF_KEY
    )
    # The project's own and local-bundle files follow their own lifecycle.
    project_owned = frozenset().union(*map(DeploymentLedgerCodec.valid_owner_keys, lockfiles))
    project_owned -= locked
    records = session.receipt_records()
    values = _claimed_values(lockfiles, deployed)
    lexical = _claimed_spellings(root, values, resolved=False)
    layout = None  # folders and shared configs, read only once a receipt is unclaimed
    survivors: list[tuple[Path, str, bool]] = []
    for physical in sorted(receipts):
        record = records.get(physical)
        named = record.owners if record is not None else ()
        if not named or not project_owned.isdisjoint(named):
            continue
        if record.locator.value.replace("\\", "/").rstrip("/") in values:
            continue  # the lock claims the very locator the receipt names: no syscalls
        path = Path(physical)
        rel = relative_posix(path, root)  # both resolved: lexical, no syscalls
        if rel is None or _is_claimed(path, lexical):
            continue
        if layout is None:
            layout = (*_native_input_prefixes(root, targets), *_shared_configs(root))
        prefixes, executables, shared, config_text, unreadable = layout
        if not _is_native_input(path, prefixes, shared) or rel in config_text:
            continue
        if (unreadable or not locked.isdisjoint(named)) and _is_native_input(
            path, executables, shared
        ):
            # A locked package's hook or extension (the executables gate decides
            # it), or any hook script while a merged config cannot be read.
            continue
        if path.is_symlink() or not path.is_file():
            if missing is not None and not path.exists() and not path.is_symlink():
                missing.append(path)
            continue
        held = session.receipt_held(path)
        if held or not held_only:
            survivors.append((path, rel, held))
    if not survivors:
        return ()
    claimed = _claimed_spellings(root, values, resolved=True)
    personal = frozenset() if retires_personal else _live_personal(session)
    return tuple(
        ReceiptOrphan(rel, held)
        for path, rel, held in survivors
        if rel not in personal and not _is_claimed(path, claimed)
    )


def _live_personal(session: DeploymentMaterializationSession) -> frozenset[str]:
    """This clone's proven personal files, which no deploy-free command retires (FdAbT).

    The one live-personal exclusion audit --ci, install --frozen and prune share
    (#5955 (c)). A personal output whose receipt, exclude line or bytes no longer
    prove it is not excluded, so prune still cleans it.
    """
    from apm_cli.install.overlay_pull_risk import live_personal  # the one ownership owner

    return live_personal(session.root, user_scope=session.scope.value == "user")


def receipt_orphans(
    deploy_root: Path,
    scope: InstallScope,
    lockfile: LockFile | None,
    *,
    targets: Iterable[TargetProfile],
    prior: LockFile | None = None,
    deployed: Iterable[str] = (),
    missing: list[Path] | None = None,
    retires_personal: bool = True,
) -> tuple[ReceiptOrphan, ...]:
    """Read-only: receipted files under *deploy_root* nothing current claims.

    *lockfile* is the current (committed or staged) lock; *prior* is the lock
    the operation started from, whose own cleanup decides its claims; and
    *deployed* names lock values this operation itself deployed. *missing*
    collects unclaimed receipted files already gone (stale receipts). Without
    a lockfile nothing is selected: an absent lock is no evidence that a file
    is unclaimed.
    """
    if lockfile is None:
        return ()
    session = _bound_session(deploy_root, scope)
    if session is None:
        return ()
    return _select(
        session,
        (lockfile, prior),
        deployed,
        targets,
        missing=missing,
        retires_personal=retires_personal,
    )


def held_orphan_paths(
    deploy_root: Path, user_scope: bool, lockfile: LockFile | None, targets: Iterable[TargetProfile]
) -> list[str]:
    """The leftovers ``audit --ci`` reports orphaned and ``install --frozen`` refuses on (I3).

    The one predicate both gates share: unedited receipted files under the
    project-relative *targets* that *lockfile* no longer claims. This clone's
    proven personal files are its own, never leftovers (#5955 (c)).
    """
    from apm_cli.core.scope import InstallScope

    scope = InstallScope.USER if user_scope else InstallScope.PROJECT
    project = [target for target in targets if target.managed_deploy_root is None]
    orphans = receipt_orphans(deploy_root, scope, lockfile, targets=project, retires_personal=False)
    held = [orphan for orphan in orphans if orphan.held]
    return [orphan.path for orphan in _untracked(deploy_root, user_scope, held)]


def _untracked(deploy_root: Path, user_scope: bool, orphans):
    """*orphans* minus each personal output force-added to git: the one tracked-path veto
    (#6608 8eXZ, FSN1l, J29).

    A tracked file this clone's personal receipt claims is the team's now, never a
    leftover: install keeps it, so audit --ci and install --frozen never report it. A
    team file no lock records is a leftover, tracked or not (I1). An unreadable personal
    record, or git that cannot say, keeps every path it might cover (fail closed).
    """
    if not orphans or user_scope:
        return list(orphans)
    from apm_cli.install.overlay_pull_risk import cleanup_keeps  # the one predicate

    kept = cleanup_keeps(deploy_root, [orphan.path for orphan in orphans])
    return [orphan for orphan in orphans if orphan.path not in kept]


def lockless_leftovers(
    deploy_root: Path, scope: InstallScope, package, targets: Iterable[TargetProfile]
) -> tuple[ReceiptOrphan, ...]:
    """Read-only: unedited receipted files left once nothing is declared and no lockfile exists.

    ``apm uninstall`` of the last dependency deletes apm.lock.yaml. Without a
    lockfile nothing proves APM still owns a file (a user may hold the same
    bytes), so these are reported and never deleted (#3188).
    """
    if package is None or package.get_all_apm_dependencies():
        return ()
    from apm_cli.deps.lockfile import LockFile

    return tuple(
        orphan
        for orphan in receipt_orphans(deploy_root, scope, LockFile(), targets=targets)
        if orphan.held
    )


def report_lockless_leftovers(project_root: Path, package, logger) -> None:
    """Name, never delete, :func:`lockless_leftovers` of a project with no apm.lock.yaml."""
    from apm_cli.core.scope import InstallScope
    from apm_cli.deps.lockfile import get_lockfile_path
    from apm_cli.integration.targets import resolve_targets
    from apm_cli.utils.diagnostics import printable_ascii_text

    if logger is None or get_lockfile_path(project_root).exists():
        return
    try:
        explicit = list(package.canonical_targets) or None
        targets = resolve_targets(project_root, user_scope=False, explicit_target=explicit)
        leftovers = lockless_leftovers(project_root, InstallScope.PROJECT, package, targets)
    except Exception:
        return
    if leftovers:
        logger.info(
            f"{len(leftovers)} file(s) APM deployed here are no longer declared, and no "
            "apm.lock.yaml proves APM still owns them; delete them if you no longer need them:"
        )
        for leftover in leftovers:
            logger.tree_item(f"  - {printable_ascii_text(leftover.path)}")


def receipt_cleanup_pending(
    project_root: Path,
    lockfile: LockFile | None,
    *,
    target: str | list[str] | None = None,
    changes_only: bool = False,
) -> bool:
    """Whether a full install of *project_root* would remove a receipted leftover (#3188).

    The install fast paths call this before skipping the pipeline, so a pull
    that drops the last dependency still converges in one install. *target* is
    the install's ``--target`` selection, which wins over apm.yml's. A receipt
    whose unclaimed file is already gone is work too: cleanup retires it (I1).
    Doubt (no lock, no receipt, unresolvable targets) answers ``False``: the
    no-op keeps every file. *changes_only*: only what cleanup would change counts, not
    an edited leftover it merely keeps and names (a dry run never advertises that).
    """
    from apm_cli.core.scope import InstallScope, manifest_file
    from apm_cli.integration.targets import resolve_targets
    from apm_cli.models.apm_package import APMPackage

    if lockfile is None:
        return False
    session = _bound_session(project_root, InstallScope.PROJECT)
    if session is None or not session.receipt_hashes():
        return False
    try:
        package = APMPackage.from_apm_yml(manifest_file(project_root))
        explicit = target or list(package.canonical_targets) or None
        targets = resolve_targets(project_root, user_scope=False, explicit_target=explicit)
    except Exception:
        return False
    missing: list[Path] = []
    orphans = _select(session, (lockfile,), (), targets, missing=missing)
    held = [orphan for orphan in orphans if orphan.held]
    # A force-added personal output is the team's: cleanup vetoes it, so it is no work.
    if missing or (held and _untracked(project_root, False, held)):
        return True
    # An edited leftover is work too: cleanup keeps it and names it (req-lk-024),
    # unless the personal layer claims it, which names its own edits.
    if changes_only or not orphans:
        return False
    from apm_cli.install.overlay_pull_risk import personal_claims  # the owner reads it

    personal = personal_claims(project_root)
    edited = [orphan for orphan in orphans if orphan.path not in personal]
    return bool(edited and _untracked(project_root, False, edited))


def remove_receipt_orphans(
    deploy_root: Path,
    scope: InstallScope,
    lockfile: LockFile | None,
    *,
    diagnostics,
    targets: Iterable[TargetProfile],
    prior: LockFile | None = None,
    deployed: Iterable[str] = (),
    retires_personal: bool = True,
    withheld: Iterable[str] = (),
) -> CleanupResult:
    """Delete receipted files nothing current claims and that hold their receipted bytes.

    Callers invoke this only after a complete, successful, non-narrowed
    install or prune; arguments are those of :func:`receipt_orphans`. An
    edited file is kept with its receipt and named in one diagnostic;
    deleted files retire their receipt rows, and only directories left
    empty are removed.
    """
    from apm_cli.integration.base_integrator import BaseIntegrator
    from apm_cli.integration.cleanup import (
        CleanupResult,
        DeploymentEvidence,
        remove_stale_deployed_files,
    )

    user_scope = scope.value == "user"
    session = _bound_session(deploy_root, scope) if lockfile is not None else None
    if session is None:
        return CleanupResult(user_scope=user_scope)
    missing: list[Path] = []
    orphans = _select(
        session,
        (lockfile, prior),
        deployed,
        targets,
        missing=missing,
        retires_personal=retires_personal,
    )
    if missing:
        # A receipt for a file the user moved aside is stale: identical bytes the
        # user writes there later are theirs, never APM's to delete (I1).
        session.retire(missing)
    orphans = _untracked(deploy_root, user_scope, orphans)
    if orphans and not user_scope:
        # A *withheld* (policy-refused) harness's receipted personal file is the overlay
        # owner's to keep, never a team orphan (#5955 clause 8); any other is cleaned.
        kept = _withheld_personal(deploy_root, [o.path for o in orphans], withheld)
        orphans = [orphan for orphan in orphans if orphan.path not in kept]
    if not orphans:
        return CleanupResult(user_scope=user_scope)
    root = session.root
    result = remove_stale_deployed_files(
        [orphan.path for orphan in orphans],
        root,
        dep_key="",
        targets=None,
        diagnostics=diagnostics,
        # Receipts only: no lock entry names these files, so there is no
        # locked render, and a receipt mismatch keeps the file as edited.
        evidence=DeploymentEvidence(
            deploy_root=root,
            receipts=session.receipt_hashes(),
            render=None,
            user_scope=user_scope,
            kept=(),
        ),
        failed_path_retained=False,
        user_scope=user_scope,
    )
    BaseIntegrator.cleanup_empty_parents(result.deleted_targets, stop_at=root)
    return result


def _withheld_personal(
    project_root: Path, paths: list[str], withheld: Iterable[str]
) -> frozenset[str]:
    """The *paths* this clone's personal receipt claims for a *withheld* harness (its
    writer or a shared reader); none when nothing is withheld (no receipt read). When the
    record is unreadable (even once this command named it: unreadable_state reads past
    the memo), every shared-root path."""
    harnesses = frozenset(withheld)
    if not harnesses:
        return frozenset()
    from apm_cli.install.overlay_state import load_receipt
    from apm_cli.install.overlay_state_file import OverlayStateUnreadable, unreadable_state

    if unreadable_state(project_root) is not None:
        return _shared_root_paths(paths)
    try:
        receipt = load_receipt(project_root)
    except OverlayStateUnreadable:  # nothing proves a shared-root path is not personal
        return _shared_root_paths(paths)
    return frozenset(
        path for path in paths if path in receipt and receipt[path].consumers & harnesses
    )


def _shared_root_paths(paths: list[str]) -> frozenset[str]:
    """The *paths* under a root more than one harness deploys into: only there can a
    personal file sit among the team's. A root one harness owns is the team's (QL)."""
    from apm_cli.integration.targets import KNOWN_TARGETS, get_integration_prefixes

    owners = [get_integration_prefixes([profile]) for profile in KNOWN_TARGETS.values()]
    return frozenset(
        path for path in paths if sum(path.startswith(prefixes) for prefixes in owners) > 1
    )


def release_team_replaced(project_root: Path, paths: list[str]) -> frozenset[str]:
    """Forget APM's deployment records of personal outputs a teammate commit replaced
    (#5955 t5a): APM no longer treats those files as its own, so no later cleanup
    retires the team's tracked file, whatever bytes it holds.

    A path the team lock claims keeps its records: the lock wins, so J29 still retires
    the team's leftover once the team drops the package. An unreadable lock releases
    nothing (fail closed: a kept record never deletes a file the predicate keeps).

    Returns the *paths* whose personal claim may drop: those released, and those the
    lock claims (the lock wins). After an unreadable lock, none: every claim stays."""
    from apm_cli.core.scope import InstallScope
    from apm_cli.install.overlay_lock_claims import LockUnreadableError, lock_claimed

    if not paths:
        return frozenset()
    try:
        team = lock_claimed(project_root, paths, strict=True)
    except LockUnreadableError:
        return frozenset()
    own = [path for path in paths if path not in team]
    if not own:
        return frozenset(paths)
    session = _bound_session(project_root, InstallScope.PROJECT)
    if session is None:  # the records cannot be read: only the lock-claimed claims drop
        return frozenset(team)
    session.retire([project_root / path for path in own])
    return frozenset(paths)
