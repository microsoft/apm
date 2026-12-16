"""Onboarding presentation at the CommandLogger boundary."""

from __future__ import annotations

import json
import sys
from typing import Any

from apm_cli.core.command_logger import CommandLogger
from apm_cli.utils.json_output import with_schema_version
from apm_cli.utils.yaml_io import yaml_to_str


class DiscoveryLogger(CommandLogger):
    """Render inventory without exposing file contents or native secrets."""

    def report(self, report: dict[str, Any], fmt: str) -> None:
        """Render one complete report; machine stdout contains only data."""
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
            subject = (
                f"{finding['kind']} {finding['name']} ({finding['path']})"
                if finding.get("kind") in ("plugin", "mcp")
                else finding["path"]
            )
            self.info(f"{finding['status']}: {subject} -- {finding['reason']}")
        for entry in report["additions"]:
            shown = (
                f"{entry['name']}@{entry['marketplace']}"
                if "marketplace" in entry
                else f"path: {entry['path']}"
            )
            self.info(f"apm.yml dependencies.apm: {shown}")
        for finding in report["findings"]:
            if finding.get("also_deploys"):
                self.info(
                    f"plugin {finding['name']}@{finding['marketplace']['name']}: "
                    f"apm install --global also deploys it to {', '.join(finding['also_deploys'])}"
                    f" (it was found enabled for {finding['harness']})"
                )
        from apm_cli.models.dependency.mcp import MCPDependency

        for entry in report.get("mcp_additions") or ():
            targets = MCPDependency.from_dict(entry).targets
            scoped = f" (targets: {', '.join(targets)})" if targets else ""
            self.info(f"apm.yml dependencies.mcp: {entry['name']}{scoped}")
        for entry in report.get("marketplace_additions") or ():
            self.info(f"apm.yml marketplaces: {entry['name']} ({entry['source']})")
        if report["applied"]:
            install = "apm install --global" if report["scope"] == "global" else "apm install"
            self.success(f"Updated consumer apm.yml. Run '{install}' separately.")
        elif (
            report["additions"]
            or report.get("mcp_additions")
            or report.get("marketplace_additions")
        ):
            self.info(
                "Read-only preview. Use --apply to add these dependencies after confirmation."
            )
        else:
            self.info("No missing supported package dependencies; no manifest changes.")
