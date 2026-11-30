"""A lockfile is read only as a regular file, never blocking (#5619).

Owner: ``read-only-lockfile-path`` (``.apm/architecture/owners/contracts-tooling.json``).
Closed world: the three routes that read a lockfile's bytes from disk --
``LockFile.read``, the entry gate ``lockfile_generator._read`` and the write
authority's ``_disk_text`` -- each call ``read_lockfile_text`` and never read
the path themselves; that reader opens through the shared non-blocking
``open_regular_file(..., follow_links=True)``; and ``ensure_lockfile_writable``
refuses a non-regular lockfile through ``refuse_non_regular``.
"""

from __future__ import annotations

import ast
from collections.abc import Sequence

from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import checked_facts, violation
from scripts.architecture_linter.models import Rule, Violation

RULE_ID = "contracts-tooling-lockfile-regular-read"
GROUP = "contracts_tests"

_READER = "src/apm_cli/deps/lockfile_regular.py"
_LOCKFILE = "src/apm_cli/deps/lockfile.py"
# (file, function) pairs that read a lockfile's bytes from disk.
_READ_ROUTES = (
    (_LOCKFILE, "LockFile.read"),
    ("src/apm_cli/deps/lockfile_generator.py", "_read"),
    ("src/apm_cli/deps/lockfile_write_authority.py", "_disk_text"),
)
_DIRECT_READS = frozenset({"read_text", "read_bytes", "open"})


def _calls(nodes: Sequence[ast.AST], name: str) -> list[ast.Call]:
    return [
        node
        for node in nodes
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == name
    ]


def _reads_directly(nodes: Sequence[ast.AST]) -> bool:
    """Whether the scope reads a file itself (``path.read_text()``, ``open(...)``)."""
    return any(
        isinstance(node, ast.Call)
        and (
            (isinstance(node.func, ast.Attribute) and node.func.attr in _DIRECT_READS)
            or (isinstance(node.func, ast.Name) and node.func.id == "open")
        )
        for node in nodes
    )


def _scope(provider: FactsProvider, path: str, function: str, findings: list[Violation]):
    facts, failures = checked_facts(provider, path, RULE_ID, require_python=True)
    findings.extend(failures)
    if failures or facts.tree_index is None:
        return None
    node = facts.tree_index.function(function)
    if node is None:
        findings.append(violation(RULE_ID, path, f"{function} must exist"))
        return None
    return facts.tree_index.own_scope(node)


def _follows_links(call: ast.Call) -> bool:
    return any(
        keyword.arg == "follow_links"
        and isinstance(keyword.value, ast.Constant)
        and keyword.value.value is True
        for keyword in call.keywords
    )


def check_lockfile_regular_read(provider: FactsProvider) -> tuple[Violation, ...]:
    """Every lockfile disk read goes through the one non-blocking regular-file reader."""
    findings: list[Violation] = []
    reader = _scope(provider, _READER, "read_lockfile_text", findings)
    if reader is not None:
        opens = _calls(reader, "open_regular_file")
        if len(opens) != 1 or not _follows_links(opens[0]) or _reads_directly(reader):
            findings.append(
                violation(
                    RULE_ID,
                    _READER,
                    "read_lockfile_text must open only through "
                    "open_regular_file(path, follow_links=True), never block",
                )
            )
    for path, function in _READ_ROUTES:
        scope = _scope(provider, path, function, findings)
        if scope is None:
            continue
        if len(_calls(scope, "read_lockfile_text")) != 1 or _reads_directly(scope):
            findings.append(
                violation(
                    RULE_ID,
                    path,
                    f"{function} must read the lockfile through read_lockfile_text only",
                )
            )
    writable = _scope(provider, _LOCKFILE, "ensure_lockfile_writable", findings)
    if writable is not None and len(_calls(writable, "refuse_non_regular")) != 1:
        findings.append(
            violation(
                RULE_ID,
                _LOCKFILE,
                "ensure_lockfile_writable must refuse a non-regular lockfile (refuse_non_regular)",
            )
        )
    return tuple(findings)


RULES = (
    Rule(
        id=RULE_ID,
        group=GROUP,
        guard_ids=(RULE_ID,),
        description="A lockfile is read only through the non-blocking regular-file reader.",
        check=check_lockfile_regular_read,
    ),
)
