"""Guard that the user-link roots come from the target catalog (#5838 D0a, QL).

path_security judges a component above every user-link root from one ``lstat`` of
its name, and lists each directory at or below a root. Which names are probed is
therefore decided by the roots alone, so the roots must be the catalog's harness
roots, never a hand list:

- ``following_user_links`` (the one setter of the roots) is called in ``src/``
  only by :data:`DERIVER` (``enter_user_scope_link_policy``);
- that function derives its roots by iterating ``KNOWN_TARGETS.values()``;
- the roots variable is set only by its owner (``following_user_links``) and
  cleared only by ``user_link_policy``.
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

GUARD_USER_LINK_ROOTS = "install-deployment-user-link-roots-from-catalog"
DERIVER_PATH = "src/apm_cli/integration/user_scope_links.py"
DERIVER = "enter_user_scope_link_policy"
SETTER_PATH = "src/apm_cli/utils/path_security.py"
SETTER = "following_user_links"
CLEARER_PATH = "src/apm_cli/utils/user_link_policy.py"
ROOTS = frozenset({"_USER_LINK_ROOTS", "USER_LINK_ROOTS"})


def _called(node: ast.Call) -> str | None:
    func = node.func
    return func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)


def _enclosing(root: ast.AST) -> dict[int, str]:
    """Each node id -> the name of its innermost enclosing function."""
    owners: dict[int, str] = {}

    def visit(node: ast.AST, owner: str) -> None:
        for child in ast.iter_child_nodes(node):
            name = (
                child.name if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) else owner
            )
            owners[id(child)] = name
            visit(child, name)

    visit(root, "")
    return owners


def _iterates_catalog(function: ast.AST) -> bool:
    for node in ast.walk(function):
        if isinstance(node, ast.For) and isinstance(node.iter, ast.Call):
            func = node.iter.func
            if (
                isinstance(func, ast.Attribute)
                and func.attr == "values"
                and isinstance(func.value, ast.Name)
                and func.value.id == "KNOWN_TARGETS"
            ):
                return True
    return False


def _module_findings(path: str, root: ast.AST) -> list[Violation]:
    findings: list[Violation] = []
    owners = _enclosing(root)
    for node in ast.walk(root):
        if not isinstance(node, ast.Call):
            continue
        name = _called(node)
        owner = owners.get(id(node), "")
        if name == SETTER and path != SETTER_PATH and (path, owner) != (DERIVER_PATH, DERIVER):
            findings.append(
                _summary(
                    GUARD_USER_LINK_ROOTS,
                    path,
                    f"line {node.lineno}: sets the user-link roots outside {DERIVER}",
                )
            )
        if (
            name == "set"
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id in ROOTS
            and (path, owner) not in {(SETTER_PATH, SETTER), (CLEARER_PATH, owner)}
        ):
            findings.append(
                _summary(
                    GUARD_USER_LINK_ROOTS,
                    path,
                    f"line {node.lineno}: writes the user-link roots outside their owner",
                )
            )
    return findings


def check_user_link_roots(provider: FactsProvider) -> tuple[Violation, ...]:
    """The user-link roots, and so the named probes, are the catalog's harness roots."""
    findings: list[Violation] = []
    for path in _python_paths(provider, _SRC_PREFIX):
        index = provider.tree_index(path)
        if index is None or index.root is None:
            continue
        findings.extend(_module_findings(path, index.root))
        if path == DERIVER_PATH:
            function = next(
                (
                    node
                    for node in ast.walk(index.root)
                    if isinstance(node, ast.FunctionDef) and node.name == DERIVER
                ),
                None,
            )
            if function is None or not _iterates_catalog(function):
                findings.append(
                    _summary(
                        GUARD_USER_LINK_ROOTS,
                        path,
                        f"{DERIVER} must derive its roots from KNOWN_TARGETS.values()",
                    )
                )
    return tuple(findings)
