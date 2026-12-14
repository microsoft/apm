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
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from apm_cli.core import remediation

_log = logging.getLogger(__name__)


def _mutant() -> str:  # [mutant] #6091 evidence switch, never merged
    return os.environ.get("APM_I3_MUTANT", "")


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

    @property
    def kept_names(self) -> set[str]:
        if _mutant() == "kept-unmasked":
            return set()
        return {entry.name for entry in self.kept}

    def kept_pair(self, name: str, runtime: str) -> bool:
        if _mutant() == "kept-unmasked":
            return False
        return any(entry.name == name and entry.runtime == runtime for entry in self.kept)

    def deselection_only(self, stored: Mapping[str, Any], current: Mapping[str, Any]) -> set[str]:
        """The kept servers whose locked baseline differs from the declaration only in ``targets:``.

        That difference is the deselection itself, already reported as kept; any
        other change is a real config change and keeps its own finding.
        """
        if _mutant() == "mask-all-changed":
            return set(self.kept_names)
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


def kept_remedy(count: int, *, user_scope: bool) -> str:
    """The one remedy both commands print for *count* kept entries."""
    fix = remediation.KEPT_MCP_ENTRY_UNPROVEN
    if user_scope:
        fix = fix.with_command("apm install -g")
    noun = "kept MCP entry" if count == 1 else "kept MCP entries"
    return f"{count} {noun} APM cannot prove it wrote -- {fix.clause()}"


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
    if _mutant() == "all-undecided":
        undecided |= {name for names in (lock.mcp_target_servers or {}).values() for name in names}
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
    deselected: frozenset[str] = frozenset(),
) -> ClaimVerdict:
    """Partition the lockfile's claims the manifest (*declared*) no longer selects. Read-only.

    *undecided* servers (see :func:`undecided_servers`) are never judged. A
    *deselected* runtime (:func:`deselected_runtimes`) deploys nothing, so its
    claims are judged whatever the declaration says, and a shared-file peer
    vouches for an entry only while it stays selected.
    """
    from apm_cli.install.mcp.ownership import shared_destination_peers

    verdict = ClaimVerdict(user_scope=user_scope)
    for runtime, names in sorted((lock.mcp_target_servers or {}).items()):
        peers = shared_destination_peers(runtime, user_scope=user_scope) - deselected
        if _mutant() == "no-shared-peer":
            peers = frozenset()
        pending = sorted(
            name
            for name in set(names) - set(undecided)
            if (runtime in deselected or not declares_runtime(declared.get(name), runtime))
            and not any(declares_runtime(declared.get(name), peer) for peer in peers)
        )
        if pending:
            _judge(verdict, lock, runtime, pending, Path(project_root), user_scope)
    return verdict


def deselected_runtimes(claimed: Any, package: Any, target: Any = None) -> frozenset[str]:
    """The *claimed* runtimes the command's effective targets positively leave out (#4864).

    The decision is the install owner's: *target* (this run's ``--target``, raw or
    as an :class:`EffectiveTargetDecision`), else apm.yml's ``targets:``. Runtimes
    compare by canonical target (the ``vscode`` alias is copilot). A runtime no
    target maps to, or no ``--target`` and no ``targets:``, drops nothing.
    """
    from apm_cli.core.target_detection import (
        FLAG_TARGET_SOURCE,
        MANIFEST_TARGET_SOURCE,
        EffectiveTargetDecision,
        get_target_capability,
    )
    from apm_cli.models.apm_package import package_target_selection

    if _mutant() == "b-ignore-flag":
        target = None
    decision = target
    if target and not isinstance(target, EffectiveTargetDecision):
        decision = EffectiveTargetDecision(target, FLAG_TARGET_SOURCE)
    if decision is None or decision.value is None or not decision.from_flag:
        selection = package_target_selection(package) if package is not None else None
        decision = EffectiveTargetDecision(selection, MANIFEST_TARGET_SOURCE) if selection else None
    if decision is None or decision.value is None:
        return frozenset()

    def canonical(runtime: str) -> str | None:
        try:
            if _mutant() == "b-no-alias":
                return runtime if get_target_capability(runtime) else None
            return get_target_capability(runtime).name
        except KeyError:
            return None

    from apm_cli.install.mcp.ownership import shared_destination_peers

    # A shared-file peer vouches for a claim only while selected, so it is judged too.
    judged = set(claimed)
    for runtime in list(judged):
        judged |= shared_destination_peers(runtime, user_scope=False)
    selected = {canonical(runtime) for runtime in decision.runtime_equivalents or ()}
    return frozenset(
        runtime
        for runtime in judged
        if (name := canonical(runtime)) is not None and name not in selected
    )


def frozen_kept_refusal(verdict: ClaimVerdict, *, user_scope: bool) -> Exception | None:
    """The ``--frozen`` refusal for kept entries, raised before any write; None when clean."""
    from apm_cli.install.errors import FrozenInstallError

    if not verdict.kept or _mutant() == "frozen-off":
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
    from apm_cli.core.conflict_detector import MCPConflictDetector
    from apm_cli.factory import ClientFactory
    from apm_cli.install.mcp.ownership import _native_config_key
    from apm_cli.install.mcp.write_receipts import _parses

    try:
        client = ClientFactory.create_client(
            runtime, project_root=project_root, user_scope=user_scope
        )
        # A read-only judgment: peek, never get_config_path (VS Code creates .vscode).
        config = Path(
            client.get_config_path()
            if __import__("os").environ.get("APM_I3_MUTANT", "") == "c-kept-verdict"
            else client.peek_config_path()
        ).absolute()
    except Exception:
        _log.debug("No MCP client for %s", runtime, exc_info=True)
        reason = f"no MCP client for {runtime} in this APM"
        verdict.unreadable.extend((runtime, name, runtime, reason) for name in names)
        return
    shown = _display(config, project_root)
    if not config.exists():
        if _mutant() == "absent-as-stale" or (
            _mutant() != "project-absent-kept"
            and not user_scope
            and config.is_relative_to(project_root.absolute())
        ):
            # A project file is part of the checkout: absent means the entry is gone.
            verdict.stale.extend((runtime, name) for name in names)
        else:
            # A user-wide file absent from this environment (a CI runner) proves nothing.
            verdict.kept.extend(
                KeptMcpEntry(name, runtime, shown)
                for name in names
                if _mutant() != "receipt-read"
                or _receipted(runtime, name, project_root, user_scope)
            )
        return
    try:
        entries = MCPConflictDetector(client).server_table()
        problem = None if entries is not None else "its MCP server table is not an object"
        jsonc = bool(getattr(client, "reads_jsonc", False))
        if problem is None and not entries and not _parses(config.as_posix(), jsonc=jsonc):
            problem = "it is not valid"
    except Exception as exc:
        entries, problem = None, str(exc) or type(exc).__name__
    if problem is not None or entries is None:
        reason = problem or "unreadable"
        verdict.unreadable.extend((runtime, name, shown, reason) for name in names)
        return
    for name in names:
        key = _native_config_key(client, name, stored_config=(lock.mcp_configs or {}).get(name))
        if key in entries or _mutant() == "k1-as-kept":
            if _mutant() != "receipt-read" or _receipted(runtime, name, project_root, user_scope):
                verdict.kept.append(KeptMcpEntry(name, runtime, shown))
        else:
            verdict.stale.append((runtime, name))


def _receipted(runtime: str, name: str, project_root: Path, user_scope: bool) -> bool:
    from apm_cli.install.mcp.write_receipts import McpWriteReceipts

    try:
        store = McpWriteReceipts.open(project_root, user_scope=user_scope)
    except Exception:
        return False
    return any(w.runtime == runtime and w.name == name for w in store.writes.values())


def _display(config: Path, project_root: Path) -> str:
    from apm_cli.utils.paths import portable_relpath

    try:
        return portable_relpath(config, project_root.absolute())
    except ValueError:
        return config.as_posix()
