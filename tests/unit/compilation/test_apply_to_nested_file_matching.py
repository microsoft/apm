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
    on_disk = sorted(path for path in tmp_path.rglob("*.py") if path.is_file())
    matched = {
        pattern: [
            path.relative_to(tmp_path).as_posix()
            for path in on_disk
            if optimizer._file_matches_pattern(path, pattern)
        ]
        for pattern in ("src/**/*.py", "*.py", "src/*.py")
    }
    assert matched == {
        "src/**/*.py": ["src/a.py", "src/api/b.py"],
        "*.py": ["src/a.py", "src/api/b.py"],
        "src/*.py": ["src/a.py"],
    }
