"""Architecture rule install-deployment-policy-mcp-pin-roots, clause by clause (#5542)."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.architecture_linter.runner import run_selected_rules

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-DOC-policy-mcp-require-pinned-version"),
]

_ROOT = Path(__file__).resolve().parents[3]
_RULE_ID = "install-deployment-policy-mcp-pin-roots"


def _messages(path: str, old: str, new: str) -> list[str]:
    source = (_ROOT / path).read_text(encoding="utf-8")
    assert source.count(old) == 1
    report = run_selected_rules(
        _ROOT, {_RULE_ID}, source_overrides={path: source.replace(old, new, 1)}
    )
    assert report.failures == ()
    return [v.message for v in report.violations if v.rule_id == _RULE_ID and v.path == path]


def test_the_pin_root_owner_boundary_is_clean() -> None:
    report = run_selected_rules(_ROOT, {_RULE_ID})
    assert report.failures == ()
    assert report.violations == ()


def test_a_gate_that_skips_the_owner_fails_the_routing_clause_alone() -> None:
    """The MCP-only gate passes its merged view without the owner's root declarations."""
    messages = _messages(
        "src/apm_cli/install/fast_output.py",
        "mcp_policy_subjects(list(prepared.dependencies), manifest),",
        "list(prepared.dependencies),",
    )
    assert len(messages) == 1
    assert messages[0].startswith("check_merged_mcp must route the MCP pin roots through")


def test_subjects_built_outside_the_owner_fail_the_construction_clause_alone() -> None:
    """The commit gate keeps its owner route but builds the narrowed subjects itself."""
    messages = _messages(
        "src/apm_cli/install/commit_gate.py",
        "mcp_deps=mcp_deps.narrowed(subjects),",
        "mcp_deps=McpPolicySubjects(subjects, roots),",
    )
    assert len(messages) == 1
    assert messages[0].startswith("Only src/apm_cli/policy/mcp_version_pinning.py constructs")
