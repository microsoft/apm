"""contracts-tests-edit-seam-writers catches each way a writer slips its edit seam.

The owner-rule mutation matrix holds one case per guard (the TEAM_SET_WRITE drop);
these are the rule's other mutations, judged by the same oracle: the rule reports a
Violation on the mutated registry and nothing on the restored one.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.architecture_linter.runner import run_selected_rules

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-LAW-transaction.failed_command_keeps_concurrent_user_edit"),
]

ROOT = Path(__file__).resolve().parents[2]
RULE = "contracts-tests-edit-seam-writers"
REGISTRY = "tests/lifecycle/crash/edit_points.py"
_MUTATIONS = {
    # A writer is excused as a gap without naming why.
    "blank-gap-reason": (
        '    "apm_cli.adopt.materialize:_record": "apm adopt has no edit scenario yet",\n',
        '    "apm_cli.adopt.materialize:_record": "",\n',
    ),
    # A writer through the transaction route journal_manifest_write loses its seam.
    "journal-route-seam-dropped": (
        '    "apm_cli.deps.revision_pins:apply_revision_pin_updates": DEFERRED_COMMIT,\n',
        "",
    ),
}


def _blamed(source: str) -> list[str]:
    report = run_selected_rules(ROOT, (RULE,), source_overrides={REGISTRY: source})
    broken = [f.stage for f in report.failures if f.stage.endswith(f":{REGISTRY}")]
    assert not broken, broken
    return [item.message for item in report.violations if item.rule_id == RULE]


@pytest.mark.parametrize("mutation", sorted(_MUTATIONS))
def test_the_rule_fails_the_mutation_and_passes_the_restored_registry(mutation: str) -> None:
    old, new = _MUTATIONS[mutation]
    original = (ROOT / REGISTRY).read_text(encoding="utf-8")
    assert original.count(old) == 1, mutation

    mutated = _blamed(original.replace(old, new))
    restored = _blamed(original)

    assert mutated, f"{RULE} stayed silent on {mutation}"
    assert restored == [], restored
