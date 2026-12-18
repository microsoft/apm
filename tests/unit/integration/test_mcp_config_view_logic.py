"""Tests for the canonical current MCP configuration view (pure logic cases)."""

from __future__ import annotations

import pytest

from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
from apm_cli.deps.lockfile import LockFile
from apm_cli.integration.mcp_config_view import (
    CurrentMcpConfigView,
    McpConfigDiff,
    bundle_mcp_owners,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-mcp-declaration-scope")]


def test_symmetric_diff_reports_changed_source_only_and_lock_only() -> None:
    """Diff partitions changed and one-sided server names."""
    diff = McpConfigDiff.between(
        {
            "changed": {"name": "changed", "command": "new"},
            "source-only": {"name": "source-only"},
            "same": {"name": "same"},
        },
        {
            "changed": {"name": "changed", "command": "old"},
            "lock-only": {"name": "lock-only"},
            "same": {"name": "same"},
        },
    )

    assert diff.changed == frozenset({"changed"})
    assert diff.source_only == frozenset({"source-only"})
    assert diff.lock_only == frozenset({"lock-only"})
    assert not diff.is_empty
    assert McpConfigDiff.between({}, {}).is_empty


def test_provenance_never_exempts_lock_only_name() -> None:
    """Historical provenance cannot prove a current declaration exists."""
    view = CurrentMcpConfigView(
        dependencies=(),
        configs={},
        provenance={"removed": "old-package"},
        problems=(),
    )

    diff = view.diff({"removed": {"name": "removed"}})

    assert diff.lock_only == frozenset({"removed"})


def test_bundle_mcp_owners_names_only_owners_with_a_deployed_receipt() -> None:
    """A bundle owner holds MCP only through a receipted server, never a bare claim (#6826)."""
    lockfile = LockFile()
    DeploymentLedgerCodec.replace_mcp_target_servers(
        lockfile,
        {"copilot": ["kept", "claim-only"]},
        native_hashes={"copilot": {"kept": "sha256:" + "a" * 64}},
    )
    lockfile.mcp_configs = {"kept": {}, "claim-only": {}, "pkg-server": {}}
    lockfile.mcp_config_provenance = {
        "kept": "bundle:pkg",
        "claim-only": "bundle:claim",
        "pkg-server": "some-package",
    }

    assert bundle_mcp_owners(lockfile) == frozenset({"pkg"})
    assert bundle_mcp_owners(None) == frozenset()
