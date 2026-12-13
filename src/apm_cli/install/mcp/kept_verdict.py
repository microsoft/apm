"""One verdict on kept MCP entries for ``install --frozen`` and ``apm audit --ci`` (#4864 I3).

A refused deselection leaves a native MCP entry on a runtime the lockfile no
longer claims, and ``apm.lock.yaml`` records that kept claim
(:mod:`apm_cli.deps.mcp_kept_claims`). While the entry stays in place and no
claim covers it again, both commands report it under ``kept-mcp-entries``
with the same remedy and detail lines, naming entries and never their values.
The finding comes from the lockfile and the native config alone; this
machine's write receipts only refine the reason, or show that the next
complete install retires the entry (then it is not kept).
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from apm_cli.core import remediation

_log = logging.getLogger(__name__)

EDITED = "edited after APM wrote it"
UNRECEIPTED = "APM has no record of writing it"
CHECK_ID = "kept-mcp-entries"
REFUSAL = f"Frozen install refused ({CHECK_ID}): nothing was written."


@dataclass(frozen=True)
class KeptMcpEntry:
    """A kept native MCP entry APM cannot prove it wrote."""

    name: str
    runtime: str
    config: str
    reason: str

    def detail(self) -> str:
        return f"Kept MCP server '{self.name}' in {self.config} ({self.runtime}): {self.reason}"


def kept_remedy(count: int, *, user_scope: bool) -> str:
    """The one remedy both commands print for *count* kept entries."""
    fix = remediation.KEPT_MCP_ENTRY_UNPROVEN
    if user_scope:
        fix = fix.with_command("apm install -g")
    noun = "kept MCP entry" if count == 1 else "kept MCP entries"
    return f"{count} {noun} APM cannot prove it wrote -- {fix.clause()}"


def kept_mcp_entries(
    lock: Any, *, project_root: Path, user_scope: bool, runtimes: Any = None
) -> list[KeptMcpEntry]:
    """Each lock-recorded kept claim whose native entry is still present and unclaimed.

    *runtimes*, when given, limits the verdict to those runtimes. Read-only.
    """
    pending = _pending_claims(lock, runtimes)
    if not pending:
        return []
    evidence = _Evidence(Path(project_root), user_scope)
    found: list[KeptMcpEntry] = []
    for runtime, names in sorted(pending.items()):
        client, existing = _native_entries(runtime, project_root, user_scope)
        if client is None or existing is None:
            continue
        for name in sorted(names):
            if _native_key(client, name, lock) not in existing:
                continue
            reason = evidence.reason(runtime, name)
            if reason is not None:
                found.append(KeptMcpEntry(name, runtime, _display(client, project_root), reason))
    return found


def frozen_kept_refusal(lock: Any, *, project_root: Path, user_scope: bool) -> Exception | None:
    """The ``--frozen`` refusal for kept entries, raised before any write; None when clean."""
    from apm_cli.install.errors import FrozenInstallError

    kept = kept_mcp_entries(lock, project_root=project_root, user_scope=user_scope)
    if not kept:
        return None
    reasons = [f"[x] {kept_remedy(len(kept), user_scope=user_scope)}"]
    reasons.extend(f"    {entry.detail()}" for entry in kept)
    return FrozenInstallError(REFUSAL, reasons=reasons, tip="")


def settle_kept_claims(lock_path: Path, project_root: Path, user_scope: bool) -> None:
    """After a complete install, drop each kept claim a runtime claims again or whose entry
    is verified absent. Unreadable configs keep their claims; nothing is written otherwise."""
    from dataclasses import replace

    from apm_cli.deps.lockfile import LockFile
    from apm_cli.deps.mcp_kept_claims import normalized

    lock = LockFile.read(lock_path)
    if lock is None or not lock.mcp_kept_servers:
        return
    pending = _pending_claims(lock, None)
    settled: dict[str, set[str]] = {}
    for runtime, names in pending.items():
        client, existing = _native_entries(runtime, project_root, user_scope)
        for name in names:
            if client is None or existing is None or _native_key(client, name, lock) in existing:
                settled.setdefault(runtime, set()).add(name)
    claims = normalized(settled)
    if claims != lock.mcp_kept_servers:
        replace(lock, mcp_kept_servers=claims).write(lock_path, existing_lockfile=lock)


def retire_and_settle(
    lock_path: Path,
    configs: Any,
    project_root: Path,
    user_scope: bool,
    exclude: str | None,
    logger: Any,
) -> None:
    """A complete install's retirement of unowned entries, then its kept-claim settlement."""
    from apm_cli.install.mcp.unowned_writes import retire_unowned_mcp_writes

    retire_unowned_mcp_writes(lock_path, configs, project_root, user_scope, exclude, logger)
    settle_kept_claims(lock_path, project_root, user_scope)


def kept_claims(lock: Any) -> dict[str, set[str]]:
    """Runtime to the kept claims no lock row claims and no declaration targets there.

    A declaration that targets the runtime makes a same-name entry a collision,
    which ``native-mcp-ownership`` reports instead.
    """
    claimed = lock.mcp_target_servers or {}
    configs = lock.mcp_configs or {}
    kept = {
        runtime: {
            name
            for name in names
            if name not in claimed.get(runtime, ())
            and not declares_runtime(configs.get(name), runtime)
        }
        for runtime, names in (getattr(lock, "mcp_kept_servers", None) or {}).items()
    }
    return {runtime: names for runtime, names in kept.items() if names}


def declares_runtime(declaration: Any, runtime: str) -> bool:
    """Whether the locked declaration deploys to *runtime* (no ``targets:`` means every one)."""
    if not isinstance(declaration, dict):
        return False
    targets = declaration.get("targets")
    return not isinstance(targets, list) or runtime in targets


def _pending_claims(lock: Any, runtimes: Any) -> dict[str, set[str]]:
    return {
        runtime: names
        for runtime, names in kept_claims(lock).items()
        if runtimes is None or runtime in runtimes
    }


def _native_entries(runtime: str, project_root: Any, user_scope: bool) -> tuple[Any, Any]:
    """The runtime's client and its native MCP entries; entries are None when unreadable."""
    from apm_cli.core.conflict_detector import MCPConflictDetector
    from apm_cli.factory import ClientFactory

    try:
        client = ClientFactory.create_client(
            runtime, project_root=project_root, user_scope=user_scope
        )
    except ValueError:
        return None, None
    try:
        return client, MCPConflictDetector(client).server_table()
    except Exception:
        _log.debug("Unreadable %s MCP config", runtime, exc_info=True)
        return client, None


def _native_key(client: Any, name: str, lock: Any) -> str:
    from apm_cli.install.mcp.ownership import _native_config_key

    return _native_config_key(client, name, stored_config=(lock.mcp_configs or {}).get(name))


def _display(client: Any, project_root: Any) -> str:
    from apm_cli.utils.paths import portable_relpath

    config = Path(client.get_config_path()).absolute()
    try:
        return portable_relpath(config, Path(project_root).absolute())
    except ValueError:
        return config.as_posix()


class _Evidence:
    """This machine's write receipts, read once; they refine a kept entry's reason only."""

    def __init__(self, project_root: Path, user_scope: bool) -> None:
        from apm_cli.install.mcp.write_receipts import (
            McpWriteEvidenceError,
            McpWriteReceipts,
            _evidence_path,
        )

        self._store: Any = None
        self._foreign: list[Path] = []
        path = _evidence_path(project_root, user_scope=user_scope)
        try:
            self._store = McpWriteReceipts.open(project_root, user_scope=user_scope)
        except McpWriteEvidenceError:
            if path is not None:
                self._foreign.append(path)  # another installation's evidence, in place
        except (OSError, ValueError):
            _log.debug("Unusable MCP write evidence", exc_info=True)
        if path is not None and path.parent.is_dir():
            self._foreign.extend(sorted(path.parent.glob(f"{path.name}.superseded*")))

    def reason(self, runtime: str, name: str) -> str | None:
        """Why the entry is kept, or None when this machine's record proves it (retirable)."""
        store = self._store
        own = [
            write
            for write in (store.writes.values() if store is not None else ())
            if write.runtime == runtime and write.name == name and store._selected(write)
        ]
        if own:
            return None if any(store.retirable(write) for write in own) else EDITED
        for path in self._foreign:
            if _records(path, runtime, name):
                return f"recorded by another APM installation ({path.as_posix()})"
        return UNRECEIPTED


def _records(path: Path, runtime: str, name: str) -> bool:
    """Whether the evidence file at *path* lists a write of *name* for *runtime*."""
    try:
        if path.is_symlink() or not path.is_file():
            return False
        rows = json.loads(path.read_text(encoding="utf-8")).get("writes")
    except (OSError, ValueError, AttributeError):
        return False
    return isinstance(rows, list) and any(
        isinstance(row, dict) and row.get("runtime") == runtime and row.get("name") == name
        for row in rows
    )
