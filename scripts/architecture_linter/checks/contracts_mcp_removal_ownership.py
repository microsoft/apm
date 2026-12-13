"""Closed-world guard: every MCP native-entry removal is proven by the ownership owner (#4792).

A config cleaner deletes runtime MCP entries by key. Before #4792 most
``MCPIntegrator.remove_stale`` branches handed their cleaner the stale names
directly and deleted entries the user had edited. This guard scans every
product module, not a list of known callers:

* a config cleaner (``_clean_json_mcp_config`` and its TOML, Hermes and Claude
  twins, the IntelliJ adapter's ``remove_managed_servers`` and the legacy
  migrators ``migrate_legacy_managed_servers``) is called only with ``verify=``
  bound to the owner check (``_owner_check``, the ``remove_stale`` local
  ``owner`` or ``migration_owner_check``), except inside the exact-key remover
  and at a site that hands it only names it already proved;
* the exact-key remover ``_remove_native_entry`` is called only from its
  owner-gated sites, each of which proves the entry before removing it;
* no remover is handed around by reference, so a caller cannot reach one
  outside these call sites.
"""

from __future__ import annotations

import ast

from scripts.architecture_linter.checks.contracts_test_shared import _summary
from scripts.architecture_linter.checks.install_deployment_shared import _facts_for, _python_paths
from scripts.architecture_linter.checks.registry_shared import GROUP
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.models import Rule, Violation

MCP_REMOVAL_RULE = "install-deployment-mcp-removal-ownership"
_CLEANERS = frozenset(
    {
        "_clean_claude_config",
        "_clean_hermes_mcp_config",
        "_clean_json_mcp_config",
        "_clean_toml_mcp_config",
        "migrate_legacy_managed_servers",
        "remove_managed_servers",
    }
)
_EXACT_KEY_REMOVER = "_remove_native_entry"
_OWNER_CHECKS = frozenset({"_owner_check", "migration_owner_check", "owner"})
# The exact-key remover runs a cleaner on a key its caller already proved.
_UNVERIFIED_CLEANER_SITES = frozenset(
    {("src/apm_cli/integration/mcp_install_support.py", "_remove_native_entry")}
)
# Owner-gated exact-key removals: each proves the entry before it calls the remover.
_EXACT_KEY_SITES = frozenset(
    {
        ("src/apm_cli/install/mcp/native_runtimes.py", "retire_runtime_claim"),
        ("src/apm_cli/install/mcp/write_receipts.py", "McpWriteReceipts.retire_undeclared"),
    }
)
# Sites that prove each name with the comparator first and hand the cleaner only
# that set, named here: the Codex migration takes its verified names (#4792).
_PROVEN_NAME_SITES = {
    ("src/apm_cli/integration/mcp_integrator_install.py", "run_mcp_install"): "verified_names",
}
_REMOVERS = _CLEANERS | {_EXACT_KEY_REMOVER}


def _callee(node: ast.Call) -> str:
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


def _owner_verified(node: ast.Call) -> bool:
    for keyword in node.keywords:
        if keyword.arg == "verify":
            value = keyword.value
            return isinstance(value, ast.Call) and _callee(value) in _OWNER_CHECKS
    return False


def _proven_names(node: ast.Call, path: str, scope: str) -> bool:
    proven = _PROVEN_NAME_SITES.get((path, scope))
    first = node.args[0] if node.args else None
    return proven is not None and isinstance(first, ast.Name) and first.id == proven


def _removal_findings(path: str, scope: str, nodes: tuple[ast.AST, ...]) -> list[Violation]:
    findings: list[Violation] = []
    called: set[int] = set()
    for node in nodes:
        if not isinstance(node, ast.Call):
            continue
        name = _callee(node)
        called.add(id(node.func))
        if name in _CLEANERS and not (
            _owner_verified(node)
            or (path, scope) in _UNVERIFIED_CLEANER_SITES
            or _proven_names(node, path, scope)
        ):
            findings.append(
                _summary(
                    MCP_REMOVAL_RULE,
                    path,
                    f"{scope or '<module>'} calls {name} (line {node.lineno}) without "
                    "verify=_owner_check(...): an MCP removal must be proven by the "
                    "ownership owner (install/mcp/removal_proof.py)",
                )
            )
        if name == _EXACT_KEY_REMOVER and (path, scope) not in _EXACT_KEY_SITES:
            findings.append(
                _summary(
                    MCP_REMOVAL_RULE,
                    path,
                    f"{scope or '<module>'} calls {_EXACT_KEY_REMOVER} (line {node.lineno}) "
                    "outside its owner-gated sites",
                )
            )
    for node in nodes:
        referenced = (isinstance(node, ast.Name) and node.id in _REMOVERS) or (
            isinstance(node, ast.Attribute) and node.attr in _REMOVERS
        )
        if referenced and id(node) not in called and isinstance(node.ctx, ast.Load):
            findings.append(
                _summary(
                    MCP_REMOVAL_RULE,
                    path,
                    f"{scope or '<module>'} references an MCP remover by value "
                    f"(line {node.lineno}); call it at an owner-verified site instead",
                )
            )
    return findings


def check_mcp_removal_ownership(provider: FactsProvider) -> tuple[Violation, ...]:
    """Every MCP native-entry removal is proven by the ownership owner (#4792)."""
    findings: list[Violation] = []
    for path in _python_paths(provider, "src/apm_cli/"):
        _facts, failures = _facts_for(provider, path, MCP_REMOVAL_RULE)
        findings.extend(failures)
        index = provider.tree_index(path)
        if failures or index is None or index.root is None:
            continue
        module_nodes: list[ast.AST] = []
        for child in index.module_children():
            if not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                module_nodes.extend(index.walk(child))
        findings.extend(_removal_findings(path, "", tuple(module_nodes)))
        for function in index.functions():
            scope = index.function_qualname(function)
            findings.extend(_removal_findings(path, scope, index.own_scope(function)))
    return tuple(findings)


RULES = (
    Rule(
        MCP_REMOVAL_RULE,
        GROUP,
        (MCP_REMOVAL_RULE,),
        "Every MCP native-entry removal is proven by the ownership owner.",
        check_mcp_removal_ownership,
    ),
)
