"""Guard the one answer to "is this root the user scope's HOME?" for content scanners (#6054).

At user scope the synthetic local package is rooted at HOME, but HOME's own top
level is never content; a project rooted at HOME is project scope and keeps it.
``core/scope.py`` owns that answer: ``get_source_root(InstallScope.USER)`` records
the root the command reads, and ``is_user_scope_source_root`` is the one
predicate. The guard is closed-world:

- ``get_source_root`` records the user scope's source root;
- each local-content scanner asks the predicate (:data:`SCANNERS`);
- no other module defines the predicate or a path-only HOME test, or names
  the owner's memo;
- no caller hands a scanner a HOME it derived itself (``Path.home()``,
  ``expanduser``): a user-scope root comes from ``get_source_root``.
"""

from __future__ import annotations

import ast

from scripts.architecture_linter.checks.contracts_test_shared import _summary
from scripts.architecture_linter.checks.install_deployment_shared import (
    _SRC_PREFIX,
    _python_paths,
)
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.models import Violation

GUARD_USER_SCOPE_SOURCE_ROOT = "install-deployment-user-scope-source-root"
OWNER = "src/apm_cli/core/scope.py"
PREDICATE = "is_user_scope_source_root"
RECORDER = "_record_user_scope_source_root"
MEMO_NAME = "user-scope-source-roots"
# The predicate's owner and the retired path-only form (#6055 Gate A).
OWNED_DEFINITIONS = frozenset({PREDICATE, RECORDER, "is_user_home"})
# file -> the function that scans a package root's own top level.
SCANNERS = {
    "src/apm_cli/integration/base_integrator.py": "find_files_by_glob",
    "src/apm_cli/integration/hook_integrator.py": "find_hook_files",
    "src/apm_cli/install/deployable_source_plan.py": "add_direct_matching_files",
}
# Calls whose first argument is the root a scanner lists.
ROOT_TAKERS = frozenset(
    {"find_files_by_glob", "find_hook_files", "build_project_local_package_info"}
)


def _called_name(node: ast.Call) -> str | None:
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _function(root: ast.AST, name: str) -> ast.AST | None:
    for node in ast.walk(root):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return node
    return None


def _calls(scope: ast.AST, name: str) -> bool:
    return any(
        isinstance(node, ast.Call) and _called_name(node) == name for node in ast.walk(scope)
    )


def _derives_home(expression: ast.AST) -> bool:
    """``Path.home()``, ``os.path.expanduser(...)`` or ``<path>.expanduser()`` anywhere in it."""
    for node in ast.walk(expression):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr == "home" and not node.args:
                return True
            if node.func.attr == "expanduser":
                return True
    return False


def _required_findings(provider: FactsProvider) -> list[Violation]:
    findings: list[Violation] = []
    required = {
        OWNER: ("get_source_root", RECORDER),
        **{p: (f, PREDICATE) for p, f in SCANNERS.items()},
    }
    for path, (function, callee) in sorted(required.items()):
        index = provider.tree_index(path)
        scope = _function(index.root, function) if index is not None and index.root else None
        if scope is None or not _calls(scope, callee):
            findings.append(
                _summary(
                    GUARD_USER_SCOPE_SOURCE_ROOT,
                    path,
                    f"{function} must call {callee} (the user scope's source root, {OWNER})",
                )
            )
    return findings


def _defined(root: ast.AST) -> list[str]:
    """Owned names defined anywhere: a def, or a binding (``name = lambda ...``)."""
    names: list[str] = []
    for node in ast.walk(root):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            names.append(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names.extend(target.id for target in targets if isinstance(target, ast.Name))
    return [name for name in names if name in OWNED_DEFINITIONS]


def _module_findings(path: str, root: ast.AST) -> list[Violation]:
    findings = [
        _summary(
            GUARD_USER_SCOPE_SOURCE_ROOT,
            path,
            f"{name} re-decides whether a root is the user scope's HOME; ask {OWNER}",
        )
        for name in _defined(root)
    ]
    if any(isinstance(node, ast.Constant) and node.value == MEMO_NAME for node in ast.walk(root)):
        findings.append(
            _summary(GUARD_USER_SCOPE_SOURCE_ROOT, path, f"names the owner's memo {MEMO_NAME!r}")
        )
    findings.extend(
        _summary(
            GUARD_USER_SCOPE_SOURCE_ROOT,
            path,
            f"line {node.lineno}: {_called_name(node)} gets a HOME derived outside "
            "get_source_root(InstallScope.USER)",
        )
        for node in ast.walk(root)
        if isinstance(node, ast.Call)
        and _called_name(node) in ROOT_TAKERS
        and node.args
        and _derives_home(node.args[0])
    )
    return findings


def check_user_scope_source_root(provider: FactsProvider) -> tuple[Violation, ...]:
    """HOME's top level is excluded only for the user scope, through one owner predicate."""
    findings = _required_findings(provider)
    for path in _python_paths(provider, _SRC_PREFIX):
        if path == OWNER:
            continue
        index = provider.tree_index(path)
        if index is None or index.root is None:
            continue
        findings.extend(_module_findings(path, index.root))
    return tuple(findings)
