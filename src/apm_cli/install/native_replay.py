"""Whether the install fast path may skip the native plugin phases (#6361).

Native plugin registration and retirement run only in the full install's last
phases (install/pipeline.py: codex_plugins, claude_plugins), which the replay
omits. A project whose lock records native plugins replays only when those
phases would change nothing: every recorded root, the catalog, the harness
settings entries and Claude's marketplace registry are already in place, no
Codex ledger exists (only Codex's client can confirm its registrations) and
no Claude release is pending. The registrar
answers for its own state (claude_plugins/registrar.py).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any


def refusal(project_root: Path, lock: Any, targets: Any, policy: Any = None) -> str | None:
    """The reason the replay must decline, or ``None`` when the phases are settled."""
    from apm_cli.codex_plugins.ledger import ledger_path_for
    from apm_cli.constants import APM_MODULES_DIR
    from apm_cli.native_plugins.record import lock_native_plugins

    modules_dir = project_root / APM_MODULES_DIR
    if os.path.lexists(ledger_path_for(modules_dir)):
        # Codex owns its registrations' health; only the full run's client asks it.
        return "codex native registrations"
    native = lock_native_plugins(lock)
    # A non-native plugin row is diff_apply._refuse_plugin_packages' to judge (#6332).
    for key, dep in lock.dependencies.items():
        if key in native and dep.deployed_file_hashes:
            return "native plugin with loose files"
    if not native:
        from apm_cli.native_plugins.claude_marketplaces import project_release_pending

        # A Claude registry entry a failed uninstall left: the full run releases it (#5258).
        return "claude marketplace registration" if project_release_pending(project_root) else None
    from apm_cli.claude_plugins.registrar import native_ownership, project_replay_refusal
    from apm_cli.install import verdict_record

    # The verified-state record keys each native root's bytes and file modes, both
    # settings files, and Claude's registry entries for a row Claude loads
    # (install/verdict_native.py); a row whose harnesses the lock does not record
    # never records, so each run re-checks here (#6361, #6332).
    if any(own.declared is None for own in native_ownership(lock).values()):
        verdict_record.unknown("native plugin harnesses unknown")
    try:
        return project_replay_refusal(
            modules_dir=modules_dir,
            lockfile=lock,
            deploy_root=project_root,
            run_targets=frozenset(target.name for target in targets),
        ) or _admission_refusal(project_root, modules_dir, lock, policy)
    except (OSError, ValueError, RuntimeError):
        return "native plugin state unreadable"


def _admission_refusal(project_root: Path, modules_dir: Path, lock: Any, policy: Any) -> str | None:
    """Native admission re-judges each plugin on every full run (claude_plugins/admission.py):
    live trust (a deny, a changed pin) and org policy may park it, or warn under
    ``enforcement: warn``; the replay serves only a plugin that run admits silently.
    """
    from apm_cli.claude_plugins.admission import locked_native_retired, native_policy_finding
    from apm_cli.core.scope import scope_manifest_path
    from apm_cli.install.exec_gate import trust_context_for_policy
    from apm_cli.models.apm_package import APMPackage

    manifest_path = scope_manifest_path(project_root, user_scope=False)
    allow = APMPackage.from_apm_yml(manifest_path).allow_executables
    trust = trust_context_for_policy(manifest_path, policy, allow)  # once per run; never writes
    native = [dep for dep in lock.dependencies.values() if dep.native_plugin is not None]
    if policy is None and not trust.gate_enabled and all((d.depth or 1) <= 1 for d in native):
        # Gate off, no org policy, direct plugins only: admission admits each one
        # unconditionally (security/trust.py admit_native_plugin), so no per-entry probe.
        return None
    if locked_native_retired(lock, modules_dir, lambda: trust, policy):
        return "native plugin admission"
    for dep in native:
        root = dep.to_dependency_ref().get_install_path(modules_dir)
        if native_policy_finding(root, policy, transitive=(dep.depth or 1) > 1):
            return "native plugin policy"
    return None


def route_notice(project_root: Path, dep: Any) -> str:
    """The native-route notice the full run's claude_plugins phase prints for *dep*."""
    from types import SimpleNamespace

    from apm_cli.claude_plugins.admission import has_loose_route, native_route_notice
    from apm_cli.constants import APM_MODULES_DIR
    from apm_cli.native_plugins.scopes import AGENT_PLUGIN_TYPE, drops_skill_selection

    dep_ref = dep.to_dependency_ref()
    agent_plugin = dep.package_type == AGENT_PLUGIN_TYPE
    plugin = SimpleNamespace(
        agent_plugin=agent_plugin,
        source_root=dep_ref.get_install_path(project_root / APM_MODULES_DIR),
    )
    return native_route_notice(
        loose_route=has_loose_route(plugin, user_scope=False),
        dropped_selection=agent_plugin and drops_skill_selection(dep_ref),
    )


def policy_warnings(project_root: Path, lock: Any) -> list[str]:
    """The managed-policy warnings the full run's claude_plugins phase prints (#6411)."""
    from apm_cli.claude_plugins.registrar import native_ownership
    from apm_cli.native_plugins.claude_managed_policy import marketplace_policy_warnings
    from apm_cli.native_plugins.layout import plugins_root
    from apm_cli.native_plugins.scopes import CLAUDE

    plugins = [own.record.name for own in native_ownership(lock).values() if CLAUDE in own.declared]
    return marketplace_policy_warnings(plugins_root(project_root), plugins, user_scope=False)
