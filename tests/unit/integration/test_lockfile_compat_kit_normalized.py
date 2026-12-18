"""Twin-run noise in the lockfile compatibility kit: timings never fail a compare.

``apm compile`` prints its generation time in whole milliseconds, so a control
run and an aged run that straddle a millisecond boundary differ only there.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.integration._lockfile_compat_kit import normalized

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-COMPAT-newer-writer-warns-once")]

_ROOTS = (Path("/nowhere"),)


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("+- Generation time:       2ms", "+- Generation time:       3ms"),
        ("[+] Done in 1.5s", "[+] Done in 2s"),
    ],
)
def test_twin_runs_that_differ_only_in_timing_compare_equal(left: str, right: str) -> None:
    assert normalized(left, _ROOTS) == normalized(right, _ROOTS)


def test_ms_inside_a_word_or_version_is_not_a_timing() -> None:
    line = "items 12 forms v2ms 3msg"
    assert normalized(line, _ROOTS) == [line]
