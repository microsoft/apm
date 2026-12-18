"""Project audit receipts have one writer (#6989).

``core/deployment_audit_receipts.py`` (owned by the deployment provenance row)
alone appends ``.apm-local/audit-receipts.jsonl``: it fsyncs each receipt
before the caller activates anything, and install/oci_wiring.py records OCI
override and mirror-fetch receipts only through it. No other module names a
``*receipts.jsonl`` file of its own.
"""

from __future__ import annotations

import ast

from scripts.architecture_linter.checks.install_deployment_shared import (
    _facts_for,
    _present,
    _python_paths,
    _summary,
)
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import violation
from scripts.architecture_linter.models import Violation

GUARD_AUDIT_RECEIPT_WRITER = "install-deployment-audit-receipt-writer"

_OWNER = "src/apm_cli/core/deployment_audit_receipts.py"
_OWNER_NEEDLES = (
    'AUDIT_RECEIPTS_FILE = "audit-receipts.jsonl"',
    'if record.get("kind") not in RECEIPT_KINDS:',
    "os.fsync(receipt_fd)",
)
_CALLER = "src/apm_cli/install/oci_wiring.py"
_CALLER_NEEDLES = ("record_audit_receipt(root, record)",)


def _receipt_file_literals(index) -> list[int]:
    return [
        node.lineno
        for node in index.nodes
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and node.value.endswith("receipts.jsonl")
    ]


def check_audit_receipt_writer(provider: FactsProvider) -> tuple[Violation, ...]:
    """One fsync'd writer of project audit receipts, used by the OCI install wiring."""
    rule = GUARD_AUDIT_RECEIPT_WRITER
    findings: list[Violation] = []
    for path, needles, what in (
        (_OWNER, _OWNER_NEEDLES, "The audit receipt owner lost"),
        (_CALLER, _CALLER_NEEDLES, "The OCI wiring stopped recording through the owner"),
    ):
        facts, failed = _facts_for(provider, path, rule)
        if failed:
            findings.extend(failed)
            continue
        findings.extend(
            _summary(rule, path, f"{what}: {needle}")
            for needle in needles
            if not _present(facts, needle)
        )
    for path in _python_paths(provider, "src/apm_cli/"):
        if path == _OWNER:
            continue
        facts, failed = _facts_for(provider, path, rule)
        if failed:
            findings.extend(failed)
            continue
        if facts.tree_index is None:
            continue
        findings.extend(
            violation(
                rule,
                path,
                f"a receipts file outside {_OWNER}; record through record_audit_receipt",
                line=line,
            )
            for line in _receipt_file_literals(facts.tree_index)
        )
    return tuple(findings)
