"""The MCP registry rule and its lockfile evidence have one owner.

Guard ``install-deployment-policy-mcp-registry-evidence`` (#7668): only
``policy/mcp_registry_allow.py`` decides which registry an MCP server came
from (``resolved_registry``), what the lockfile records as ``mcp_registries``
(``installed_registries``) and how ``mcp.registry.allow`` judges it
(``mcp_registry_checks``). Every MCP install path that writes the lockfile
records through the owner, ``--frozen`` compares through it, and only
``policy/policy_checks.py::mcp_policy_checks`` runs the check. Routes are read
from AST call facts, so a comment or a string naming the owner earns no credit.
"""

from __future__ import annotations

from collections.abc import Iterable

from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import (
    checked_facts,
    leaf,
    unrouted_functions,
    violation,
)
from scripts.architecture_linter.models import Violation

RULE_POLICY_MCP_REGISTRY_EVIDENCE = "install-deployment-policy-mcp-registry-evidence"

_SRC_TREE = "src/apm_cli/"
_OWNER = "src/apm_cli/policy/mcp_registry_allow.py"
_CHECKS = "src/apm_cli/policy/policy_checks.py"
_RECORD_CALL = "installed_registries"
_COMPARE_CALL = "registries_by_server"
_CHECK_CALL = "mcp_registry_checks"
_CHECK_CALLS = frozenset({_CHECK_CALL, "check_mcp_registry_allow"})

# path -> {function: the owner callee that function must call}
_ROUTES: dict[str, dict[str, str]] = {
    "src/apm_cli/install/mcp/integration.py": {"run_mcp_integration": _RECORD_CALL},
    "src/apm_cli/install/mcp/entry_integration.py": {"integrate_mcp_entry": _RECORD_CALL},
    "src/apm_cli/install/frozen_mcp_drift.py": {"registry_reasons": _COMPARE_CALL},
    _CHECKS: {"mcp_policy_checks": _CHECK_CALL},
}


def check_policy_mcp_registry_evidence(provider: FactsProvider) -> Iterable[Violation]:
    """Every MCP registry record, comparison and judgement goes through the one owner."""
    rule_id = RULE_POLICY_MCP_REGISTRY_EVIDENCE
    owner, failures = checked_facts(provider, _OWNER, rule_id, require_python=True)
    yield from failures
    if not failures:
        defined = {d.name for d in owner.definitions if d.kind != "class"}
        for name in sorted(
            {_RECORD_CALL, _COMPARE_CALL, *_CHECK_CALLS, "resolved_registry"} - defined
        ):
            yield violation(rule_id, _OWNER, f"{_OWNER} must define {name}")
    yield from unrouted_functions(
        provider,
        _ROUTES,
        rule_id,
        "{function} must route MCP registry evidence through {callee} (" + _OWNER + ")",
    )
    for path in provider.inventory:
        if not (path.startswith(_SRC_TREE) and path.endswith(".py")) or path == _OWNER:
            continue
        lines, _error = provider.lexical_lines(path)
        if not any(call in line for line in lines for call in _CHECK_CALLS):
            continue
        facts, failures = checked_facts(provider, path, rule_id, require_python=True)
        yield from failures
        for call in () if failures else facts.calls:
            if leaf(call.qualname) in _CHECK_CALLS and not (
                path == _CHECKS and leaf(call.scope) == "mcp_policy_checks"
            ):
                yield violation(
                    rule_id,
                    path,
                    f"Only mcp_policy_checks runs {leaf(call.qualname)}",
                    line=call.line,
                )
