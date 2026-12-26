"""Retire stale MCP claims, recording what reached disk if a retirement is refused (#4792).

``run_mcp_integration`` (install/mcp/integration.py) hands over the deselected
and stale claims; :func:`retire_mcp_claims` plans each retirement as
``(runtime, names, exclude)`` and runs them in order.
When the owner refuses one because the user edited a managed entry
(``require_removable_mcp_connections`` raises ``RequiredIntegrationError``),
:func:`record_refused_retirement` persists the claims this run wrote and every
earlier claim the run did not actually remove, then the refusal propagates.
"""

from __future__ import annotations

import builtins
from collections.abc import Callable, Collection, Mapping
from pathlib import Path
from typing import Any

from apm_cli.install.mcp.ownership import declarations_share_native_key

Retirement = tuple[str | None, builtins.set, str | None]


def retire_mcp_claims(
    deselected: dict[str, builtins.set],
    stale: tuple[builtins.set, dict[str | None, builtins.set], str | None],
    remove: Callable[[builtins.set, str | None, str | None], None],
    on_refusal: Callable[[dict[str | None, builtins.set], list[Retirement]], None],
) -> builtins.set:
    """Run each planned retirement; on a refusal, report what was and was not removed.

    *deselected* maps a runtime to the claims it loses; *stale* is
    ``(stale_servers, cleanup_owners, exclude)`` for servers no longer declared.
    Returns the ``(runtime, name, file)`` of each proven user edit a stale retirement
    kept and released (#4864): the install converged, so the caller names each once.
    """
    from apm_cli.install.errors import RequiredIntegrationError
    from apm_cli.integration.mcp_integrator import keeping_edited_mcp_entries

    stale_servers, cleanup_owners, exclude = stale
    # Each run carries its kind: only a stale one (no longer declared) may release an edit.
    runs: list[tuple[Retirement, bool]] = [
        ((target, set(names), None), False) for target, names in deselected.items() if names
    ]
    runs += [
        ((owner, stale_servers & owned, exclude), True)
        for owner, owned in sorted(cleanup_owners.items(), key=lambda item: item[0] or "")
        if stale_servers & owned
    ]
    planned = [run for run, _stale in runs]
    removed: dict[str | None, builtins.set] = {}
    released: builtins.set = set()
    try:
        for (runtime, names, run_exclude), releases_edits in runs:
            if not releases_edits:  # a still-declared server: never released
                remove(names, runtime, run_exclude)
            else:
                with keeping_edited_mcp_entries() as edited:
                    remove(names, runtime, run_exclude)
                released |= edited
            removed.setdefault(runtime, set()).update(names)
    except RequiredIntegrationError:
        on_refusal(removed, planned)
        raise
    return released


def retire_undeclared_claims(
    remove: Callable[[builtins.set, str | None, str | None], None],
    cleanup_owners: dict[str, builtins.set],
    servers: builtins.set,
    exclude: str | None,
) -> builtins.set:
    """No server is declared any more: retire every runtime's claims (#4864).

    Returns the ``(runtime, name, file)`` of each proven user edit kept and released.
    """
    from apm_cli.integration.mcp_integrator import keeping_edited_mcp_entries

    with keeping_edited_mcp_entries() as released:
        for runtime, managed in sorted(cleanup_owners.items()):
            if scoped := set(servers) & managed:
                remove(scoped, runtime, exclude)
    return released


def kept_edits_note(runtime: str, entries: builtins.set) -> str:
    """The kept line for user-edited MCP entries released from APM's claim (#4864).

    *entries* holds ``(name, file)`` pairs; each file gets one line naming it.
    """
    from apm_cli.core.remediation import kept_note

    by_file: dict[str, set[str]] = {}
    for name, where in entries:
        by_file.setdefault(where, set()).add(name)
    notes = []
    for where, names in sorted(by_file.items()):
        many = len(names) > 1
        shown = ", ".join(f"'{name}'" for name in sorted(names))
        notes.append(
            kept_note(
                f"your edited MCP server{'s' if many else ''} {shown} "
                f"entr{'ies' if many else 'y'} in the {runtime} config ({where})",
                f"{'they are' if many else 'it is'} yours now and APM no longer manages "
                f"{'them' if many else 'it'}",
            )
        )
    return " ".join(notes)


def warn_released_edits(logger: Any, released: builtins.set) -> None:
    """Name each proven user edit an install kept and released, once (#4864, QL (1)).

    The install converged (the claim is gone, the entry is the user's), so it is
    a warning, never a refusal.
    """
    by_runtime: dict[str, set[tuple[str, str]]] = {}
    for runtime, name, where in released:
        by_runtime.setdefault(runtime, set()).add((name, where))
    for runtime, entries in sorted(by_runtime.items()):
        logger.warning(kept_edits_note(runtime, entries))


def stale_claim_remover(
    logger: Any,
    destination: tuple[Path | None, bool, Any],
    baselines: tuple[dict, dict],
) -> Callable[[builtins.set, str | None, str | None], None]:
    """Return the ``remove`` step: retire stale claims against their recorded baselines."""
    from apm_cli.install.errors import RequiredIntegrationError
    from apm_cli.integration.mcp_integrator import MCPIntegrator

    project_root, user_scope, scope = destination
    stored_configs, native_hashes = baselines

    def remove(names: builtins.set, runtime: str | None, exclude: str | None) -> None:
        kept: builtins.set = set()
        try:
            MCPIntegrator.remove_stale(
                names,
                runtime,
                exclude,
                project_root=project_root,
                user_scope=user_scope,
                scope=scope,
                fail_on_write_error=True,
                stored_configs=stored_configs,
                native_hashes=native_hashes,
                kept=kept,
            )
        except RequiredIntegrationError as exc:
            raise _kept_refusal(exc, user_scope=user_scope) from exc
        logger.record_mcp_removed(names - kept)

    return remove


def _kept_refusal(error: Exception, *, user_scope: bool) -> Exception:
    """An install's refused retirement keeps a claim the manifest no longer selects: name
    the one kept-mcp-entries remedy frozen install and audit print (#4864 R)."""
    from apm_cli.core import remediation
    from apm_cli.install.errors import RequiredIntegrationError
    from apm_cli.install.mcp.ownership import RECONCILE_MANUALLY

    fix = remediation.KEPT_MCP_ENTRY_UNPROVEN
    if user_scope:
        fix = fix.with_command("apm install -g")
    message = str(error)
    if RECONCILE_MANUALLY not in message:
        return error
    return RequiredIntegrationError(message.replace(RECONCILE_MANUALLY, fix.sentence()))


def keep_retained_claims(
    retained: Collection[str],
    managed: dict[str, builtins.set],
    old_managed: Mapping[str, Collection[str]],
    receipts: tuple[dict[str, dict[str, str]], Mapping[str, Mapping[str, str]]],
) -> None:
    """Keep the claims and receipts of *retained* servers on every selected target (#3955).

    *receipts* is ``(this run's, recorded)``; *managed* and this run's receipts
    are updated in place.
    """
    hashes, old_hashes = receipts
    for target, owned in old_managed.items():
        kept = builtins.set(owned) & builtins.set(retained)
        if not kept or target not in managed:
            continue
        managed[target] |= kept
        for name in kept:
            receipt = old_hashes.get(target, {}).get(name)
            if receipt is not None:
                hashes.setdefault(target, {}).setdefault(name, receipt)


def record_refused_retirement(
    lock_path: Path,
    logger: Any,
    *,
    managed_target_servers: dict[str, builtins.set],
    old_target_servers: dict[str, builtins.set],
    removed: dict[str | None, builtins.set],
    planned: list[Retirement],
    servers: tuple[builtins.set, builtins.set],
    configs: tuple[dict, dict],
    provenance: tuple[dict, dict],
    native_hashes: tuple[dict[str, dict[str, str]], dict[str, dict[str, str]]],
    stamp_version: bool = False,
    registries: dict[tuple[str, str], str] | None = None,
) -> dict[str, builtins.set]:
    """Persist the claims a run wrote before a refused retirement stopped it (#4792).

    The entries this run wrote stay claimed, as the write-path partial-failure
    branch records them (req-lk-006), so the lockfile equals disk. Earlier
    claims the run did not remove are kept for the retry: untouched ones, and
    every planned retirement that did not run, including a runtime that a
    still-declared server's ``targets:`` deselected. A claim the run revoked
    for a requested server (a preserved collision) is not restored. When the
    declaration changed and a runtime claims the server for the first time,
    the refused baseline would vouch for bytes APM never wrote there, so the
    pending claim is dropped instead: the edited entry stays, unowned.

    Returns those dropped claims, runtime to servers, so this machine's write
    evidence can retire the entries once they are APM's again (#4864).
    """
    from apm_cli.install.mcp.ownership import retain_deferred_mcp_claims
    from apm_cli.integration.mcp_integrator import MCPIntegrator

    planned, old_target_servers, removed = _concrete_retirements(
        planned, old_target_servers, removed
    )
    new_servers, old_servers = servers
    retained = {
        target: set(names) - removed.get(target, set())
        for target, names in old_target_servers.items()
    }
    retain_deferred_mcp_claims(managed_target_servers, retained, set(new_servers))
    new_hashes, old_hashes = native_hashes
    new_configs, old_configs = configs
    pending: dict[str, builtins.set] = {}
    for runtime, names, _exclude in planned:
        if runtime is not None and runtime in old_target_servers:
            pending.setdefault(runtime, set()).update(names & retained[runtime])
    keep_baseline = {
        name
        for name in set().union(*pending.values(), set())
        if _baseline_can_stand(name, pending, managed_target_servers, old_target_servers, configs)
    }
    dropped: dict[str, builtins.set] = {}
    pending_rows: dict[str, builtins.set] = {}
    for runtime, names in pending.items():
        # The lockfile holds one declaration per server: the refused baseline
        # stays only where APM itself wrote it on every runtime claiming the
        # server; otherwise the edited entry is left unowned, never deleted.
        for name in names & keep_baseline:
            managed_target_servers.setdefault(runtime, set()).add(name)
            if name in old_hashes.get(runtime, {}):
                new_hashes.setdefault(runtime, {})[name] = old_hashes[runtime][name]
        # Also undo a claim retain_deferred_mcp_claims restored for an inactive runtime.
        # The fingerprint APM recorded there stays as a pending retirement, outside
        # the runtime's claims, so any machine can retire the entry once it is
        # APM's again (#4864); without one the entry is left unowned.
        for name in names - keep_baseline:
            managed_target_servers.get(runtime, set()).discard(name)
            dropped.setdefault(runtime, set()).add(name)
            if name in old_hashes.get(runtime, {}):
                pending_rows.setdefault(runtime, set()).add(name)
                new_hashes.setdefault(runtime, {})[name] = old_hashes[runtime][name]
                continue
            new_hashes.get(runtime, {}).pop(name, None)
        if runtime in managed_target_servers and not managed_target_servers[runtime]:
            del managed_target_servers[runtime]
    claimed = set().union(*managed_target_servers.values())
    gone = removed_names(removed) - claimed
    kept_old = {name for name in old_servers if name not in gone}
    # A kept pending retirement keeps its recorded declaration as its baseline,
    # so an identical retry still refuses an edit matching only the new one.
    baselines = {n: c for n, c in old_configs.items() if n in kept_old}
    baselines.update({n: c for n, c in new_configs.items() if n not in keep_baseline})
    new_provenance, old_provenance = provenance
    MCPIntegrator.update_lockfile(
        set(new_servers) | kept_old,
        lock_path,
        mcp_configs=baselines,
        mcp_target_servers=managed_target_servers,
        mcp_config_provenance={
            **{n: p for n, p in old_provenance.items() if n in kept_old},
            **new_provenance,
        },
        mcp_registries=registries,
        native_hashes=new_hashes,
        logger=logger,
        fail_on_write_error=True,
        stamp_version=stamp_version,
        pending_retirements=pending_rows,
    )
    return dropped


def reconcile_skipped_baseline(
    name: str,
    configs: tuple[dict, dict],
    managed_target_servers: dict[str, builtins.set],
    native_hashes: dict[str, dict[str, str]],
    *,
    skipped: builtins.set,
) -> None:
    """Keep the old declaration of *name* for the runtimes this run skipped (#4949).

    A skipped runtime whose native key differs between the old and new
    declaration drops its claim (its entry stays, unowned) and the new
    declaration stays in the lock: the old baseline would retire the wrong key
    and mask what the active runtimes wrote.
    """
    new_configs, old_configs = configs
    stale = {
        runtime
        for runtime in skipped
        if name in managed_target_servers.get(runtime, ())
        and not declarations_share_native_key(
            [runtime], name, old_configs.get(name), new_configs.get(name)
        )
    }
    if not stale:
        new_configs[name] = old_configs[name]
        return
    for runtime in stale:
        managed_target_servers[runtime].discard(name)
        native_hashes.get(runtime, {}).pop(name, None)


def _concrete_retirements(
    planned: list[Retirement],
    owners: dict,
    removed: dict,
) -> tuple[list[Retirement], dict[str, builtins.set], dict[str, builtins.set]]:
    """Expand an untargeted legacy cleanup (runtime ``None``) into each runtime it reaches.

    ``remove_stale`` with no runtime cleans every supported client but the
    excluded one; claims are recorded per concrete runtime, never under ``None``.
    """
    from apm_cli.factory import ClientFactory

    exclude = next((ex for runtime, _names, ex in planned if runtime is None), None)
    every = sorted(set(ClientFactory.supported_clients()) - {exclude})

    def expand(mapping: dict) -> dict[str, builtins.set]:
        out = {k: set(v) for k, v in mapping.items() if k is not None}
        for runtime in every if None in mapping else ():
            out.setdefault(runtime, set()).update(mapping[None])
        return out

    concrete = [
        (target, names, ex)
        for runtime, names, ex in planned
        for target in ([runtime] if runtime is not None else every)
    ]
    return concrete, expand(owners), expand(removed)


def removed_names(removed: dict[str | None, builtins.set]) -> builtins.set:
    """Every server name a retirement removed from at least one runtime."""
    return set().union(*removed.values()) if removed else set()


def _baseline_can_stand(
    name: str,
    pending: dict[str, builtins.set],
    managed_target_servers: dict[str, builtins.set],
    old_target_servers: dict[str, builtins.set],
    configs: tuple[dict, dict],
) -> bool:
    """Whether the refused (old) declaration of *name* may stay its recorded baseline.

    A claim with no recorded declaration can never be retired, and a baseline
    that keys *name* to another native entry than the new declaration would
    retire the wrong key (#4899): either way the new declaration stands.
    """
    new_configs, old_configs = configs
    if name in new_configs:
        if name not in old_configs:
            return False
        runtimes = {r for r, names in managed_target_servers.items() if name in names}
        runtimes |= {r for r, names in pending.items() if name in names}
        if not declarations_share_native_key(runtimes, name, old_configs[name], new_configs[name]):
            return False
    return _refused_baseline_is_ours(
        name, managed_target_servers, old_target_servers
    ) or old_configs.get(name) == new_configs.get(name)


def _refused_baseline_is_ours(
    name: str,
    managed_target_servers: dict[str, builtins.set],
    old_target_servers: dict[str, builtins.set],
) -> bool:
    """Whether every runtime claiming *name* now also claimed it before this run."""
    return all(
        name in old_target_servers.get(runtime, set())
        for runtime, names in managed_target_servers.items()
        if name in names
    )
