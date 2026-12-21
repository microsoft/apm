"""Grouped ``apm install`` options, applied in declaration order.

Each group is one decorator: ``@transport_options`` adds the Git transport flags
and ``@mcp_options`` the ``--mcp`` entry flags, in the order ``--help`` lists them.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import click

_TRANSPORT_OPTIONS = (
    click.option(
        "--ssh",
        "use_ssh",
        is_flag=True,
        default=False,
        help="Prefer SSH transport for shorthand (owner/repo) dependencies. Mutually exclusive with --https.",
    ),
    click.option(
        "--https",
        "use_https",
        is_flag=True,
        default=False,
        help="Prefer HTTPS transport for shorthand (owner/repo) dependencies. Mutually exclusive with --ssh.",
    ),
    click.option(
        "--allow-protocol-fallback",
        "allow_protocol_fallback",
        is_flag=True,
        default=False,
        help="Restore the legacy permissive cross-protocol fallback chain (escape hatch for migrating users; also: APM_ALLOW_PROTOCOL_FALLBACK=1). Caveat: fallback reuses the same port across schemes; on servers that use different SSH and HTTPS ports, omit this flag and pin the dependency with an explicit ssh:// or https:// URL.",
    ),
    click.option(
        "--auth-first",
        "auth_first",
        is_flag=True,
        default=False,
        help="Skip the anonymous-first HTTPS attempt for github.com and use your resolved credentials immediately (also: APM_GITHUB_AUTH_FIRST=1, apm config set github-auth-first true). Escape hatch for TLS-inspecting proxies the isolated anonymous attempt cannot pass. Trade-off: forwards credentials on the first attempt.",
    ),
)

_MCP_OPTIONS = (
    click.option(
        "--mcp",
        "mcp_name",
        default=None,
        metavar="NAME",
        help=(
            "Add an MCP server entry to apm.yml. Use with --transport, --url, --env, "
            "--header, --mcp-version, or a stdio command after `--`. Resolves active "
            "targets as --runtime/--target > apm.yml targets: > apm config set target ... > auto-detect "
            "(only when no higher-priority selection exists); writes only for active targets."
        ),
    ),
    click.option(
        "--transport",
        type=click.Choice(["stdio", "http", "sse", "streamable-http"]),
        default=None,
        help="MCP transport (stdio, http, sse, streamable-http). Inferred from --url or post-- command when omitted (requires --mcp).",
    ),
    click.option(
        "--url",
        "url",
        default=None,
        help="MCP server URL for http/sse/streamable-http transports (requires --mcp).",
    ),
    click.option(
        "--env",
        "env_pairs",
        multiple=True,
        metavar="KEY=VALUE",
        help="Environment variable for stdio MCP, repeatable (requires --mcp).",
    ),
    click.option(
        "--header",
        "header_pairs",
        multiple=True,
        metavar="KEY=VALUE",
        help="HTTP header for remote MCP, repeatable (requires --mcp and --url).",
    ),
    click.option(
        "--mcp-version",
        "mcp_version",
        default=None,
        help="Pin MCP registry entry to a specific version (requires --mcp).",
    ),
    click.option(
        "--registry",
        "registry_url",
        default=None,
        metavar="URL",
        help=(
            "MCP registry URL (http:// or https://) for resolving --mcp NAME. "
            "Precedence: this flag, MCP_REGISTRY_URL, apm config, then the public "
            "default. Captured in apm.yml on the entry's "
            "'registry:' field for auditability. Not valid with --url "
            "or a stdio command (self-defined entries)."
        ),
    ),
)


def _apply(options: tuple[Callable[[Any], Any], ...], func: Any) -> Any:
    # Click lists a command's options in decorator order; applying the group
    # bottom-up keeps that order.
    for option in reversed(options):
        func = option(func)
    return func


def transport_options(func: Any) -> Any:
    """``--ssh``, ``--https``, ``--allow-protocol-fallback`` and ``--auth-first``."""
    return _apply(_TRANSPORT_OPTIONS, func)


def mcp_options(func: Any) -> Any:
    """``--mcp`` and the entry flags it takes (``--transport`` ... ``--registry``)."""
    return _apply(_MCP_OPTIONS, func)
