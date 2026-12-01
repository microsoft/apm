"""Guard the lock-write backstop for an indeterminate commit (#5552).

A commits-API throttle, server error, unreadable answer or unreachable API
says nothing about the ref, so on every host except Artifactory the resolver
falls back to the origin's ref listing and, when that fails, records the
repository (``deps/git_reference_resolver.py`` ``_record_unresolved``) and the lockfile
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
    findings.extend(_resolver_findings(provider))
    return tuple(findings)


def _host_gated_returns(function: ast.AST) -> bool:
    """Whether a branch returns early on the GitHub-family test (every host is in scope)."""
    return any(
        isinstance(node, ast.If)
        and "github_family" in ast.unparse(node.test)
        and any(isinstance(child, ast.Return) for child in ast.walk(node))
        for node in ast.walk(function)
    )


def _resolver_findings(provider: FactsProvider) -> list[Violation]:
    """Every non-Artifactory host resolves through the API or the listing, or is recorded."""
    findings: list[Violation] = []
    resolve = _function(
        provider, RESOLVER, "GitReferenceResolver.resolve_commit_sha_for_ref", findings
    )
    listing = _function(provider, RESOLVER, "GitReferenceResolver._resolve_by_listing", findings)
    throttled = _function(
        provider, RESOLVER, "GitReferenceResolver._resolve_after_throttle", findings
    )
    if resolve is not None and (
        not _calls(resolve, "_resolve_by_listing") or not _calls(resolve, "_resolve_after_throttle")
    ):
        findings.append(
            _summary(RULE, RESOLVER, "an indeterminate commits-API failure must reach the listing")
        )
    if listing is not None and not _calls(listing, "_record_unresolved"):
        findings.append(_summary(RULE, RESOLVER, "a failed listing must be recorded"))
    if resolve is not None and "is_azure_devops()" in ast.unparse(resolve):
        findings.append(_summary(RULE, RESOLVER, "only Artifactory may skip commit resolution"))
    for function in (resolve, throttled):
        if function is not None and _host_gated_returns(function):
            findings.append(
                _summary(RULE, RESOLVER, "commit resolution must not return early per host family")
            )
    return findings


RULES = (
    Rule(
        id=RULE,
        group="contracts_tests",
        guard_ids=(RULE,),
        description="No lock row lacks its commit after an indeterminate resolution.",
        check=check_lock_commit_backstop,
    ),
)
