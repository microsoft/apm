"""Refuse ``<VAR>`` MCP placeholders an apm.yml author can fix, before any write (#6297).

``MCPDependency.removed_placeholders`` detects (``authored_removed_placeholders`` on a
raw entry, with the same rule); this module is the install and
update entries' refusal. A dependency's such server is the MCP view's to hold
back (``integration/mcp_config_view.py``), since the consumer cannot edit it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any


def prepare_install_entry(scope: Any, *, dry_run: bool, logger: Any) -> None:
    """Before an install or update entry writes: refuse ``<VAR>``, then replay (#6297, #4863)."""
    from apm_cli.install.transaction import replay_before_install_entry

    refuse_removed_mcp_placeholders(scope, logger=logger)
    replay_before_install_entry(scope, dry_run=dry_run, logger=logger)


def refuse_removed_mcp_placeholders(scope: Any, *, logger: Any) -> None:
    """Refuse the scope manifest's ``<VAR>`` MCP servers before any entry writes (#6297).

    A manifest that does not parse is left to the command's own parse error.
    """
    from apm_cli.core.scope import InstallScope, get_manifest_path

    _fail_with(
        removed_placeholder_refusals(
            get_manifest_path(scope), user_scope=scope is InstallScope.USER
        ),
        logger=logger,
    )


def removed_placeholder_refusals(manifest: Path, *, user_scope: bool) -> list[str]:
    """The refusal for each MCP server *manifest* authors with ``<VAR>``; none when clean.

    The one rule: install refuses with these lines, and ``apm audit --ci`` fails its
    ``removed-mcp-placeholders`` check with the same lines (#6297, #7082).
    """
    from apm_cli.models.dependency.mcp import authored_removed_placeholder_refusal

    entries = _authored_mcp_entries(manifest)
    if not _declares_any(entries):
        return []
    where = ascii(manifest.resolve().as_posix())[1:-1] if user_scope else "apm.yml"
    return [
        message
        for entry in entries
        if (message := authored_removed_placeholder_refusal(entry, where)) is not None
    ]


def declares_removed_placeholders(project_root: Path) -> bool:
    """True when the project manifest still uses ``<VAR>``: the install fast path then
    declines, so the full run renders the one refusal above (#6297)."""
    from apm_cli.core.scope import manifest_file

    return _declares_any(_authored_mcp_entries(manifest_file(project_root)))


def _declares_any(entries: list[Any]) -> bool:
    from apm_cli.models.dependency.mcp import authored_removed_placeholders

    return any(authored_removed_placeholders(entry) for entry in entries)


def _authored_mcp_entries(manifest: Path) -> list[Any]:
    """The manifest's prod and dev MCP entries as authored; none when it is absent or
    its YAML does not load.

    A raw read: the YAML is walked, never interpreted, so no manifest notice code
    (a deprecation, a newer-OpenAPM notice, a once-only latch of any kind) runs, and
    the command's own parse prints each notice once. Nothing is cached or memoized;
    the command's own read applies the duplicate-key and anchor checks.
    """
    from apm_cli.utils.yaml_io import load_yaml_str, sealed_bytes

    if not manifest.is_file():
        return []
    try:
        sealed = sealed_bytes(manifest)
        if sealed is None:
            sealed = manifest.read_bytes()  # sealed-source-exempt: the consumer's apm.yml
        text = sealed.decode("utf-8")
        data = load_yaml_str(text)
    except Exception:
        return []
    if not isinstance(data, dict):
        return []
    entries: list[Any] = []
    for key in ("dependencies", "devDependencies"):
        group = data.get(key)
        servers = group.get("mcp") if isinstance(group, dict) else None
        if isinstance(servers, list):
            entries.extend(servers)
    return entries


def refuse_removed_placeholder_servers(dependencies: Any, *, where: str, logger: Any) -> None:
    """Name every authored MCP server still using ``<VAR>``, then fail before any write."""
    _fail_with(
        [
            message
            for dependency in dependencies
            if (refusal := getattr(dependency, "removed_placeholder_refusal", None)) is not None
            and (message := refusal(where)) is not None
        ],
        logger=logger,
    )


def _fail_with(refusals: list[str], *, logger: Any) -> None:
    from apm_cli.install.errors import InstallFailureAlreadyRendered

    if not refusals:
        return
    for message in refusals:
        logger.error(message)
    raise InstallFailureAlreadyRendered("apm.yml declares removed <VAR> MCP placeholders")
