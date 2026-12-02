"""Which apm_cli origins count as another checkout's source tree (#5808).

Pure path classification; the session wiring is proven in
tests/integration/test_source_tree_guard_session.py.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.utils.source_tree_guard import foreign_source_root

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I7")]


def _package(root: Path) -> Path:
    package = root / "src" / "apm_cli"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="ascii")
    return package


def test_another_checkouts_source_tree_is_foreign(tmp_path: Path) -> None:
    other = tmp_path / "other-worktree"
    origin = _package(other) / "__init__.py"

    assert foreign_source_root(tmp_path / "this-worktree", str(origin)) == other.resolve()


@pytest.mark.parametrize(
    "relative",
    [
        pytest.param("src/apm_cli/__init__.py", id="this-checkout"),
        pytest.param("mutants/src/apm_cli/__init__.py", id="in-checkout-copy"),
        pytest.param("venv/lib/site-packages/apm_cli/__init__.py", id="installed-build"),
    ],
)
def test_local_copies_and_installed_builds_are_allowed(tmp_path: Path, relative: str) -> None:
    origin = tmp_path / relative
    origin.parent.mkdir(parents=True)
    origin.write_text("", encoding="ascii")

    assert foreign_source_root(tmp_path, str(origin)) is None
