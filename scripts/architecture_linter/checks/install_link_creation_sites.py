"""Guard the closed set of modules that create links (#5838 D0a, AUD D0a-1).

Path resolution's link-free proofs and path_security's named home probes are
per-command answers that must not outlive a link APM itself creates. Every link
creation calls ``release_held`` first, which drops both (the held-directory rule
holds each site in :data:`LINK_CREATORS` to that). This guard keeps the set of
creators closed: ``os.symlink`` (also through ``import ... as`` or ``from os
import``) and ``<path>.symlink_to(...)`` appear in no other module, so a new one
joins the list, and the release rule, by review.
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

GUARD_LINK_CREATION_SITES = "install-deployment-link-creation-sites"
LINK_CREATORS = frozenset(
    {
        "src/apm_cli/install/deploy_snapshot.py",
        "src/apm_cli/install/journal_modes.py",
        "src/apm_cli/utils/file_ops.py",
    }
)


def _symlink_names(root: ast.AST) -> tuple[set[str], set[str]]:
    """Local names bound to the ``os`` module and to ``os.symlink``."""
    modules, functions = {"os"}, set()
    for node in ast.walk(root):
        if isinstance(node, ast.Import):
            modules.update(a.asname or a.name for a in node.names if a.name == "os")
        elif isinstance(node, ast.ImportFrom) and node.module == "os":
            functions.update(a.asname or a.name for a in node.names if a.name == "symlink")
    return modules, functions


def _link_creations(root: ast.AST) -> list[int]:
    modules, functions = _symlink_names(root)
    lines = []
    for node in ast.walk(root):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if (
            (isinstance(func, ast.Attribute) and func.attr == "symlink_to")
            or (
                isinstance(func, ast.Attribute)
                and func.attr == "symlink"
                and isinstance(func.value, ast.Name)
                and func.value.id in modules
            )
            or (isinstance(func, ast.Name) and func.id in functions)
        ):
            lines.append(node.lineno)
    return lines


def check_link_creation_sites(provider: FactsProvider) -> tuple[Violation, ...]:
    """Only the closed list of modules creates links."""
    findings: list[Violation] = []
    for path in _python_paths(provider, _SRC_PREFIX):
        if path in LINK_CREATORS:
            continue
        index = provider.tree_index(path)
        if index is None or index.root is None:
            continue
        findings.extend(
            _summary(
                GUARD_LINK_CREATION_SITES,
                path,
                f"line {line}: creates a link outside the closed list of link creators "
                "(each releases held proofs and named probes first)",
            )
            for line in _link_creations(index.root)
        )
    return tuple(findings)
