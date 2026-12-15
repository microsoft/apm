"""Apply an approved manifest delta, never source or deployment content."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from apm_cli.deps.lockfile_write_authority import LockfileWriter, lockfile_writer
from apm_cli.install.locking import lifecycle_operation

from .discovery import discover
from .manifest_edit import local_directory, read_manifest, write_manifest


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

    Each recorded local entry gets a lock row through the lockfile owner's
    constructor and save path, with ``content_hash`` over the source where it
    lives. Nothing is resolved, fetched, copied or deployed, and no other
    declared dependency is read. User scope is not pinned in this slice.
    """
    if report["scope"] != "project" or not report.get("applied"):
        return
    from apm_cli.deps.lockfile import LockedDependency, LockFile, get_lockfile_path
    from apm_cli.models.dependency import DependencyReference
    from apm_cli.utils.content_hash import compute_package_hash

    root = Path(report["root"])
    lock_path = get_lockfile_path(root)
    with lifecycle_operation():
        existing = LockFile.read(lock_path)
        lock = LockFile.read(lock_path) or LockFile()
        for entry in report["additions"]:
            reference = DependencyReference.parse_from_dict(dict(entry))
            locked = LockedDependency.from_dependency_ref(
                reference, resolved_commit=None, depth=1, resolved_by=None
            )
            locked.content_hash = compute_package_hash(
                local_directory(reference, root), framed=lock.framed_content_hashes
            )
            lock.add_dependency(locked)
        lock.save(lock_path, existing_lockfile=existing)
