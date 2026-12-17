"""Every deleter consults the one pull-risk ownership predicate (t5a, QL).

PROMISE: P-LAW-ownership.preserve_unowned -- whose deployment record claims a path
decides what a deleter may do with it: a tracked path a personal record claims is
never retired. ``apm_cli.install.overlay_pull_risk.cleanup_keeps`` is the one owner of
that decision. Closed world: every module that calls the deployed-file deletion
primitive (``integration.cleanup.remove_stale_deployed_files``), and the uninstall
engine, also calls ``cleanup_keeps``. A new deleter that skips it fails here.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-ownership.preserve_unowned")]

_SRC = Path(__file__).resolve().parents[3] / "src" / "apm_cli"
_PRIMITIVE = "remove_stale_deployed_files"
_PREDICATE = "cleanup_keeps"
_PRIMITIVE_OWNER = "integration/cleanup.py"
_PREDICATE_OWNER = "install/overlay_pull_risk.py"
# Deleters that do not go through the primitive but remove deployed files (t5a grid).
_OTHER_DELETERS = frozenset({"commands/uninstall/engine.py"})
# The four deleter kinds of the t5a grid must be among the scanned modules.
_GRID_DELETERS = frozenset(
    {
        "core/receipt_orphans.py",  # orphan cleanup (install, prune)
        "install/phases/cleanup.py",  # stale retire
        "commands/prune.py",  # prune
        "commands/uninstall/engine.py",  # uninstall
    }
)


def _called(tree: ast.AST) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name):
                names.add(func.id)
            elif isinstance(func, ast.Attribute):
                names.add(func.attr)
    return names


def _deleters() -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    for path in sorted(_SRC.rglob("*.py")):
        rel = path.relative_to(_SRC).as_posix()
        if rel in (_PRIMITIVE_OWNER, _PREDICATE_OWNER):
            continue
        called = _called(ast.parse(path.read_text(encoding="utf-8"), filename=rel))
        if _PRIMITIVE in called or rel in _OTHER_DELETERS:
            found[rel] = called
    return found


def test_the_scan_sees_every_deleter_of_the_grid() -> None:
    assert set(_deleters()) >= _GRID_DELETERS, sorted(_deleters())


def test_every_deleter_consults_the_one_ownership_predicate() -> None:
    skipping = sorted(rel for rel, called in _deleters().items() if _PREDICATE not in called)
    assert skipping == [], (
        f"these modules delete deployed files without {_PREDICATE_OWNER}::{_PREDICATE}: {skipping}"
    )


# Overlay-receipt ownership reads: only the predicate owner makes them (QL, #6916 move).
_RECEIPT_READS = frozenset({"load_receipt", "excluded_personal_files", "_proven_personal"})


def test_no_deleter_reads_the_personal_receipt_itself() -> None:
    reading = sorted(rel for rel, called in _deleters().items() if called & _RECEIPT_READS)
    assert reading == [], (
        f"these deleters read the personal receipt outside {_PREDICATE_OWNER}: {reading}"
    )


def test_a_personal_file_the_run_skipped_is_never_retired() -> None:
    """#6978: a receipted personal file this run skipped as an existing local file, or one
    inside a skipped skill folder, stays out of retirement; an unskipped one does not."""
    from types import SimpleNamespace

    from apm_cli.install.overlay_pull_risk import skipped_by_run
    from apm_cli.utils.diagnostics import DiagnosticCollector

    diagnostics = DiagnosticCollector()
    diagnostics.skip(".claude/rules/kit.md")
    diagnostics.skip(".claude/skills/kit/")
    names = [".claude/rules/kit.md", ".claude/skills/kit/SKILL.md", ".claude/rules/notes.md"]

    kept = skipped_by_run(SimpleNamespace(diagnostics=diagnostics), names)

    assert kept == {".claude/rules/kit.md", ".claude/skills/kit/SKILL.md"}
    assert skipped_by_run(SimpleNamespace(diagnostics=None), names) == frozenset()
