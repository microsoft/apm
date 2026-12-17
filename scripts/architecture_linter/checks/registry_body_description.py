"""A description derived from a Markdown body has one owner (#6792).

``integration/body_description.py`` (owner ``derived-body-description``)
derives the description a Cursor rule or a Codex agent gets when its source
declares none: past HTML comments and fenced code blocks, a heading kept whole,
else the first sentence. Both deriving integrators call ``body_description``,
and no other code under ``src/apm_cli`` strips Markdown heading markers
itself (``.lstrip("#")``) to derive one again.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from scripts.architecture_linter.checks.registry_shared import GROUP, _python_paths
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import checked_facts, violation
from scripts.architecture_linter.models import Rule, Violation

RULE_BODY_DESCRIPTION = "hooks-integrations-body-description"
GUARD_BODY_DESCRIPTION = "hooks-integrations-body-description"
_OWNER = "src/apm_cli/integration/body_description.py"
_FUNCTION = "body_description"
_CALLERS = (
    "src/apm_cli/integration/agent_integrator.py",
    "src/apm_cli/integration/instruction_integrator.py",
)
_HEADING_STRIP = re.compile(r"""\.lstrip\(\s*(['"])#\1\s*\)""")


def _owner_findings(provider: FactsProvider, rule_id: str) -> list[Violation]:
    facts, failures = checked_facts(provider, _OWNER, rule_id, require_python=True)
    if failures or facts is None:
        return list(failures)
    definitions = [
        item
        for item in facts.definitions
        if item.name == _FUNCTION and item.kind == "function" and item.scope == "<module>"
    ]
    if len(definitions) == 1:
        return []
    return [violation(rule_id, _OWNER, f"{_FUNCTION} must have one module-level definition")]


def _caller_findings(provider: FactsProvider, rule_id: str) -> list[Violation]:
    findings: list[Violation] = []
    for path in _CALLERS:
        facts, failures = checked_facts(provider, path, rule_id, require_python=True)
        if failures or facts is None:
            findings.extend(failures)
            continue
        if not any(call.qualname.rsplit(".", 1)[-1] == _FUNCTION for call in facts.calls):
            findings.append(
                violation(rule_id, path, f"a derived description must come from {_FUNCTION}")
            )
    return findings


def _strip_findings(provider: FactsProvider, rule_id: str) -> list[Violation]:
    findings: list[Violation] = []
    for path in _python_paths(provider, under="src/apm_cli/"):
        if path == _OWNER:
            continue
        facts, failures = checked_facts(provider, path, rule_id, require_python=True)
        if failures or facts is None:
            if path not in _CALLERS:  # the caller check already reports these
                findings.extend(failures)
            continue
        findings.extend(
            violation(
                rule_id,
                path,
                f'strips Markdown heading markers (.lstrip("#")); derive the description '
                f"through integration/body_description.py {_FUNCTION}",
                line=number,
            )
            for number, line in enumerate(facts.lines, start=1)
            if _HEADING_STRIP.search(line)
        )
    return findings


def check_body_description(provider: FactsProvider) -> Iterable[Violation]:
    """Derived descriptions route through ``body_description``; no second derivation."""
    rule_id = RULE_BODY_DESCRIPTION
    return tuple(
        _owner_findings(provider, rule_id)
        + _caller_findings(provider, rule_id)
        + _strip_findings(provider, rule_id)
    )


RULES: tuple[Rule, ...] = (
    Rule(
        id=RULE_BODY_DESCRIPTION,
        group=GROUP,
        guard_ids=(GUARD_BODY_DESCRIPTION,),
        description="A description derived from a Markdown body comes from body_description.",
        check=check_body_description,
    ),
)
