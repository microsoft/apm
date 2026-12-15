"""Apply an approved manifest delta, never source or deployment content."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from apm_cli.deps.lockfile_write_authority import LockfileWriter, lockfile_writer
from apm_cli.install.locking import lifecycle_operation

from .discovery import discover
from .manifest_edit import read_manifest, write_manifest


def apply_report(report: dict[str, Any]) -> dict[str, Any]:
    """Revalidate the consented plan under the normal lifecycle lock."""
    if any(item["status"] == "unsafe" for item in report["findings"]):
        raise ValueError(
            "Unsafe paths or install identity collisions found. Repair them and rediscover."
        )
    if not report["additions"]:
        return report
    root = Path(report["root"])
    manifest = Path(report["manifest"])
    with lifecycle_operation():
        data, _, original = read_manifest(manifest, root)
        current = discover(root, manifest, user_scope=report["scope"] == "global")
        if current != report:
            raise ValueError(
                "Discovery changed since the preview. Review the new report and retry."
            )
        current["applied"] = write_manifest(manifest, root, data, current["additions"], original)
    return current


@lockfile_writer(LockfileWriter.INIT)
def pin_applied(report: dict[str, Any]) -> None:
    """Pin the skills a consented project apply recorded, in place (#6550).

    Each recorded local entry gets the lock row a later ``apm install`` would
    write, through the install integrate owner for its own harness only.
    Nothing is resolved, fetched, copied or deployed, and no other declared
    dependency is read. User scope is not pinned in this slice.
    """
    if report["scope"] != "project" or not report.get("applied"):
        return
    from apm_cli.install.in_place_pin import pin_local_packages_in_place

    with lifecycle_operation():
        pin_local_packages_in_place(Path(report["root"]), report["additions"])
