"""Fail fast when the session imports another checkout's apm_cli (#5808).

A venv borrowed from another worktree carries an editable ``apm_cli`` that
points at that worktree's ``src/``. Tests then run that tree's code, and
subprocesses that drop ``PYTHONPATH`` (full-collection topology checks)
import it too, so local results silently disagree with CI.

Only a ``src/apm_cli`` source tree outside this checkout is refused. An
installed build (site-packages) and a copy inside the checkout (mutmut's
``mutants/src``) are allowed.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

HINT = (
    "run 'uv sync --frozen --extra dev' in this checkout and use its .venv "
    '(check: python -c "import apm_cli; print(apm_cli.__file__)")'
)


def foreign_source_root(repo_root: Path, origin: str | None) -> Path | None:
    """Return the foreign source checkout ``origin`` belongs to, else None."""
    if not origin:
        return None
    package = Path(origin).resolve().parent
    if package.name != "apm_cli" or package.parent.name != "src":
        return None
    checkout = package.parent.parent
    repo = repo_root.resolve()
    if checkout == repo or repo in checkout.parents:
        return None
    return checkout


def require_local_apm_cli(repo_root: Path) -> None:
    """Raise ``pytest.UsageError`` when apm_cli comes from another checkout."""
    spec = importlib.util.find_spec("apm_cli")
    origin = spec.origin if spec else None
    foreign = foreign_source_root(repo_root, origin)
    if foreign is not None:
        raise pytest.UsageError(
            f"apm_cli resolves to {Path(origin).resolve().parent}, outside this "
            f"checkout {repo_root.resolve()}; {HINT}"
        )
