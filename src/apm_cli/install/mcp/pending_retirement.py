"""A refused deselection's MCP entry, retired on the lockfile's own fingerprint (#4864).

A refused deselection keeps the fingerprint of what APM last wrote to the
deselected runtime as a pending-retirement row: a ``deployments`` row outside
``mcp_target_servers`` (see :func:`apm_cli.core._deployment_legacy.pending_mcp_rows`).
The committed lock alone then proves the entry on any machine, with or
without this machine's write receipts. After a complete install,
:func:`retire_pending_mcp_rows` removes each entry the fingerprint proves and
drops its row; an entry that differs is kept, reported once, and its row stays
unchanged. Proof is the fingerprint only, never a render of the current
declaration (``compare_native_mcp_connection``'s pending-retirement branch).
"""

from __future__ import annotations

import builtins
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from apm_cli.deps.lockfile import LockFile


# The lockfile's pending-retirement rows a removal or audit is judging, as
# (runtime, server): each is proven by its recorded fingerprint only (#4864).
_PENDING_ROWS: ContextVar[frozenset[tuple[str, str]]] = ContextVar(
    "apm_pending_mcp_rows", default=frozenset()
)


@contextmanager
def judging_pending_rows(rows: Mapping[str, Iterable[str]]) -> Iterator[None]:
    """Judge the lockfile's pending rows *rows* (runtime -> servers) by fingerprint alone."""
    token = _PENDING_ROWS.set(
        frozenset((runtime, name) for runtime, names in rows.items() for name in names)
    )
    try:
        yield
    finally:
        _PENDING_ROWS.reset(token)


def _pending_retirement(
    client: Any,
    name: str,
    stored_config: Any,
    native: object,
    native_hash: str | None,
    *,
    removal: bool,
) -> bool:
    """Whether a removal judges a pending retirement: a lock row marked pending, or a
    claim its declaration no longer targets on *client*. Only the fingerprint proves it;
    without one nothing does, so the entry is kept."""
    if not removal or not isinstance(native, dict):
        return False
    if (client.target_name, name) in _PENDING_ROWS.get():
        return True
    if native_hash is None or not isinstance(stored_config, dict):
        return False
    # architecture-authority-exempt: dependency-target-subset
    targets = stored_config.get("targets")
    return isinstance(targets, list) and client.target_name not in targets


def retire_pending_mcp_rows(
    written: LockFile,
    lock_path: Path,
    project_root: Path,
    user_scope: bool,
    exclude: str | None,
    logger: Any,
) -> dict[str, builtins.set]:
    """Retire each pending row's entry its fingerprint proves; keep and report the rest.

    Returns every pending row as read (runtime -> servers), so no other evidence
    judges those entries again in this run.
    """
    pending = {runtime: set(names) for runtime, names in written._pending_mcp_retirements.items()}
    if not any(pending.values()):
        return {}
    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
    from apm_cli.integration.mcp_user_scope_runtimes import filter_excluded_mcp_runtimes

    hashes = DeploymentLedgerCodec.mcp_native_hashes(written)
    settled: dict[str, builtins.set] = {}
    for runtime in filter_excluded_mcp_runtimes(sorted(pending), exclude):
        shared = _owned_by_active_peers(written, runtime, pending[runtime], user_scope)
        for name in sorted(pending[runtime]):
            content_hash = hashes.get(runtime, {}).get(name)
            if content_hash is None:
                continue
            if name in shared:
                # A peer writing the same file claims the entry now: only the row is obsolete.
                settled.setdefault(runtime, set()).add(name)
            elif _retire(name, runtime, content_hash, written, project_root, user_scope, logger):
                settled.setdefault(runtime, set()).add(name)
    if settled:
        _drop_rows(written, lock_path, hashes, settled)
    return pending


def pending_mcp_verdicts(
    lock: LockFile, project_root: Path, *, user_scope: bool
) -> list[tuple[str, str, str, bool]]:
    """Read-only: ``(runtime, name, config, proven)`` of each pending row whose entry is present.

    *proven* is whether the recorded fingerprint proves the entry, so the next
    complete install removes it; otherwise that install keeps and reports it.
    An entry no longer in its config has nothing left to judge.
    """
    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
    from apm_cli.factory import ClientFactory
    from apm_cli.install.mcp.removal_proof import _existing_servers, mcp_removal_conflicts

    hashes = DeploymentLedgerCodec.mcp_native_hashes(lock)
    verdicts: list[tuple[str, str, str, bool]] = []
    for runtime, names in sorted(lock._pending_mcp_retirements.items()):
        try:
            client = ClientFactory.create_client(
                runtime, project_root=project_root, user_scope=user_scope
            )
            existing = _existing_servers(client, None) if names else {}
        except (ValueError, OSError):
            continue
        shared = _owned_by_active_peers(lock, runtime, names, user_scope)
        for name in sorted(names - shared):
            content_hash = hashes.get(runtime, {}).get(name)
            written = _pending_declaration(
                client, name, lock.mcp_configs.get(name), content_hash, existing
            )
            if written is None:
                continue
            with judging_pending_rows({runtime: {name}}):
                conflicts = mcp_removal_conflicts(
                    client, {name}, {**lock.mcp_configs, name: written}, {name: content_hash}
                )
            display = _display(runtime, project_root, user_scope)
            verdicts.append((runtime, name, display, not conflicts))
    return verdicts


def _owned_by_active_peers(
    lock: LockFile, runtime: str, names: Iterable[str], user_scope: bool
) -> builtins.set:
    """Pending *names* a runtime sharing *runtime*'s config file claims, so they stay."""
    from apm_cli.install.mcp.ownership import names_owned_by_active_peers

    return names_owned_by_active_peers(
        runtime, set(names), lock.mcp_target_servers, user_scope=user_scope
    )


def _pending_declaration(
    client: Any, name: str, stored: Any, content_hash: str | None, existing: Mapping[str, Any]
) -> dict | None:
    """The declaration form whose native key holds *name*'s pending write (#6655).

    The lock's declaration can key *name* differently from the write the row
    records (a registry server turned self-defined: ``registered`` becomes
    ``io.example/registered``), and no lock field keeps the old key. *name* has
    a registry and a self-defined key on *client*: the pending write is the
    present entry its fingerprint proves, else the first present one, which the
    removal then keeps and reports. None when no form's entry is present.
    """
    from apm_cli.install.mcp.fingerprint import (
        is_masked_fingerprint,
        proves_managed_fingerprint,
    )
    from apm_cli.install.mcp.ownership import _native_config_key

    forms = [stored if isinstance(stored, dict) else {"name": name}]
    forms += [{"name": name}, {"name": name, "registry": False}]
    present: list[tuple[dict, dict]] = []
    keys: builtins.set = set()
    for form in forms:
        key = _native_config_key(client, name, stored_config=form)
        native = existing.get(key)
        if key not in keys and isinstance(native, dict):
            keys.add(key)
            present.append((form, native))
    for form, native in present:
        if not is_masked_fingerprint(content_hash) and proves_managed_fingerprint(
            client, client.managed_server_config(native), content_hash
        ):
            return form
    return present[0][0] if present else None


def _written_declaration(
    name: str,
    runtime: str,
    content_hash: str,
    written: LockFile,
    project_root: Path,
    user_scope: bool,
) -> dict | None:
    """:func:`_pending_declaration` on *runtime*'s config as it is now; None when unreadable."""
    from apm_cli.factory import ClientFactory
    from apm_cli.install.mcp.removal_proof import _existing_servers

    try:
        client = ClientFactory.create_client(
            runtime, project_root=project_root, user_scope=user_scope
        )
        existing = _existing_servers(client, None)
    except (ValueError, OSError):
        return None
    return _pending_declaration(client, name, written.mcp_configs.get(name), content_hash, existing)


def _retire(
    name: str,
    runtime: str,
    content_hash: str,
    written: LockFile,
    project_root: Path,
    user_scope: bool,
    logger: Any,
) -> bool:
    """Remove *name*'s entry on *runtime* when its fingerprint proves it; False when kept."""
    from apm_cli.core.scope import InstallScope
    from apm_cli.install.errors import RequiredIntegrationError
    from apm_cli.integration.mcp_integrator import MCPIntegrator

    kept: builtins.set = set()
    stored_configs = written.mcp_configs
    declaration = _written_declaration(
        name, runtime, content_hash, written, project_root, user_scope
    )
    if declaration is not None:
        stored_configs = {**stored_configs, name: declaration}
    try:
        with judging_pending_rows({runtime: {name}}):
            MCPIntegrator.remove_stale(
                {name},
                runtime,
                None,
                project_root=project_root,
                user_scope=user_scope,
                scope=InstallScope.USER if user_scope else InstallScope.PROJECT,
                fail_on_write_error=True,
                stored_configs=stored_configs,
                native_hashes={runtime: {name: content_hash}},
                kept=kept,
            )
    except RequiredIntegrationError:
        _warn_kept(name, runtime, content_hash, project_root, user_scope, logger)
        return False
    if name in kept:
        return False
    logger.record_mcp_removed({name})
    return True


def _warn_kept(
    name: str,
    runtime: str,
    content_hash: str,
    project_root: Path,
    user_scope: bool,
    logger: Any,
) -> None:
    from apm_cli.install.mcp.unowned_writes import unclaimed_kept_note

    subject = f"MCP server '{name}' in {_display(runtime, project_root, user_scope)}"
    logger.warning(unclaimed_kept_note(subject, runtime, content_hash, user_scope=user_scope))


def _display(runtime: str, project_root: Path, user_scope: bool) -> str:
    """The runtime's config file, relative to the project when inside it."""
    from apm_cli.factory import ClientFactory
    from apm_cli.utils.paths import portable_relpath

    try:
        client = ClientFactory.create_client(
            runtime, project_root=project_root, user_scope=user_scope
        )
        path = client.peek_config_path()
    except (ValueError, OSError):
        path = None
    if not path:
        return f"the {runtime} MCP config"
    return portable_relpath(Path(path).absolute(), project_root)


def _drop_rows(
    written: LockFile,
    lock_path: Path,
    hashes: dict[str, dict[str, str]],
    settled: dict[str, builtins.set],
) -> None:
    """Rewrite the lock without the settled rows, through the one MCP lock writer."""
    from apm_cli.integration.mcp_integrator import MCPIntegrator

    remaining = {
        runtime: {
            name: value for name, value in names.items() if name not in settled.get(runtime, ())
        }
        for runtime, names in hashes.items()
    }
    MCPIntegrator.update_lockfile(
        set(written.mcp_servers),
        lock_path,
        mcp_target_servers={
            runtime: set(names) for runtime, names in written.mcp_target_servers.items()
        },
        native_hashes=remaining,
        fail_on_write_error=True,
    )
