"""Every journaled phase registers a kill point (#5515 O18).

``contracts-tests-journal-kill-points``: a journal phase is a public method of
a top-level ``*Journal`` class under ``src/apm_cli/`` (properties excluded).
Each one must be a ``KillPoint(<module>, "<Class.method>", <scenario>)`` in
``tests/lifecycle/crash/kill_points.py``, so the crash grid SIGKILLs the process
on both sides of it; and every registered kill point must name a phase that
still exists. Module arguments may be string literals or module-level string
constants of the registry.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable

from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import checked_facts, violation
from scripts.architecture_linter.models import Rule, Violation

RULE_ID = "contracts-tests-journal-kill-points"
REGISTRY = "tests/lifecycle/crash/kill_points.py"
_SOURCE = "src/apm_cli/"
_SUFFIX = "Journal"


def _module_of(path: str) -> str:
    return path.removeprefix("src/").removesuffix(".py").replace("/", ".")


def _is_property(node: ast.FunctionDef) -> bool:
    return any(
        (isinstance(d, ast.Name) and d.id == "property")
        or (isinstance(d, ast.Attribute) and d.attr in {"setter", "getter", "deleter"})
        for d in node.decorator_list
    )


def journal_phases(path: str, top_level: Iterable[ast.AST]) -> dict[str, int]:
    """``module:Class.method`` -> line, for every phase defined in one source file."""
    module = _module_of(path)
    phases: dict[str, int] = {}
    for node in top_level:
        if not (isinstance(node, ast.ClassDef) and node.name.endswith(_SUFFIX)):
            continue
        for item in node.body:
            if (
                isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
                and not item.name.startswith("_")
                and not _is_property(item)
            ):
                phases[f"{module}:{node.name}.{item.name}"] = item.lineno
    return phases


def registered_phases(top_level: Iterable[ast.AST], nodes: Iterable[ast.AST]) -> dict[str, int]:
    """``module:Class.method`` -> line, for every ``KillPoint(...)`` in the registry."""
    constants = {
        target.id: node.value.value
        for node in top_level
        if isinstance(node, ast.Assign)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    found: dict[str, int] = {}
    for node in nodes:
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "KillPoint"
            and len(node.args) >= 2
        ):
            continue
        module, qualname = node.args[0], node.args[1]
        if isinstance(module, ast.Name):
            module_text = constants.get(module.id)
        elif isinstance(module, ast.Constant) and isinstance(module.value, str):
            module_text = module.value
        else:
            module_text = None
        if module_text and isinstance(qualname, ast.Constant) and isinstance(qualname.value, str):
            found[f"{module_text}:{qualname.value}"] = node.lineno
    return found


def _check(provider: FactsProvider) -> Iterable[Violation]:
    findings: list[Violation] = []
    phases: dict[str, tuple[str, int]] = {}
    for path in sorted(
        p for p in provider.inventory if p.startswith(_SOURCE) and p.endswith(".py")
    ):
        facts, failures = checked_facts(provider, path, RULE_ID, require_python=True)
        if failures:
            findings.extend(failures)
            continue
        if facts.tree_index is None or not any(
            d.kind == "class" and d.name.endswith(_SUFFIX) for d in facts.definitions
        ):
            continue
        for phase, line in journal_phases(path, facts.tree_index.module_children()).items():
            phases[phase] = (path, line)
    facts, failures = checked_facts(provider, REGISTRY, RULE_ID, require_python=True)
    if failures or facts.tree_index is None:
        return [*findings, *failures]
    index = facts.tree_index
    registered = registered_phases(index.module_children(), index.nodes)
    for phase in sorted(set(phases) - set(registered)):
        path, line = phases[phase]
        findings.append(
            violation(
                RULE_ID,
                path,
                f"journal phase {phase} has no kill point: register "
                f"KillPoint(module, qualname, scenario) in {REGISTRY}",
                line=line,
            )
        )
    for phase in sorted(set(registered) - set(phases)):
        findings.append(
            violation(
                RULE_ID,
                REGISTRY,
                f"kill point {phase} names no journal phase: remove it or fix the name",
                line=registered[phase],
            )
        )
    return findings


RULES = (
    Rule(
        RULE_ID,
        "contracts_tests",
        (RULE_ID,),
        "Every public method of a *Journal class under src/apm_cli/ has a kill point in "
        "tests/lifecycle/crash/kill_points.py, and every kill point names a journal phase.",
        _check,
    ),
)
