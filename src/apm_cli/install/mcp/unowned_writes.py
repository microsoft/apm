"""A refused deselection's leftover MCP entry, retired on this machine's write evidence (#4864).

With ``apm.lock.yaml`` present, a refused deselection can leave an entry on a
runtime no lock row claims: the refusal drops that claim and marks the
entry's write record unowned (:func:`mark_unowned_mcp_writes`). A later
complete install retires such an entry only when its record proves it is
still exactly what APM last wrote to that runtime, config and native key, and
no claimed server deploys to that destination
(:func:`retire_unowned_mcp_writes`). A masked fingerprint cannot prove
that, so the entry is kept and reported, as is any entry that differs;
``apm audit --ci`` reports both kinds (:func:`unclaimed_mcp_writes`).

The records stay in :mod:`apm_cli.install.mcp.write_receipts`, which owns the
evidence; :class:`UnownedMcpWrites` is its #4864 side.
"""

from __future__ import annotations

import logging
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from apm_cli.install.mcp.write_receipts import McpWrite, McpWriteReceipts

_log = logging.getLogger(__name__)


class UnownedMcpWrites:
    """The :class:`~apm_cli.install.mcp.write_receipts.McpWriteReceipts` side of #4864."""

    def unclaimed(
        self: McpWriteReceipts, claimed: dict[str, set[str]], configs: dict[str, Any]
    ) -> list[McpWrite]:
        """Present records a refused deselection left unowned that no lock row claims.

        *claimed* maps each runtime to the servers the lockfile claims on it. Only
        a record :meth:`mark_unowned` marked qualifies, and only while its
        runtime's claim omits its server and no claimed server, on any runtime,
        deploys to its (config, native key).
        """
        active = self.active(claimed, configs)
        return [
            write
            for _, write in sorted(self.writes.items())
            if write.unowned
            and write.key is not None
            and self._selected(write)
            and write.name not in claimed.get(write.runtime, ())
            and (write.config or "", write.key) not in active
            and self._presence(write)
        ]

    def mark_unowned(self: McpWriteReceipts, dropped: dict[str, set[str]]) -> None:
        """Mark the selected config's records of each (runtime, server) whose claim a refused
        deselection dropped; another profile's record of that server is never marked."""
        for ident, write in list(self.writes.items()):
            if (
                write.name in dropped.get(write.runtime, ())
                and not write.unowned
                and self._selected(write)
            ):
                self.writes[ident] = replace(write, unowned=True)
                self._dirty = True
        self.save()

    def retirable(self: McpWriteReceipts, write: McpWrite) -> bool:
        """Whether *write*'s record proves its entry, through a fingerprint that hides nothing."""
        from apm_cli.install.mcp.fingerprint import is_masked_fingerprint

        return not is_masked_fingerprint(write.content_hash) and self.proven(write)

    def retire_unclaimed(
        self: McpWriteReceipts,
        claimed: dict[str, set[str]],
        configs: dict[str, Any],
        *,
        exclude: str | None,
        logger: Any,
        owned: frozenset[tuple[str, str]] | set[tuple[str, str]] = frozenset(),
    ) -> set[str]:
        """Remove each unclaimed entry its record proves; keep and report the rest.

        An entry at a destination in *owned* (an active claim's or a current
        declaration's config file and native key) belongs to that claim now and is
        left alone (#6655). Returns the names of the servers whose entries were removed.
        """
        from apm_cli.install.mcp.fingerprint import is_masked_fingerprint
        from apm_cli.install.mcp.mcp_destinations import mcp_destination_file

        included = self.included_runtimes(exclude)
        removed: set[str] = set()
        for write in self.unclaimed(claimed, configs):
            if write.runtime not in included:
                continue
            if write.config and (mcp_destination_file(write.config), write.key) in owned:
                continue
            # A masked fingerprint cannot rule out an edit; the owner proves the rest.
            masked = is_masked_fingerprint(write.content_hash)
            if not masked and self._remove_entry(write, logger):
                removed.add(write.name)
                continue
            self.warn_unclaimed(write, logger)
        self.save()
        return removed

    def warn_unclaimed(self: McpWriteReceipts, write: McpWrite, logger: Any) -> None:
        logger.warning(
            unclaimed_kept_note(
                f"MCP server '{write.name}' in {self.display(write)}",
                write.runtime,
                write.content_hash,
                user_scope=self.user_scope,
            )
        )


def unclaimed_kept_note(
    subject: str, runtime: str, content_hash: str | None, *, user_scope: bool
) -> str:
    """The one kept line for an entry APM no longer deploys and cannot prove is its write,
    whether this machine's record or the lockfile's pending row speaks for it (#4864)."""
    from apm_cli.core import remediation
    from apm_cli.core.remediation import kept_note
    from apm_cli.install.mcp.fingerprint import is_masked_fingerprint

    reason = (
        f"{runtime}'s config can hold values APM resolved at install, so APM "
        "cannot confirm the entry is the one it wrote"
        if is_masked_fingerprint(content_hash)
        else f"the entry is not the one APM last wrote for {runtime}"
    )
    fix = remediation.KEPT_MCP_ENTRY_UNPROVEN
    if user_scope:
        fix = fix.with_command("apm install -g")
    return kept_note(
        subject,
        f"APM no longer deploys it there and {reason}",
        fix.sentence(),  # the remedy frozen install and audit print (#4864 R)
    )


def _open_for_install(project_root: Path, user_scope: bool, logger: Any) -> McpWriteReceipts | None:
    from apm_cli.install.mcp.write_receipts import McpWriteReceipts

    try:
        return McpWriteReceipts.open_for_install(project_root, user_scope=user_scope, logger=logger)
    except (OSError, ValueError):
        _log.debug("No usable MCP write evidence; unowned entries are kept", exc_info=True)
        return None


def mark_unowned_mcp_writes(
    project_root: Path, user_scope: bool, dropped: dict[str, set[str]], logger: Any
) -> None:
    """Note on this machine's evidence the entries a refused deselection left unowned.

    Without usable evidence nothing is noted: those entries are only ever kept.
    """
    if not any(dropped.values()):
        return
    store = _open_for_install(project_root, user_scope, logger)
    if store is not None:
        store.mark_unowned(dropped)


def retire_unclaimed_mcp_writes(
    claimed: dict[str, set[str]],
    configs: dict[str, Any] | None,
    project_root: Path,
    user_scope: bool,
    exclude: str | None,
    logger: Any,
    owned: frozenset[tuple[str, str]] | set[tuple[str, str]] = frozenset(),
) -> None:
    """Retire what a refused deselection left that no claim in *claimed* covers.

    *claimed* is the lockfile's per-runtime claims as this install wrote them;
    *owned* the destinations an active claim or declaration holds (never retired).
    Without usable evidence nothing is removed.
    """
    store = _open_for_install(project_root, user_scope, logger)
    if store is None:
        return
    removed = store.retire_unclaimed(
        claimed, configs or {}, exclude=exclude, logger=logger, owned=owned
    )
    if removed:
        logger.record_mcp_removed(removed)


def retire_unowned_mcp_writes(
    lock_path: Path,
    configs: dict[str, Any] | None,
    project_root: Path,
    user_scope: bool,
    exclude: str | None,
    logger: Any,
    target_decision: Any = None,
) -> None:
    """After a complete install, retire on the claims of the lockfile it just wrote.

    The runtimes *target_decision* resolved for this install are where a declaration
    without ``targets:`` holds its entry (mcp_destinations.target_less_selection).
    """
    from apm_cli.install.mcp.mcp_destinations import UNKNOWN_RUNTIMES, mcp_runtime_selection

    selected_runtimes = (
        UNKNOWN_RUNTIMES
        if target_decision is None
        else mcp_runtime_selection(project_root, user_scope=user_scope, decision=target_decision)
    )
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.deps.lockfile_write_authority import lockfile_exists
    from apm_cli.install.mcp.pending_retirement import retire_pending_mcp_rows

    written = LockFile.read(lock_path) if lockfile_exists(lock_path) else None
    if written is None:
        return
    claimed = {target: set(names) for target, names in written.mcp_target_servers.items()}
    # The lock's own pending rows are judged first, on their fingerprint; this
    # machine's records never judge those entries a second time.
    pending = retire_pending_mcp_rows(
        written,
        lock_path,
        project_root,
        user_scope,
        exclude,
        logger,
        selected_runtimes=selected_runtimes,
    )
    for runtime, names in pending.items():
        claimed.setdefault(runtime, set()).update(names)
    from apm_cli.install.mcp.mcp_destinations import active_mcp_destinations

    # The entry a declaration selects is that declaration's, even before a claim records it.
    owned = active_mcp_destinations(
        written.mcp_target_servers,
        configs or written.mcp_configs,
        project_root,
        user_scope=user_scope,
        declared_on=set(written.manifest_targets or ())
        | set(claimed)
        | (set() if selected_runtimes in (None, UNKNOWN_RUNTIMES) else set(selected_runtimes)),
        selected_runtimes=selected_runtimes,
        manifest_targets=written.manifest_targets,
    )
    retire_unclaimed_mcp_writes(
        claimed, configs, project_root, user_scope, exclude, logger, owned=owned
    )


def unclaimed_mcp_writes(
    project_root: Path,
    *,
    user_scope: bool,
    claimed: dict[str, set[str]],
    configs: dict[str, Any] | None = None,
) -> list[tuple[McpWrite, str, bool]]:
    """Read-only: ``(record, config, retirable)`` of each entry no lock row claims.

    *retirable* is whether the next complete install removes it; otherwise it keeps
    and reports it, as this does.
    """
    from apm_cli.install.mcp.write_receipts import McpWriteReceipts

    try:
        store = McpWriteReceipts.open(project_root, user_scope=user_scope)
    except (OSError, ValueError):
        return []
    return [
        (write, store.display(write), store.retirable(write))
        for write in store.unclaimed(claimed, configs or {})
    ]
