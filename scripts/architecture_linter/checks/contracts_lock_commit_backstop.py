"""Guard the lock-write backstop for an indeterminate commit (#5552).

A commits-API throttle, server error, unreadable answer or unreachable GitHub
API says nothing about the ref, so the resolver records the repository
(``deps/git_reference_resolver.py`` ``_record_unresolved``) and the lockfile
phase refuses, before it builds the lock, any row of that repository without
``resolved_commit`` (``install/phases/lockfile_commit_guard.py``). A row
without its commit and exit 0 is silent integrity loss.
"""

from __future__ import annotations

import ast

from scripts.architecture_linter.checks.contracts_test_shared import _summary
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import checked_facts
from scripts.architecture_linter.models import Rule, Violation

RULE = "contracts-tooling-lock-commit-backstop"
LOCKFILE = "src/apm_cli/install/phases/lockfile.py"
GUARD = "src/apm_cli/install/phases/lockfile_commit_guard.py"
RESOLVER = "src/apm_cli/deps/git_reference_resolver.py"


def _calls(function: ast.AST, name: str) -> list[ast.Call]:
    return [
        node
        for node in ast.walk(function)
        if isinstance(node, ast.Call)
        and (
            (isinstance(node.func, ast.Name) and node.func.id == name)
            or (isinstance(node.func, ast.Attribute) and node.func.attr == name)
        )
    ]


def _function(provider: FactsProvider, path: str, qualname: str, findings: list) -> ast.AST | None:
    facts, failures = checked_facts(provider, path, RULE, require_python=True)
    findings.extend(failures)
    if facts is None or facts.tree_index is None:
        return None
    function = facts.tree_index.function(qualname)
    if function is None:
        findings.append(_summary(RULE, path, f"{qualname} is missing"))
    return function


def _backstop_precedes_build(build: ast.AST) -> bool:
    """``refuse_throttle_unresolved_rows(self.ctx)`` runs before the lock is built."""
    guard = _calls(build, "refuse_throttle_unresolved_rows")
    built = _calls(build, "from_installed_packages")
    return bool(guard and built) and min(c.lineno for c in guard) < min(c.lineno for c in built)


def check_lock_commit_backstop(provider: FactsProvider) -> tuple[Violation, ...]:
    """No lock row is written without its commit after an indeterminate resolution."""
    findings: list[Violation] = []
    build = _function(provider, LOCKFILE, "LockfileBuilder.build_and_save", findings)
    if build is not None and not _backstop_precedes_build(build):
        findings.append(
            _summary(RULE, LOCKFILE, "build_and_save must call the backstop before building")
        )
    guard = _function(provider, GUARD, "refuse_throttle_unresolved_rows", findings)
    if guard is not None:
        text = ast.unparse(guard)
        if (
            "unresolved_commit_repositories()" not in text
            or "throttle_repository_key(dep_ref)" not in text
            or not any(isinstance(node, ast.Raise) for node in ast.walk(guard))
        ):
            findings.append(_summary(RULE, GUARD, "the backstop must refuse a recorded row"))
    resolve = _function(
        provider, RESOLVER, "GitReferenceResolver.resolve_commit_sha_for_ref", findings
    )
    if resolve is not None and not _calls(resolve, "_record_unresolved"):
        findings.append(
            _summary(RULE, RESOLVER, "an indeterminate commits-API failure must be recorded")
        )
    return tuple(findings)


RULES = (
    Rule(
        id=RULE,
        group="contracts_tests",
        guard_ids=(RULE,),
        description="No lock row lacks its commit after an indeterminate resolution.",
        check=check_lock_commit_backstop,
    ),
)
