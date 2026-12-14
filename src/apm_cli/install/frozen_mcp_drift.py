"""Frozen-install MCP drift reasons.

Turns a selected :class:`~apm_cli.integration.mcp_config_view.CurrentMcpConfigView`
and the committed lockfile into the reasons a ``--frozen`` install reports.
Consumed by :class:`~apm_cli.install.service.InstallService`.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.integration.mcp_config_view import CurrentMcpConfigView, McpConfigDiff


def frozen_mcp_drift_reasons(
    current: CurrentMcpConfigView,
    lockfile: LockFile,
    diff: McpConfigDiff,
    pending: frozenset[str],
    package: Any = None,
) -> list[str]:
    """Name every way *current* (whose config *diff* InstallService computed) differs from *lockfile*.

    A claim the manifest no longer selects and whose entry is still there is
    refused first, with audit's kept-mcp-entries verdict (#4864 I3); its server
    then gets no other reason.
    """
    claims = _claims(current, lockfile, package)
    kept = claims.kept_names if claims is not None else set()
    masked = (
        claims.deselection_only(lockfile.mcp_configs or {}, current.configs) if claims else set()
    )
    reasons = [f"  - {problem.package_key}: {problem.message}" for problem in current.problems]
    consent = current.consent_problems(lockfile)
    for name, message in consent.items():
        reasons.append(f"  - MCP server {name!r} is {message}")
    for name in sorted(set(diff.changed) - masked):
        reasons.append(f"  - MCP server {name!r} config differs from apm.lock.yaml")
    for name in sorted(diff.source_only):
        reasons.append(f"  - MCP server {name!r} is missing from apm.lock.yaml")
    for name in sorted(diff.lock_only - pending - set(consent) - kept):
        evidence = current.omissions.get(name)
        reason = evidence.get("reason") if isinstance(evidence, Mapping) else None
        if reason is not None:
            # Still declared: the gate left it out this run (#3957).
            reasons.append(f"  - MCP server {name!r} is now left out ({reason})")
        else:
            reasons.append(f"  - MCP server {name!r} is no longer declared in apm.yml")
    reasons.extend(f"  - MCP server {note}" for note in (claims.notes() if claims else ()))
    if set(current.configs) | pending | kept != set(lockfile.mcp_servers) and not reasons:
        reasons.append("  - MCP server names in apm.lock.yaml are out of sync with apm.yml")
    return reasons


def _claims(current: Any, lockfile: Any, package: Any) -> Any:
    """The claim verdict at audit's root and scope; raises the kept refusal before any write."""
    from apm_cli.install.mcp.kept_verdict import (
        claim_verdict,
        frozen_kept_refusal,
        undecided_servers,
    )
    from apm_cli.policy.ci_checks import resolve_audit_scope

    root = getattr(package, "package_path", None)
    if root is None or not lockfile.mcp_target_servers:
        return None
    deploy_root, user_scope, _targets = resolve_audit_scope(_lock_workspace(Path(root)), lockfile)
    claims = claim_verdict(
        lockfile,
        manifest_selected(current.configs, package, user_scope=user_scope),
        project_root=deploy_root,
        user_scope=user_scope,
        undecided=undecided_servers(current, lockfile),
    )
    if (refusal := frozen_kept_refusal(claims, user_scope=user_scope)) is not None:
        raise refusal
    return claims


def _lock_workspace(root: Path) -> Path:
    """Where the lockfile and native configs live: ``install --root DEST`` reads sources
    at *root* but deploys under DEST, its working directory (#4864)."""
    from apm_cli.core.scope import InstallScope, get_lockfile_dir, get_source_root_override

    override = get_source_root_override()
    if override is not None and root.resolve() == override:
        return get_lockfile_dir(InstallScope.PROJECT)
    return root


def manifest_selected(declared: Mapping[str, Any], package: Any, *, user_scope: bool) -> dict:
    """*declared* with each server's runtimes narrowed to the manifest's top-level ``targets:``.

    A runtime the manifest no longer selects deploys nothing, so a claim on it is
    judged like a per-server ``targets:`` drop, and a shared-file peer exempts a
    claim only while it stays selected (#4864).
    """
    from apm_cli.install.mcp.integration import _declared_manifest_runtimes

    runtimes = _declared_manifest_runtimes(package, user_scope=user_scope) if package else None
    if runtimes is None:
        return dict(declared)
    narrowed: dict = {}
    for name, spec in declared.items():
        if isinstance(spec, Mapping):
            own = spec.get("targets")  # architecture-authority-exempt: dependency-target-subset
            allowed = runtimes & set(own) if isinstance(own, list) else runtimes
            spec = {**spec, "targets": sorted(allowed)}
        narrowed[name] = spec
    return narrowed


def frozen_drift_headline(
    reasons: list[str], default: str = "--frozen: apm.lock.yaml is out of sync with apm.yml."
) -> str:
    """The ``--frozen`` headline: a policy refusal leads when org policy caused the drift."""
    from apm_cli.integration.mcp_config_view import POLICY_WITHHELD

    if any(POLICY_WITHHELD in reason for reason in reasons):
        return "--frozen: org MCP policy refuses server(s) that apm.lock.yaml admitted."
    return default
