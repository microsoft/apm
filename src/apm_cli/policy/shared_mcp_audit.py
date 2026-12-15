"""Project audit of claimed MCP entries in a shared user-wide config (#4864).

Some runtimes keep no workspace MCP config: a project install writes one
user-wide file every project of the user shares (Windsurf, Hermes, IntelliJ).
Another project's install can remove an entry there that this project's
lockfile still declares. ``apm audit --ci`` reports each declared entry this
machine's install of the project wrote, or adopted as an identical entry already
there (#6408), that is missing from such a file, and a
file it cannot read as unusable, never as a config without servers. The check
only warns: it never fails the audit or changes its exit code. Without that
local write evidence (a fresh clone, a cold CI runner) or with the file absent,
nothing is judged.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..core import remediation
from .models import CheckResult

if TYPE_CHECKING:
    from ..deps.lockfile import LockFile
    from ..install.audit_replay import PreparedCiAuditReplay

CHECK_NAME = "shared-mcp-entries"
# (runtime, detail, whether it names an entry this project only adopted)
_Finding = tuple[str, str, bool]


def _shared_config(client: Any, project_root: Path) -> Path | None:
    """The user-wide config *client* writes for this project, or None for a workspace one.

    Resolved read-only: audit never creates a runtime's config directory.
    """
    from ..utils.paths import resolved_or_none

    config = Path(client.peek_config_path())
    resolved = resolved_or_none(config)
    root = resolved_or_none(Path(project_root))
    # A path that cannot be resolved (a symlink loop, on every Python) is judged, and
    # read as unusable, never skipped as a workspace file (#6472).
    inside = resolved is not None and root is not None and resolved.is_relative_to(root)
    return None if inside else config


def _written_here(project_root: Path) -> tuple[dict[str, dict[str, str]], dict[str, set[str]]]:
    """Servers this machine's install of the project recorded writing, or adopting, in the
    config each runtime selects now, by runtime with each recorded config path, and those
    it only adopted. A record of another profile's config proves nothing. An adopted
    entry is the identical one another project wrote, found already there (#6408): this
    project relies on it, so its removal is reported too, though no lock row claims it.

    Unusable evidence proves nothing here; ``kept-mcp-entries`` reports it.
    """
    from ..install.mcp.write_receipts import McpWriteReceipts

    try:
        store = McpWriteReceipts.open(project_root, user_scope=False)
    except (OSError, ValueError):
        return {}, {}
    relied = store.written_to_selected(adopted=True)
    written = store.written_to_selected()
    adopted = {
        runtime: only
        for runtime, names in relied.items()
        if (only := set(names) - set(written.get(runtime, {})))
    }
    return relied, adopted


def _deployed_for(view: Any, project_root: Path, runtime: str) -> set[str]:
    """Servers install writes for *runtime* from audit's MCP view (consent applied).

    Candidates are the admitted declarations only; a removed, deselected or withheld
    server (even one the lock retains for consent) is not one. A local bundle's server
    is not judged either: plain ``apm install`` does not redeploy it, so this check's
    remedy could not restore it. A pair the env-reference owner refuses (a
    dependency's ``!`` value, a reference the harness cannot hold) is never written,
    so never missing.
    """
    from ..integration.mcp_integrator_install import mcp_servers_for_runtime
    from ..mcp_env_reference import refused_pairs

    admitted = [
        dep
        for dep in view.dependencies
        if dep.name in view.configs and dep.name not in view.bundle_owned
    ]
    refused = {name for name, _ in refused_pairs(view, [runtime], project_root, False)}
    return mcp_servers_for_runtime(admitted, runtime) - refused


def _shared_entry_findings(
    project_root: Path, view: Any, lock: LockFile, targets: Sequence[str]
) -> tuple[list[_Finding], list[_Finding]]:
    """``(missing, unusable)`` as ``(runtime, detail, adopted)``: this project's servers
    absent from, or unverifiable in, a shared user-wide config; *adopted* when one of
    them is an entry this project only adopted (no lock claim, #6408).
    A server counts only when the current declarations select and admit it for that
    runtime and this machine recorded this project's install writing it there. A lock
    claim alone never makes a server a candidate (it can be stale), a deliberate
    omission never counts, and an absent file is never judged."""
    from ..core.receipt_root import profile_mcp_entries
    from ..factory import ClientFactory
    from ..install.mcp.ownership import _native_config_key
    from ..utils.path_security import PathTraversalError
    from ..utils.paths import lexists_or_unreadable

    stored = lock.mcp_configs or {}
    omitted = set(lock.mcp_omissions or {})
    written, adopted = _written_here(project_root)
    missing: list[_Finding] = []
    unusable: list[_Finding] = []
    # An MCP-only runtime (IntelliJ) resolves to another target's profile, so a lock
    # claim, or an entry this project only adopted there (no lock claim, #6408),
    # discovers it alongside the profiles. Neither re-adds an ordinary runtime the
    # current targets dropped. Only runtimes this machine recorded writing to or
    # adopting on are resolved at all.
    claimed = _claimed_mcp_only(lock) | (set(adopted) & _mcp_only_targets())
    for runtime in sorted((set(targets) | claimed) & set(written)):
        try:
            client = ClientFactory.create_client(runtime, project_root=project_root)
        except ValueError:
            continue
        names = (_deployed_for(view, project_root, runtime) & set(written[runtime])) - omitted
        try:
            config = _shared_config(client, project_root)
        except PathTraversalError:
            # Containment refuses the lookup itself (a looping config folder, #6472):
            # the config this project recorded writing is unverifiable, not absent.
            config, present = Path(next(iter(written[runtime].values()))), None
        else:
            present = lexists_or_unreadable(config) if config is not None else False
        if config is None or present is False or not names:
            continue
        shown = config.as_posix()
        entries = profile_mcp_entries(client, config) if present else None
        if entries is None:
            unusable.append(
                (
                    runtime,
                    f"{runtime} MCP config {shown} cannot be read, so the "
                    f"{len(names)} MCP server(s) this project declares there cannot be verified",
                    bool(names & adopted.get(runtime, set())),
                )
            )
            continue
        missing.extend(
            (
                runtime,
                f"MCP server {name!a} ({runtime}): this project declares it, but it is "
                f"missing from {shown}",
                name in adopted.get(runtime, set()),
            )
            for name in sorted(names)
            if _native_config_key(client, name, stored_config=stored.get(name)) not in entries
        )
    return missing, unusable


def _mcp_only_targets() -> frozenset[str]:
    from ..core.target_detection import MCP_ONLY_TARGETS

    return frozenset(MCP_ONLY_TARGETS)


def _claimed_mcp_only(lock: LockFile) -> set[str]:
    """MCP-only runtimes (IntelliJ) the lock claims servers for: no profile names them."""
    return {
        runtime
        for runtime, servers in (lock.mcp_target_servers or {}).items()
        if servers and runtime in _mcp_only_targets()
    }


def _remedy(
    fix: remediation.Remediation,
    findings: list[_Finding],
    targets: Sequence[str],
    lock: LockFile,
) -> remediation.Remediation:
    """*fix*, run for the findings' runtimes: plain install redeploys the project's own
    targets, but an MCP-only runtime outside them (IntelliJ) is written only by naming it,
    and plain install deselects one the lock claims, so the command names every such
    claim too (#6481). A named --target set replaces the project's own targets for that
    run, so it keeps them as well: dropping one would deselect it, or fail the LSP
    preflight when only it configures LSP. An adopted entry has no lock claim, so a
    frozen install (the default with CI set and a lockfile) cannot write it: the
    remedy then names ``--no-frozen`` (#6408)."""
    runtimes = {runtime for runtime, _, _ in findings} | _claimed_mcp_only(lock)
    frozen = " --no-frozen" if any(adopted for *_, adopted in findings) else ""
    selected = (
        "" if runtimes <= set(targets) else f" --target {','.join(sorted(runtimes | set(targets)))}"
    )
    if not frozen and not selected:
        return fix
    return fix.with_command(f"apm install{frozen}{selected}")


def check_shared_mcp_entries(
    manifest: Any,
    lock: LockFile,
    targets: Sequence[Any],
    user_scope: bool,
    no_policy: bool,
    prepared_replay: PreparedCiAuditReplay | None = None,
) -> tuple[CheckResult, ...]:
    """Warn about claimed entries missing from, or unverifiable in, shared user-wide configs.

    Warn-only: each result passes (``warned``), so the audit verdict is unchanged.

    *targets* are the audit's resolved target profiles; *manifest* and *no_policy*
    select the same MCP view config-consistency judges, read from
    *prepared_replay*'s modules when audit prepared one. Empty when the project
    declares nothing for a shared user-wide config, so audit
    output is unchanged for every other project. A user-scope audit owns those
    files outright and is not judged here.
    """
    if user_scope:
        return ()
    from .ci_checks import audit_mcp_view

    names = [getattr(target, "name", target) for target in targets]
    project_root = Path(manifest.package_path or Path.cwd())
    modules_root = prepared_replay.modules_root if prepared_replay is not None else None
    view, _ = audit_mcp_view(manifest, lock, modules_root=modules_root, no_policy=no_policy)
    missing, unusable = _shared_entry_findings(project_root, view, lock, names)
    results: list[CheckResult] = []
    if unusable:
        fix = _remedy(remediation.SHARED_MCP_CONFIG_UNUSABLE, unusable, names, lock)
        results.append(
            CheckResult(
                name=CHECK_NAME,
                passed=True,
                warned=True,
                advisory=True,
                message=(f"{len(unusable)} shared MCP config(s) cannot be read -- {fix.clause()}"),
                remediations=(fix,),
                details=[detail for _, detail, _ in unusable],
            )
        )
    if missing:
        fix = _remedy(remediation.SHARED_MCP_ENTRY_MISSING, missing, names, lock)
        results.append(
            CheckResult(
                name=CHECK_NAME,
                passed=True,
                warned=True,
                advisory=True,
                message=(
                    f"{len(missing)} MCP entr(ies) this project declares are missing from a "
                    f"shared user-wide config -- {fix.clause()}"
                ),
                remediations=(fix,),
                details=[detail for _, detail, _ in missing],
            )
        )
    return tuple(results)
