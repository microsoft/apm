"""The MCP pin rule judges root declarations that one owner decides.

Guard ``install-deployment-policy-mcp-pin-roots`` (#5542): only
``policy/mcp_version_pinning.py::root_mcp_policy_inputs`` decides which
root-manifest MCP declarations ``mcp.require_pinned_version`` judges. Every
install, update, bundle and audit entry that judges MCP servers routes through
it (its ``mcp_policy_subjects`` / ``bundle_mcp_policy_subjects`` factories, or
``install/phases/policy_gate.py`` for the install's own server selection), only
the owner module constructs ``McpPolicySubjects``, and only
``policy/policy_checks.py::run_dependency_policy_checks`` runs the pin check.
Routes are read from AST call facts, so a comment or a string naming the owner
earns no credit.
"""

from __future__ import annotations

from collections.abc import Iterable

from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import checked_facts, violation
from scripts.architecture_linter.models import Violation

RULE_POLICY_MCP_PIN_ROOTS = "install-deployment-policy-mcp-pin-roots"

_SRC_TREE = "src/apm_cli/"
_OWNER = "src/apm_cli/policy/mcp_version_pinning.py"
_CHECKS = "src/apm_cli/policy/policy_checks.py"
_OWNER_CALL = "root_mcp_policy_inputs"
_SUBJECTS_CALL = "mcp_policy_subjects"
_BUNDLE_CALL = "bundle_mcp_policy_subjects"
_GATE_CALL = "direct_mcp_policy_inputs"
_BROUGHT_CALL = "direct_mcp_policy_brought"
_PIN_CHECK = "check_mcp_pinned_version"
_SUBJECTS_TYPE = "McpPolicySubjects"

# path -> {function: the callee that function must call}
_ROUTES: dict[str, dict[str, str]] = {
    "src/apm_cli/install/phases/policy_gate.py": {
        "direct_mcp_policy_inputs": _OWNER_CALL,
        "run": _GATE_CALL,
    },
    "src/apm_cli/install/commit_gate.py": {"_check_merged_mcp_policy": _SUBJECTS_CALL},
    "src/apm_cli/install/service_integration.py": {"run_service_integrations": _BROUGHT_CALL},
    "src/apm_cli/install/mcp/integration.py": {"run_mcp_integration": _SUBJECTS_CALL},
    "src/apm_cli/install/fast_output.py": {"check_merged_mcp": _SUBJECTS_CALL},
    "src/apm_cli/install/mcp/command.py": {"run_mcp_policy_preflight": _SUBJECTS_CALL},
    "src/apm_cli/install/pipeline_entry.py": {"preview_declared_policy": _SUBJECTS_CALL},
    "src/apm_cli/commands/update.py": {"_enforce_policy_without_changes": _SUBJECTS_CALL},
    "src/apm_cli/install/bundle_admission.py": {"admit_bundle": _BUNDLE_CALL},
    _CHECKS: {"run_policy_checks": _OWNER_CALL, "run_dependency_policy_checks": _PIN_CHECK},
}


def _leaf(name: str) -> str:
    return name.rsplit(".", 1)[-1]


def check_policy_mcp_pin_roots(provider: FactsProvider) -> Iterable[Violation]:
    """Every MCP policy entry takes its pin roots from the one owner."""
    rule_id = RULE_POLICY_MCP_PIN_ROOTS
    owner, failures = checked_facts(provider, _OWNER, rule_id, require_python=True)
    yield from failures
    if not failures:
        defined = {d.name for d in owner.definitions if d.kind != "class"}
        for name in sorted({_OWNER_CALL, _SUBJECTS_CALL, _BUNDLE_CALL, "pin_roots"} - defined):
            yield violation(rule_id, _OWNER, f"{_OWNER} must define {name}")
    for path, functions in _ROUTES.items():
        facts, failures = checked_facts(provider, path, rule_id, require_python=True)
        yield from failures
        if failures:
            continue
        for function, callee in functions.items():
            if not any(
                _leaf(call.scope) == function and _leaf(call.qualname) == callee
                for call in facts.calls
            ):
                yield violation(
                    rule_id,
                    path,
                    f"{function} must route the MCP pin roots through {callee} ({_OWNER})",
                )
    for path in provider.inventory:
        if not (path.startswith(_SRC_TREE) and path.endswith(".py")) or path == _OWNER:
            continue
        lines, _error = provider.lexical_lines(path)
        if not any(_PIN_CHECK in line or _SUBJECTS_TYPE in line for line in lines):
            continue
        facts, failures = checked_facts(provider, path, rule_id, require_python=True)
        yield from failures
        for call in () if failures else facts.calls:
            callee = _leaf(call.qualname)
            if callee == _SUBJECTS_TYPE:
                yield violation(
                    rule_id,
                    path,
                    f"Only {_OWNER} constructs {_SUBJECTS_TYPE}; call {_SUBJECTS_CALL}",
                    line=call.line,
                )
            elif callee == _PIN_CHECK and not (
                path == _CHECKS and _leaf(call.scope) == "run_dependency_policy_checks"
            ):
                yield violation(
                    rule_id,
                    path,
                    f"Only run_dependency_policy_checks runs {_PIN_CHECK}, on the owner's roots",
                    line=call.line,
                )
