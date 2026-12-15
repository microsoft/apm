"""``apm audit --ci`` checks read from the MCP ownership owner (#4792)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .models import CheckResult


def obsolete_mcp_copy_checks(project_root: Path, lock: Any) -> tuple[CheckResult, ...]:
    """Name the obsolete JetBrains copies a migration keeps; fail where it refuses (#4792).

    Read from the lockfile's JetBrains claims, as install migrates them: JetBrains
    is an MCP-only runtime, not a recorded file target. Empty when there is no
    obsolete copy to report, so audit output is unchanged for every other project.
    """
    from ..install.mcp.removal_proof import obsolete_mcp_copy_findings

    notes, refusal = obsolete_mcp_copy_findings(lock, project_root=project_root)
    if refusal is None and not notes:
        return ()
    check = CheckResult(
        name="obsolete-mcp-copies",
        passed=refusal is None,
        message=refusal or f"{len(notes)} obsolete JetBrains MCP cop(ies) kept",
        notes=tuple(notes),
    )
    return (check,)
