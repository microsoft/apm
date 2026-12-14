"""Owner table on a real tree: ``**`` and slash-free applyTo patterns still match nested files (#6304)."""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.compilation.context_optimizer import ContextOptimizer

pytestmark = [pytest.mark.component, pytest.mark.promise("P-OWN-apply-to-hidden-tool-placement")]


def test_recursive_and_bare_name_patterns_keep_matching_nested_files(tmp_path: Path) -> None:
    """#6304 leaves ``**`` and patterns without ``/`` as they were."""
    for relative in ("src/a.py", "src/api/b.py"):
        (tmp_path / relative).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / relative).write_text("x\n", encoding="utf-8")
    optimizer = ContextOptimizer(str(tmp_path))
    optimizer._analyze_project_structure()
    matched = {
        pattern: [
            optimizer._file_matches_pattern(tmp_path / relative, pattern)
            for relative in ("src/a.py", "src/api/b.py")
        ]
        for pattern in ("src/**/*.py", "*.py", "src/*.py")
    }
    assert matched == {
        "src/**/*.py": [True, True],
        "*.py": [True, True],
        "src/*.py": [True, False],
    }
