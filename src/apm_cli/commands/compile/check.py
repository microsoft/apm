"""``apm compile --check``: fail when the APM-owned AGENTS.md content is stale (#6981)."""

from __future__ import annotations

from pathlib import Path


def refused_with_check(flags: dict[str, object]) -> str | None:
    """The usage error for ``--check`` beside a flag that changes what compile writes.

    ``--check`` judges the team's project-root compile, exactly what a plain
    ``apm compile`` in this directory writes, so every flag that selects other
    outputs (another root, scope or target, a preview, a watch or a cleanup) is
    refused rather than silently ignored.
    """
    given = [name for name, value in flags.items() if value]
    if not given:
        return None
    return (
        f"Cannot use --check together with {', '.join(given)}: --check judges the team's "
        "project-root AGENTS.md exactly as a plain compile writes it in this directory"
    )


def _warn_unparsed(logger, project_root: Path) -> None:
    """Name each project file the check could not parse (#7748)."""
    from ...compilation import CompilationConfig
    from ...primitives.discovery import describe_parse_failures, discover_primitives

    exclude = CompilationConfig.from_apm_yml(project_root).exclude
    primitives = discover_primitives(
        str(project_root), exclude_patterns=exclude, report_failures=False
    )
    for line in describe_parse_failures(primitives, project_root):
        logger.warning(line)


def run_check(logger, project_root: Path) -> int:
    """Print ``apm audit --ci``'s ``agents-md-current`` verdict; 1 when stale. Writes nothing."""
    from ...compilation.agents_md_check import agents_md_check
    from ...integration.targets import resolve_audit_targets
    from ...primitives.discovery import UnreadNotices

    _warn_unparsed(logger, project_root)
    check = agents_md_check(project_root, resolve_audit_targets(project_root))
    if check is None:
        logger.success("No team target reads AGENTS.md; nothing to check", symbol="check")
        return 0
    UnreadNotices(logger).name_all(project_root)  # the check compiled them (#7574)
    if check.passed:
        logger.success(check.message, symbol="check")
        return 0
    for line in check.details:
        logger.error(line)
    logger.progress(check.message)
    return 1
