"""apm.yml round-trip rewrites keep the file's leading UTF-8 BOM (#6774).

``utils/yaml_io.yaml_roundtrip_for`` is the one place that decides whether a
rewrite re-emits a byte order mark: the one the file carries now, never a new
one. Closed world over ``src/apm_cli``: no module but the owner renders
round-trip YAML with ``yaml_roundtrip_to_str`` (which never writes a BOM), and
each round-trip ``apm.yml`` writer renders through ``yaml_roundtrip_for``.
"""

from __future__ import annotations

import ast

from scripts.architecture_linter.checks.lexical_shared import python_paths
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import checked_facts, source_text, violation
from scripts.architecture_linter.models import Rule, Violation

BOM_RULE = "contracts-tooling-yaml-roundtrip-bom"
_OWNER = "src/apm_cli/utils/yaml_io.py"
_RENDER = "yaml_roundtrip_to_str"
_KEEPER = "yaml_roundtrip_for"
# (file, function): every round-trip apm.yml writer renders through the keeper.
_WRITERS = (
    (_OWNER, "dump_yaml_roundtrip"),
    ("src/apm_cli/install/manifest_journal.py", "publish_journaled_manifest"),
    ("src/apm_cli/adopt/manifest_edit.py", "write_manifest"),
)


def _names(node: ast.AST, name: str) -> bool:
    if isinstance(node, ast.ImportFrom):
        return any(alias.name == name for alias in node.names)
    if isinstance(node, ast.Attribute):
        return node.attr == name
    return isinstance(node, ast.Name) and node.id == name


def _tree(
    provider: FactsProvider, path: str, needle: str
) -> tuple[ast.Module | None, list[Violation]]:
    """*path*'s syntax tree, or None when its text never names *needle*."""
    facts, failures = checked_facts(provider, path, BOM_RULE, require_python=True)
    if failures:
        return None, list(failures)
    text = source_text(facts)
    return (ast.parse(text, filename=path) if needle in text else None), []


def check_yaml_roundtrip_bom(provider: FactsProvider) -> tuple[Violation, ...]:
    """Round-trip YAML is rendered for a file only by the BOM keeper."""
    findings: list[Violation] = []
    for path in python_paths(provider, under="src/apm_cli/"):
        if path == _OWNER:
            continue
        tree, failures = _tree(provider, path, _RENDER)
        findings.extend(failures)
        if tree is None:
            continue
        findings.extend(
            violation(
                BOM_RULE,
                path,
                f"{_RENDER} drops a manifest's BOM; render a file's next text with "
                f"utils/yaml_io.{_KEEPER}",
                line=node.lineno,
                column=node.col_offset + 1,
            )
            for node in ast.walk(tree)
            if _names(node, _RENDER)
        )
    for path, function in _WRITERS:
        tree, failures = _tree(provider, path, function)
        findings.extend(failures)
        if tree is None:
            findings.append(violation(BOM_RULE, path, f"missing apm.yml writer {function}"))
            continue
        writer = next(
            (
                node
                for node in ast.walk(tree)
                if isinstance(node, ast.FunctionDef) and node.name == function
            ),
            None,
        )
        if writer is None:
            findings.append(violation(BOM_RULE, path, f"missing apm.yml writer {function}"))
        elif not any(
            isinstance(node, ast.Call) and _names(node.func, _KEEPER) for node in ast.walk(writer)
        ):
            findings.append(
                violation(BOM_RULE, path, f"{function} must render through yaml_io.{_KEEPER}")
            )
    return tuple(findings)


RULES = (
    Rule(
        BOM_RULE,
        "contracts_tests",
        (BOM_RULE,),
        "apm.yml round-trip rewrites render through yaml_io.yaml_roundtrip_for, which keeps "
        "the file's BOM.",
        check_yaml_roundtrip_bom,
    ),
)
