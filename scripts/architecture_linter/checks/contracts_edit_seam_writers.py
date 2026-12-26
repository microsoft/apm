"""Every apm.yml or consent writer declares an edit seam (Law B, R9).

``contracts-tests-edit-seam-writers``: a writer is a function under ``src/apm_cli/``
(outside the YAML I/O owner) that calls an apm.yml write primitive: the round-trip
renderer ``yaml_roundtrip_for``, ``dump_yaml_roundtrip``, ``publish_journaled_manifest``,
the transaction route ``journal_manifest_write``, ``write_manifest`` or the consent
writer ``write_project_executables``. Each writer must be a key of ``WRITER_SEAMS``
(mapped to a registered edit point phase: a kill point phase or one of the
registry's own seams) or of ``WRITER_GAPS`` (with a nonblank reason)
in ``tests/lifecycle/crash/edit_points.py``; and every key must name a writer that
still exists, so the declarations never go stale.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable

from scripts.architecture_linter.checks.contracts_journal_kill_points import (
    REGISTRY as KILL_REGISTRY,
)
from scripts.architecture_linter.checks.contracts_journal_kill_points import registered_phases
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import checked_facts, violation
from scripts.architecture_linter.models import Rule, Violation

RULE_ID = "contracts-tests-edit-seam-writers"
REGISTRY = "tests/lifecycle/crash/edit_points.py"
_SOURCE = "src/apm_cli/"
_YAML_OWNER = "src/apm_cli/utils/yaml_io.py"
_PRIMITIVES = frozenset(
    {
        "yaml_roundtrip_for",
        "dump_yaml_roundtrip",
        "publish_journaled_manifest",
        "journal_manifest_write",
        "write_manifest",
        "write_project_executables",
    }
)
# The registry's own seams beside the kill point phases.
_OWN_SEAMS = ("DEFERRED_COMMIT", "TEAM_SET_WRITE", "CONSENT_WRITE", "PATCH_WRITE")


def _module_of(path: str) -> str:
    return path.removeprefix("src/").removesuffix(".py").replace("/", ".")


def _calls_primitive(body: Iterable[ast.AST]) -> bool:
    stack = list(body)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        if isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
            if name in _PRIMITIVES:
                return True
        stack.extend(ast.iter_child_nodes(node))
    return False


def writers(path: str, top_level: Iterable[ast.AST]) -> dict[str, int]:
    """``module:qualname`` -> line, for every apm.yml writer defined in one source file."""
    module = _module_of(path)
    found: dict[str, int] = {}
    stack: list[tuple[ast.AST, tuple[str, ...]]] = [(node, ()) for node in top_level]
    while stack:
        node, outer = stack.pop()
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        qual = (*outer, node.name)
        if not isinstance(node, ast.ClassDef) and _calls_primitive(node.body):
            found[f"{module}:{'.'.join(qual)}"] = node.lineno
        stack.extend((child, qual) for child in node.body)
    return found


def _declarations(top_level: Iterable[ast.AST]) -> tuple[dict[str, str], dict[str, ast.AST]]:
    """String constants, and the ``WRITER_SEAMS`` / ``WRITER_GAPS`` dict literals."""
    constants: dict[str, str] = {}
    tables: dict[str, ast.AST] = {}
    for node in top_level:
        target = value = None
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target, value = node.targets[0], node.value
        elif isinstance(node, ast.AnnAssign):
            target, value = node.target, node.value
        if not isinstance(target, ast.Name) or value is None:
            continue
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            constants[target.id] = value.value
        elif target.id in {"WRITER_SEAMS", "WRITER_GAPS"}:
            tables[target.id] = value
    return constants, tables


def _entries(table: ast.AST | None, constants: dict[str, str]) -> dict[str, tuple[str | None, int]]:
    """Key -> (resolved string value or None, line) for a dict literal."""
    if not isinstance(table, ast.Dict):
        return {}
    entries: dict[str, tuple[str | None, int]] = {}
    for key, value in zip(table.keys, table.values, strict=True):
        if not (isinstance(key, ast.Constant) and isinstance(key.value, str)):
            continue
        if isinstance(value, ast.Name):
            resolved = constants.get(value.id)
        elif isinstance(value, ast.Constant) and isinstance(value.value, str):
            resolved = value.value
        else:
            resolved = None
        entries[key.value] = (resolved, key.lineno)
    return entries


def _source_writers(provider: FactsProvider) -> tuple[dict[str, tuple[str, int]], list[Violation]]:
    found: dict[str, tuple[str, int]] = {}
    failures_out: list[Violation] = []
    for path in sorted(
        p
        for p in provider.inventory
        if p.startswith(_SOURCE) and p.endswith(".py") and p != _YAML_OWNER
    ):
        facts, failures = checked_facts(provider, path, RULE_ID, require_python=True)
        if failures:
            failures_out.extend(failures)
            continue
        if facts.tree_index is None:
            continue
        for writer, line in writers(path, facts.tree_index.module_children()).items():
            found[writer] = (path, line)
    return found, failures_out


def _check(provider: FactsProvider) -> Iterable[Violation]:
    found, findings = _source_writers(provider)
    facts, failures = checked_facts(provider, REGISTRY, RULE_ID, require_python=True)
    kill_facts, kill_failures = checked_facts(provider, KILL_REGISTRY, RULE_ID, require_python=True)
    if failures or kill_failures or facts.tree_index is None or kill_facts.tree_index is None:
        return [*findings, *failures, *kill_failures]
    constants, tables = _declarations(facts.tree_index.module_children())
    kill_index = kill_facts.tree_index
    phases = set(registered_phases(kill_index.module_children(), kill_index.nodes))
    phases |= {constants[name] for name in _OWN_SEAMS if name in constants}
    seams = _entries(tables.get("WRITER_SEAMS"), constants)
    gaps = _entries(tables.get("WRITER_GAPS"), constants)
    for writer in sorted(set(found) - set(seams) - set(gaps)):
        path, line = found[writer]
        findings.append(
            violation(
                RULE_ID,
                path,
                f"apm.yml writer {writer} declares no edit seam: map it in WRITER_SEAMS "
                f"(or WRITER_GAPS with a reason) in {REGISTRY}",
                line=line,
            )
        )
    for writer in sorted((set(seams) | set(gaps)) - set(found)):
        line = (seams.get(writer) or gaps[writer])[1]
        findings.append(
            violation(
                RULE_ID,
                REGISTRY,
                f"{writer} names no apm.yml writer: remove it or fix the name",
                line=line,
            )
        )
    for writer, (phase, line) in sorted(seams.items()):
        if phase not in phases:
            findings.append(
                violation(
                    RULE_ID,
                    REGISTRY,
                    f"{writer} maps to {phase!r}, which is no edit point phase",
                    line=line,
                )
            )
    for writer, (reason, line) in sorted(gaps.items()):
        if not (reason and reason.strip()):
            findings.append(
                violation(
                    RULE_ID,
                    REGISTRY,
                    f"{writer} gives no reason in WRITER_GAPS: name the missing edit scenario",
                    line=line,
                )
            )
    for writer in sorted(set(seams) & set(gaps)):
        findings.append(
            violation(
                RULE_ID,
                REGISTRY,
                f"{writer} is both a seam and a gap",
                line=gaps[writer][1],
            )
        )
    return findings


RULES = (
    Rule(
        RULE_ID,
        "contracts_tests",
        (RULE_ID,),
        "Every apm.yml or consent writer under src/apm_cli/ declares an edit seam in "
        "tests/lifecycle/crash/edit_points.py (WRITER_SEAMS, or WRITER_GAPS with a reason), "
        "and every declaration names a writer that exists.",
        _check,
    ),
)
