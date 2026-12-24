"""Every "Kept ..." notice renders through core/remediation.kept_note (R132c).

``contracts-tooling-kept-note-owner``: a string literal under ``src/apm_cli``
whose text starts with ``Kept `` or ``Would keep `` (after optional indentation
and an optional ``[!]`` symbol) spells a kept-item notice by hand. Such a line must come from
:func:`apm_cli.core.remediation.kept_note` or ``would_keep_note`` (or a wrapper
that returns one), the renderers of the ``Kept <subject>: <reason>. <next step>``
shape and its dry-run prediction, so no kept
item is reported without a reason and a next step in one place. Docstrings,
bare-expression strings and f-string parts are skipped (the enclosing f-string
is checked as one literal). ``_GRANDFATHERED`` holds the sites not yet migrated:
a file over its count fails, and a file under its count fails until the entry
is lowered (shrink-only).
"""

from __future__ import annotations

import ast
import re
from collections.abc import Callable, Iterable

from scripts.architecture_linter.checks.contracts_remediation_advice import literal_text
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import checked_facts, violation
from scripts.architecture_linter.models import Rule, Violation

RULE_ID = "contracts-tooling-kept-note-owner"
_SRC = "src/apm_cli/"
_OWNER = "src/apm_cli/core/remediation.py"
# Catalog entries the owner imports and re-exports (move-only split of the owner).
_OWNER_PARTS = frozenset(
    {
        _OWNER,
        "src/apm_cli/core/remediation_install_policy.py",
        "src/apm_cli/core/remediation_lockfile_state.py",
    }
)
_RAW_KEPT = re.compile(r"^\s*(?:\[!\]\s*)?(?:Kept|Would keep)\s")

# Raw kept lines that predate the rule, per file. Shrink-only: migrate a site
# to kept_note() and lower its count in the same change.
_GRANDFATHERED: dict[str, int] = {
    "src/apm_cli/adapters/client/opencode.py": 1,
    "src/apm_cli/commands/uninstall/engine.py": 1,
    "src/apm_cli/core/command_logger.py": 1,
    "src/apm_cli/install/mcp/retired_destinations.py": 1,
    "src/apm_cli/install/mcp/write_receipts.py": 4,
    "src/apm_cli/marketplace/reconcile.py": 2,
}


def raw_kept_lines(
    nodes: Iterable[ast.AST], parent_of: Callable[[ast.AST], ast.AST | None]
) -> list[int]:
    """Return the line of every literal among *nodes* that spells a kept notice."""
    lines: list[int] = []
    for node in nodes:
        text = literal_text(node)
        if text is None or not _RAW_KEPT.match(text):
            continue
        if isinstance(parent_of(node), ast.JoinedStr | ast.Expr):
            continue  # an f-string part, or a docstring / bare string
        lines.append(node.lineno)
    return lines


def _scanned(path: str) -> bool:
    return path.startswith(_SRC) and path.endswith(".py") and path not in _OWNER_PARTS


def _check(provider: FactsProvider) -> Iterable[Violation]:
    findings: list[Violation] = []
    seen: set[str] = set()
    for path in sorted(p for p in provider.inventory if _scanned(p)):
        facts, failures = checked_facts(provider, path, RULE_ID, require_python=True)
        if failures:
            findings.extend(failures)
            continue
        index = facts.tree_index
        lines = [] if index is None else raw_kept_lines(index.nodes, index.parent)
        allowed = _GRANDFATHERED.get(path, 0)
        seen.add(path)
        if len(lines) > allowed:
            findings.extend(
                violation(
                    RULE_ID,
                    path,
                    "raw kept notice: render it with core/remediation.kept_note() so it "
                    f"carries a reason and a next step ({len(lines)} in this file, "
                    f"allowed {allowed})",
                    line=line,
                )
                for line in lines
            )
        elif len(lines) < allowed:
            findings.append(
                violation(
                    RULE_ID,
                    path,
                    f"{len(lines)} raw kept notice(s) but _GRANDFATHERED allows {allowed}: "
                    "lower the entry in contracts_kept_note.py (shrink-only)",
                )
            )
    findings.extend(
        violation(RULE_ID, path, "_GRANDFATHERED names a file that is gone")
        for path in sorted(_GRANDFATHERED)
        if path not in seen
    )
    return findings


RULES = (
    Rule(
        RULE_ID,
        "contracts_tests",
        (RULE_ID,),
        "Every 'Kept ...' notice is rendered by core/remediation.kept_note(), never "
        "spelled by hand, so a kept item always names its reason and next step.",
        _check,
    ),
)
