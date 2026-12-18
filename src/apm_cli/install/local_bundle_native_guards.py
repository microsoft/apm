"""What the loose route and org policy are handed before the native plan (#6823).

A Claude bundle's plugin-root MCP and LSP servers never reach the loose route;
when the bundle is native-eligible, policy and the pending approval record judge
every server the plugin would start, and a same-name conflict is refused. This
module owns those guards; ``local_bundle_native`` plans and publishes.
"""

from __future__ import annotations

import json
from typing import Any

from .local_bundle_native import _bundle_files, native_eligible
from .local_bundle_native_inventory import _LSP, _executables, _json, verified_source
from .local_bundle_native_receipt import _CLAUDE


def only_claude(targets: list[Any]) -> bool:
    """Whether Claude is the only resolved target: the loose route then gets nothing."""
    return all(getattr(target, "name", None) == _CLAUDE for target in targets)


class _Quiet:
    """A logger that names nothing: the native route ships what the guard would skip."""

    def warning(self, *_args: Any, **_kwargs: Any) -> None:
        return None


def guarded_servers(
    servers: list[Any],
    bundle_info: Any,
    targets: list[Any],
    *,
    bundle_arg: str,
    user_scope: bool,
    logger: Any,
) -> tuple[list[Any], list[Any] | None]:
    """``(loose servers, servers policy and the pending record judge, or None)``.

    The loose route never gets a plugin-root server (``refuse_plugin_root_servers``);
    a native-eligible bundle ships them in its plugin, so org policy judges every
    one of them before anything is written (#6823).
    """
    from apm_cli.install.bundle_route import refuse_plugin_root_servers

    loose = refuse_plugin_root_servers(
        servers,
        bundle_arg=bundle_arg,
        archive=bundle_info.is_archive,
        logger=guard_logger(bundle_info, targets, logger, user_scope=user_scope),
        user_scope=user_scope,
    )
    if not native_eligible(bundle_info, targets, user_scope=user_scope):
        return loose, None
    # Every server the plugin would start, inline manifest forms included, is judged.
    judged = {_declaration(server) for server in servers}
    native = [s for s in native_policy_subjects(bundle_info) if _declaration(s) not in judged]
    _refuse_same_name([*servers, *native], bundle_arg, logger)
    return loose, [*servers, *native]


def guarded_lsp_servers(
    servers: list[Any],
    bundle_info: Any,
    targets: list[Any],
    *,
    bundle_arg: str,
    user_scope: bool,
    logger: Any,
) -> tuple[list[Any], list[Any]]:
    """``(loose LSP servers, every LSP server the pending record names)`` (#6847).

    The loose route never gets a plugin-root server; a native-eligible bundle ships
    it in its plugin, so the record names it for ``apm approve`` and a Claude-only
    install names no skip.
    """
    from apm_cli.install.bundle_route import refuse_plugin_root_servers

    loose = refuse_plugin_root_servers(
        servers,
        bundle_arg=bundle_arg,
        archive=bundle_info.is_archive,
        logger=guard_logger(bundle_info, targets, logger, user_scope=user_scope),
        kind="LSP",
        user_scope=user_scope,
    )
    if not native_eligible(bundle_info, targets, user_scope=user_scope):
        return loose, loose
    named = {server.name for server in servers}  # inline manifest servers too (#6847 :138)
    return loose, [*servers, *(s for s in _native_lsp(bundle_info) if s.name not in named)]


def _native_lsp(bundle_info: Any) -> list[Any]:
    """The LSP servers the native plugin would start, as dependencies."""
    from apm_cli.deps.plugin_parser import lsp_servers_to_apm_deps
    from apm_cli.models.dependency.lsp import LSPDependency

    source = verified_source(bundle_info, _bundle_files(bundle_info) or {})  # GSPqf
    manifest = _json(source / ".claude-plugin" / "plugin.json")
    present = _executables(
        source, _bundle_files(bundle_info) or {}, manifest if isinstance(manifest, dict) else {}
    )
    specs = lsp_servers_to_apm_deps(present.get(_LSP) or {}, source, warn_on_invalid=False)
    return [LSPDependency.from_dict(spec) for spec in specs]


def _declaration(server: Any) -> tuple[Any, ...]:
    """Everything a declaration sets that Claude would run (#6826 round 2)."""

    def frozen(value: Any) -> str:  # empty and absent are the same; any shape hashes
        return json.dumps(value or None, sort_keys=True, default=str)

    settings = (server.args, server.env, server.headers)
    return (server.name, server.transport, server.url, server.command, *map(frozen, settings))


def _refuse_same_name(servers: list[Any], bundle_arg: str, logger: Any) -> None:
    """Refuse two different declarations of one server name (#6847 :249).

    Claude may start either, while org policy judges one declaration per name.
    """
    from apm_cli.install.errors import InstallFailureAlreadyRendered
    from apm_cli.utils.diagnostics import printable_ascii_text

    seen: dict[str, Any] = {}
    for server in servers:
        first = seen.setdefault(server.name, server)
        if _declaration(first) == _declaration(server):
            continue
        name = printable_ascii_text(server.name)
        logger.error(
            f"Local bundle {bundle_arg} declares MCP server '{name}' twice with different "
            f"settings ({first.transport} and {server.transport}); Claude may start either, "
            "so policy cannot judge it. Nothing was registered. Keep one declaration per "
            "server name, then repack the bundle."
        )
        raise InstallFailureAlreadyRendered(f"MCP server '{name}' declared twice")


def guard_logger(bundle_info: Any, targets: list[Any], logger: Any, *, user_scope: bool) -> Any:
    """The logger the plugin-root guard names skips with (#6823).

    A Claude-only install of a native-eligible bundle registers the plugin, so
    the guard's "registers no plugin" skip would be false: it is not printed.
    """
    native = only_claude(targets) and native_eligible(bundle_info, targets, user_scope=user_scope)
    return _Quiet() if native else logger


def native_policy_subjects(bundle_info: Any) -> list[Any]:
    """The MCP servers the native plugin would start, as org policy subjects."""
    from apm_cli.models.dependency.mcp import MCPDependency

    # The same verified bytes the plan approves from, so policy and approval agree (GSPqf).
    source = verified_source(bundle_info, _bundle_files(bundle_info) or {})
    manifest = _json(source / ".claude-plugin" / "plugin.json")
    from apm_cli.deps.plugin_parser import claude_native_mcp_servers

    # Every occurrence, never one per name: Claude may start any of them (#6847 :249).
    servers, _unmodeled = claude_native_mcp_servers(
        source, manifest if isinstance(manifest, dict) else {}
    )
    return [
        MCPDependency(
            name=server["name"],
            transport=server["transport"],
            registry=False,
            url=server["url"],
            command=server["command"],
            args=server["spec"].get("args"),
            env=server["spec"].get("env"),
            headers=server["spec"].get("headers"),
        )
        for server in servers
    ]
