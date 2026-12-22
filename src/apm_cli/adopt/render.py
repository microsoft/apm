"""Onboarding presentation at the CommandLogger boundary."""

from __future__ import annotations

import json
import sys
from typing import Any

from apm_cli.core.command_logger import CommandLogger
from apm_cli.core.json_envelope import local_path_field
from apm_cli.utils.json_output import with_schema_version
from apm_cli.utils.yaml_io import yaml_to_str


def _entry(entry: Any) -> Any:
    """A dependency entry with its local path in the one printed form."""
    if not isinstance(entry, dict) or "path" not in entry:
        return entry
    return {**entry, "path": local_path_field(entry["path"], mode="text")}


def _shown(report: dict[str, Any]) -> dict[str, Any]:
    """The report as printed: every local path through ``local_path_field``, so CI
    logs never name the home folder or its parents (outside CI, paths as written)."""
    return {
        **report,
        "root": local_path_field(report["root"], mode="text"),
        "manifest": local_path_field(report.get("manifest"), mode="text"),
        "findings": [
            {
                **finding,
                "path": local_path_field(finding["path"], mode="text"),
                "dependency": _entry(finding.get("dependency")),
            }
            for finding in report["findings"]
        ],
        "additions": [_entry(entry) for entry in report["additions"]],
    }


class DiscoveryLogger(CommandLogger):
    """Render inventory without exposing file contents, native secrets or, in CI,
    local paths (the report itself keeps them for apply)."""

    def report(self, report: dict[str, Any], fmt: str) -> None:
        """Render one complete report; machine stdout contains only data."""
        report = _shown(report)
        if fmt != "text":
            content = (
                json.dumps(with_schema_version(report), indent=2) + "\n"
                if fmt == "json"
                else yaml_to_str(report)
            )
            sys.stdout.write(content)
            return
        self.info(f"Discovery ({report['scope']}): {report['root']}")
        for finding in report["findings"]:
            self.info(f"{finding['status']}: {finding['path']} -- {finding['reason']}")
        for entry in report["additions"]:
            self.info(f"apm.yml dependencies.apm: path: {entry['path']}")
        if report["applied"]:
            install = "apm install --global" if report["scope"] == "global" else "apm install"
            self.success(f"Updated consumer apm.yml. Run '{install}' separately.")
        elif report["additions"]:
            self.info(
                "Read-only preview. Use --apply to add these dependencies after confirmation."
            )
        else:
            self.info("No missing supported package dependencies; no manifest changes.")
