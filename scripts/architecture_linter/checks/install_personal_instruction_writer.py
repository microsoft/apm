"""Guard: one writer of a personal harness's local instruction file (#6672).

``compilation/personal_instructions.py`` alone decides where the team's
instructions go for a personal harness and writes that file. This closed-world
rule refuses any other source that reads the catalog's
``personal_instruction_file`` or names ``CLAUDE.local.md``; the catalog that
declares it and the ``apm list`` reader that only lists it are named here.
"""

from __future__ import annotations

import ast

from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import checked_facts, violation
from scripts.architecture_linter.models import Violation

GUARD_PERSONAL_INSTRUCTIONS = "install-deployment-personal-instruction-writer"
_OWNER = "src/apm_cli/compilation/personal_instructions.py"
_SCANNED_PREFIX = "src/apm_cli/"
_FIELD = "personal_instruction_file"
_FILE = "CLAUDE.local.md"
# path -> why it may name the file without writing it.
_NAMED: dict[str, str] = {
    "src/apm_cli/integration/targets.py": "the catalog declares claude's personal file",
    "src/apm_cli/lens/readers/records.py": "apm list reads it as Claude's memory, never writes",
}


def _offending(nodes) -> list[ast.AST]:
    return [
        node
        for node in nodes
        if (isinstance(node, ast.Attribute) and node.attr == _FIELD)
        or (isinstance(node, ast.Constant) and isinstance(node.value, str) and _FILE in node.value)
    ]


def check_personal_instruction_writer(provider: FactsProvider) -> tuple[Violation, ...]:
    """Refuse a second reader-writer of the personal instruction file."""
    rule_id = GUARD_PERSONAL_INSTRUCTIONS
    findings: list[Violation] = []
    for path in provider.inventory:
        if not path.endswith(".py") or not path.startswith(_SCANNED_PREFIX):
            continue
        if path == _OWNER or path in _NAMED:
            continue
        facts, failures = checked_facts(provider, path, rule_id, require_python=True)
        findings.extend(failures)
        if facts is None or facts.tree_index is None:
            continue
        for node in _offending(facts.tree_index.nodes):
            findings.append(
                violation(
                    rule_id,
                    path,
                    f"names a personal instruction file outside {_OWNER}; route the "
                    "write through compilation.personal_instructions",
                    line=getattr(node, "lineno", None),
                    column=getattr(node, "col_offset", 0) + 1,
                )
            )
    return tuple(findings)


__all__ = ["GUARD_PERSONAL_INSTRUCTIONS", "check_personal_instruction_writer"]
