"""Refuse ``<VAR>`` MCP placeholders an apm.yml author can fix, before any write (#6297).

``MCPDependency.removed_placeholders`` detects; this module is the install and
update entries' refusal. A dependency's such server is the MCP view's to hold
back (``integration/mcp_config_view.py``), since the consumer cannot edit it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any


def refuse_removed_mcp_placeholders(scope: Any, *, logger: Any) -> None:
    """Refuse the scope manifest's ``<VAR>`` MCP servers before any entry writes (#6297).

    A manifest that does not parse is left to the command's own parse error.
    """
    from apm_cli.core.scope import InstallScope, get_manifest_path

    manifest = get_manifest_path(scope)
    servers = _authored_mcp_servers(manifest)
    where = ascii(manifest.resolve().as_posix())[1:-1] if scope is InstallScope.USER else "apm.yml"
    refuse_removed_placeholder_servers(servers, where=where, logger=logger)


def declares_removed_placeholders(project_root: Path) -> bool:
    """True when the project manifest still uses ``<VAR>``: the install fast path then
    declines, so the full run renders the one refusal above (#6297)."""
    from apm_cli.core.scope import manifest_file

    return any(
        server.removed_placeholders()
        for server in _authored_mcp_servers(manifest_file(project_root))
    )


def _authored_mcp_servers(manifest: Path) -> list[Any]:
    """The manifest's prod and dev MCP servers; none when it is absent or does not parse.

    A silent, side-effect-free probe: uncached, and recording no once-only warning,
    so the command's own parse still prints the manifest's notices, once.
    """
    from apm_cli.install.fast_output import quiet
    from apm_cli.models.apm_package import APMPackage
    from apm_cli.models.dependency.mcp import passthrough_warnings_unrecorded
    from apm_cli.models.manifest_io import load_manifest
    from apm_cli.models.manifest_targets import manifest_key_warnings_unrecorded

    if not manifest.is_file():
        return []
    try:
        with quiet(), passthrough_warnings_unrecorded(), manifest_key_warnings_unrecorded():
            data = load_manifest(manifest)
            if not isinstance(data, dict):
                return []
            package = APMPackage.from_mapping(
                data, package_path=manifest.parent, manifest_path=manifest, create_config=False
            )
    except Exception:
        return []
    return package.get_all_mcp_dependencies()


def refuse_removed_placeholder_servers(dependencies: Any, *, where: str, logger: Any) -> None:
    """Name every authored MCP server still using ``<VAR>``, then fail before any write."""
    from apm_cli.install.errors import InstallFailureAlreadyRendered

    refusals = [
        message
        for dependency in dependencies
        if (refusal := getattr(dependency, "removed_placeholder_refusal", None)) is not None
        and (message := refusal(where)) is not None
    ]
    if not refusals:
        return
    for message in refusals:
        logger.error(message)
    raise InstallFailureAlreadyRendered("apm.yml declares removed <VAR> MCP placeholders")
