"""Only ``source_helpers.record_package_digests`` writes ``ctx.package_hashes`` (#5838).

``package_hashes`` holds the content hash this run accepted for each package.
The lockfile records it, and a replayed local plugin's install-hint record is
keyed by it, so a second writer could re-key or re-hash a package without the
bytes having been verified. Closed world over ``src/apm_cli``: no assignment,
augmented assignment or deletion through ``<x>.package_hashes`` (item or
attribute), and no mutating method call on it, outside the owner.
"""

from __future__ import annotations

import ast

from scripts.architecture_linter.checks.contracts_lockfile_regular_read import (
    _SCOPES,
    _own_nodes,
)
from scripts.architecture_linter.checks.lexical_shared import python_paths
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import checked_facts, source_text, violation
from scripts.architecture_linter.models import Violation

GUARD_PACKAGE_HASH_WRITER = "install-deployment-package-hash-writer"
_FIELD = "package_hashes"
_OWNER = ("src/apm_cli/install/source_helpers.py", "record_package_digests")
_MUTATORS = frozenset({"update", "setdefault", "pop", "popitem", "clear", "__setitem__"})


def _is_field(node: ast.expr) -> bool:
    return isinstance(node, ast.Attribute) and node.attr == _FIELD


def _written(target: ast.expr) -> bool:
    if isinstance(target, ast.Tuple | ast.List):
        return any(_written(item) for item in target.elts)
    return _is_field(target) or (isinstance(target, ast.Subscript) and _is_field(target.value))


def _writes(tree: ast.Module) -> list[tuple[int, str]]:
    found: list[tuple[int, str]] = []
    for scope in (tree, *(n for n in ast.walk(tree) if isinstance(n, _SCOPES))):
        name = getattr(scope, "name", "<module>")
        for node in _own_nodes(scope):
            if isinstance(node, ast.Assign):
                targets = node.targets
            elif isinstance(node, ast.AugAssign | ast.AnnAssign):
                targets = [node.target]
            elif isinstance(node, ast.Delete):
                targets = node.targets
            elif (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in _MUTATORS
                and _is_field(node.func.value)
            ):
                found.append((node.lineno, name))
                continue
            else:
                continue
            if any(_written(target) for target in targets):
                found.append((node.lineno, name))
    return sorted(found)


def check_package_hash_writer(provider: FactsProvider) -> tuple[Violation, ...]:
    """``ctx.package_hashes`` has one writer: ``record_package_digests``."""
    rule = GUARD_PACKAGE_HASH_WRITER
    findings: list[Violation] = []
    for path in python_paths(provider, under="src/apm_cli/"):
        facts, failures = checked_facts(provider, path, rule, require_python=True)
        findings.extend(failures)
        if failures:
            continue
        text = source_text(facts)
        if _FIELD not in text:
            continue
        for line, scope in _writes(ast.parse(text, filename=path)):
            if (path, scope) == _OWNER:
                continue
            findings.append(
                violation(
                    rule,
                    path,
                    f"line {line}: ctx.package_hashes is written outside "
                    "install/source_helpers.record_package_digests, its only writer (#5838)",
                )
            )
    return tuple(findings)
