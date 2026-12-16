"""Which route an imperative ``apm install <bundle>`` takes (#6823).

A Claude-format bundle directory installed for Claude goes through the
dependency pipeline, so ``apm install [-g] <bundle>`` produces exactly what
declaring the same bundle in apm.yml produces at the same scope. The declared
route's owner decides the outcome: native registration for a complete Claude
plugin (``.claude-plugin/plugin.json``), otherwise its loose deploy at project
scope or its named park at user scope. The bundle's ``pack.bundle_files``
manifest is still verified first, as the local-bundle route does, because the
pipeline does not read it. Archives and installs without Claude keep the
local-bundle route.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any


def takes_dependency_route(bundle_info: Any, *, target: Any, user_scope: bool, logger: Any) -> bool:
    """Whether *bundle_info* is installed as a declared dependency would be."""
    from ..bundle.formats import BundleFormat

    if bundle_info.is_archive or bundle_info.format != BundleFormat.CLAUDE_PLUGIN.value:
        return False
    from ..core.scope import InstallScope, get_manifest_path
    from ..core.target_detection import resolve_manifest_target_decision
    from ..integration.targets import resolve_targets
    from ..models.apm_package import invalidate_apm_yml_cache_entry

    scope = InstallScope.USER if user_scope else InstallScope.PROJECT
    project_root = Path.home() if user_scope else Path.cwd()
    manifest_path = get_manifest_path(scope)
    try:
        explicit = resolve_manifest_target_decision(
            project_root,
            manifest_path=manifest_path,
            explicit_target=target or None,
            user_scope=user_scope,
            auto_detect=False,
            create_config=False,
        ).value
        targets = resolve_targets(
            project_root, user_scope=user_scope, explicit_target=explicit, create_config=False
        )
    finally:
        # A read-only probe: the install that follows adds this bundle to the
        # manifest and must parse the rewritten file, not this cached parse.
        invalidate_apm_yml_cache_entry(manifest_path)
    if "claude" not in {resolved.name for resolved in targets}:
        return False
    from .bundle_admission import plugin_bundle_integrity

    plugin_bundle_integrity(bundle_info, logger)(False)
    return True


PLUGIN_ROOT_VARIABLE = "${CLAUDE_PLUGIN_ROOT}"


def refuse_plugin_root_servers(dependencies: list[Any], *, bundle_arg: str, logger: Any) -> list:
    """Drop bundle MCP servers run from the plugin root; the local-bundle route has none.

    Only a registered Claude plugin gets ``${CLAUDE_PLUGIN_ROOT}`` set, and this
    route registers no plugin, so such a server would be written broken (#6823).
    """
    import json

    kept = []
    for dependency in dependencies:
        if PLUGIN_ROOT_VARIABLE not in json.dumps(dependency.to_dict(), default=str):
            kept.append(dependency)
            continue
        logger.warning(
            f"Skipped MCP server '{dependency.name}' from {bundle_arg}: it runs from "
            f"{PLUGIN_ROOT_VARIABLE}, which only a registered Claude plugin sets, and "
            "this install registers no plugin. Install the unpacked bundle directory "
            f"for Claude (apm install --target claude <dir>) to load it as a plugin."
        )
    return kept
