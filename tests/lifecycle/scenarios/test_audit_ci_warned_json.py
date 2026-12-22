"""``apm audit --ci`` JSON names a check that ``enforcement: warn`` downgraded (#6305).

The text report already says a warn-mode violation is not a clean pass
(#3994). The JSON report of the same run carries it too, additively: the
check gains ``"warned": true`` and ``summary.warned`` counts such checks, while
``passed`` and the exit code keep their gate meaning. A clean run marks no
check and counts ``warned`` 0.
"""

from __future__ import annotations

import json

import pytest

from tests.lifecycle.scenarios._kit import Scenario, assert_changes
from tests.lifecycle.world import World
from tests.utils.audit_ci_schema import expected_not_run

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-INV-I5", "P-INV-I8", "P-LAW-outcome.status_matches_state"),
]

_POLICY = (
    "name: org\nversion: 1.0.0\nenforcement: warn\nmanifest:\n  required_fields: [description]\n"
)
_COUNT_LINE = "1 reports violations under 'enforcement: warn'"


@pytest.mark.parametrize("violated", [True, False], ids=["warn-violation", "clean"])
def test_audit_ci_json_counts_the_checks_warn_enforcement_downgraded(
    lifecycle_world: World, violated: bool
) -> None:
    """Keep the text verdict, pass count and exit status while exposing each warning."""
    project = lifecycle_world.project
    description = "" if violated else "description: a demo\n"
    (project / "apm.yml").write_text(f"name: demo\nversion: 1.0.0\n{description}", encoding="utf-8")
    (project / "policy.yml").write_text(_POLICY, encoding="utf-8")
    run = Scenario(lifecycle_world)
    command = "audit --ci --policy policy.yml"
    text = run.run(command, read_only=True, exit=0)
    assert_changes(text.changed, (), label="text audit")
    assert (_COUNT_LINE in text.output) is violated, text.output
    assert '"warned"' not in text.output
    report = project / "result.json"
    written = run.run(f"{command} --output result.json", exit=0)
    assert_changes(written.changed, ("project:result.json",), label="JSON report")
    payload = json.loads(report.read_text(encoding="utf-8"))
    checks = payload["checks"]
    assert checks
    warned = [check["name"] for check in checks if check.get("warned") is True]
    assert warned == (["required-manifest-fields"] if violated else []), checks
    assert payload["passed"] is True, payload
    assert all(check["passed"] is True for check in checks), checks
    assert payload["summary"] == {
        "total": len(checks),
        "passed": len(checks),
        "failed": 0,
        "warned": 1 if violated else 0,
        # Under the default fail-fast the policy runner stops after the violated check
        # and names the checks it skipped once, at report level (#7358).
        "not_run": expected_not_run(project / "apm.lock.yaml") + (1 if violated else 0),
    }, payload["summary"]
    assert payload["complete"] is not violated, payload
    if violated:
        (stop,) = payload["not_run"]
        assert stop["subject"] == "checks after the first failure", stop
        assert "required-manifest-fields" in stop["reason"], stop
        # The control: with --no-fail-fast every check runs and the report is complete.
        full = project / "full.json"
        everything = run.run(f"{command} --no-fail-fast --output full.json", exit=0)
        assert_changes(everything.changed, ("project:full.json",), label="full JSON report")
        complete = json.loads(full.read_text(encoding="utf-8"))
        assert complete["complete"] is True and "not_run" not in complete, complete
        assert complete["summary"]["not_run"] == expected_not_run(project / "apm.lock.yaml")
    run.finish()
