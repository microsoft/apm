"""Guard the one owner of the verified-state record primitives (#5838 L3, car A).

``install/verdict_core.py`` owns the no-follow read, the tagged HMAC digest, the
output tee and the build identity. The guard is closed-world:

- no other module under ``src/apm_cli`` defines one of the owned primitives
  (a second implementation is a split authority);
- ``install/verdict_record.py`` keeps its private compatibility names only as
  plain aliases of the owner (``_name = _core.name``);
- only :data:`IMPORTERS` import the owner module.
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

GUARD_VERDICT_CORE_OWNER = "install-deployment-verdict-core-owner"
OWNER = "src/apm_cli/install/verdict_core.py"
OWNER_MODULE = "apm_cli.install.verdict_core"
ALIASES_PATH = "src/apm_cli/install/verdict_record.py"
# verdict_record's private name -> the owner's public name.
ALIASES = {
    "FROZEN_MANIFEST": "FROZEN_MANIFEST",
    "_Digest": "Digest",
    "_Tee": "Tee",
    "_build_identity": "build_identity",
    "_compute_build_identity": "compute_build_identity",
    "_installed_record": "installed_record",
    "_read_nofollow": "read_nofollow",
    "_tree": "tree",
    "_walk_files": "walk_files",
    "reset_build_identity": "reset_build_identity",
}
# Names distinctive enough that a definition elsewhere is a second implementation.
OWNED_DEFINITIONS = frozenset(
    {
        "FROZEN_MANIFEST",
        "_frozen_manifest",
        "frozen_manifest",
        "Digest",
        "_Digest",
        "Tee",
        "_Tee",
        "build_identity",
        "_build_identity",
        "compute_build_identity",
        "_compute_build_identity",
        "installed_record",
        "_installed_record",
        "read_nofollow",
        "_read_nofollow",
    }
)
# The closed list of modules that import the owner (the local re-pass record is #6053).
IMPORTERS = frozenset({ALIASES_PATH, "src/apm_cli/install/local_repass_record.py"})


def _imports_owner(root: ast.AST) -> bool:
    for node in ast.walk(root):
        if isinstance(node, ast.Import) and any(a.name == OWNER_MODULE for a in node.names):
            return True
        if isinstance(node, ast.ImportFrom):
            if node.module == OWNER_MODULE:
                return True
            if node.module == "apm_cli.install" and any(
                alias.name == "verdict_core" for alias in node.names
            ):
                return True
    return False


def _is_owner_alias(value: ast.AST | None) -> bool:
    """``_core.<name>``: the alias shim's plain re-export of the owner (checked by name below)."""
    return (
        isinstance(value, ast.Attribute)
        and isinstance(value.value, ast.Name)
        and value.value.id == "_core"
    )


_SCOPE_BLOCKS = (
    ast.If,
    ast.Try,
    ast.With,
    ast.AsyncWith,
    ast.For,
    ast.AsyncFor,
    ast.While,
    ast.Match,
)
if hasattr(ast, "TryStar"):
    _SCOPE_BLOCKS = (*_SCOPE_BLOCKS, ast.TryStar)


def _module_statements(root: ast.AST) -> list[ast.stmt]:
    """Every statement that runs at module scope: the body and every if/try/with/
    for/while/match block under it (Gate D T1, V2), never a def or class body."""
    found: list[ast.stmt] = []
    pending = list(getattr(root, "body", ()))
    while pending:
        node = pending.pop(0)
        found.append(node)
        if isinstance(node, _SCOPE_BLOCKS):
            for field in ("body", "orelse", "finalbody"):
                pending.extend(getattr(node, field, ()))
            for handler in getattr(node, "handlers", ()):
                pending.extend(handler.body)
            for case in getattr(node, "cases", ()):
                pending.extend(case.body)
    return found


_NEW_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)


def _module_expression_bindings(node: ast.stmt) -> list[str]:
    """Names a module-scope statement binds inside its own expressions: assignment
    expressions (Gate D V3) and match capture patterns (V2). Nested statements are
    visited on their own; def, class and lambda bodies are another scope."""
    names: list[str] = []
    pending: list[ast.AST] = [
        child for child in ast.iter_child_nodes(node) if not isinstance(child, ast.stmt)
    ]
    while pending:
        current = pending.pop()
        if isinstance(current, _NEW_SCOPES):
            continue
        if isinstance(current, ast.NamedExpr):
            names.extend(_names(current.target))
        elif isinstance(current, (ast.MatchAs, ast.MatchStar)) and current.name:
            names.append(current.name)
        elif isinstance(current, ast.MatchMapping) and current.rest:
            names.append(current.rest)
        pending.extend(
            child for child in ast.iter_child_nodes(current) if not isinstance(child, ast.stmt)
        )
    return names


def _module_bindings(root: ast.AST) -> list[tuple[str, ast.AST | None]]:
    """(name, value) for every module-scope binding: plain, annotated (Gate D T2)
    and augmented assignments, loop and ``with`` targets, assignment expressions
    and match captures (V2, V3). A value of ``None`` is never a plain alias."""
    bindings: list[tuple[str, ast.AST | None]] = []
    for node in _module_statements(root):
        bindings.extend((name, None) for name in _module_expression_bindings(node))
        if isinstance(node, ast.Assign):
            for target in node.targets:
                bindings.extend((name, node.value) for name in _names(target))
        elif isinstance(node, ast.AnnAssign):
            bindings.extend((name, node.value) for name in _names(node.target))
        elif isinstance(node, (ast.AugAssign, ast.For, ast.AsyncFor)):
            bindings.extend((name, None) for name in _names(node.target))
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                if item.optional_vars is not None:
                    bindings.extend((name, None) for name in _names(item.optional_vars))
    return bindings


def _names(target: ast.AST) -> list[str]:
    if isinstance(target, ast.Name):
        return [target.id]
    if isinstance(target, (ast.Tuple, ast.List)):
        return [name for element in target.elts for name in _names(element)]
    return []


def _plain_alias(name: str, value: ast.AST | None) -> bool:
    """``name = _core.<its own public name>``: the only binding the shim may make."""
    return _is_owner_alias(value) and ALIASES.get(name) == value.attr  # type: ignore[union-attr]


def _defined(root: ast.AST, *, alias_shim: bool = False) -> list[str]:
    """Owned names a module defines: a def/class anywhere, or any module-scope
    binding (in an if/try/with/for/while block too).

    A binding (a lambda, ``functools.partial``, another callable) is a
    definition. Only the alias shim may bind an owned name, and only as its own
    plain ``_core.<name>`` alias (:func:`_alias_findings`).
    """
    names = [
        node.name
        for node in ast.walk(root)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        and node.name in OWNED_DEFINITIONS
    ]
    names.extend(
        name
        for name, value in _module_bindings(root)
        if name in OWNED_DEFINITIONS and not (alias_shim and _plain_alias(name, value))
    )
    return names


def _alias_findings(root: ast.AST) -> list[Violation]:
    """Each private name is bound, everywhere at module scope, only as its plain alias."""
    bound: dict[str, list[bool]] = {}
    for name, value in _module_bindings(root):
        if name in ALIASES:
            bound.setdefault(name, []).append(_plain_alias(name, value))
    return [
        _summary(
            GUARD_VERDICT_CORE_OWNER,
            ALIASES_PATH,
            f"{name} must be bound only as the plain alias '{name} = _core.{public}'",
        )
        for name, public in sorted(ALIASES.items())
        if not bound.get(name) or not all(bound[name])
    ]


def check_verdict_core_owner(provider: FactsProvider) -> tuple[Violation, ...]:
    """The record primitives have one implementation, one alias shim and closed importers."""
    findings: list[Violation] = []
    for path in _python_paths(provider, _SRC_PREFIX):
        if path == OWNER:
            continue
        index = provider.tree_index(path)
        if index is None or index.root is None:
            continue
        for name in _defined(index.root, alias_shim=path == ALIASES_PATH):
            findings.append(
                _summary(
                    GUARD_VERDICT_CORE_OWNER,
                    path,
                    f"{name} re-implements a record primitive; import it from {OWNER}",
                )
            )
        if path not in IMPORTERS and _imports_owner(index.root):
            findings.append(
                _summary(
                    GUARD_VERDICT_CORE_OWNER,
                    path,
                    f"imports {OWNER_MODULE} outside the closed importer list",
                )
            )
        if path == ALIASES_PATH:
            findings.extend(_alias_findings(index.root))
    return tuple(findings)
