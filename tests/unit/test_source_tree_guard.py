"""The session refuses another checkout's apm_cli before any test runs (#5808).

A venv borrowed from another worktree imports that worktree's ``src/apm_cli``,
so local results silently disagree with CI. The pytester case runs an inner
session in a subprocess with a foreign ``src/apm_cli`` first on ``sys.path``.
"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from tests.utils.source_tree_guard import HINT, foreign_source_root

pytest_plugins = ["pytester"]

pytestmark = [pytest.mark.component, pytest.mark.promise("P-INV-I7")]

_REPO_ROOT = Path(__file__).resolve().parents[2]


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


def test_a_session_on_a_foreign_apm_cli_fails_with_the_hint(
    pytester: pytest.Pytester, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    foreign = _package(tmp_path / "other-worktree")
    pytester.makeconftest(
        textwrap.dedent(
            f"""
            from pathlib import Path

            from tests.utils.source_tree_guard import require_local_apm_cli

            require_local_apm_cli(Path({str(pytester.path)!r}))
            """
        )
    )
    pytester.makepyfile(test_inner="def test_never_runs():\n    pass\n")
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([str(foreign.parent), str(_REPO_ROOT)]))

    result = pytester.runpytest_subprocess("-p", "no:cacheprovider", "-p", "no:xdist")

    assert result.ret != 0
    output = result.stdout.str() + result.stderr.str()
    assert f"apm_cli resolves to {foreign.resolve()}" in output
    assert HINT in output
    assert "test_never_runs" not in result.stdout.str()


def test_the_repository_conftest_refuses_a_foreign_apm_cli(tmp_path: Path) -> None:
    """Wiring proof: the real tests/conftest.py, not a copy, runs the guard."""
    foreign = _package(tmp_path / "other-worktree")
    env = {key: value for key, value in os.environ.items() if not key.startswith("PYTEST_")}
    env["PYTHONPATH"] = str(foreign.parent)

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--collect-only",
            "-q",
            "-p",
            "no:cacheprovider",
            "-p",
            "no:xdist",
            "tests/unit/test_source_tree_guard.py",
        ],
        cwd=_REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert f"apm_cli resolves to {foreign.resolve()}" in output
    assert HINT in output
