"""Content of a local bundle that needs a registered Claude plugin (#6823).

The local-bundle route (``apm install <bundle>``) deploys a bundle's files and
registers no plugin, so nothing sets ``${CLAUDE_PLUGIN_ROOT}`` for it. A bundle
MCP or LSP server run from that root is skipped and named here, never written broken;
hook commands get the same rule in ``local_bundle_hook_roots``. Declaring the
bundle folder in apm.yml is the route that loads it as a native Claude plugin.
"""

from __future__ import annotations

from typing import Any


def folder_route_fix(*, archive: bool) -> str:
    """The one next step for content that needs a registered Claude plugin (#6823).

    A bundle declared in apm.yml loads as a native Claude plugin (when it carries
    ``.claude-plugin/plugin.json``); ``apm unpack`` refuses plugin-format archives,
    so an archive is extracted with an archive tool first.
    """
    lead = (
        "Extract the archive with an archive tool, then declare the folder that holds plugin.json"
        if archive
        else "Declare the bundle folder"
    )
    return (
        f"{lead} under dependencies.apm in apm.yml (~/.apm/apm.yml for user scope) and "
        "install again: a declared bundle with .claude-plugin/plugin.json loads as a "
        "native Claude plugin."
    )


def refuse_plugin_root_servers(
    dependencies: list[Any], *, bundle_arg: str, archive: bool, logger: Any, kind: str = "MCP"
) -> list:
    """Drop bundle *kind* (MCP or LSP) servers run from the plugin root; the local-bundle
    route has none.

    Only a registered Claude plugin gets ``${CLAUDE_PLUGIN_ROOT}`` set, and this
    route registers no plugin, so such a server would be written broken (#6823).
    """
    from ..deps.plugin_root_render import PLUGIN_ROOT_PLACEHOLDER, contains_plugin_root

    fix = folder_route_fix(archive=archive)
    kept = []
    for dependency in dependencies:
        if not contains_plugin_root(dependency.to_dict()):  # values only, as rendering
            kept.append(dependency)
            continue
        logger.warning(
            f"Skipped {kind} server '{dependency.name}' from {bundle_arg}: it runs from "
            f"{PLUGIN_ROOT_PLACEHOLDER}, which only a registered Claude plugin sets, and "
            f"this install registers no plugin. {fix}"
        )
    return kept
