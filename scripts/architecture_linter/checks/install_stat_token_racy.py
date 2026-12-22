"""Guard: the stat-token racy rule has one owner, ``utils/stat_token.py`` (#6608).

A stat token is trusted only once its file was written a full racy window
before its bytes were verified, and only where ``st_ctime`` is the change time:
on Windows it is the creation time, so an in-place edit with its mtime restored
keeps the whole token. Any racy timestamp comparison made elsewhere can trust a
token the owner would refuse (a hole on Windows), so this closed-world rule
refuses an ordering comparison over ``st_ctime``/``st_ctime_ns``, a ``ctime``
value or a racy window outside the owner. Equality comparisons (a stamp that
moved) are not window judgments and stay free. The legacy sites below predate
the owner and are named for Quality; a new one routes through ``stat_token``.
"""

from __future__ import annotations

import ast

from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import checked_facts, violation
from scripts.architecture_linter.models import Violation

GUARD_RACY_STAMP = "install-deployment-stat-token-racy"
# One answer to "is this filesystem local" (its clock stamps it): stat_token.filesystem_is_local.
GUARD_LOCAL_FS = "install-deployment-filesystem-locality"
_LOCALITY_PROBES = frozenset({"GetDriveTypeW", "MNT_LOCAL", "_MNT_LOCAL"})
_OWNER = "src/apm_cli/utils/stat_token.py"
_SCANNED_PREFIX = "src/apm_cli/"
_ORDERING = (ast.Lt, ast.LtE, ast.Gt, ast.GtE)
_RACY_TOKENS = frozenset({"ctime", "racy"})
# (path, enclosing function) -> reason. Both predate the owner; each routes through
# stat_token.trusted() in the follow-up right after #6608 (QL), which deletes this map.
_FOLLOW_UP = "routes through stat_token after #6608"
_LEGACY: dict[tuple[str, str], str] = {
    ("src/apm_cli/install/read_set.py", "_racy"): (
        "read-set replay grain (RACY_GRAIN_NS); POSIX-only: start() returns None "
        "unless os.name == 'posix' (pinned by tests/unit/install/test_read_set_gates.py"
        f"::test_windows_takes_the_full_path); {_FOLLOW_UP}"
    ),
    ("src/apm_cli/install/deploy_replay_state.py", "_racy"): (
        f"lockfile journal opened_ns rule (#6383); Windows ctime hole closed by #6739; {_FOLLOW_UP}"
    ),
}
# Exactly this many exceptions: a third cannot join silently, and the follow-up
# lowers it to zero together with the map.
_LEGACY_PIN = 2


def _is_racy_identifier(name: str) -> bool:
    """``st_ctime_ns``, ``ctime`` and ``RACY_NS`` are; ``accuracy`` is not."""
    return not _RACY_TOKENS.isdisjoint(name.lower().split("_"))


def _names_racy_time(index, node: ast.AST) -> bool:
    for sub in index.walk(node):
        if isinstance(sub, ast.Attribute) and _is_racy_identifier(sub.attr):
            return True
        if isinstance(sub, ast.Name) and _is_racy_identifier(sub.id):
            return True
    return False


def _enclosing_function(index, node: ast.AST) -> str:
    current = index.parent(node)
    while current is not None and not isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef)):
        current = index.parent(current)
    return "<module>" if current is None else current.name


def _racy_comparisons(index) -> list[tuple[ast.Compare, str]]:
    """Each ordering comparison over a ctime or racy value, with its enclosing function."""
    return [
        (node, _enclosing_function(index, node))
        for node in index.nodes
        if isinstance(node, ast.Compare)
        and any(isinstance(op, _ORDERING) for op in node.ops)
        and _names_racy_time(index, node)
    ]


def check_stat_token_racy(provider: FactsProvider) -> tuple[Violation, ...]:
    """Refuse a racy timestamp comparison outside the stat-token owner."""
    rule_id = GUARD_RACY_STAMP
    findings: list[Violation] = []
    if len(_LEGACY) != _LEGACY_PIN:
        findings.append(
            violation(
                rule_id,
                "scripts/architecture_linter/checks/install_stat_token_racy.py",
                f"the racy allowlist holds {len(_LEGACY)} exceptions, pinned at {_LEGACY_PIN}; "
                "route a new site through utils/stat_token.py instead",
            )
        )
    for path in provider.inventory:
        if not path.endswith(".py") or not path.startswith(_SCANNED_PREFIX) or path == _OWNER:
            continue
        facts, failures = checked_facts(provider, path, rule_id, require_python=True)
        findings.extend(failures)
        if facts is None or facts.tree_index is None:
            continue
        for node, function in _racy_comparisons(facts.tree_index):
            if (path, function) in _LEGACY:
                continue
            findings.append(
                violation(
                    rule_id,
                    path,
                    "compares a ctime or racy-window timestamp outside utils/stat_token.py; "
                    "use stat_token.trusted() (on Windows st_ctime is the creation time)",
                    line=node.lineno,
                    column=node.col_offset + 1,
                )
            )
    return tuple(findings)


def check_filesystem_locality(provider: FactsProvider) -> tuple[Violation, ...]:
    """Refuse a filesystem-locality probe (Windows ``GetDriveTypeW``, macOS
    ``MNT_LOCAL``) outside the stat-token owner: callers ask
    ``stat_token.filesystem_is_local`` (#7223). ``statfs`` itself stays free: other
    owners read the filesystem type for other questions."""
    findings: list[Violation] = []
    for path in provider.inventory:
        if not path.endswith(".py") or not path.startswith(_SCANNED_PREFIX) or path == _OWNER:
            continue
        facts, failures = checked_facts(provider, path, GUARD_LOCAL_FS, require_python=True)
        findings.extend(failures)
        if facts is None or facts.tree_index is None:
            continue
        for node in facts.tree_index.nodes:
            name = node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", None)
            if isinstance(node, (ast.Attribute, ast.Name)) and name in _LOCALITY_PROBES:
                findings.append(
                    violation(
                        GUARD_LOCAL_FS,
                        path,
                        f"probes filesystem locality ({name}) outside utils/stat_token.py; "
                        "use stat_token.filesystem_is_local()",
                        line=node.lineno,
                        column=node.col_offset + 1,
                    )
                )
    return tuple(findings)


__all__ = [
    "GUARD_LOCAL_FS",
    "GUARD_RACY_STAMP",
    "check_filesystem_locality",
    "check_stat_token_racy",
]
