"""Guard the one list of shell bookkeeping variables a no-op replay ignores (#6339, #6409).

``install/verdict_env_log.py`` owns ``SHELL_BOOKKEEPING_ENV`` (``verdict_record``
re-exports it, #6491): the variables a shell rewrites on every nesting level or
``cd`` (``SHLVL``, ``_``, ...). The local re-pass record ignores the same
variables, plus ``PWD``. A second copy of the list would drift, and the replay
would miss again in some shells. The guard:

- the owner assigns ``SHELL_BOOKKEEPING_ENV`` a tuple of string literals;
- ``install/local_repass_record.py`` derives ``_VOLATILE_ENV`` from
  ``SHELL_BOOKKEEPING_ENV`` (through ``verdict_record``), and restates none of its
  names;
- no other module under ``src/apm_cli`` restates ``SHLVL``.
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

GUARD_SHELL_BOOKKEEPING_ENV = "install-deployment-shell-bookkeeping-env"
OWNER = "src/apm_cli/install/verdict_env_log.py"
OWNER_NAME = "SHELL_BOOKKEEPING_ENV"
DERIVER = "src/apm_cli/install/local_repass_record.py"
DERIVED_NAME = "_VOLATILE_ENV"
MARKER = "SHLVL"


def _assigned(root: ast.AST, name: str) -> ast.AST | None:
    for node in ast.walk(root):
        if isinstance(node, ast.Assign) and any(
            getattr(target, "id", None) == name for target in node.targets
        ):
            return node.value
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", None) == name:
            return node.value
    return None


def _owner_names(provider: FactsProvider) -> frozenset[str] | None:
    index = provider.tree_index(OWNER)
    if index is None or index.root is None:
        return None
    value = _assigned(index.root, OWNER_NAME)
    if not isinstance(value, ast.Tuple) or not value.elts:
        return None
    if not all(
        isinstance(item, ast.Constant) and isinstance(item.value, str) for item in value.elts
    ):
        return None
    return frozenset(item.value for item in value.elts)


def _strings(node: ast.AST) -> set[str]:
    return {
        item.value
        for item in ast.walk(node)
        if isinstance(item, ast.Constant) and isinstance(item.value, str)
    }


def _derives(value: ast.AST | None) -> bool:
    return value is not None and any(
        isinstance(item, ast.Attribute) and item.attr == OWNER_NAME for item in ast.walk(value)
    )


def _deriver_findings(provider: FactsProvider, names: frozenset[str]) -> list[Violation]:
    index = provider.tree_index(DERIVER)
    if index is None or index.root is None:
        return [_summary(GUARD_SHELL_BOOKKEEPING_ENV, DERIVER, "the re-pass record is missing")]
    findings = []
    if not _derives(_assigned(index.root, DERIVED_NAME)):
        findings.append(
            _summary(
                GUARD_SHELL_BOOKKEEPING_ENV,
                DERIVER,
                f"{DERIVED_NAME} must derive from verdict_record.{OWNER_NAME}",
            )
        )
    restated = sorted(names & _strings(index.root))
    if restated:
        findings.append(
            _summary(
                GUARD_SHELL_BOOKKEEPING_ENV,
                DERIVER,
                f"restates shell bookkeeping {restated}; route them through {OWNER}",
            )
        )
    return findings


def check_shell_bookkeeping_env(provider: FactsProvider) -> tuple[Violation, ...]:
    """One owner lists the shell bookkeeping variables; the re-pass record derives from it."""
    names = _owner_names(provider)
    if names is None:
        return (
            _summary(
                GUARD_SHELL_BOOKKEEPING_ENV,
                OWNER,
                f"{OWNER_NAME} must be a tuple of variable-name literals",
            ),
        )
    findings = _deriver_findings(provider, names)
    for path in _python_paths(provider, _SRC_PREFIX):
        if path in (OWNER, DERIVER):
            continue
        index = provider.tree_index(path)
        if index is not None and index.root is not None and MARKER in _strings(index.root):
            findings.append(
                _summary(
                    GUARD_SHELL_BOOKKEEPING_ENV,
                    path,
                    f"restates {MARKER}; route shell bookkeeping through {OWNER}",
                )
            )
    return tuple(findings)
