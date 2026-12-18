"""``apm compile --check``: fail when the APM-owned AGENTS.md content is stale (#6981)."""

from __future__ import annotations

from pathlib import Path


def run_check(logger, project_root: Path) -> int:
    """Print ``apm audit --ci``'s ``agents-md-current`` verdict; 1 when stale. Writes nothing."""
    from ...compilation.agents_md_check import agents_md_check
    from ...integration.targets import resolve_audit_targets

    check = agents_md_check(project_root, resolve_audit_targets(project_root))
    if check is None:
        logger.success("No team target reads AGENTS.md; nothing to check", symbol="check")
        return 0
    if check.passed:
        logger.success(check.message, symbol="check")
        return 0
    for line in check.details:
        logger.error(line)
    logger.progress(check.message)
    return 1
