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

The per-clone state folder ``<git-dir>/apm/`` has one path owner,
``core/git_checkout.py``'s ``checkout_state_file(git_dir, name)``: the personal
skill record (``personal/store.py``), the personal harness overlay, once-per-clone
notices and the released-sources record (``released-sources/<key>``, #6571) all
reach their file through it. So no other module builds a ``<git-dir>/apm`` path,
and the overlay may import only the store's accessor and ``find_checkout``.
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
_STATE_FILE_USERS = frozenset(
    {"src/apm_cli/install/overlay_state.py", "src/apm_cli/core/team_inputs.py"}
)
_STATE_FILE_NAMES = frozenset({"ProfileError", "checkout_state_file", "find_checkout"})
_STATE_RULE_ID = "registry_delegation.checkout_state_owner"
# Closed world: core/git_checkout.py's checkout_state_file is the one builder of a
# path in <git-dir>/apm/; the store, the overlay and released_sources call it.
_STATE_DIR_BUILDERS = frozenset({"src/apm_cli/core/git_checkout.py"})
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
    """Only core/git_checkout.py's checkout_state_file builds a path under
    ``<git-dir>/apm/``."""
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
                "<git-dir>/apm/ is per-clone state whose paths only "
                "core/git_checkout.checkout_state_file builds; reach a file there through it",
                line=node.lineno,
            )
            for node in ast.walk(tree)
            if _builds_checkout_state(node)
        )
    return tuple(findings)


_DENY_RULE_ID = "registry_delegation.deny_refusal_owner"
_DENY_OWNER = "src/apm_cli/core/deployment_personal.py"
_DENY_LINE = re.compile(r"unmanaged_files: deny does not let")


def _check_deny_refusal_owner(provider: FactsProvider) -> tuple[Violation, ...]:
    """Only core/deployment_personal.deny_edit_refusal spells the deny refusal (#6608 R17c)."""
    from scripts.architecture_linter.checks.contracts_remediation_advice import literal_text

    findings: list[Violation] = []
    for path in _python_paths(provider, under=_SRC):
        if path == _DENY_OWNER:
            continue
        facts, failures = checked_facts(provider, path, _DENY_RULE_ID, require_python=True)
        if failures:
            findings.extend(failures)
            continue
        index = facts.tree_index
        findings.extend(
            violation(
                _DENY_RULE_ID,
                path,
                "the unmanaged_files: deny refusal of an edited file has one renderer, "
                "core/deployment_personal.deny_edit_refusal; ask personal_edit_refusal for it",
                line=node.lineno,
            )
            for node in (() if index is None else index.nodes)
            if _DENY_LINE.search(literal_text(node) or "")
            and not isinstance(index.parent(node), ast.JoinedStr | ast.Expr)
        )
    return tuple(findings)


_SKILL_COPY_RULE_ID = "registry_delegation.skill_copy_collision"
_SKILL_INTEGRATOR = "src/apm_cli/integration/skill_integrator.py"
# A public helper outside install: no personal writer reaches it.
_SKILL_COPY_EXEMPT = frozenset({"copy_skill_to_target"})


def _calls(node: ast.AST, name: str) -> list[ast.Call]:
    return [
        call
        for call in ast.walk(node)
        if isinstance(call, ast.Call)
        and isinstance(call.func, ast.Attribute)
        and call.func.attr == name
    ]


def _check_skill_copy_collision(provider: FactsProvider) -> tuple[Violation, ...]:
    """Every skill copy route asks check_collision first (#6608 F-E): the one writer-keyed
    decision that keeps a tracked file from a personal harness, --force or not."""
    facts, failures = checked_facts(
        provider, _SKILL_INTEGRATOR, _SKILL_COPY_RULE_ID, require_python=True
    )
    if failures:
        return tuple(failures)
    tree = facts.tree_index.root if facts.tree_index is not None else None
    findings: list[Violation] = []
    for node in ast.walk(tree) if tree is not None else ():
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        if node.name in _SKILL_COPY_EXEMPT or not _calls(node, "_copy_skill_bundle"):
            continue
        if not _calls(node, "check_collision"):
            findings.extend(
                violation(
                    _SKILL_COPY_RULE_ID,
                    _SKILL_INTEGRATOR,
                    f"{node.name} copies a skill without asking check_collision, the "
                    "writer-keyed keep for a tracked file (F-E)",
                    line=call.lineno,
                )
                for call in _calls(node, "_copy_skill_bundle")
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
        guard_ids=(
            "registry-delegation-checkout-state-owner",
            "registry-delegation-checkout-state-owner-released-sources",
        ),
        description=(
            "Per-clone state under <git-dir>/apm/ has one path owner, "
            "core/git_checkout.checkout_state_file; every state file there is reached through it."
        ),
        check=_check_checkout_state_owner,
    ),
    Rule(
        id=_DENY_RULE_ID,
        group=GROUP,
        guard_ids=("registry-delegation-deny-refusal-owner",),
        description=(
            "The unmanaged_files: deny refusal of an edited file is rendered only by "
            "core/deployment_personal.deny_edit_refusal; every refusal branch asks it."
        ),
        check=_check_deny_refusal_owner,
    ),
    Rule(
        id=_SKILL_COPY_RULE_ID,
        group=GROUP,
        guard_ids=("registry-delegation-skill-copy-collision",),
        description=(
            "Every skill copy route in the skill integrator asks check_collision first, so "
            "a personal harness never writes over a tracked file, --force or not."
        ),
        check=_check_skill_copy_collision,
    ),
)


COLLECTORS: tuple[object, ...] = ()


__all__ = ["COLLECTORS", "RULES"]
