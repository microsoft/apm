"""Registry map for registry_source on an MCP-only install (``mcp-registry-source-map``).

``registry_source.require`` names registries that must be configured. The
package pipeline judges it against ``APMPackage.registries`` (the manifest's
``registries:`` block merged with ``apm config`` by
``resolve_effective_registries``). An MCP-only install has no package, so
``policy/install_preflight.run_policy_preflight`` resolves the same map through
``deps/registry/config_loader.manifest_effective_registries`` when a caller
passes none (#5779). This rule keeps that shape:

* ``manifest_effective_registries`` merges through ``manifest_registries`` (the
  manifest owner's contract-aware parse) and ``resolve_effective_registries``;
* ``run_policy_preflight`` keeps the fallback, so no MCP caller is judged
  against no registries;
* no other module calls ``manifest_effective_registries`` (one consumer).
"""

from __future__ import annotations

from collections.abc import Iterable

from scripts.architecture_linter.checks.registry_shared import GROUP, _python_paths
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import checked_facts, source_text, violation
from scripts.architecture_linter.models import Rule, Violation

_RULE_ID = "registry_delegation.mcp_effective_registries"
_OWNER = "src/apm_cli/deps/registry/config_loader.py"
_CONSUMER = "src/apm_cli/policy/install_preflight.py"
_CALL = "manifest_effective_registries("
_FALLBACK = "registries = manifest_effective_registries(manifest_file(project_root))"


def _owner_findings(provider: FactsProvider) -> list[Violation]:
    facts, failures = checked_facts(provider, _OWNER, _RULE_ID, require_python=True)
    if failures:
        return list(failures)
    text = source_text(facts)
    start = text.find("def manifest_effective_registries(")
    if start < 0:
        return [
            violation(_RULE_ID, _OWNER, "config_loader must define manifest_effective_registries")
        ]
    body = text[start : text.find("\ndef ", start + 1) if "\ndef " in text[start + 1 :] else None]
    missing = [
        name
        for name in ("manifest_registries(", "resolve_effective_registries(")
        if name not in body
    ]
    return [
        violation(
            _RULE_ID,
            _OWNER,
            f"manifest_effective_registries must merge through {name.rstrip('(')}, "
            "as the package pipeline does",
        )
        for name in missing
    ]


def _check_mcp_effective_registries(provider: FactsProvider) -> Iterable[Violation]:
    """Keep one registry-map resolution for registry_source on MCP-only installs."""
    findings = _owner_findings(provider)
    consumer, failures = checked_facts(provider, _CONSUMER, _RULE_ID, require_python=True)
    findings.extend(failures)
    if not failures and _FALLBACK not in source_text(consumer):
        findings.append(
            violation(
                _RULE_ID,
                _CONSUMER,
                "run_policy_preflight must resolve the effective registries when a caller "
                "passes none (manifest_effective_registries)",
            )
        )
    for path in _python_paths(provider, under="src/apm_cli/"):
        if path in (_OWNER, _CONSUMER):
            continue
        facts, path_failures = checked_facts(provider, path, _RULE_ID, require_python=True)
        if path_failures:
            continue
        findings.extend(
            violation(
                _RULE_ID,
                path,
                "only policy/install_preflight.py resolves the MCP registry map; "
                "pass registries or let run_policy_preflight resolve them",
                line=number,
            )
            for number, line in enumerate(facts.lines, start=1)
            if _CALL in line
        )
    return tuple(findings)


RULES: tuple[Rule, ...] = (
    Rule(
        id=_RULE_ID,
        group=GROUP,
        guard_ids=("registry-delegation-mcp-effective-registries",),
        description=(
            "registry_source on an MCP-only install is judged against the package "
            "pipeline's registry map: run_policy_preflight resolves it through "
            "config_loader.manifest_effective_registries, its only consumer."
        ),
        check=_check_mcp_effective_registries,
    ),
)


COLLECTORS: tuple[object, ...] = ()


__all__ = ["COLLECTORS", "RULES"]
