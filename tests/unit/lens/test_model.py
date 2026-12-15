"""The lens data model stays a dependency-free contract module."""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

from apm_cli.lens import model

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-deployment-provenance-state")]


def test_model_imports_only_the_standard_library() -> None:
    # Readers, renderers and the CLI fast path import the model; an APM or
    # third-party import here would pull its import cost into every list run.
    tree = ast.parse(Path(model.__file__).read_text(encoding="utf-8"))
    roots = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "relative import in lens/model.py"
            roots.add((node.module or "").split(".")[0])
    assert roots - {"__future__"} <= set(sys.stdlib_module_names)
