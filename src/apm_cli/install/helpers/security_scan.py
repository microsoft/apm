"""Pre-deploy security scan that runs before any file is written to the project tree.

Wraps the :class:`~apm_cli.security.gate.SecurityGate` scanner used by the
install pipeline. The scan detects hidden characters (zero-width joiners,
bidirectional overrides, etc.) that could be used to smuggle malicious payloads
into prompts, skills, or agent definitions.
"""

from pathlib import Path

from apm_cli.install.deployable_source_plan import DeployableSourcePlan, _is_safe_source_path
from apm_cli.utils.diagnostics import DiagnosticCollector, printable_ascii_text

_ROOT_PRIMITIVE_FOLDERS = (
    ("instructions", ".instructions.md"),
    ("agents", ".agent.md"),
    ("context", ".context.md"),
    ("memory", ".memory.md"),
)


def _warn_unparsed_sources(
    source_plan: DeployableSourcePlan, diagnostics: DiagnosticCollector
) -> None:
    """Name each of the project's own primitives that could not be parsed (#7748).

    Reads the files the plan already lists. A kind no target deploys is not
    listed, so only its ``.apm`` folder is walked, under the plan's own path
    checks. A replayed package builds no root plan and does no work here.
    """
    from apm_cli.integration.base_integrator import BaseIntegrator
    from apm_cli.primitives.discovery import (
        _named_by_agent_classifier,
        describe_parse_failures,
    )
    from apm_cli.primitives.models import PrimitiveCollection
    from apm_cli.primitives.parser import parse_primitive_file

    root = source_plan.source_root
    failed = PrimitiveCollection()
    suffixes = tuple(suffix for _, suffix in _ROOT_PRIMITIVE_FOLDERS)
    paths = {root / relative for relative in source_plan.paths if relative.endswith(suffixes)}
    for folder, suffix in _ROOT_PRIMITIVE_FOLDERS:
        base = root / ".apm" / folder
        listed = f".apm/{folder}/"
        if any(p.startswith(listed) and p.endswith(suffix) for p in source_plan.paths):
            continue
        if not (_is_safe_source_path(base, root) and base.is_dir()):
            continue
        try:
            for parent, _, names in BaseIntegrator.walk_source_tree(base):
                found = (Path(parent) / name for name in names if name.endswith(suffix))
                # is_file: opening a FIFO would block install forever.
                paths.update(p for p in found if _is_safe_source_path(p, root) and p.is_file())
        except OSError as error:
            # A diagnostic scan never fails an install that would otherwise succeed.
            diagnostics.warn(printable_ascii_text(str(error)))
    for path in sorted(paths):
        try:
            parse_primitive_file(path, source="local")
        except Exception as error:
            # Install's agent classification already names an undecodable agent file.
            if not (
                isinstance(error.__cause__, UnicodeDecodeError)
                and _named_by_agent_classifier(path, str(root))
            ):
                failed.parse_failures[path] = error
    for line in describe_parse_failures(failed, root):
        diagnostics.warn(line)


def _pre_deploy_security_scan(
    source_plan: DeployableSourcePlan,
    diagnostics: DiagnosticCollector,
    package_name: str = "",
    force: bool = False,
    logger=None,
) -> bool:
    """Scan authorized deployable source files for hidden characters before deployment.

    Delegates to :class:`SecurityGate` for the scan->classify->decide pipeline.
    Inline CLI feedback (error/info lines) is kept here because it is
    install-specific formatting.

    Returns:
        True if deployment should proceed, False to block.
    """
    from apm_cli.security.gate import BLOCK_POLICY, SecurityGate

    if package_name == "_local":
        _warn_unparsed_sources(source_plan, diagnostics)
    verdict = source_plan.scan_security(policy=BLOCK_POLICY, force=force)
    if not verdict.has_findings:
        return True

    # Record into diagnostics (consistent messaging via gate)
    SecurityGate.report(verdict, diagnostics, package=package_name, force=force)

    if verdict.should_block:
        if logger:
            logger.error(
                "  Blocked: "
                f"{printable_ascii_text(package_name or 'package')} "
                "contains critical hidden character(s)"
            )
            affected_paths = sorted(verdict.findings_by_file)
            for path in affected_paths[:5]:
                logger.error_detail(f"  |-- {printable_ascii_text(path)}")
            if len(affected_paths) > 5:
                logger.error_detail(f"  |-- ... and {len(affected_paths) - 5} more file(s)")
            logger.error_detail(
                "  |-- Fix the reported file(s) in the package source, then reinstall"
            )
            logger.error_detail(
                "  |-- Use --force only after reviewing the reported findings "
                f"from {printable_ascii_text(str(source_plan.source_root))}"
            )
        return False

    return True
