"""The perf counter reports apm's own RECORD apart from fs.hashed_bytes (RC2 step).

The install build identity hashes apm's installed dist-info RECORD
(install/verdict_core.compute_build_identity), so a PR that adds or resizes a
src file moved every no-op row by its RECORD line. Those bytes are reported as
``self_record_bytes``; a new hash site still counts in ``fs.hashed_bytes``.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from tests.fixtures.perf.count_budgets import flatten
from tests.fixtures.perf.counters import run_counted

pytestmark = [pytest.mark.component, pytest.mark.promise("P-PERF-count-budgets")]

_RECORD = b"apm_cli/__init__.py,sha256=" + b"a" * 43 + b",120\napm_cli-1.0.0.dist-info/RECORD,,\n"
_PLANTED = b"x" * 1000
# L1c's mutant: a buffer that carries RECORD's markers but is not apm's RECORD.
_MUTANT = b"x" * 5000 + b"\napm_cli/__init__.py,\nfoo.dist-info/RECORD,,\n"


def _hash_in_child(tmp_path: Path) -> tuple[object, object]:
    site = tmp_path / "site"
    (site / "apm_cli-1.0.0.dist-info").mkdir(parents=True)
    (site / "apm_cli-1.0.0.dist-info" / "RECORD").write_bytes(_RECORD)
    code = (
        "import hashlib;"
        f"hashlib.sha256({_PLANTED!r});"
        f"hashlib.sha256({_MUTANT!r});"
        f"h = hashlib.sha256(); h.update({_RECORD!r});"
        f"hashlib.new('sha256', {_RECORD!r})"
    )
    result, counts = run_counted(
        [sys.executable, "-c", code],
        cwd=tmp_path,
        env={"PYTHONPATH": str(site)},
        log=tmp_path / "log.jsonl",
    )
    return result, flatten(counts, {})


def test_apm_own_record_is_reported_apart_from_hashed_bytes(tmp_path: Path) -> None:
    result, observed = _hash_in_child(tmp_path)

    assert result.returncode == 0, result.stderr
    assert observed.self_record_bytes == 2 * len(_RECORD)


def test_a_planted_hash_site_still_counts_in_hashed_bytes(tmp_path: Path) -> None:
    """Negative controls: a planted hash site, and a buffer that only carries RECORD's
    markers (not apm's own RECORD, matched by identity), still move fs.hashed_bytes."""
    result, observed = _hash_in_child(tmp_path)

    assert result.returncode == 0, result.stderr
    assert observed["fs.hashed_bytes"] == len(_PLANTED) + len(_MUTANT)
