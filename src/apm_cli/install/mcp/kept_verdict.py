"""One verdict on MCP claims the manifest no longer selects (#4864 I3, record v10).

``apm install --frozen`` and ``apm audit --ci`` both ask :func:`claim_verdict`
which (runtime, server) pairs the committed lockfile claims in
``mcp_target_servers`` while the manifest no longer declares the server for
that runtime. Each pair gets exactly one outcome, decided before either
command renders:

* kept: the native entry is still present, or its config file is absent from
  this environment (a user-wide file on a CI runner). Reported under
  ``kept-mcp-entries`` with one remedy; frozen install refuses before any write.
* stale: the config is readable here and the entry is gone. The lockfile is
  merely out of date; ``config-consistency`` reports it and ``apm install``
  converges.
* unreadable: the config cannot be read. Its own diagnosis, never a removal
  remedy.

A key a surviving runtime sharing the same native file still selects is not a
pair (project ``.mcp.json``, claude and copilot). The verdict reads only the
lockfile, the manifest's declarations and native configs, never this
machine's write receipts, so CI reaches it too. Limit (stated in the docs): a
claim a refused deselection dropped (the declaration changed as it moved to a
new runtime) is not visible here.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from apm_cli.core import remediation

_log = logging.getLogger(__name__)

CHECK_ID = "kept-mcp-entries"
REFUSAL = f"Frozen install refused ({CHECK_ID}): nothing was written."


@dataclass(frozen=True)
class KeptMcpEntry:
    """A native MCP entry the lockfile still claims for a runtime the manifest dropped."""

    name: str
    runtime: str
    config: str

    def detail(self) -> str:
        return remediation.kept_note(
            f"MCP server '{self.name}' in {self.config} ({self.runtime})",
            "APM no longer deploys it there",
        )


@dataclass
class ClaimVerdict:
    """Every undeclared claim, partitioned into exactly one outcome."""

    kept: list[KeptMcpEntry] = field(default_factory=list)
    stale: list[tuple[str, str]] = field(default_factory=list)
    unreadable: list[tuple[str, str, str, str]] = field(default_factory=list)
    user_scope: bool = False
    # The lockfile's pending retirements present in their configs (#4864):
    # (runtime, name, config, proven), from pending_retirement.pending_mcp_verdicts.
    pending: list[tuple[str, str, str, bool]] = field(default_factory=list)
    # runtimes -> the destinations a current claim or declaration holds (#6655):
    # this machine's write records never report an entry there as retirable.
    held: Any = None

    @property
    def kept_names(self) -> set[str]:
        return {entry.name for entry in self.kept}

    def kept_pair(self, name: str, runtime: str) -> bool:
        return any(entry.name == name and entry.runtime == runtime for entry in self.kept)

    def deselection_only(self, stored: Mapping[str, Any], current: Mapping[str, Any]) -> set[str]:
        """The kept servers whose locked baseline differs from the declaration only in ``targets:``.

        That difference is the deselection itself, already reported as kept; any
        other change is a real config change and keeps its own finding.
        """
        return {
            name
            for name in self.kept_names
            if _without_targets(stored.get(name)) == _without_targets(current.get(name))
        }

    def notes(self) -> list[str]:
        """The stale and unreadable lines ``config-consistency`` and frozen install print."""
        fix = remediation.KEPT_MCP_CLAIM_STALE
        if self.user_scope:
            fix = fix.with_command("apm install -g")
        lines = [
            f"{name} ({runtime}): no longer in its config; {fix.clause()}"
            for runtime, name in self.stale
        ]
        lines.extend(
            f"{name} ({runtime}): cannot read {config}: {reason}"
            for runtime, name, config, reason in self.unreadable
        )
        return lines


def kept_fix(*, user_scope: bool) -> Any:
    """The kept-entry remediation, its command bound to the scope (``-g`` for user)."""
    fix = remediation.KEPT_MCP_ENTRY_UNPROVEN
    return fix.with_command("apm install -g") if user_scope else fix


def kept_remedy(count: int, *, user_scope: bool) -> str:
    """The one remedy both commands print for *count* kept entries."""
    noun = "kept MCP entry" if count == 1 else "kept MCP entries"
    return f"{count} {noun} APM cannot prove it wrote -- {kept_fix(user_scope=user_scope).clause()}"


def declares_runtime(declaration: Any, runtime: str) -> bool:
    """Whether a declaration deploys to *runtime* (no ``targets:`` means every runtime)."""
    if not isinstance(declaration, Mapping):
        return False
    targets = declaration.get("targets")  # architecture-authority-exempt: dependency-target-subset
    return not isinstance(targets, list) or runtime in targets


def _without_targets(declaration: Any) -> Any:
    if not isinstance(declaration, Mapping):
        return declaration
    return {key: value for key, value in declaration.items() if key != "targets"}


def undecided_servers(view: Any, lock: Any) -> set[str]:
    """Servers never judged as dropped (record v13): ones whose recorded declarer's source is
    pending (not downloaded yet) or has a manifest problem, and ones the manifest still
    declares while the selection withholds them (``--only apm``, the executables or trust
    gate). A server removed from apm.yml is judged even if an old omission record remains."""
    blocked_keys = set(getattr(view, "pending_packages", ()) or ()) | {
        problem.package_key for problem in getattr(view, "problems", ()) or ()
    }
    blocked = {
        dependency.name
        for key, dependency in (lock.dependencies or {}).items()
        if key in blocked_keys and dependency.name
    }
    declared = set(getattr(view, "declaration_fingerprints", None) or ())
    undecided = set(view.pending_servers(lock)) | (declared - set(view.configs))
    for server, provenance in (lock.mcp_config_provenance or {}).items():
        owners = {provenance} if isinstance(provenance, str) else set(provenance or ())
        if owners & blocked:
            undecided.add(server)
    return undecided


def claim_verdict(
    lock: Any,
    declared: Mapping[str, Any],
    *,
    project_root: Path,
    user_scope: bool,
    undecided: set[str] | frozenset[str] = frozenset(),
) -> ClaimVerdict:
    """Partition the lockfile's claims the manifest (*declared*) no longer selects. Read-only.

    *undecided* servers (see :func:`undecided_servers`) are never judged.
    """
    from apm_cli.install.mcp.ownership import shared_destination_peers

    verdict = ClaimVerdict(user_scope=user_scope)
    for runtime, names in sorted((lock.mcp_target_servers or {}).items()):
        peers = shared_destination_peers(runtime, user_scope=user_scope)
        pending = sorted(
            name
            for name in set(names) - set(undecided)
            if not declares_runtime(declared.get(name), runtime)
            and not any(declares_runtime(declared.get(name), peer) for peer in peers)
        )
        if pending:
            _judge(verdict, lock, runtime, pending, Path(project_root), user_scope)
    return verdict


def frozen_kept_refusal(verdict: ClaimVerdict, *, user_scope: bool) -> Exception | None:
    """The ``--frozen`` refusal for kept entries, raised before any write; None when clean."""
    from apm_cli.install.errors import FrozenInstallError

    if not verdict.kept:
        return None
    reasons = [f"[x] {kept_remedy(len(verdict.kept), user_scope=user_scope)}"]
    reasons.extend(f"    {entry.detail()}" for entry in verdict.kept)
    return FrozenInstallError(REFUSAL, reasons=reasons, tip="")


def _judge(
    verdict: ClaimVerdict,
    lock: Any,
    runtime: str,
    names: list[str],
    project_root: Path,
    user_scope: bool,
) -> None:
    from apm_cli.factory import ClientFactory
    from apm_cli.install.mcp.ownership import _native_config_key

    try:
        client = ClientFactory.create_client(
            runtime, project_root=project_root, user_scope=user_scope
        )
        # A read-only judgment: peek, never get_config_path (VS Code creates .vscode).
        config = Path(client.peek_config_path()).absolute()
    except Exception:
        _log.debug("No MCP client for %s", runtime, exc_info=True)
        reason = f"no MCP client for {runtime} in this APM"
        verdict.unreadable.extend((runtime, name, runtime, reason) for name in names)
        return
    shown = _display(config, project_root)
    state, value = read_mcp_config(client, config)
    if state == UNREADABLE:
        verdict.unreadable.extend((runtime, name, shown, value) for name in names)
        return
    if state == ABSENT:
        if not user_scope and config.is_relative_to(project_root.absolute()):
            # A project file is part of the checkout: absent means the entry is gone.
            verdict.stale.extend((runtime, name) for name in names)
        else:
            # A user-wide file absent from this environment (a CI runner) proves nothing.
            verdict.kept.extend(KeptMcpEntry(name, runtime, shown) for name in names)
        return
    entries = value
    for name in names:
        key = _native_config_key(client, name, stored_config=(lock.mcp_configs or {}).get(name))
        if key in entries:
            verdict.kept.append(KeptMcpEntry(name, runtime, shown))
        else:
            verdict.stale.append((runtime, name))


ABSENT, UNREADABLE, TABLE = "absent", "unreadable", "table"


def read_mcp_config(client: Any, config: Path) -> tuple[str, Any]:
    """Read *client*'s MCP config at *config* for a read-only judgment (one owner, #4864).

    ``(ABSENT, None)`` when no file is there; ``(UNREADABLE, reason)`` when one is
    but cannot be judged (a broken or looping link, an unreadable path, a document
    that does not parse or whose server table is not an object), which proves
    nothing either way and is never read as absence; else ``(TABLE, entries)``.
    """
    from apm_cli.core.conflict_detector import MCPConflictDetector
    from apm_cli.integration.user_config_reader import config_parses_as_object as _parses
    from apm_cli.utils.paths import lexists_or_unreadable

    if not config.exists():
        if lexists_or_unreadable(config) is not False:
            # A dangling or looping link, or a path that cannot be read, is not an
            # absent config: it proves nothing either way (#6265).
            return UNREADABLE, "its path is a broken or looping link, or cannot be read"
        return ABSENT, None
    try:
        # None: the adapter refused the document (#5596); never an empty table.
        raw = client.get_current_config()
        entries = None if raw is None else MCPConflictDetector(client).server_table(raw)
        problem = None if entries is not None else "its MCP server table is not an object"
        jsonc = bool(getattr(client, "reads_jsonc", False))
        servers_key = getattr(client, "mcp_servers_key", None)
        if (
            problem is None
            and not entries
            and not _parses(config.as_posix(), jsonc=jsonc, servers_key=servers_key)
        ):
            problem = "it is not valid"
    except Exception as exc:
        entries, problem = None, str(exc) or type(exc).__name__
    if problem is not None or entries is None:
        return UNREADABLE, problem or "unreadable"
    return TABLE, entries


def _display(config: Path, project_root: Path) -> str:
    from apm_cli.utils.paths import portable_relpath

    try:
        return portable_relpath(config, project_root.absolute())
    except ValueError:
        return config.as_posix()
