"""The published ``apm audit --ci`` JSON report schema (#5999).

``docs/public/specs/schemas/audit-ci-output-v1.schema.json`` is the contract
for ``apm audit --ci --format json`` reports. These cells hold the schema to
the rules its description states, offline and without the CLI: it is a valid
Draft 2020-12 schema served at its ``$id``; the published example validates;
wrong or missing versions, renamed required keys, wrong nested types, unknown
enum values, ordinary reports without ``policy``, refusals that carry policy,
drift or a passing verdict, scan reports, error envelopes and hybrids are
rejected; and unknown keys at any level are accepted. Real CLI output is
validated by ``tests/integration/policy/test_audit_ci_output_schema_e2e.py``.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from copy import deepcopy
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from tests.utils.audit_ci_schema import (
    EXAMPLE_PATH,
    SCHEMA_ID,
    SCHEMA_PATH,
    audit_ci_schema,
    audit_ci_schema_errors,
    audit_ci_schema_failures,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-DOC-audit-ci-output-schema")]

Doc = dict[str, Any]

REFUSAL: Doc = {
    "schema_version": 1,
    "passed": False,
    "checks": [
        {
            "name": "lockfile-fields-certifiable",
            "passed": False,
            "message": "apm.lock.yaml records fields this version of APM cannot certify",
            "details": ["future_top_field"],
        }
    ],
    "summary": {"total": 1, "passed": 0, "failed": 1, "warned": 0},
}

# The shapes of the other JSON documents ``apm audit`` prints.
SCAN_REPORT: Doc = {
    "schema_version": 1,
    "version": "1",
    "passed": True,
    "exit_code": 0,
    "summary": {"files_scanned": 1, "files_affected": 0, "critical": 0, "warning": 0, "info": 0},
    "findings": [],
}
ERROR_ENVELOPE: Doc = {
    "schema_version": 1,
    "ok": False,
    "errors": [{"code": "unexpected", "message": "boom"}],
}


def _example() -> Doc:
    return json.loads(EXAMPLE_PATH.read_text(encoding="utf-8"))


def _check(doc: Doc, name: str) -> Doc:
    return next(check for check in doc["checks"] if check["name"] == name)


def _set(path: tuple[str | int, ...], value: Any) -> Callable[[Doc], None]:
    def mutate(doc: Doc) -> None:
        parent: Any = doc
        for key in path[:-1]:
            parent = parent[key]
        parent[path[-1]] = value

    return mutate


def _drop(*path: str | int) -> Callable[[Doc], None]:
    def mutate(doc: Doc) -> None:
        parent: Any = doc
        for key in path[:-1]:
            parent = parent[key]
        del parent[path[-1]]

    return mutate


def _rename(key: str, new: str) -> Callable[[Doc], None]:
    def mutate(doc: Doc) -> None:
        doc[new] = doc.pop(key)

    return mutate


def _on_check(name: str, mutate: Callable[[Doc], None]) -> Callable[[Doc], None]:
    return lambda doc: mutate(_check(doc, name))


def _first_row(doc: Doc) -> Doc:
    return _check(doc, "dependency-denylist")["policy_attribution"][0]


REJECTED: dict[str, Callable[[Doc], None]] = {
    "version-2": _set(("schema_version",), 2),
    "version-string": _set(("schema_version",), "1"),
    "version-bool": _set(("schema_version",), True),
    "version-missing": _drop("schema_version"),
    "passed-renamed": _rename("passed", "pass"),
    "checks-renamed": _rename("checks", "results"),
    "summary-renamed": _rename("summary", "totals"),
    "passed-string": _set(("passed",), "false"),
    "summary-warned-missing": _drop("summary", "warned"),
    "summary-warned-string": _set(("summary", "warned"), "0"),
    "summary-negative": _set(("summary", "failed"), -1),
    "check-name-missing": _drop("checks", 0, "name"),
    "check-details-string": _set(("checks", 0, "details"), "one line"),
    "check-warned-string": _on_check("dependency-denylist", _set(("warned",), "true")),
    "remediation-without-command": _on_check(
        "lockfile-exists", lambda check: check["remediation"].pop("command")
    ),
    "remediations-empty": _on_check("lockfile-exists", _set(("remediations",), [])),
    "policy-missing": _drop("policy"),
    "policy-enforcement-unknown": _set(("policy", "enforcement"), "strict"),
    "policy-source-number": _set(("policy", "source"), 0),
    "policy-chain-empty": _set(("policy", "chain"), []),
    "attribution-basis-unknown": lambda doc: _first_row(doc).update(basis="maybe"),
    "attribution-source-string": lambda doc: _first_row(doc).update(sources=["0"]),
    "attribution-negative-index": lambda doc: _first_row(doc).update(detail_index=-1),
    "attribution-rule-missing": lambda doc: _first_row(doc).pop("rule"),
    "drift-kind-unknown": lambda doc: doc["drift"]["drift"].append(
        {"path": "a.md", "kind": "edited", "package": "", "inline_diff": ""}
    ),
    "drift-list-missing": _set(("drift",), {}),
    "finding-severity-unknown": lambda doc: doc["checks"][0].update(
        content_findings=[
            {
                "severity": "high",
                "file": "a.md",
                "line": 1,
                "column": 1,
                "codepoint": "U+200B",
                "category": "zero-width",
                "description": "Zero-width space",
            }
        ]
    ),
    "finding-without-coordinates": lambda doc: doc["checks"][0].update(
        content_findings=[
            {
                "severity": "critical",
                "file": "a.md",
                "codepoint": "U+202E",
                "category": "bidi-override",
                "description": "Right-to-left override",
            }
        ]
    ),
    "coverage-status-unknown": lambda doc: doc["checks"][0].update(
        primitive_coverage=[
            {
                "file": "a.md",
                "target": "copilot",
                "kind": "instruction",
                "pointer": "",
                "tracked": True,
                "status": "skipped",
                "diagnostic": None,
                "strippable": False,
                "owned_entry": False,
            }
        ]
    ),
    "hybrid-scan-findings": _set(("findings",), []),
    "hybrid-scan-exit-code": _set(("exit_code",), 1),
    "hybrid-error-envelope": lambda doc: doc.update(ok=False, errors=[]),
}


# Why each mutation fails: the JSON path and schema keyword of an expected error.
# dependency-denylist is checks[2] and lockfile-exists is checks[0] in the example.
_ROW = "$.checks[2].policy_attribution[0]"
REASONS: dict[str, tuple[str, str]] = {
    "version-2": ("$.schema_version", "const"),
    "version-string": ("$.schema_version", "type"),
    "version-bool": ("$.schema_version", "type"),
    "version-missing": ("$", "required"),
    "passed-renamed": ("$", "required"),
    "checks-renamed": ("$", "required"),
    "summary-renamed": ("$", "required"),
    "passed-string": ("$.passed", "type"),
    "summary-warned-missing": ("$.summary", "required"),
    "summary-warned-string": ("$.summary.warned", "type"),
    "summary-negative": ("$.summary.failed", "minimum"),
    "check-name-missing": ("$.checks[0]", "required"),
    "check-details-string": ("$.checks[0].details", "type"),
    "check-warned-string": ("$.checks[2].warned", "type"),
    "remediation-without-command": ("$.checks[0].remediation", "required"),
    "remediations-empty": ("$.checks[0].remediations", "minItems"),
    "policy-missing": ("$", "required"),
    "policy-enforcement-unknown": ("$.policy.enforcement", "enum"),
    "policy-source-number": ("$.policy.source", "type"),
    "policy-chain-empty": ("$.policy.chain", "minItems"),
    "attribution-basis-unknown": (f"{_ROW}.basis", "enum"),
    "attribution-source-string": (f"{_ROW}.sources[0]", "type"),
    "attribution-negative-index": (f"{_ROW}.detail_index", "minimum"),
    "attribution-rule-missing": (_ROW, "required"),
    "drift-kind-unknown": ("$.drift.drift[0].kind", "enum"),
    "drift-list-missing": ("$.drift", "required"),
    "finding-severity-unknown": ("$.checks[0].content_findings[0].severity", "enum"),
    "finding-without-coordinates": ("$.checks[0].content_findings[0]", "oneOf"),
    "coverage-status-unknown": ("$.checks[0].primitive_coverage[0].status", "enum"),
    "hybrid-scan-findings": ("$", "not"),
    "hybrid-scan-exit-code": ("$", "not"),
    "hybrid-error-envelope": ("$", "not"),
}


def test_the_schema_is_a_draft_2020_12_schema_served_at_its_id() -> None:
    schema = audit_ci_schema()
    Draft202012Validator.check_schema(schema)
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert schema["$id"] == SCHEMA_ID
    assert SCHEMA_ID.rsplit("/", 1)[1] == SCHEMA_PATH.name


def test_the_published_example_validates_and_its_counts_agree() -> None:
    example = _example()
    checks = example["checks"]

    assert audit_ci_schema_errors(example) == []
    assert example["summary"] == {
        "total": len(checks),
        "passed": sum(check["passed"] for check in checks),
        "failed": sum(not check["passed"] for check in checks),
        "warned": sum(check.get("warned", False) for check in checks),
    }
    assert example["passed"] is all(check["passed"] for check in checks)
    # The example exercises every optional branch the rejection table mutates.
    assert len(example["policy"]["chain"]) == 2 and "drift" in example
    assert _check(example, "dependency-denylist")["warned"] is True
    assert _check(example, "lockfile-exists")["remediations"]


def test_every_rejection_names_its_reason() -> None:
    assert REASONS.keys() == REJECTED.keys()


@pytest.mark.parametrize("case", REJECTED, ids=REJECTED.keys())
def test_the_schema_rejects(case: str) -> None:
    document = _example()
    REJECTED[case](document)

    assert REASONS[case] in audit_ci_schema_failures(document), audit_ci_schema_errors(document)


@pytest.mark.parametrize(
    "document",
    [SCAN_REPORT, ERROR_ENVELOPE, {**SCAN_REPORT, "checks": [], "policy": {}}],
    ids=["scan-report", "error-envelope", "scan-report-with-checks"],
)
def test_other_audit_documents_are_not_audit_ci_reports(document: Doc) -> None:
    assert ("$", "not") in audit_ci_schema_failures(document), audit_ci_schema_errors(document)


def test_a_lockfile_refusal_validates_without_policy_or_drift() -> None:
    assert audit_ci_schema_errors(REFUSAL) == []


@pytest.mark.parametrize(
    ("mutation", "reason"),
    [
        (
            lambda doc: doc.update(policy={"enforced": False, "source": None, "enforcement": None}),
            ("$", "not"),
        ),
        (lambda doc: doc.update(drift={"drift": []}), ("$", "not")),
        (lambda doc: doc.update(passed=True), ("$.passed", "const")),
        (lambda doc: doc["checks"][0].update(passed=True), ("$.checks[0].passed", "const")),
        (
            lambda doc: doc["checks"].append(deepcopy(_example()["checks"][0])),
            ("$.checks", "maxItems"),
        ),
    ],
    ids=["with-policy", "with-drift", "passing-verdict", "passing-check", "second-check"],
)
def test_a_lockfile_refusal_is_only_its_failed_check(
    mutation: Callable[[Doc], None], reason: tuple[str, str]
) -> None:
    document = deepcopy(REFUSAL)
    mutation(document)

    assert reason in audit_ci_schema_failures(document), audit_ci_schema_errors(document)


@pytest.mark.parametrize(
    "mutation",
    [
        lambda doc: doc.update(generated_at="2026-12-16T10:00:00Z"),
        lambda doc: doc["checks"][0].update(severity_hint="low"),
        lambda doc: doc["summary"].update(skipped=0),
        lambda doc: doc["policy"].update(fetched=True),
        lambda doc: _first_row(doc).update(note="added later"),
        lambda doc: _check(doc, "lockfile-exists")["remediation"].update(docs="https://x"),
        lambda doc: doc["drift"].update(replayed=True),
    ],
    ids=["top-level", "check", "summary", "policy", "attribution", "remediation", "drift"],
)
def test_unknown_additions_at_any_level_are_accepted(mutation: Callable[[Doc], None]) -> None:
    document = _example()
    mutation(document)

    assert audit_ci_schema_errors(document) == []
