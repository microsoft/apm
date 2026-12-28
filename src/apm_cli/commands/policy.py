"""APM policy command group.

Diagnostic surface for the policy enforcement layer.  ``apm policy status``
lets admins and developers verify discovery, cache freshness, inheritance
chain, and the count of effective rules without running a full install or
audit.

The command is **always exit 0** -- failure to fetch is reported in the
output (machine or rendered), never via process exit, so it remains safe
for CI / SIEM ingestion.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

import click

from apm_cli.utils.console import new_table
from apm_cli.utils.json_output import with_schema_version

from ..core.command_logger import CommandLogger
from ..policy._help_text import POLICY_SOURCE_FORMS_HELP
from ..policy.discovery import (
    MAX_STALE_TTL,
    PolicyFetchResult,
    _read_cache_entry,
    _redact_policy_ref,
    discover_policy_with_chain,
)
from ..policy.parser import policy_schema_pin
from ..policy.schema import ApmPolicy
from ..utils.console import (
    RICH_AVAILABLE,
    _get_console,
    _rich_error,
    _rich_panel,
)

# -- Helpers --------------------------------------------------------


def _strip_source_prefix(source: str) -> str:
    """Strip ``org:`` / ``url:`` / ``file:`` prefix from a source label."""
    for prefix in ("org:", "url:", "file:"):
        if source.startswith(prefix):
            return source[len(prefix) :]
    return source


def _format_age(seconds: int | None) -> str:
    """Render a cache age in a compact, human-friendly way."""
    if seconds is None or seconds < 0:
        return "n/a"
    if seconds < 60:
        return f"{seconds}s ago"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes}m ago"
    hours = minutes // 60
    if hours < 24:
        return f"{hours}h ago"
    days = hours // 24
    return f"{days}d ago"


def _count_rules(policy: ApmPolicy | None) -> dict[str, int]:
    """Count actionable rules across every top-level policy section.

    Returns a flat dict keyed by ``<section>_<axis>`` with integer values.
    Allow-lists report ``-1`` to distinguish "no opinion" (``None``) from
    "explicitly empty" (``0``); callers are expected to render the
    difference.
    """
    if policy is None:
        return {}

    def _allow_count(value: tuple | None) -> int:
        return -1 if value is None else len(value)

    target_enforce = (policy.compilation.target.enforce or "").strip()
    strategy_enforce = (policy.compilation.strategy.enforce or "").strip()
    return {
        "dependencies_deny": len(policy.dependencies.effective_deny),
        "dependencies_allow": _allow_count(policy.dependencies.allow),
        "dependencies_require": len(policy.dependencies.effective_require),
        "mcp_deny": len(policy.mcp.deny),
        "mcp_allow": _allow_count(policy.mcp.allow),
        "mcp_transports_allowed": _allow_count(policy.mcp.transport.allow),
        "compilation_targets_allowed": _allow_count(policy.compilation.target.allow),
        "compilation_target_enforced": int(bool(target_enforce)),
        "compilation_strategy_enforced": int(bool(strategy_enforce)),
        "manifest_required_fields": len(policy.manifest.required_fields),
        "unmanaged_files_directories": len(policy.unmanaged_files.directories or ()),
    }


def _pinned_allow_entries(policy: ApmPolicy | None) -> list[str]:
    """Return literal dependency allow entries carrying a full commit SHA."""
    if policy is None:
        return []
    return [
        entry
        for entry in (policy.dependencies.allow or ())
        if (
            entry.count("#") == 1
            and not any(char in entry.rsplit("#", 1)[0] for char in "*?[]")
            and re.fullmatch(r"[0-9a-fA-F]{40}", entry.rsplit("#", 1)[1])
        )
    ]


def _summarize_rules(counts: dict[str, int], policy: ApmPolicy | None = None) -> list[str]:
    """Render rule counts as a list of one-line human summaries.

    Skips axes that report ``-1`` (no opinion) or ``0``.  An axis with
    explicit empty allow-list (``0`` returned through a separate channel)
    is intentionally omitted from the human summary -- the JSON view keeps
    full fidelity.
    """
    labels = [
        ("dependencies_deny", "dependency denies"),
        ("dependencies_allow", "dependency allow patterns"),
        ("dependencies_require", "required dependencies"),
        ("mcp_deny", "mcp denies"),
        ("mcp_allow", "mcp allow patterns"),
        ("mcp_transports_allowed", "mcp transport restrictions"),
        ("compilation_targets_allowed", "compilation target restrictions"),
        ("compilation_target_enforced", "enforced compilation target"),
        ("compilation_strategy_enforced", "enforced compilation strategy"),
        ("manifest_required_fields", "required manifest fields"),
        ("unmanaged_files_directories", "unmanaged-file directories"),
    ]
    enforced_names: dict[str, str] = {}
    if policy is not None:
        target_enforce = (policy.compilation.target.enforce or "").strip()
        strategy_enforce = (policy.compilation.strategy.enforce or "").strip()
        if target_enforce:
            enforced_names["compilation_target_enforced"] = target_enforce
        if strategy_enforce:
            enforced_names["compilation_strategy_enforced"] = strategy_enforce
    summary: list[str] = []
    for key, label in labels:
        value = counts.get(key, -1)
        if value > 0:
            if key in enforced_names:
                summary.append(f"{label} ({enforced_names[key]})")
            else:
                summary.append(f"{value} {label}")
    return summary


def _resolve_chain_refs(result: PolicyFetchResult, project_root: Path) -> list[str]:
    """Best-effort lookup of the resolved ``extends`` chain for ``result``.

    For org / URL fetches the chain is persisted in cache meta.json by
    ``discover_policy_with_chain``; we read it back via the cache key.
    For file overrides (no cache) we fall back to the leaf's declared
    ``policy.extends`` value when present.
    """
    if result.policy is None:
        return []
    if result.chain_sources:
        # Composed GitLab ancestry (#2753): ordered, redacted, root first.
        return [_redact_policy_ref(ref) for ref in result.chain_sources[:-1]]

    # Try cache lookup first (org / URL paths populate chain_refs in meta).
    repo_ref = result.cache_ref or _strip_source_prefix(result.source)
    if repo_ref and not result.source.startswith("file:"):
        try:
            entry = _read_cache_entry(repo_ref, project_root, ttl=MAX_STALE_TTL)
            if entry is not None and entry.chain_refs:
                # Drop the leaf itself from the visible chain (a composed
                # GitLab ancestry entry is keyed apart from its leaf).
                leaf_refs = {
                    _redact_policy_ref(repo_ref),
                    _redact_policy_ref(_strip_source_prefix(result.source)),
                }
                tail = [
                    _redact_policy_ref(ref)
                    for ref in entry.chain_refs
                    if _redact_policy_ref(ref) not in leaf_refs
                ]
                if tail:
                    return tail
        except Exception:
            pass

    # Fallback: declared extends on the merged/leaf policy.
    if result.policy.extends:
        return [_redact_policy_ref(result.policy.extends)]
    return []


def _enforcement_label(result: PolicyFetchResult) -> str:
    """Map a fetch result to a stable enforcement label for the report."""
    if result.outcome == "disabled":
        return "off"
    if result.policy is None:
        return "n/a"
    enf = result.policy.enforcement or "warn"
    if enf not in ("block", "warn", "off"):
        return enf
    return enf


def _cache_age_label(result: PolicyFetchResult) -> str:
    """Render the cache-age column with stale / refresh-failure context."""
    if result.outcome == "disabled" or (result.policy is None and not result.cached):
        return "n/a"
    age = _format_age(result.cache_age_seconds)
    if result.cache_stale and result.fetch_error:
        return f"stale ({age}, refresh failed: {result.fetch_error})"
    if result.cache_stale:
        return f"stale ({age})"
    if result.cached:
        return age
    return "fresh fetch"


def _build_report(
    result: PolicyFetchResult,
    chain: list[str],
    counts: dict[str, int],
    *,
    scope: str = "project",
) -> dict[str, Any]:
    """Assemble the structured report consumed by both renderers."""
    source_label = _redact_policy_ref(result.source) if result.source else "n/a"
    if scope == "user" and not result.source:
        source_label = "none"

    report = {
        "scope": scope,
        "outcome": result.outcome or "unknown",
        "source": source_label,
        "enforcement": _enforcement_label(result),
        "cache_age_seconds": result.cache_age_seconds,
        "cache_age_human": _cache_age_label(result),
        "cache_stale": bool(result.cache_stale),
        "cached": bool(result.cached),
        "fetch_error": result.fetch_error,
        "error": result.error,
        "warnings": result.warnings,
        "discovery_hint": result.discovery_hint,
        "extends_chain": chain,
        "rule_counts": counts,
        "rule_summary": _summarize_rules(counts, result.policy),
    }
    pinned_entries = _pinned_allow_entries(result.policy)
    if pinned_entries:
        report["pinned_dependency_allow_entries"] = pinned_entries
        report["rule_summary"].append(
            "pinned dependency allow entries: " + ", ".join(pinned_entries)
        )
    pin = policy_schema_pin(result.policy)
    if pin is not None:
        # Only a pinned policy carries the key: unpinned reports stay as before (#6626).
        report["schema_pin"] = pin
    return report


# -- Renderers ------------------------------------------------------


def _render_json(report: dict[str, Any]) -> None:
    """Emit the report as a single JSON object on stdout."""
    click.echo(json.dumps(with_schema_version(report), indent=2, sort_keys=True))


def _render_table(report: dict[str, Any]) -> None:
    """Render the report as a Rich table (with a plain-text fallback)."""
    rows = [
        ("Scope", report["scope"]),
        ("Outcome", report["outcome"]),
        ("Source", report["source"]),
        ("Enforcement", report["enforcement"]),
        *([("Schema pin", report["schema_pin"])] if "schema_pin" in report else []),
        ("Cache age", report["cache_age_human"]),
        (
            "Layers",
            "; ".join(f"{row['layer']}: {row['source']} ({row['state']})" for row in layers)
            if (layers := report.get("layers"))
            else "none",
        ),
        (
            "Extends chain",
            ", ".join(report["extends_chain"]) if report["extends_chain"] else "none",
        ),
        (
            "Effective rules",
            "; ".join(report["rule_summary"]) if report["rule_summary"] else "none",
        ),
        (
            "Warnings",
            "; ".join(report["warnings"]) if report["warnings"] else "none",
        ),
    ]

    console = _get_console()
    if RICH_AVAILABLE and console is not None:
        try:
            table = new_table(
                title="APM Policy Status",
                show_header=True,
                header_style="bold cyan",
            )
            table.add_column("Field", style="bold white", no_wrap=True)
            table.add_column("Value", style="white")
            from rich.text import Text

            for field_name, value in rows:
                # A pin is one long URL: fold it rather than cut it to an ellipsis.
                cell = Text(value, overflow="fold") if field_name == "Schema pin" else value
                table.add_row(field_name, cell)
            console.print(table)
            if report.get("error"):
                _rich_panel(
                    f"Discovery error: {report['error']}",
                    title="Notice",
                    style="yellow",
                )
            if report.get("discovery_hint"):
                _rich_panel(report["discovery_hint"], title="Hint", style="cyan")
            return
        except Exception:
            pass

    # Plain-text fallback (still ASCII-only).
    click.echo("APM Policy Status")
    click.echo("-----------------")
    for field_name, value in rows:
        click.echo(f"  {field_name:15s}  {value}")
    if report.get("error"):
        click.echo(f"\nNotice: Discovery error: {report['error']}")
    if report.get("discovery_hint"):
        click.echo(f"\nHint: {report['discovery_hint']}")


# -- CLI surface ----------------------------------------------------


@click.group(help="Inspect and diagnose APM policy")
def policy():
    """APM policy diagnostics and (future) tooling."""
    pass


@policy.command(
    "status",
    help="Show the current policy posture (discovery, cache, rules)",
)
@click.option(
    "--policy-source",
    "policy_source",
    default=None,
    help=f"Override discovery. {POLICY_SOURCE_FORMS_HELP}",
)
@click.option(
    "--no-cache",
    "no_cache",
    is_flag=True,
    help="Force a fresh fetch (skip the policy cache).",
)
@click.option(
    "--json",
    "as_json",
    is_flag=True,
    help="Emit the report as JSON (alias of -o json).",
)
@click.option(
    "-o",
    "--output",
    "output_format",
    type=click.Choice(["table", "json"], case_sensitive=False),
    default="table",
    help="Output format (default: table).",
)
@click.option(
    "--check",
    "check",
    is_flag=True,
    help=(
        "Exit non-zero (1) when no usable policy is found. "
        "Use in CI to gate on policy resolvability; default exit is "
        "always 0 for human / SIEM use."
    ),
)
@click.option(
    "--global",
    "-g",
    "global_",
    is_flag=True,
    help="Show the user-scope (apm install -g) policy posture instead of the project's.",
)
def status(policy_source, no_cache, as_json, output_format, check, global_):
    """Render a diagnostic snapshot of the active APM policy.

    Default exit code is always 0 -- discovery failures are reported in
    the output, never via process exit code, so the command is safe for
    human and SIEM use. Pass ``--check`` to make the command exit 1 when
    no usable policy is resolved (anything other than ``outcome=found``),
    which is suitable for CI pre-checks.
    """
    from ..core.scope import manifest_root

    logger = CommandLogger("policy status")
    project_root = manifest_root(Path.cwd(), user_scope=global_)

    try:
        result = discover_policy_with_chain(
            project_root,
            policy_override=policy_source,
            no_cache=no_cache,
            policy_flag="--policy-source",
            **({"user_scope": True} if global_ else {}),  # names the -g layer
        )
    except Exception as e:
        # Diagnostic must never exit non-zero; surface the failure as a
        # synthetic ``cache_miss_fetch_fail`` report and continue.
        _rich_error(
            f"Unexpected error while resolving policy: {e}",
            symbol="error",
        )
        result = PolicyFetchResult(
            outcome="cache_miss_fetch_fail",
            error=str(e),
            fetch_error=str(e),
        )

    chain = _resolve_chain_refs(result, project_root)
    counts = _count_rules(result.policy)
    report = _build_report(result, chain, counts, scope="user" if global_ else "project")
    # Every composed layer, admin first (#3703 slice 3).
    report["layers"] = [
        {**row, "source": _redact_policy_ref(row["source"])} for row in result.layers or ()
    ]

    use_json = as_json or output_format.lower() == "json"
    try:
        if use_json:
            _render_json(report)
        else:
            _render_table(report)
    except Exception as e:
        _rich_error(f"Failed to render policy status: {e}", symbol="error")
        # Even render failure must not change exit code.
    finally:
        logger.render_summary()

    if check and report["outcome"] != "found":
        sys.exit(1)
    sys.exit(0)


@policy.command(
    "explain",
    help="Explain the effective executable-trust decision for an installed package",
)
@click.argument("package")
@click.option(
    "-g",
    "--global",
    "global_scope",
    is_flag=True,
    help="Explain a package installed at user scope (apm install -g).",
)
def explain(package, global_scope):
    """Explain the effective executable-trust decision for PACKAGE.

    Prints, per executable type the package declares, whether it is allowed,
    the deciding precedence layer (org / project / user), and any
    lower-authority layers that decision shadowed. This is the per-package
    companion to ``apm policy status`` (the policy-chain view) and the
    fleet-level executable-trust drift check in ``apm doctor``.

    Note: resolves packages installed in the current project, or at user
    scope (apm install -g) with -g.
    """
    from ..install.errors import PolicyViolationError
    from .approve import _report_policy_block, explain_decision

    logger = CommandLogger("policy explain")
    try:
        explain_decision(package, logger=logger, global_scope=global_scope)
    except PolicyViolationError as exc:
        _report_policy_block(exc)
        sys.exit(1)
    finally:
        logger.render_summary()
