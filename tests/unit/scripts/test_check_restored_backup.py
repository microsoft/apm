"""Which copies the restored-backup Lint step (S89) allows; the real-git runs are in
tests/integration/test_restored_backup_lint.py."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-ci-validation-topology")]

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "check_restored_backup.py"


def _module():
    spec = importlib.util.spec_from_file_location("check_restored_backup", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_an_allowed_pair_of_copies_passes_and_a_third_copy_does_not() -> None:
    blobs = {"src/a.py": "1" * 40, "src/b.py": "1" * 40, "src/c.py": "1" * 40}
    allowed = frozenset({frozenset({"src/a.py", "src/b.py"})})
    lines = _module().find_copies(blobs, ["src/a.py", "src/b.py"], allowed=allowed)
    assert lines == [
        "[x] src/a.py is byte-identical to tracked src/c.py",
        "[x] src/b.py is byte-identical to tracked src/c.py",
    ]
