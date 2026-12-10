"""Owner table: ``_file_matches_pattern`` decodes a sole escaped applyTo pattern (#5939)."""

from __future__ import annotations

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
