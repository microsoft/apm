"""The entrypoint perf cells reuse a built wheel venv only while its inputs hold (#6578).

PROMISE: P-PERF-count-budgets -- the wheel-measured budget rows are measured on the
tree and the ``uv.lock`` pins under test: changing any input the venv depends on
(a source file, ``pyproject.toml`` or ``uv.lock``) changes the cache key, so the
next session rebuilds instead of reusing a stale venv.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.utils.wheel_cache import wheel_cache_key

pytestmark = [pytest.mark.component, pytest.mark.promise("P-PERF-count-budgets")]


def _tree(root: Path) -> Path:
    (root / "src" / "pkg").mkdir(parents=True)
    (root / "src" / "pkg" / "__init__.py").write_text("VERSION = 1\n", encoding="utf-8")
    (root / "pyproject.toml").write_text("[project]\nname = 'pkg'\n", encoding="utf-8")
    (root / "uv.lock").write_text("version = 1\n[[package]]\nname = 'a'\n", encoding="utf-8")
    return root


@pytest.mark.parametrize("changed", ["uv.lock", "pyproject.toml", "src/pkg/__init__.py"])
def test_changing_an_input_of_the_wheel_venv_changes_its_key(tmp_path: Path, changed: str) -> None:
    root = _tree(tmp_path)
    before = wheel_cache_key(root)

    path = root / changed
    original = path.read_bytes()
    path.write_bytes(original + b"# changed\n")

    assert path.read_bytes() == original + b"# changed\n"
    assert wheel_cache_key(root) != before


def test_an_unchanged_tree_keeps_its_key(tmp_path: Path) -> None:
    """Negative control: the same inputs reuse the same venv."""
    root = _tree(tmp_path)
    (root / "src" / "pkg" / "__pycache__").mkdir()
    before = wheel_cache_key(root)
    pyc = root / "src" / "pkg" / "__pycache__" / "x.pyc"
    pyc.write_bytes(b"\0")  # never an input

    assert pyc.read_bytes() == b"\0"
    assert wheel_cache_key(root) == before
