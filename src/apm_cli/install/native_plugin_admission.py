"""Native Agent Plugin admission after the shared install gates.

Extracted from ``services.py`` to stay within the LOC budget. These helpers
decide whether a verified Agent Plugin may be handed to GitHub Copilot as a
live natively loaded plugin, once ``integrate_package_primitives`` has already
run the canonical target filter, executable trust gate, and pre-deploy scan.

Copilot loads the whole plugin unit live, so an Agent Plugin's ``mcp_servers``
(arbitrary local execution) and bin executables cannot be partially deployed:
if the trust gate did not clear them, the plugin is not registered natively at
all. The lockfile ``exec_status`` is recorded either way so the audit never
treats the package as trusted-by-default.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from apm_cli.core.remediation import (
    AGENT_PLUGIN_EXECUTABLES_UNAPPROVED,
    NATIVE_PLUGIN_CACHE_DIFFERS,
    NATIVE_PLUGIN_HASH_MISSING,
)

if TYPE_CHECKING:
    from pathlib import Path

    from apm_cli.deps.lockfile import LockedDependency, LockFile
    from apm_cli.install.context import InstallContext
    from apm_cli.install.logger import InstallLogger
    from apm_cli.utils.diagnostics import DiagnosticCollector


def plugin_root_exec_types(install_path: Any) -> tuple[str, ...]:
    """Exec trust types of NATIVE-layout root components (see the trust owner)."""
    from apm_cli.security.trust import native_root_exec_types

    return native_root_exec_types(install_path)


def record_native_exec_status(
    ctx: InstallContext | None,
    package_name: str,
    package_info: Any,
    exec_types: tuple[str, ...],
) -> None:
    """Record the lockfile ``exec_status`` for a native plugin's exec surface."""
    if ctx is None or not exec_types:
        return
    trust_ctx = getattr(ctx, "exec_trust_ctx", None)
    if trust_ctx is None:
        return
    from pathlib import Path

    from apm_cli.install.exec_gate import resolve_package_key
    from apm_cli.security.executables import more_severe_exec_status
    from apm_cli.security.trust import package_exec_status

    candidate_keys = [resolve_package_key(package_info, package_name)]
    if package_name and package_name not in candidate_keys:
        candidate_keys.append(package_name)
    install_path = getattr(package_info, "install_path", None)
    status = package_exec_status(
        trust_ctx,
        tuple(candidate_keys),
        Path(install_path) if install_path is not None else None,
        exec_types,
        native=True,
    )
    if status is not None:
        # FOLD, never assign: the exec gate already recorded the worst-case
        # status over ALL exec types found on disk (hooks, canvas, lsp, ...),
        # but the IR-derived status here sees only MCP/BIN. A partial grant
        # (e.g. mcp approved, hooks unbounded) must not downgrade a gated/denied
        # verdict into ``deployed`` -- keep the more severe of the two.
        existing = ctx.package_exec_status.get(package_name)
        ctx.package_exec_status[package_name] = more_severe_exec_status(existing, status)


def finalize_native_plugin(
    result: dict,
    package_info: Any,
    package_name: str,
    targets: Any,
    *,
    hooks_approved: bool,
    mcp_approved: bool,
    bin_approved: bool,
    canvas_approved: bool,
    lsp_approved: bool,
    ctx: InstallContext | None,
    diagnostics: DiagnosticCollector,
    logger: InstallLogger | None,
) -> dict:
    """Admit or refuse a native Agent Plugin after the shared gates ran."""
    from pathlib import Path

    from apm_cli.integration.targets import agent_plugin_host_names
    from apm_cli.security.executables import (
        EXEC_TYPE_BIN,
        EXEC_TYPE_CANVAS,
        EXEC_TYPE_HOOKS,
        EXEC_TYPE_LSP,
        EXEC_TYPE_MCP,
    )
    from apm_cli.security.trust import agent_plugin_exec_types, native_plugin_exec_types

    # SECURITY: a per-dependency or package target subset that excludes every
    # Agent Plugins host drops native registration; the plugin is not
    # deployable to any other target, so nothing is written.
    if not set(agent_plugin_host_names()) & {getattr(t, "name", t) for t in targets}:
        return result

    install_path = getattr(package_info, "install_path", None)
    record_native_exec_status(
        ctx, package_name, package_info, agent_plugin_exec_types(install_path)
    )

    # For a natively registered plugin, PRESENCE IS DEPLOYMENT: Copilot loads the
    # WHOLE deployed copy of the plugin root, so every component the trust owner
    # finds (root mcp.json, .apm/ layout, native root layout) gates registration.
    # A skill frontmatter hook can only add an unapproved type when hooks are not
    # approved (the gate's own decision): an approved or gate-off install reads none.
    present_types = (
        set(native_plugin_exec_types(Path(install_path), skill_hooks=not hooks_approved))
        if install_path is not None
        else set()
    )

    approvals = {
        EXEC_TYPE_MCP: mcp_approved,
        EXEC_TYPE_BIN: bin_approved,
        EXEC_TYPE_HOOKS: hooks_approved,
        EXEC_TYPE_CANVAS: canvas_approved,
        EXEC_TYPE_LSP: lsp_approved,
    }
    # Fail closed: an exec type present on disk that is not in the approval map
    # is treated as unapproved.
    denied = any(not approvals.get(exec_type, False) for exec_type in present_types)
    if denied:
        from apm_cli.core.scope import is_user_scope
        from apm_cli.security.trust import approve_command

        label = package_name or "the plugin"
        command = approve_command(label, user_scope=is_user_scope(getattr(ctx, "scope", None)))
        approve = AGENT_PLUGIN_EXECUTABLES_UNAPPROVED.bind(package=label).with_command(command)
        # ONE authoritative refusal owned by the DiagnosticCollector, with the
        # actionable fix folded into the message itself (the summary line is not
        # verbose-gated, so the fix must live there, not in a dim detail line).
        from apm_cli.security.approve_remedy import native_pin_refusal

        refusal = native_pin_refusal(Path(install_path)) if install_path is not None else None
        reason = refusal or f"its executables are not approved. {approve.sentence()}"
        diagnostics.warn(
            f"Agent Plugin not registered with GitHub Copilot: {reason}", package=package_name
        )
        _record_rejected(ctx, package_info)
        return result

    # The copy is bound to the saved whole-plugin approval, judged on the bytes
    # as they are now: a change since the question parks it by name (#6802).
    verdict = _saved_plugin_verdict(ctx, package_name, package_info)
    if verdict is not None and not verdict.allowed:
        from apm_cli.core.scope import is_user_scope
        from apm_cli.security.trust import parked_plugin_message

        user_scope = is_user_scope(getattr(ctx, "scope", None))
        label = package_name or "the plugin"
        reason = str(verdict.reason)
        diagnostics.warn(
            parked_plugin_message(label, reason, verdict.detail, user_scope=user_scope),
            package=package_name,
        )
        _record_parked_status(ctx, package_name, verdict.exec_status)
        _record_rejected(ctx, package_info)
        return result
    result["native_plugin"] = True
    queue_native_agent_plugin(
        ctx, package_name, package_info, diagnostics, approved_pin=getattr(verdict, "pin", None)
    )
    # Only the hostless-target skip: the native owner reports its own outcome.
    skipped = sorted({getattr(t, "name", t) for t in targets} - set(agent_plugin_host_names()))
    if skipped:
        diagnostics.warn(
            f"Agent Plugin not deployed to {', '.join(skipped)} (no native Agent Plugins host).",
            package=package_name,
        )
    return result


def _saved_plugin_verdict(ctx: InstallContext | None, package_name: str, package_info: Any) -> Any:
    """The trust owner's whole-plugin verdict against the run's current approvals.

    ``None`` when the run's gate is off: there is no approval to bind the copy
    to, and the gate's verdict stands as before.
    """
    trust = getattr(ctx, "exec_trust_ctx", None)
    if trust is None or not getattr(trust, "gate_enabled", False):
        return None
    from pathlib import Path

    from apm_cli.install.plan_admission import native_plugin_verdict
    from apm_cli.install.template import effective_allow_map
    from apm_cli.security.executables import materialize_exec_map
    from apm_cli.security.trust_fingerprint import seal_native_plugin

    allow = effective_allow_map(ctx)
    if allow is None:  # a context that carries the trust context but not its map
        allow = materialize_exec_map(ctx.exec_trust_ctx)
    # Judged, recorded and copied from one read of the plugin (#6802).
    seal_native_plugin(Path(package_info.install_path))
    return native_plugin_verdict(package_name, package_info, allow, ctx=ctx)


def _record_parked_status(ctx: InstallContext | None, package_name: str, status: str) -> None:
    """A plugin parked after the gate passed records the trust owner's *status* for its
    final verdict (denied, or pending approval), folded on the deny-wins ladder and
    never left ``deployed`` (#6802, #6825)."""
    if ctx is None:
        return
    from apm_cli.security.executables import more_severe_exec_status

    existing = ctx.package_exec_status.get(package_name)
    ctx.package_exec_status[package_name] = more_severe_exec_status(existing, status)
    allowed = getattr(ctx, "package_exec_allowed_types", None)
    if allowed is not None:
        allowed.pop(package_name, None)


def _record_rejected(ctx: InstallContext | None, package_info: Any) -> None:
    """Name a refused Agent Plugin, so its legacy registration retires (#3921)."""
    plugin = getattr(getattr(package_info, "package", None), "agent_plugin", None)
    name = getattr(getattr(plugin, "identity", None), "name", None)
    if ctx is not None and isinstance(name, str):
        ctx.native_rejected_names.add(name)


def queue_native_agent_plugin(
    ctx: InstallContext | None,
    package_name: str,
    package_info: Any,
    diagnostics: DiagnosticCollector,
    *,
    approved_pin: str | None = None,
) -> None:
    """Hand an admitted Agent Plugin to the shared native owner (#3921).

    *approved_pin* is the saved whole-plugin approval that admitted it; the
    native owner publishes a copy only when its staged bytes carry that pin.

    Copilot loads it from the deployed profile root like any other native
    plugin; the lock records its root and digest. A plugin whose name is not
    a safe path segment, or whose root holds a symlink, is refused with one
    diagnostic and never declared (req-na-002).
    """
    if ctx is None:
        return
    from pathlib import Path

    from apm_cli.claude_plugins.admission import (
        ClaudeNativePlugin,
        ClaudeNativePluginError,
        fingerprint_native_claude_source,
        queue_native_claude,
    )
    from apm_cli.core.scope import is_user_scope
    from apm_cli.native_plugins.record import NativePluginRecordError, is_safe_plugin_name
    from apm_cli.native_plugins.scopes import COPILOT

    package = getattr(package_info, "package", None)
    plugin = getattr(package, "agent_plugin", None)
    name = getattr(getattr(plugin, "identity", None), "name", None)
    root = Path(package_info.install_path)
    try:
        if not is_safe_plugin_name(name):
            raise NativePluginRecordError(f"its name {name!r} is not a safe plugin name")
        fingerprint = fingerprint_native_claude_source(
            root, portable=not is_user_scope(getattr(ctx, "scope", None))
        )
    except (ClaudeNativePluginError, NativePluginRecordError) as exc:
        diagnostics.warn(
            f"Agent Plugin not activated for GitHub Copilot: {exc}. Fix the plugin, or "
            "exclude copilot from this dependency's targets.",
            package=package_name,
        )
        _record_rejected(ctx, package_info)
        return
    queue_native_claude(
        ctx,
        package_name,
        ClaudeNativePlugin(
            package_name,
            name,
            root.resolve(),
            fingerprint,
            harnesses=frozenset({COPILOT}),
            agent_plugin=True,
            approved_pin=approved_pin,
        ),
        diagnostics,
    )


def verify_native_plugin_cache(
    lock_dep: LockedDependency,
    source: Path,
    replay_path: Path,
    live_modules: Path,
    scratch_root: Path,
    lockfile: LockFile | None = None,
) -> None:
    """Compare an admitted native unit without inventing deployed-file claims.

    Local replay images are written at ``replay_path`` by install's own
    local package image owner (``materialize_local_package``), so in-package
    symlinks already carry exactly the materialized bytes. Remote units use
    the existing locked package digest, with the packages *lockfile* nests in
    them left out (#7330); a pin marker alone cannot prove their file contents.
    """
    from apm_cli.agent_plugins.errors import AgentPluginDeploymentBoundaryError
    from apm_cli.deps.carried_license import verify_locked_package
    from apm_cli.utils.content_hash import compute_package_hash
    from apm_cli.utils.path_security import ensure_path_within

    candidate = lock_dep.to_dependency_ref().get_install_path(live_modules)
    ensure_path_within(candidate, live_modules)
    if lock_dep.is_local_source:
        ensure_path_within(replay_path, scratch_root)
        expected_hash = compute_package_hash(replay_path, framed=lock_dep.content_hash_framed)
    else:
        expected_hash = lock_dep.content_hash
        # Cold-cache CI has already materialized the pinned unit in scratch.
        if not candidate.exists():
            candidate = source
        if not expected_hash:
            raise AgentPluginDeploymentBoundaryError(
                f"Native Agent Plugin {lock_dep.get_unique_key()} has no content hash; "
                f"{NATIVE_PLUGIN_HASH_MISSING.clause()}"
            )
    from apm_cli.install.nested_packages import nested_rows_match_lock, verify_locked_row

    if not candidate.is_dir():
        intact = False
    elif not lock_dep.is_local_source:
        # The harness loads the whole plugin root, nested packages' folders included.
        intact = verify_locked_row(candidate, lock_dep, lockfile) and nested_rows_match_lock(
            candidate, lock_dep, lockfile
        )
    else:
        intact = verify_locked_package(
            candidate, expected_hash, (), framed=lock_dep.content_hash_framed
        )
    if not intact:
        from apm_cli.core.cache_drift import package_cache_drift

        raise AgentPluginDeploymentBoundaryError(
            package_cache_drift(
                f"Native Agent Plugin {candidate}", NATIVE_PLUGIN_CACHE_DIFFERS.clause()
            )
        )
