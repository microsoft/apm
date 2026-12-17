"""The unfinished-install journal, marker and record store touch disk only through owners (#6649).

``install/manifest_journal.py``, ``install/unfinished_marker.py``,
``install/transaction.py`` and ``install/deploy_replay_state.py`` read, probe, remove and rename only through
``utils/path_security``: reads through ``read_regular_file`` (non-blocking, a
regular file judged on its descriptor) or ``read_regular_or_none``; probes through
``status_or_none`` / ``present``, where only a missing path is absent and any
other failure is evidence; listings through ``entries_named``, where only a missing
folder is empty and one that cannot be listed raises (``glob`` reads it as empty);
removals and renames through ``folder_without_links``
with ``unlink_in`` / ``rename_in``, by name in a folder opened without following a
link. Closed world over those modules: no builtin ``open(...)``, ``os.lstat``,
``os.path.exists`` / ``lexists``, ``os.rename`` / ``replace`` / ``unlink`` /
``remove`` / ``listdir`` / ``scandir`` / ``walk``, and no ``.exists()`` /
``.read_bytes()`` / ``.read_text()`` / ``.unlink()`` / ``.rename()`` / ``.glob()`` /
``.rglob()`` / ``.iterdir()`` call.
"""

from __future__ import annotations

import ast

from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import checked_facts, source_text, violation
from scripts.architecture_linter.models import Violation

GUARD_JOURNAL_FS_SAFETY = "install-deployment-journal-fs-safety"
_MODULES = (
    "src/apm_cli/install/manifest_journal.py",
    "src/apm_cli/install/unfinished_marker.py",
    "src/apm_cli/install/transaction.py",
    "src/apm_cli/install/deploy_replay_state.py",
)
_OS_CALLS = frozenset(
    {"lstat", "rename", "replace", "unlink", "remove", "listdir", "scandir", "walk"}
)
_OS_PATH_CALLS = frozenset({"exists", "lexists"})
_METHODS = frozenset(
    {"exists", "read_bytes", "read_text", "unlink", "rename", "glob", "rglob", "iterdir"}
)


def _is_name(node: ast.expr, name: str) -> bool:
    return isinstance(node, ast.Name) and node.id == name


def _raw_call(call: ast.Call) -> str | None:
    """The raw filesystem call *call* makes, or ``None``."""
    func = call.func
    if _is_name(func, "open"):
        return "open()"
    if not isinstance(func, ast.Attribute):
        return None
    owner = func.value
    if _is_name(owner, "os"):
        return f"os.{func.attr}" if func.attr in _OS_CALLS else None
    if isinstance(owner, ast.Attribute) and owner.attr == "path" and _is_name(owner.value, "os"):
        return f"os.path.{func.attr}" if func.attr in _OS_PATH_CALLS else None
    return f".{func.attr}()" if func.attr in _METHODS else None


def check_journal_fs_safety(provider: FactsProvider) -> tuple[Violation, ...]:
    """No raw read, probe, listing, removal or rename in the journal, marker and store modules."""
    rule = GUARD_JOURNAL_FS_SAFETY
    findings: list[Violation] = []
    for path in _MODULES:
        facts, failures = checked_facts(provider, path, rule, require_python=True)
        findings.extend(failures)
        if failures:
            continue
        tree = ast.parse(source_text(facts), filename=path)
        for node in ast.walk(tree):
            raw = _raw_call(node) if isinstance(node, ast.Call) else None
            if raw is None:
                continue
            findings.append(
                violation(
                    rule,
                    path,
                    f"line {node.lineno}: raw {raw}; read, probe, remove and rename through "
                    "utils/path_security (read_regular_file, status_or_none/present, "
                    "entries_named, folder_without_links with unlink_in/rename_in) (#6649)",
                )
            )
    return tuple(findings)
