"""Every bundle format reads the lock it packs from through ``bundle/pack_lock.py`` (#7443).

Closed world under the ``contracts-tooling-lockfile-read`` guard: each exporter
imports and calls ``read_pack_lockfile`` and never loads or resolves the lock
itself (``LockFile.read``/``from_yaml``, ``resolve_lockfile_path_for_read``,
``get_lockfile_path``, ``migrate_lockfile_if_needed``), so a bypass cannot skip
the refusal or migrate the lock during ``--dry-run``.
"""

from __future__ import annotations

import ast

from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import checked_facts, violation
from scripts.architecture_linter.models import Violation

PACK_EXPORTERS = (
    "src/apm_cli/bundle/agent_plugin_exporter.py",
    "src/apm_cli/bundle/packer.py",
    "src/apm_cli/bundle/plugin_exporter.py",
)
_OWNER = "read_pack_lockfile"
_BYPASS_NAMES = frozenset(
    {"resolve_lockfile_path_for_read", "get_lockfile_path", "migrate_lockfile_if_needed"}
)


def _bypasses(nodes: tuple[ast.AST, ...]) -> bool:
    for node in nodes:
        if isinstance(node, ast.Name) and node.id in _BYPASS_NAMES:
            return True
        if isinstance(node, ast.alias) and node.name in _BYPASS_NAMES:
            return True
        if (
            isinstance(node, ast.Attribute)
            and node.attr in {"read", "from_yaml"}
            and isinstance(node.value, ast.Name)
            and node.value.id == "LockFile"
        ):
            return True
    return False


def pack_exporter_findings(provider: FactsProvider, rule_id: str) -> list[Violation]:
    """Each exporter delegates its lock read to ``read_pack_lockfile`` and nothing else."""
    findings: list[Violation] = []
    for path in PACK_EXPORTERS:
        facts, failures = checked_facts(provider, path, rule_id, require_python=True)
        findings.extend(failures)
        if failures or facts.tree_index is None:
            continue
        nodes = tuple(facts.tree_index.nodes)
        imported = {
            alias.name for node in nodes if isinstance(node, ast.ImportFrom) for alias in node.names
        }
        calls = [
            node
            for node in nodes
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == _OWNER
        ]
        if _OWNER not in imported or len(calls) != 1 or _bypasses(nodes):
            findings.append(
                violation(
                    rule_id,
                    path,
                    "Bundle formats must read the pack lock only through read_pack_lockfile",
                )
            )
    return findings
