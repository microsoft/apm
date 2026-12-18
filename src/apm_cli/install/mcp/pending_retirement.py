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

from apm_cli.install.mcp.mcp_destinations import UNKNOWN_RUNTIMES, UNRESOLVED_RUNTIMES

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
    selected_runtimes: Any = UNKNOWN_RUNTIMES,
) -> dict[str, builtins.set]:
    """Retire each pending row's entry its fingerprint proves; keep and report the rest.

    Returns every pending row as read (runtime -> servers), so no other evidence
    judges those entries again in this run.
    """
    pending = {runtime: set(names) for runtime, names in written._pending_mcp_retirements.items()}
    if not any(pending.values()):
        return {}
    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
    from apm_cli.install.mcp.mcp_destinations import active_mcp_destinations
    from apm_cli.integration.mcp_user_scope_runtimes import filter_excluded_mcp_runtimes

    hashes = DeploymentLedgerCodec.mcp_native_hashes(written)
    claimed = active_mcp_destinations(
        written.mcp_target_servers,
        written.mcp_configs,
        project_root,
        user_scope=user_scope,
        declared_on=pending,
        selected_runtimes=selected_runtimes,
        manifest_targets=written.manifest_targets,
    )
    settled: dict[str, builtins.set] = {}
    reported: builtins.set = set()  # one kept warning per entry, whichever rows share it
    for runtime in filter_excluded_mcp_runtimes(sorted(pending), exclude):
        reading = _read_runtime(runtime, project_root, user_scope)
        for name in sorted(pending[runtime]):
            content_hash = hashes.get(runtime, {}).get(name)
            if content_hash is None:
                continue
            row = _judged_row(reading, name, written.mcp_configs.get(name), content_hash)
            if row is not None and row.ambiguous:
                # Two present keys: never settled away, even where a peer holds one.
                _warn_kept(
                    name, runtime, content_hash, project_root, user_scope, logger, row, reported
                )
            elif row is not None and row.destination in claimed:
                # An active claim (any runtime writing that file, this one included) now
                # owns the entry at that key: only the row is obsolete (#6655).
                settled.setdefault(runtime, set()).add(name)
            elif _retire(
                name,
                runtime,
                content_hash,
                written,
                project_root,
                user_scope,
                logger,
                row,
                reported,
            ):
                settled.setdefault(runtime, set()).add(name)
    if settled:
        _drop_rows(written, lock_path, hashes, settled)
    return pending


def pending_mcp_verdicts(
    lock: LockFile,
    project_root: Path,
    *,
    user_scope: bool,
    unreadable: list[tuple[str, str, str, str]] | None = None,
    selected_runtimes: Any = UNKNOWN_RUNTIMES,
    declared_configs: Mapping[str, Any] | None = None,
) -> list[tuple[str, str, str, bool]]:
    """Read-only: ``(runtime, name, config, proven)`` of each pending row whose entry is present.

    *proven* is whether the recorded fingerprint proves the entry, so the next
    complete install removes it; otherwise that install keeps and reports it. A
    present value that is not an object is never proven. An entry no longer in
    its config has nothing left to judge; a config that cannot be read is never
    absence: its rows go to *unreadable* as ``(runtime, name, config, reason)``.
    """
    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
    from apm_cli.install.mcp.kept_verdict import UNREADABLE
    from apm_cli.install.mcp.mcp_destinations import active_mcp_destinations
    from apm_cli.install.mcp.removal_proof import mcp_removal_conflicts

    hashes = DeploymentLedgerCodec.mcp_native_hashes(lock)
    # Undecided targets: that install refuses before any cleanup, so no removal is
    # promised; an entry APM cannot confirm is still reported.
    undecided = selected_runtimes is UNRESOLVED_RUNTIMES
    claimed = active_mcp_destinations(
        lock.mcp_target_servers,
        lock.mcp_configs,
        project_root,
        user_scope=user_scope,
        declared_on=lock._pending_mcp_retirements,
        selected_runtimes=selected_runtimes,
        manifest_targets=lock.manifest_targets,
        declared_configs=declared_configs,
    )
    verdicts: list[tuple[str, str, str, bool]] = []
    for runtime, names in sorted(lock._pending_mcp_retirements.items()):
        if not names:
            continue
        reading = _read_runtime(runtime, project_root, user_scope)
        if reading is None:
            continue
        display = _display(runtime, project_root, user_scope)
        if reading.state == UNREADABLE:
            if unreadable is not None:
                unreadable.extend((runtime, name, display, reading.value) for name in sorted(names))
            continue
        for name in sorted(names):
            content_hash = hashes.get(runtime, {}).get(name)
            row = _judged_row(reading, name, lock.mcp_configs.get(name), content_hash)
            if row is None or (row.destination in claimed and not row.ambiguous):
                continue
            with judging_pending_rows({runtime: {name}}):
                conflicts = mcp_removal_conflicts(
                    reading.client,
                    {name},
                    {**lock.mcp_configs, name: row.declaration},
                    {name: content_hash},
                )
            proven = not conflicts and not row.ambiguous
            if undecided and proven:
                continue
            verdicts.append((runtime, name, display, proven))
    return verdicts


class _Reading:
    """One runtime's MCP config as :func:`kept_verdict.read_mcp_config` read it."""

    def __init__(self, client: Any, config: str, state: str, value: Any) -> None:
        self.client, self.config, self.state, self.value = client, config, state, value


class _Row:
    """A pending row's declaration form, and the (config file, native key) it sits at.

    *ambiguous*: more than one of its keys holds an entry, so content cannot say
    which one APM wrote; it is kept and reported (#6655).
    """

    def __init__(self, declaration: dict, destination: tuple[str, str], ambiguous: bool) -> None:
        self.declaration, self.destination = declaration, destination
        self.ambiguous = ambiguous


def _read_runtime(runtime: str, project_root: Path, user_scope: bool) -> _Reading | None:
    """*runtime*'s config read once, or None when this APM has no client for it."""
    from apm_cli.factory import ClientFactory
    from apm_cli.install.mcp.kept_verdict import read_mcp_config
    from apm_cli.install.mcp.mcp_destinations import mcp_destination_file

    try:
        client = ClientFactory.create_client(
            runtime, project_root=project_root, user_scope=user_scope
        )
        path = client.peek_config_path()
    except (ValueError, OSError):
        return None
    if not path:
        return None
    from apm_cli.install.mcp.kept_verdict import UNREADABLE
    from apm_cli.integration.user_config_reader import symlinked_mcp_config

    config = Path(path).absolute()
    if symlinked_mcp_config(config):
        # Install refuses to change a linked config, so audit cannot promise a removal.
        reason = "it is a symbolic link APM does not change"
        return _Reading(client, mcp_destination_file(path), UNREADABLE, reason)
    state, value = read_mcp_config(client, config)
    return _Reading(client, mcp_destination_file(path), state, value)


def _judged_row(
    reading: _Reading | None, name: str, stored: Any, content_hash: str | None
) -> _Row | None:
    """The pending write's form and destination, or None when nothing is there to judge."""
    from apm_cli.install.mcp.kept_verdict import TABLE
    from apm_cli.install.mcp.ownership import _native_config_key

    if reading is None or reading.state != TABLE:
        return None
    judged = _pending_declaration(reading.client, name, stored, content_hash, reading.value)
    if judged is None:
        return None
    declaration, ambiguous = judged
    key = _native_config_key(reading.client, name, stored_config=declaration)
    return _Row(declaration, (reading.config, key), ambiguous)


def _pending_declaration(
    client: Any, name: str, stored: Any, content_hash: str | None, existing: Mapping[str, Any]
) -> tuple[dict, bool] | None:
    """The declaration form whose native key holds *name*'s pending write (#6655).

    The lock's declaration can key *name* differently from the write the row
    records (a registry server turned self-defined: ``registered`` becomes
    ``io.example/registered``), and no lock field keeps the old key. *name* has
    a registry and a self-defined key on *client*: the pending write is the
    present entry its fingerprint proves, else the first present one (any value,
    an object or not), which the removal then keeps and reports. The flag says
    more than one of its keys is present (ambiguous: kept and reported). None
    when no form's key is present.
    """
    from apm_cli.install.mcp.fingerprint import (
        is_masked_fingerprint,
        proves_managed_fingerprint,
    )
    from apm_cli.install.mcp.ownership import _native_config_key

    forms = [stored if isinstance(stored, dict) else {"name": name}]
    forms += [{"name": name}, {"name": name, "registry": False}]
    present: list[tuple[dict, Any]] = []
    keys: builtins.set = set()
    for form in forms:
        key = _native_config_key(client, name, stored_config=form)
        if key not in keys and key in existing:
            keys.add(key)
            present.append((form, existing[key]))
    proving = [
        form
        for form, native in present
        if isinstance(native, dict)
        and not is_masked_fingerprint(content_hash)
        and proves_managed_fingerprint(client, client.managed_server_config(native), content_hash)
    ]
    # Two present keys cannot say which one APM wrote, whichever of them matches.
    if proving:
        return proving[0], len(present) > 1
    return (present[0][0], len(present) > 1) if present else None


def _retire(
    name: str,
    runtime: str,
    content_hash: str,
    written: LockFile,
    project_root: Path,
    user_scope: bool,
    logger: Any,
    row: _Row | None,
    reported: builtins.set,
) -> bool:
    """Remove *name*'s entry on *runtime* when its fingerprint proves it; False when kept."""
    from apm_cli.core.scope import InstallScope
    from apm_cli.install.errors import McpOwnershipRefusal
    from apm_cli.integration.mcp_integrator import MCPIntegrator

    kept: builtins.set = set()
    stored_configs = written.mcp_configs
    if row is not None:
        stored_configs = {**stored_configs, name: row.declaration}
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
    except McpOwnershipRefusal:
        # Only the ownership refusal means "edited"; any other failure keeps its diagnosis.
        _warn_kept(name, runtime, content_hash, project_root, user_scope, logger, row, reported)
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
    row: _Row | None,
    reported: builtins.set,
) -> None:
    """One kept-entry warning per entry: rows on runtimes sharing it stay, unrepeated."""
    from apm_cli.install.mcp.unowned_writes import unclaimed_kept_note

    if row is not None:
        if row.destination in reported:
            return
        reported.add(row.destination)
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
