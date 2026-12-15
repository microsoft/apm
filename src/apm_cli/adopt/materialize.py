"""Apply an approved manifest delta, never source or deployment content."""

from __future__ import annotations

from pathlib import Path
from typing import Any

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


def pin_applied(report: dict[str, Any], *, verbose: bool = False) -> None:
    """Pin the skills a consented project apply recorded, in place, deploying nothing.

    Runs the lock pipeline over exactly the recorded entries, so each gets a
    ``local_path`` lock entry and no other declared dependency is fetched,
    resolved or deployed (#6550). User scope is not pinned in this slice.
    """
    if report["scope"] != "project" or not report.get("applied"):
        return
    from apm_cli.cache.paths import read_only_caches
    from apm_cli.commands.install import _install_apm_dependencies
    from apm_cli.core.command_logger import InstallLogger
    from apm_cli.core.scope import InstallScope
    from apm_cli.install.summary import exit_unless_install_result_allows_success
    from apm_cli.models.apm_package import APMPackage

    logger = InstallLogger(verbose=verbose)
    package = APMPackage.from_apm_yml(Path(report["manifest"]))
    # Local entries need no download, so no cache is created or refreshed.
    with read_only_caches():
        result = _install_apm_dependencies(
            package,
            verbose=verbose,
            only_packages=[str(entry["path"]) for entry in report["additions"]],
            scope=InstallScope.PROJECT,
            logger=logger,
            lockfile_only=True,
        )
    exit_unless_install_result_allows_success(logger=logger, result=result)
