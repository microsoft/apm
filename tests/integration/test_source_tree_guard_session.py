"""A test session refuses another checkout's apm_cli before any test runs (#5808).

A venv borrowed from another worktree imports that worktree's ``src/apm_cli``,
so local results silently disagree with CI. Each case runs a real pytest
session in a subprocess with a foreign ``src/apm_cli`` first on ``PYTHONPATH``
and asserts its exit code and output.
"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from tests.utils.source_tree_guard import HINT

pytest_plugins = ["pytester"]

pytestmark = [pytest.mark.component, pytest.mark.promise("P-INV-I7")]

_REPO_ROOT = Path(__file__).resolve().parents[2]


def _package(root: Path) -> Path:
    package = root / "src" / "apm_cli"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="ascii")
    return package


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
