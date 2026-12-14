"""[mutant] #6174 do not merge: each #5507 mutant must turn its named cell RED.

Each case re-executes policy/unmanaged_scan.py with ONE mutation in memory (no
file changes) and runs the #5507 cells against it; it passes only when the
named cell fails. Select one with -k <mutant id>.
"""

from __future__ import annotations

import importlib
import inspect
import pathlib
import sys
import tempfile
import types

import pytest

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I5")]

MODULE = "apm_cli.policy.unmanaged_scan"
FIXED = "    return {label, Path(real).as_posix()}"
MUTANTS = {
    "drop-the-real-path": (
        FIXED,
        "    return {label}",
        [
            "test_a_projected_write_through_a_linked_entry_is_judged_at_its_real_path",
            "test_a_governed_subfolder_beneath_a_linked_parent_is_judged_at_its_real_path",
        ],
    ),
    "drop-the-outside-guard": (
        "    if _outside(real) or real == os.curdir:",
        "    if real == os.curdir:",
        ["test_a_link_resolving_outside_or_to_the_project_root_adds_no_projection_root"],
    ),
    "drop-the-project-root-guard": (
        "    if _outside(real) or real == os.curdir:",
        "    if _outside(real):",
        ["test_a_link_resolving_outside_or_to_the_project_root_adds_no_projection_root"],
    ),
    "govern-the-target-parent": (
        FIXED,
        "    return {label, Path(real).as_posix(), Path(real).parent.as_posix()}",
        ["test_a_sibling_of_the_link_target_stays_ungoverned"],
    ),
}


def _mutate(monkeypatch: pytest.MonkeyPatch, old: str, new: str) -> None:
    original = importlib.import_module(MODULE)
    source = pathlib.Path(inspect.getsourcefile(original)).read_text(encoding="utf-8")
    assert source.count(old) == 1, "mutation anchor not found once"
    mutant = types.ModuleType(MODULE)
    mutant.__file__, mutant.__package__ = original.__file__, original.__package__
    exec(compile(source.replace(old, new), original.__file__, "exec"), mutant.__dict__)  # noqa: S102
    monkeypatch.setitem(sys.modules, MODULE, mutant)
    monkeypatch.setattr(sys.modules["apm_cli.policy"], "unmanaged_scan", mutant)
    checks = importlib.import_module("apm_cli.policy.policy_checks")
    if hasattr(checks, "unmanaged_scan"):
        monkeypatch.setattr(checks, "unmanaged_scan", mutant)
    # The boundary cell's module binds unmanaged_scan at import; swap that binding too.
    roots = importlib.import_module("tests.unit.policy.test_unmanaged_projection_roots")
    monkeypatch.setattr(roots, "unmanaged_scan", mutant)


def _fails(cell: str) -> bool:
    from tests.unit.policy import test_unmanaged_projection_roots as roots
    from tests.unit.policy.test_policy_checks_io import TestUnmanagedFiles

    function = getattr(roots, cell, None) or getattr(TestUnmanagedFiles(), cell)
    try:
        function(pathlib.Path(tempfile.mkdtemp()))
    except pytest.skip.Exception:
        pytest.skip("symlinks unavailable")
    except AssertionError:
        return True  # only the cell's own assertion counts as a kill; anything else errors
    return False


def test_the_cells_pass_without_a_mutation() -> None:
    cells = {cell for _old, _new, named in MUTANTS.values() for cell in named}
    assert [cell for cell in sorted(cells) if _fails(cell)] == []


@pytest.mark.parametrize("mutant", sorted(MUTANTS))
def test_each_mutant_turns_its_cell_red(monkeypatch: pytest.MonkeyPatch, mutant: str) -> None:
    old, new, cells = MUTANTS[mutant]
    _mutate(monkeypatch, old, new)

    assert [cell for cell in cells if not _fails(cell)] == [], f"{mutant} survived"
