"""Legacy-row rebuild of the deployment ledger, kept beside its codec (#5578 X11)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from apm_cli.core.deployment_state import (
    DeploymentLedger,
    DeploymentLocator,
    DeploymentRecord,
    LocatorKind,
)

if TYPE_CHECKING:
    from apm_cli.deps.lockfile import LockFile


def rebuild_from_legacy(
    codec: Any,
    lockfile: LockFile,
    prior_bundle_paths: frozenset[str],
    *,
    prior_ledger: DeploymentLedger | None = None,
    preferred_locators: dict[str, DeploymentLocator] | None = None,
    bundle_scopes: Mapping[str, str] | None = None,
) -> None:
    """Rebuild compatibility rows and restore surviving bundle provenance.

    A surviving bundle row keeps the scope its unambiguous prior claim
    recorded (*bundle_scopes*, default: from *prior_ledger*); the path
    prefix alone cannot tell a user-scope ``.claude/`` path from a project
    one (#3995).
    """
    if bundle_scopes is None and prior_ledger is not None:
        bundle_scopes = codec._bundle_scopes((prior_ledger,))
    lockfile.deployment_ledger = DeploymentLedger(records={})
    lockfile._deployments_present = False
    lockfile.deployment_ledger = codec.from_lockfile(lockfile)
    lockfile._deployments_present = True
    if prior_ledger is not None:
        previous_by_locator = {
            (
                record.locator.kind,
                (record.locator.target if record.locator.kind == LocatorKind.URI else None),
                record.locator.value,
                record.locator.runtime,
                record.locator.scope,
            ): record
            for record in prior_ledger.records.values()
        }
        records: dict[str, DeploymentRecord] = {}
        for record in lockfile.deployment_ledger.records.values():
            locator = record.locator
            previous = previous_by_locator.get(
                (
                    locator.kind,
                    locator.target if locator.kind == LocatorKind.URI else None,
                    locator.value,
                    locator.runtime,
                    locator.scope,
                )
            )
            preferred = (
                (preferred_locators or {}).get(locator.value)
                if locator.kind == LocatorKind.PROJECT_RELATIVE
                else None
            )
            if previous is None and preferred is None:
                records[locator.key] = record
                continue
            active_owner = (
                previous.active_owner
                if previous is not None and previous.active_owner in record.owners
                else record.active_owner
            )
            # URI locators (MCP/LSP servers) are re-synthesized with
            # content_hash=None by from_lockfile().  Carry forward the
            # prior hash so a rebuild cycle does not silently drop a
            # baseline recorded by a successful native write.
            content_hash = record.content_hash
            if (
                content_hash is None
                and previous is not None
                and previous.content_hash is not None
                and locator.kind is LocatorKind.URI
            ):
                content_hash = previous.content_hash
            preserved = DeploymentRecord(
                locator=preferred or previous.locator,
                owners=record.owners,
                active_owner=active_owner,
                content_hash=content_hash,
            )
            records[preserved.locator.key] = preserved
        _carry_pending_mcp_rows(lockfile, prior_ledger, records)
        lockfile.deployment_ledger = DeploymentLedger(records=records)
    surviving_paths = prior_bundle_paths.intersection(lockfile.local_deployed_files)
    codec._mark_local_bundle_paths(
        lockfile,
        surviving_paths,
        scopes={
            path: scope for path, scope in (bundle_scopes or {}).items() if path in surviving_paths
        },
        targets=_bundle_targets(codec, prior_ledger, surviving_paths),
    )


def _bundle_targets(
    codec: Any, prior_ledger: DeploymentLedger | None, paths: frozenset[str]
) -> dict[str, str]:
    """The target each surviving bundle claim recorded, when its prior claims agree.

    A rebuild of the compatibility rows (dropping another bundle's rows, #7598) keeps
    a user-scope row's target, so the row is written back in the form install wrote
    (target-relative), never respelled to an absolute path.
    """
    from apm_cli.core.deployment_ledger import _LOCAL_BUNDLE_OWNER

    found: dict[str, set[str]] = {}
    for record in prior_ledger.records.values() if prior_ledger is not None else ():
        value = codec.legacy_value(record.locator)
        if value in paths and record.active_owner == _LOCAL_BUNDLE_OWNER:
            found.setdefault(value, set()).add(record.locator.target)
    return {value: next(iter(t)) for value, t in found.items() if len(t) == 1}


def apply_mcp_native_hashes(
    lockfile: LockFile,
    native_hashes: dict[str, dict[str, str]],
) -> None:
    """Replace MCP URI content hashes from an authoritative map.

    Coordinates present in *native_hashes* receive the supplied hash
    (validated — malformed envelopes are rejected, stored as ``None``).
    Coordinates absent from the map receive ``None``.
    """
    from apm_cli.core.deployment_ledger import _is_mcp_entry_hash

    records = dict(lockfile.deployment_ledger.records)
    changed = False
    for key, record in list(records.items()):
        locator = record.locator
        if (
            locator.kind is not LocatorKind.URI
            or locator.target != "mcp"
            or locator.runtime is None
        ):
            continue
        supplied = (native_hashes.get(locator.runtime) or {}).get(locator.value)
        new_hash = supplied if _is_mcp_entry_hash(supplied) else None
        pending = lockfile._pending_mcp_retirements.get(locator.runtime, set())
        if new_hash is None and locator.value in pending:
            # A pending retirement exists only through its fingerprint (#4864).
            pending.discard(locator.value)
            del records[key]
            changed = True
        elif new_hash != record.content_hash:
            records[key] = DeploymentRecord(
                locator=locator,
                owners=record.owners,
                active_owner=record.active_owner,
                content_hash=new_hash,
            )
            changed = True
    if changed:
        lockfile.deployment_ledger = DeploymentLedger(records=records)


def pending_mcp_rows(lockfile: LockFile, *, fingerprinted: bool = True) -> dict[str, set[str]]:
    """MCP rows the lock records outside ``mcp_target_servers``: pending retirements.

    A refused deselection keeps the runtime's fingerprint as its claim (#4864);
    an earlier reader ignores such a row. ``fingerprinted=False`` returns the
    other rows outside the claims instead: they carry no usable fingerprint (none,
    or one the canonical MCP validator rejects), so nothing explains them.
    """
    from apm_cli.core.deployment_ledger import _is_mcp_entry_hash

    pending: dict[str, set[str]] = {}
    if not lockfile._mcp_target_servers_present:
        return pending
    # An empty map beside a server the lock still lists as installed is authored
    # ownership (APM owns nothing here): hands-off, never a pending retirement. A refusal
    # whose install dropped the last declaration lists no such server (#6655 re-land).
    hands_off = (
        set(lockfile.mcp_servers or ()) if not any(lockfile.mcp_target_servers.values()) else set()
    )
    configs = lockfile.mcp_configs or {}
    for record in lockfile.deployment_ledger.records.values():
        locator = record.locator
        if (
            locator.kind is LocatorKind.URI
            and locator.target == "mcp"
            and locator.runtime is not None
            and _is_mcp_entry_hash(record.content_hash) is fingerprinted
            and locator.value not in (lockfile.mcp_target_servers.get(locator.runtime) or ())
            and not _authored_hands_off(locator.value, locator.runtime, hands_off, configs)
        ):
            pending.setdefault(locator.runtime, set()).add(locator.value)
    return pending


def _authored_hands_off(
    name: str, runtime: str, hands_off: set[str], configs: dict[str, Any]
) -> bool:
    """Whether an authored empty map leaves *name* on *runtime* alone.

    Only where the lock's recorded declaration still deploys to *runtime*: a runtime it
    no longer selects holds a refused retirement's leftover, the shape a narrowed
    ``--target`` refusal writes, never an authored claim (#7126).
    """
    if name not in hands_off:
        return False
    from apm_cli.install.mcp.kept_verdict import declares_runtime

    declaration = configs.get(name)
    return declaration is None or declares_runtime(declaration, runtime)


def _carry_pending_mcp_rows(
    lockfile: LockFile, prior: DeploymentLedger, records: dict[str, DeploymentRecord]
) -> None:
    """Keep each marked pending MCP row a rebuild from the claim views would drop."""
    for key, record in prior.records.items():
        locator = record.locator
        if (
            key not in records
            and locator.kind is LocatorKind.URI
            and locator.target == "mcp"
            and record.content_hash is not None
            and locator.value in lockfile._pending_mcp_retirements.get(locator.runtime or "", ())
        ):
            records[key] = record


def mark_pending_mcp_retirements(
    lockfile: LockFile, pending: dict[str, set[str]], claimed: Any = None
) -> None:
    """Keep these MCP rows, with their fingerprints, as pending retirements (#4864);
    a runtime that *claimed* a server again ends its pending retirement there."""
    for runtime, names in pending.items():
        lockfile._pending_mcp_retirements.setdefault(runtime, set()).update(names)
    for runtime, names in (claimed or {}).items():
        lockfile._pending_mcp_retirements.get(runtime, set()).difference_update(names)


def carry_pending_mcp_retirements(lockfile: LockFile, existing: LockFile) -> None:
    """Carry *existing*'s pending MCP retirements, rows and markers, into a rebuilt *lockfile*.

    An install that rebuilds the lock from its dependencies (``LockfilePhase``)
    starts from a fresh ledger; without this the pending rows are gone before
    the MCP phase can retire their entries on their fingerprints (#4864).
    """
    pending = {runtime: set(names) for runtime, names in existing._pending_mcp_retirements.items()}
    if not any(pending.values()):
        return
    # Pending rows are read only beside an explicit map, even an empty one (#6655).
    lockfile._mcp_target_servers_present = True
    mark_pending_mcp_retirements(lockfile, pending)
    records = dict(lockfile.deployment_ledger.records)
    _carry_pending_mcp_rows(lockfile, existing.deployment_ledger, records)
    lockfile.deployment_ledger = DeploymentLedger(records=records)


def is_pending_mcp(lockfile: LockFile, locator: DeploymentLocator) -> bool:
    """Whether *locator* is a marked pending MCP retirement, never a claim of its runtime."""
    return locator.target == "mcp" and locator.value in lockfile._pending_mcp_retirements.get(
        locator.runtime or "", ()
    )
