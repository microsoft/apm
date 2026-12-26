"""Architecture rule install-deployment-policy-mcp-registry-evidence, clause by clause (#7668)."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.architecture_linter.runner import run_selected_rules

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-DOC-policy-mcp-registry-allow"),
]

_ROOT = Path(__file__).resolve().parents[3]
_RULE_ID = "install-deployment-policy-mcp-registry-evidence"


def _messages(path: str, old: str, new: str) -> list[str]:
    source = (_ROOT / path).read_text(encoding="utf-8")
    assert source.count(old) == 1
    report = run_selected_rules(
        _ROOT, {_RULE_ID}, source_overrides={path: source.replace(old, new, 1)}
    )
    assert report.failures == ()
    return [v.message for v in report.violations if v.rule_id == _RULE_ID and v.path == path]


def test_the_registry_evidence_owner_boundary_is_clean() -> None:
    report = run_selected_rules(_ROOT, {_RULE_ID})
    assert report.failures == ()
    assert report.violations == ()


def test_an_install_path_that_skips_the_owner_fails_the_routing_clause_alone() -> None:
    """The single-server install records no registry evidence of its own."""
    messages = _messages(
        "src/apm_cli/install/mcp/entry_integration.py",
        "new_registries = registries_by_server([dep])",
        "new_registries = {}",
    )
    assert len(messages) == 1
    assert messages[0].startswith("integrate_mcp_entry must route MCP registry evidence")


def test_the_check_run_outside_the_composition_fails_the_check_clause_alone() -> None:
    """A second caller of the registry check would judge without audit's evidence."""
    messages = _messages(
        "src/apm_cli/install/frozen_mcp_drift.py",
        "    reasons = []\n",
        "    reasons = []\n    check_mcp_registry_allow([], None)\n",
    )
    assert messages == ["Only mcp_policy_checks runs check_mcp_registry_allow"]
