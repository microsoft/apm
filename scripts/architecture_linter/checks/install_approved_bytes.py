"""Approval-pinned bytes are judged and written from one seal (#6802).

``utils/sealed_files`` is the owner: a hook's pinned members and a native
plugin's file set are read once and bound, their pin is computed from the
bound bytes, and the parse and the copy consume only those bytes, so content
changed after its approval check is never written under that approval.
``install-deployment-approved-bytes`` extends the sealed-source closed world
(``install-deployment-sealed-source-reader``) to the approval-pinned readers
and writers outside ``integration/`` and ``install/``. Its inventory is
frozen: each entry names the function and the seal call it must make, and a
function that also reads a raw ``.read_bytes()`` fails. Skills and MCP
configuration are not approval-pinned bytes and are out of scope.
"""

from __future__ import annotations

from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import checked_facts, violation
from scripts.architecture_linter.models import Violation

GUARD_APPROVED_BYTES = "install-deployment-approved-bytes"
# (path, scope, function, the seal call it must make, a raw read it must not make)
APPROVED_BYTES_INVENTORY: tuple[tuple[str, str, str, str, str | None], ...] = (
    ("src/apm_cli/security/trust.py", "HookFileAdmission", "fresh", "seal=True", None),
    (
        "src/apm_cli/security/trust_fingerprint.py",
        "<module>",
        "hook_file_fingerprint",
        "_pinned_bytes(",
        ".read_bytes()",
    ),
    (
        "src/apm_cli/utils/content_hash.py",
        "<module>",
        "_hash_native_files",
        "verified_bytes(",
        None,
    ),
    ("src/apm_cli/native_plugins/layout.py", "<module>", "deploy_plugin", "verified_bytes(", None),
    (
        "src/apm_cli/install/native_plugin_admission.py",
        "<module>",
        "_saved_plugin_verdict",
        "seal_native_plugin(",
        None,
    ),
    ("src/apm_cli/integration/write_seam.py", "<module>", "copy2", "verified_bytes(", None),
    (
        "src/apm_cli/claude_plugins/admission.py",
        "<module>",
        "plan_native_claude_plugin",
        "seal_native_plugin(",
        None,
    ),
)


def check_approved_bytes(provider: FactsProvider) -> tuple[Violation, ...]:
    """Each approval-pinned reader or writer reads through the seal."""
    rule = GUARD_APPROVED_BYTES
    findings: list[Violation] = []
    for path, scope, name, required, forbidden in APPROVED_BYTES_INVENTORY:
        facts, failures = checked_facts(provider, path, rule, require_python=True)
        if failures or facts is None:
            findings.extend(failures)
            continue
        matches = [
            item
            for item in facts.definitions
            if item.name == name and item.scope == scope and item.kind == "function"
        ]
        if len(matches) != 1:
            findings.append(violation(rule, path, f"{scope}.{name} must have one definition"))
            continue
        body = facts.lines[matches[0].line - 1 : matches[0].end_line]
        if not any(required in line for line in body):
            findings.append(
                violation(
                    rule,
                    path,
                    f"{name} must read approved bytes through the seal ({required})",
                    line=matches[0].line,
                )
            )
        if forbidden is not None and any(forbidden in line for line in body):
            findings.append(
                violation(
                    rule,
                    path,
                    f"{name} reads {forbidden} outside the seal",
                    line=matches[0].line,
                )
            )
    return tuple(findings)
