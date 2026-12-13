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


def _defined(root: ast.AST, *, alias_shim: bool = False) -> list[str]:
    """Owned names a module defines: a def/class anywhere, or a module-level binding.

    A module-level ``name = ...`` (a lambda, ``functools.partial``, another
    callable) is a definition too. Only the alias shim may bind an owned name,
    and only as a plain ``_core.<name>`` alias (:func:`_alias_findings`).
    """
    names = [
        node.name
        for node in ast.walk(root)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        and node.name in OWNED_DEFINITIONS
    ]
    for node in getattr(root, "body", ()):
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign):
            targets, value = [node.target], node.value
        else:
            continue
        if alias_shim and _is_owner_alias(value):
            continue
        names.extend(
            target.id
            for target in targets
            if isinstance(target, ast.Name) and target.id in OWNED_DEFINITIONS
        )
    return names


def _alias_findings(root: ast.AST) -> list[Violation]:
    bound: dict[str, str | None] = {}
    for node in getattr(root, "body", ()):
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            if isinstance(target, ast.Name) and target.id in ALIASES:
                value = node.value
                bound[target.id] = value.attr if _is_owner_alias(value) else None
    return [
        _summary(
            GUARD_VERDICT_CORE_OWNER,
            ALIASES_PATH,
            f"{name} must be the plain alias '{name} = _core.{public}'",
        )
        for name, public in sorted(ALIASES.items())
        if bound.get(name) != public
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
