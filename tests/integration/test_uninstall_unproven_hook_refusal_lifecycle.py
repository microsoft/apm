"""Uninstall refuses, before any change, a hook entry it cannot prove it wrote (R94b, #5593).

PROMISE: P-LAW-transaction.failed_command_preserves_state + P-LAW-ownership.preserve_unowned
-- when a removed package's merged hook entry was edited (S2), its apm-hooks.json
record is missing (S4), or a user's byte-identical twin carries no marker, uninstall
refuses first: exit 1, one named line, and the config, sidecar, apm.yml and
apm.lock.yaml byte-identical; once the user resolves it the same uninstall completes.
CELL: OP=uninstall PRIM=hook(merged) SCOPE={project,user} TGT=_MERGE_HOOK_TARGETS
STATE={edited (S2), record missing (S4), unmarked twin}
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS
from tests.integration.test_hook_unproven_entry_notice_lifecycle import (
    _CELLS,
    _add_twin,
    _Scoped,
    _text,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise(
        "P-LAW-transaction.failed_command_preserves_state",
        "P-LAW-ownership.preserve_unowned",
        "P-INV-I7",
        "P-INV-I8",
    ),
]


def _uninstall_state(cell: _Scoped) -> tuple:
    config_root = cell.world.isolated.config_root if cell.user else cell.world.project
    files = (cell.config, cell.sidecar, config_root / "apm.yml", config_root / "apm.lock.yaml")
    return tuple(path.read_bytes() if path.exists() else None for path in files)


def _assert_uninstall_refused(cell: _Scoped, notice: str) -> None:
    before = _uninstall_state(cell)

    result = cell.apm("uninstall", cell.spec)

    text = _text(result)
    assert result.returncode == 1, "uninstall did not refuse an unproven entry: " + text
    assert text.count(notice) == 1 and "(command: " in text, text
    assert _uninstall_state(cell) == before
    doc = json.loads(cell.config.read_text(encoding="utf-8"))
    doc[_MERGE_HOOK_TARGETS[cell.target].event_container_key] = {}
    cell.config.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    assert cell.apm("uninstall", cell.spec).returncode == 0


@pytest.mark.parametrize(("target", "scope"), _CELLS)
def test_uninstall_refuses_an_edited_entry(
    tmp_path: Path, apm_binary_path: Path, target: str, scope: str
) -> None:
    """S2: refused before any change, named; rerun after the fix completes."""
    cell = _Scoped.create(tmp_path, apm_binary_path, target, scope)
    cell.edit_entry()
    _assert_uninstall_refused(cell, f"Kept a hook entry in {cell.shown} that matches ")


@pytest.mark.parametrize(("target", "scope"), _CELLS)
def test_uninstall_refuses_an_entry_whose_ownership_record_is_deleted(
    tmp_path: Path, apm_binary_path: Path, target: str, scope: str
) -> None:
    """S4: refused before any change, named; rerun after the fix completes."""
    cell = _Scoped.create(tmp_path, apm_binary_path, target, scope)
    cell.sidecar.unlink()
    _assert_uninstall_refused(cell, f"Kept a hook entry in {cell.shown} that runs p's former")


def test_a_users_twin_survives_uninstall(tmp_path: Path, apm_binary_path: Path) -> None:
    """The user's unmarked byte-identical twin is unproven: refused, named, nothing changed."""
    cell = _Scoped.create(tmp_path, apm_binary_path, "claude", "project")
    twin = _add_twin(cell)
    before = _uninstall_state(cell)

    result = cell.world.apm("uninstall", cell.spec, expect=None)

    assert result.returncode == 1, _text(result)
    assert "matches p's former PreToolUse/Bash" in _text(result), _text(result)
    assert _uninstall_state(cell) == before
    remaining = json.loads(cell.config.read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
    assert twin in remaining, _text(result)
