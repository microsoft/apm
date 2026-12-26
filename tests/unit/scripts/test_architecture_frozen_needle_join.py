"""Contract for the frozen guard's newline-joined needle match (#7760).

``check_frozen`` joins source lines with a newline before searching for
its fragments, so a single-line needle whose text is split over two
source lines must not match: the joined text carries the newline in
the middle. Only the exact multi-line call the audit makes matches.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.architecture_linter.runner import run_selected_rules

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-OWN-frozen-install-mutation-eligibility"),
]

ROOT = Path(__file__).resolve().parents[3]
RULE_ID = "install-deployment-frozen-mutation-eligibility"
CI_CHECKS = "src/apm_cli/policy/ci_checks.py"


def _violations(overrides: dict[str, str] | None = None):
    report = run_selected_rules(ROOT, (RULE_ID,), source_overrides=overrides)
    assert report.failures == ()
    return [v for v in report.violations if v.rule_id == RULE_ID]


def test_single_line_needle_split_over_two_source_lines_does_not_match() -> None:
    source = (ROOT / CI_CHECKS).read_text(encoding="utf-8")
    needle = "= resolve_audit_scope(project_root, lock)"
    assert needle in source
    # Split the needle's text over two source lines, keeping the
    # override valid Python so only the needle match can fail.
    split = source.replace(needle, "= resolve_audit_scope(\n        project_root, lock)")
    assert split != source
    assert _violations({CI_CHECKS: split}) != []
