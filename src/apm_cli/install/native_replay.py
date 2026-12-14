"""Whether the install fast path may skip the native plugin phases (#6361).

Native plugin registration and retirement run only in the full install's last
phases (install/pipeline.py: codex_plugins, claude_plugins), which the replay
omits. A project whose lock records native plugins replays only when those
phases would change nothing: every recorded root, the catalog, the harness
settings entries and Claude's marketplace registry are already in place, no
Codex registration is owned and no Claude release is pending. The registrar
answers for its own state (claude_plugins/registrar.py).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any


def refusal(project_root: Path, lock: Any, targets: Any) -> str | None:
    """The reason the replay must decline, or ``None`` when the phases are settled."""
    from apm_cli.codex_plugins.ledger import ledger_path_for
    from apm_cli.constants import APM_MODULES_DIR
    from apm_cli.models.validation import PackageType
    from apm_cli.native_plugins.record import lock_native_plugins

    modules_dir = project_root / APM_MODULES_DIR
    if os.path.lexists(ledger_path_for(modules_dir)):
        reason = _codex_refusal(modules_dir)
        if reason:
            return reason
    native = lock_native_plugins(lock)
    plugins = {PackageType.AGENT_PLUGIN.value, PackageType.MARKETPLACE_PLUGIN.value}
    for key, dep in lock.dependencies.items():
        if key in native and dep.deployed_file_hashes:
            return "native plugin with loose files"
        if key not in native and getattr(dep, "package_type", None) in plugins:
            return "plugin package"
    if not native:
        from apm_cli.native_plugins.claude_marketplaces import project_release_pending

        # A Claude registry entry a failed uninstall left: the full run releases it (#5258).
        return "claude marketplace registration" if project_release_pending(project_root) else None
    from apm_cli.claude_plugins.registrar import project_replay_refusal

    try:
        return project_replay_refusal(
            modules_dir=modules_dir,
            lockfile=lock,
            deploy_root=project_root,
            run_targets=frozenset(target.name for target in targets),
        )
    except (OSError, ValueError, RuntimeError):
        return "native plugin state unreadable"


def _codex_refusal(modules_dir: Path) -> str | None:
    """Codex owns the health of its registrations: only its client can confirm one."""
    from apm_cli.codex_plugins.registrar import deployed_codex_roots

    try:
        owned = deployed_codex_roots(modules_dir)
    except (OSError, ValueError, RuntimeError):
        return "codex native registrations"
    return "codex native registrations" if owned else None


def route_notice(project_root: Path, dep: Any) -> str:
    """The native-route notice the full run's claude_plugins phase prints for *dep*."""
    from types import SimpleNamespace

    from apm_cli.claude_plugins.admission import has_loose_route, native_route_notice
    from apm_cli.constants import APM_MODULES_DIR
    from apm_cli.native_plugins.scopes import AGENT_PLUGIN_TYPE

    plugin = SimpleNamespace(
        agent_plugin=dep.package_type == AGENT_PLUGIN_TYPE,
        source_root=dep.to_dependency_ref().get_install_path(project_root / APM_MODULES_DIR),
    )
    return native_route_notice(loose_route=has_loose_route(plugin, user_scope=False))
