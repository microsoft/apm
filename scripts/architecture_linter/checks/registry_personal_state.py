"""Closed-world readers of personal skill state (``personal-skill-selection``, #5757).

Personal selections (``apm_cli/personal``) and the checkout record they write
are private to one developer and one checkout. CI, ``apm install``,
``apm audit`` and ``apm pack`` must never depend on them. This rule keeps
the static shape that promise depends on: only ``apm profile``
(``commands/profile.py``), the ``apm list`` personal layer
(``lens/personal_layer.py``), the audit scanner's exclusion of exactly the
recorded personal copies (``security/file_scanner.py``, #6490) and the
``personal`` package itself import ``apm_cli.personal``, and only
``lens/inventory.py`` imports the personal layer.

The per-clone state folder ``<git-dir>/apm/`` has one owner,
``personal/store.py``: other per-clone state (the personal harness overlay,
once-per-clone notices) is a file there reached only through
``checkout_state_file``. So no other module builds a ``<git-dir>/apm`` path,
and the overlay may import only that accessor and ``find_checkout``. The one
named exception is the released-sources record (``core/released_sources.py``,
#6571), which keeps its own ``released-sources/`` subfolder there.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterable

from scripts.architecture_linter.checks.registry_shared import GROUP, _python_paths
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import checked_facts, violation
from scripts.architecture_linter.models import Rule, Violation

_RULE_ID = "registry_delegation.personal_state_readers"
_SRC = "src/apm_cli/"
_PACKAGE = "src/apm_cli/personal/"
_PERSONAL_READERS = frozenset(
    {
        "src/apm_cli/commands/profile.py",
        "src/apm_cli/lens/personal_layer.py",
        # Only to leave this checkout's personal copies out of audit (#6490).
        "src/apm_cli/security/file_scanner.py",
    }
)
_LAYER_READERS = frozenset({"src/apm_cli/lens/inventory.py"})
# Modules that keep their own per-clone state file through the store's accessor,
# and the only store names they may import (never the personal skill record).
_STATE_FILE_USERS = frozenset({"src/apm_cli/install/overlay_state.py"})
_STATE_FILE_NAMES = frozenset({"ProfileError", "checkout_state_file", "find_checkout"})
_STATE_RULE_ID = "registry_delegation.checkout_state_owner"
_STORE = "src/apm_cli/personal/store.py"
# Closed world: personal/store.py owns the files in <git-dir>/apm/; the released-
# sources record (#6571) keeps its own subfolder, released-sources/, reached
# through the core checkout owner. No other module builds a path there.
_STATE_DIR_BUILDERS = frozenset({_STORE, "src/apm_cli/core/released_sources.py"})
_STATE_IMPORT = re.compile(r"^\s*from\s+apm_cli\.personal\.store\s+import\s+([\w\s,]+)$")

_PERSONAL_IMPORT = re.compile(
    r"^\s*(?:from\s+(?:apm_cli\.personal\b|\.+personal\b)|import\s+apm_cli\.personal\b)"
    r"|\bimport_module\(\s*[\"']apm_cli\.personal"
)
_LAYER_IMPORT = re.compile(
    r"^\s*(?:from\s+(?:apm_cli\.lens\.personal_layer\b|\.+(?:lens\.)?personal_layer\b)"
    r"|import\s+apm_cli\.lens\.personal_layer\b)"
)


def _hits(lines: Iterable[str], pattern: re.Pattern[str]) -> list[int]:
    return [number for number, line in enumerate(lines, start=1) if pattern.search(line)]


def _state_file_import(path: str, line: str) -> bool:
    match = _STATE_IMPORT.match(line)
    names = {name.strip() for name in match.group(1).split(",")} if match else set()
    return path in _STATE_FILE_USERS and bool(names) and names <= _STATE_FILE_NAMES


def _check_personal_state_readers(provider: FactsProvider) -> Iterable[Violation]:
    """Only the allowlisted modules read personal skill state."""
    findings: list[Violation] = []
    for path in _python_paths(provider, under=_SRC):
        if path.startswith(_PACKAGE):
            continue
        facts, failures = checked_facts(provider, path, _RULE_ID, require_python=True)
        if failures:
            findings.extend(failures)
            continue
        if path not in _PERSONAL_READERS:
            findings.extend(
                violation(
                    _RULE_ID,
                    path,
                    "personal skill state is private to one checkout: only apm profile and "
                    "the apm list personal layer import apm_cli.personal",
                    line=line,
                )
                for line in _hits(facts.lines, _PERSONAL_IMPORT)
                if not _state_file_import(path, facts.lines[line - 1])
            )
        if path not in _LAYER_READERS:
            findings.extend(
                violation(
                    _RULE_ID,
                    path,
                    "only lens/inventory.py (apm list) reads the personal layer",
                    line=line,
                )
                for line in _hits(facts.lines, _LAYER_IMPORT)
            )
    return tuple(findings)


def _names_record_dir(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant):
        return node.value == "apm"
    name = node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", "")
    return name == "RECORD_DIRNAME"


def _builds_checkout_state(node: ast.AST) -> bool:
    """``<git dir> / "apm"`` (or RECORD_DIRNAME), as ``/``, ``joinpath`` or ``os.path.join``."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        return _names_record_dir(node.right) and "git" in ast.unparse(node.left).lower()
    if isinstance(node, ast.Call):
        parts = [*node.args]
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr == "joinpath":
            parts.insert(0, func.value)
        elif ast.unparse(func) != "os.path.join":
            return False
        return any(_names_record_dir(part) for part in parts[1:]) and any(
            "git" in ast.unparse(part).lower() for part in parts
        )
    return False


def _check_checkout_state_owner(provider: FactsProvider) -> Iterable[Violation]:
    """Only personal/store.py (and #6571's released-sources record) builds a path
    under ``<git-dir>/apm/``."""
    findings: list[Violation] = []
    for path in _python_paths(provider, under=_SRC):
        if path in _STATE_DIR_BUILDERS:
            continue
        facts, failures = checked_facts(provider, path, _STATE_RULE_ID, require_python=True)
        if failures:
            findings.extend(failures)
            continue
        try:
            tree = ast.parse("\n".join(facts.lines))
        except SyntaxError:
            continue
        findings.extend(
            violation(
                _STATE_RULE_ID,
                path,
                "<git-dir>/apm/ is per-clone state owned by personal/store.py; reach a "
                "file there through checkout_state_file",
                line=node.lineno,
            )
            for node in ast.walk(tree)
            if _builds_checkout_state(node)
        )
    return tuple(findings)


RULES: tuple[Rule, ...] = (
    Rule(
        id=_RULE_ID,
        group=GROUP,
        guard_ids=(
            "registry-delegation-personal-state-readers",
            "registry-delegation-personal-state-readers-audit",
        ),
        description=(
            "Personal skill state is read only by apm profile and the apm list personal "
            "layer; install, audit, pack and CI never import it."
        ),
        check=_check_personal_state_readers,
    ),
    Rule(
        id=_STATE_RULE_ID,
        group=GROUP,
        guard_ids=("registry-delegation-checkout-state-owner",),
        description=(
            "Per-clone state under <git-dir>/apm/ has one owner, personal/store.py; other "
            "state files there are reached only through checkout_state_file."
        ),
        check=_check_checkout_state_owner,
    ),
)


COLLECTORS: tuple[object, ...] = ()


__all__ = ["COLLECTORS", "RULES"]
