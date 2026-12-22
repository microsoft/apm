"""The install flags a local bundle install refuses: one owner for every bundle route."""

from __future__ import annotations

from collections.abc import Mapping

import click


def local_bundle_rejected_flags(params: Mapping[str, object]) -> dict[str, object]:
    """The resolver-only flags of ``apm install`` set in *params*, in CLI declaration
    order (M-cli-3); a local bundle install accepts none of them."""
    return {
        "--update": params.get("update"),
        "--only": params.get("only"),
        "--runtime": params.get("runtime"),
        "--exclude": params.get("exclude"),
        "--dev": params.get("dev"),
        "--ssh": params.get("use_ssh"),
        "--https": params.get("use_https"),
        "--allow-protocol-fallback": params.get("allow_protocol_fallback"),
        "--auth-first": params.get("auth_first"),
        "--mcp": params.get("mcp_name"),
        "--registry": params.get("registry_url"),
        "--skill": bool(params.get("skill_names")),
        "--parallel-downloads": params.get("parallel_downloads", 4) != 4,
        "--allow-insecure": params.get("allow_insecure"),
        "--allow-insecure-host": bool(params.get("allow_insecure_hosts")),
    }


def refuse_rejected_bundle_flags(bundle_arg: str, rejected_flags: Mapping[str, object]) -> None:
    """Refuse a local bundle install given any rejected flag, as one consolidated error,
    before any route is chosen or anything is written (dry run included)."""
    bad = [name for name, value in rejected_flags.items() if value]
    if bad:
        raise click.UsageError(
            "The following flag(s) are not valid with a local bundle install "
            f"({bundle_arg}): {', '.join(bad)}.\n"
            "Local-bundle install is an imperative deploy and does not "
            "interact with the dependency resolver or registry machinery; "
            "bundle .mcp.json metadata is handled separately."
        )


def refuse_bundle_flags_before_route(
    ctx: click.Context, bundle_info: object, bundle_arg: str
) -> None:
    """For a recognised bundle, refuse the rejected flags before any route is chosen, so
    every route and the dry run refuse alike (1.0.0); its extraction is cleaned on exit."""
    if bundle_info is None:
        return
    from ..bundle.local_bundle import clean_up_on_exit

    clean_up_on_exit(ctx, bundle_info)
    refuse_rejected_bundle_flags(bundle_arg, local_bundle_rejected_flags(ctx.params))
