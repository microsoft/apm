"""Apply an approved manifest delta, never source or deployment content."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from apm_cli.deps.lockfile_write_authority import LockfileWriter, lockfile_writer
from apm_cli.install.locking import lifecycle_operation

from .discovery import discover
from .lock_pin import pin_in_place
from .manifest_edit import read_manifest, write_manifest


def _record(report: dict[str, Any], root: Path, manifest: Path) -> dict[str, Any]:
    """Pin the consented skills in place at project scope, then declare the additions."""
    data, _, original = read_manifest(manifest, root)
    current = discover(root, manifest, user_scope=report["scope"] == "global")
    if current != report:
        raise ValueError("Discovery changed since the preview. Review the new report and retry.")
    if current["additions"] and current["scope"] == "project":
        # The pin commits first (see pin_in_place), so an interrupted apply converges.
        pin_in_place(manifest.parent, root, current["additions"], data)
    current["applied"] = write_manifest(
        manifest,
        root,
        data,
        current["additions"],
        original,
        mcp=current["mcp_additions"],
        marketplaces=current["marketplace_additions"],
    )
    return current


def apply_report(report: dict[str, Any]) -> dict[str, Any]:
    """Revalidate the consented plan under the normal lifecycle lock."""
    if any(item["status"] == "unsafe" for item in report["findings"]):
        raise ValueError(
            "Unsafe paths or install identity collisions found. Repair them and rediscover."
        )
    if not (report["additions"] or report["mcp_additions"] or report["marketplace_additions"]):
        return report
    root = Path(report["root"])
    manifest = Path(report["manifest"])
    with lifecycle_operation():
        # The lockfile commits when the INIT writer scope ends, inside the lifecycle lock.
        return lockfile_writer(LockfileWriter.INIT)(_record)(report, root, manifest)
