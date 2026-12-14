"""Owner table: ``_file_matches_pattern`` decodes a sole escaped applyTo pattern (#5939)."""

from __future__ import annotations

import ntpath
import os
from pathlib import Path

import pytest

from apm_cli.compilation.context_optimizer import ContextOptimizer

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-apply-to-hidden-tool-placement")]

_ROOT = Path("/apm-5939-no-such-root")


@pytest.mark.parametrize(
    ("pattern", "matches"),
    [
        pytest.param(r"data/q1\,q2.csv", True, id="sole-escaped"),
        pytest.param(r"data/q1\,q2.csv,src/*.py", True, id="listed-escaped"),
        pytest.param("data/*.csv", True, id="sole-plain"),
        pytest.param("src/*.py,data/*.csv", True, id="listed-plain"),
        pytest.param(r"data/q1\,q3.csv", False, id="sole-escaped-other-file"),
        pytest.param("data/q1,q2.csv", False, id="unescaped-is-two-globs"),
    ],
)
def test_a_pattern_matches_alone_as_in_a_list(pattern: str, matches: bool) -> None:
    optimizer = ContextOptimizer(str(_ROOT))
    assert optimizer._file_matches_pattern(_ROOT / "data" / "q1,q2.csv", pattern) is matches


@pytest.mark.parametrize(
    ("pattern", "path", "matches"),
    [
        pytest.param("src/*.py", "src/a.py", True, id="star-same-folder"),
        pytest.param("src/*.py", "src/api/b.py", False, id="star-not-into-subfolder"),
        pytest.param("*/*.py", "src/api/b.py", False, id="two-segments-not-three"),
        pytest.param("src/*/*.py", "src/api/b.py", True, id="star-per-segment"),
        pytest.param("src/*/*.py", "src/a.py", False, id="segment-count-differs"),
        pytest.param("*.py", "src/api/b.py", True, id="bare-name-matches-anywhere"),
    ],
)
def test_a_single_star_stays_within_one_folder(pattern: str, path: str, matches: bool) -> None:
    """#6304: ``*`` matches inside one path segment; only ``**`` crosses folders."""
    optimizer = ContextOptimizer(str(_ROOT))
    assert optimizer._file_matches_pattern(_ROOT / path, pattern) is matches


def test_slash_free_patterns_keep_relative_path_and_basename_matching() -> None:
    optimizer = ContextOptimizer(str(_ROOT))
    assert optimizer._file_matches_pattern(_ROOT / "src/api/b.py", "src*.py")
    assert optimizer._file_matches_pattern(_ROOT / "lib/src_helper.py", "src*.py")


@pytest.mark.parametrize(
    ("pattern", "path", "matches"),
    [
        (r"src\*.py", "src/a.py", True),
        (r"src\api/*.py", "src/api/b.py", True),
        (r"src\api/*.py", "src/api/sub/c.py", False),
    ],
)
def test_windows_separators_in_apply_to(
    monkeypatch: pytest.MonkeyPatch, pattern: str, path: str, matches: bool
) -> None:
    """Use Windows fnmatch normalization even when running on POSIX."""
    optimizer = ContextOptimizer(str(_ROOT))
    with monkeypatch.context() as windows:
        windows.setattr(os.path, "normcase", ntpath.normcase)
        windows.setattr(os, "sep", ntpath.sep)
        assert optimizer._file_matches_pattern(_ROOT / path, pattern) is matches


@pytest.mark.skipif(os.sep != "/", reason="Backslashes are literal filename characters on POSIX")
def test_posix_backslash_is_not_a_directory_separator() -> None:
    optimizer = ContextOptimizer(str(_ROOT))
    assert optimizer._file_matches_pattern(_ROOT / "lib" / r"src\a.py", r"src\*.py")
    assert not optimizer._file_matches_pattern(_ROOT / "src/a.py", r"src\*.py")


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
