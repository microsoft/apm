"""Onboarding presentation at the CommandLogger boundary."""

from __future__ import annotations

import json
import sys
from typing import Any

from apm_cli.core.command_logger import CommandLogger
from apm_cli.core.json_envelope import local_path_field
from apm_cli.utils.json_output import with_schema_version
from apm_cli.utils.yaml_io import yaml_to_str


def _local(value: Any) -> Any:
    """*value* in the one printed form when it is an absolute local path, else as is."""
    return local_path_field(value, mode="text") if isinstance(value, str) else value


def _entry(entry: Any) -> Any:
    """A dependency entry with its local paths in the one printed form: a package path,
    or an MCP server's command, cwd and path-like args (other args as written)."""
    if not isinstance(entry, dict):
        return entry
    shown = {key: _local(entry[key]) for key in ("path", "command", "cwd") if key in entry}
    if isinstance(entry.get("args"), list):
        shown["args"] = [_local(arg) for arg in entry["args"]]
    return {**entry, **shown}


def _market(entry: Any) -> Any:
    """A marketplace entry whose source (a git URL or a local repository) is printed safely."""
    if not isinstance(entry, dict) or "source" not in entry:
        return entry
    return {**entry, "source": _local(entry["source"])}


def _finding(finding: dict[str, Any]) -> dict[str, Any]:
    shown = {
        **finding,
        "path": local_path_field(finding["path"], mode="text"),
        "dependency": _entry(finding.get("dependency")),
    }
    market = finding.get("marketplace")
    if isinstance(market, dict) and "name" in market and "source" in market:
        shown["marketplace"] = _market(market)
        shown["source"] = f"{market['name']} ({_local(market['source'])})"
    return shown


def _shown(report: dict[str, Any]) -> dict[str, Any]:
    """The report as printed: every local path through ``local_path_field``, so CI
    logs never name the home folder or its parents (outside CI, paths as written).
    That covers the adopted harness fields too: an MCP server's command, cwd and
    path-like args, and a marketplace's source (#6787)."""
    return {
        **report,
        "root": local_path_field(report["root"], mode="text"),
        "manifest": local_path_field(report.get("manifest"), mode="text"),
        "findings": [_finding(finding) for finding in report["findings"]],
        "additions": [_entry(entry) for entry in report["additions"]],
        "mcp_additions": [_entry(entry) for entry in report.get("mcp_additions") or ()],
        "marketplace_additions": [
            _market(entry) for entry in report.get("marketplace_additions") or ()
        ],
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
        for entry in report.get("mcp_additions") or ():
            self.info(f"apm.yml dependencies.mcp: {entry['name']}")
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
