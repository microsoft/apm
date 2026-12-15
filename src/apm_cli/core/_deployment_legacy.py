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
        lockfile.deployment_ledger = DeploymentLedger(records=records)
    surviving_paths = prior_bundle_paths.intersection(lockfile.local_deployed_files)
    codec._mark_local_bundle_paths(
        lockfile,
        surviving_paths,
        scopes={
            path: scope for path, scope in (bundle_scopes or {}).items() if path in surviving_paths
        },
    )
