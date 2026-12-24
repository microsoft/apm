"""A bundle's server name owned by another dependency is refused by one owner, before any write (#7232).

``install/mcp/ownership.py::refuse_mcp_owner_conflicts`` alone decides an MCP
server name conflict and ``install/lsp/integration.py::refuse_bundle_lsp_owner_conflicts``
an LSP one; no other module raises either refusal. The local bundle handler
calls both through ``_refuse_bundle_owner_conflicts`` before it builds the
deploy step, so a refused install writes nothing. Other routes call the owner
functions; they never restate the refusal.
"""

from __future__ import annotations

from scripts.architecture_linter.checks.install_deployment_shared import (
    _facts_for,
    _lines,
    _present,
    _summary,
)
from scripts.architecture_linter.checks.lexical_shared import python_paths
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.models import Violation

GUARD = "install-deployment-bundle-server-name-owner"

MCP_OWNER = "src/apm_cli/install/mcp/ownership.py"
LSP_OWNER = "src/apm_cli/install/lsp/integration.py"
HANDLER = "src/apm_cli/install/local_bundle_handler.py"

_MCP_REFUSAL = "Bundle MCP server name conflicts with another owner"
_LSP_REFUSAL = "Bundle LSP server name conflicts with another owner"
_OWNERS = {
    MCP_OWNER: (("def refuse_mcp_owner_conflicts(", _MCP_REFUSAL), _MCP_REFUSAL),
    LSP_OWNER: (("def refuse_bundle_lsp_owner_conflicts(", _LSP_REFUSAL), _LSP_REFUSAL),
}
_PREFLIGHT_CALL = "_refuse_bundle_owner_conflicts(bundle_info,"
_DEPLOY_STEP = "deploy = functools.partial("
_DELEGATIONS = (
    "refuse_mcp_owner_conflicts(lockfile, names,",
    "refuse_bundle_lsp_owner_conflicts(lockfile, lsp_deps,",
)


def check_bundle_server_name_owner(provider: FactsProvider) -> tuple[Violation, ...]:
    """One owner per refusal text, and the bundle handler refuses before deploying."""
    findings: list[Violation] = []
    for path, (needles, _text) in _OWNERS.items():
        facts, failures = _facts_for(provider, path, GUARD)
        findings.extend(failures)
        if failures:
            continue
        for needle in needles:
            if not _present(facts, needle):
                findings.append(
                    _summary(GUARD, path, f"the server name conflict owner must keep {needle!r}")
                )
    findings.extend(_preflight_findings(provider))
    for path in python_paths(provider, under="src/apm_cli/"):
        facts = provider.file_facts(path)
        for text in (_MCP_REFUSAL, _LSP_REFUSAL):
            if path in _OWNERS and _OWNERS[path][1] == text:
                continue
            if _present(facts, text):
                findings.append(
                    _summary(
                        GUARD,
                        path,
                        f"raise {text!r} only through its owner "
                        "(refuse_mcp_owner_conflicts / refuse_bundle_lsp_owner_conflicts)",
                    )
                )
    return tuple(findings)


def _preflight_findings(provider: FactsProvider) -> list[Violation]:
    facts, failures = _facts_for(provider, HANDLER, GUARD)
    if failures:
        return list(failures)
    lines = _lines(facts)
    missing = [needle for needle in _DELEGATIONS if not _present(facts, needle)]
    if missing:
        return [
            _summary(
                GUARD,
                HANDLER,
                "_refuse_bundle_owner_conflicts must refuse through both server name owners; "
                f"missing {missing}",
            )
        ]
    call = next((n for n, line in enumerate(lines) if _PREFLIGHT_CALL in line), None)
    deploy = next((n for n, line in enumerate(lines) if _DEPLOY_STEP in line), None)
    if call is None or deploy is None or call > deploy:
        return [
            _summary(
                GUARD,
                HANDLER,
                "the local bundle install must refuse a server name owned by another "
                "dependency (_refuse_bundle_owner_conflicts) before it builds the deploy step",
            )
        ]
    return []
