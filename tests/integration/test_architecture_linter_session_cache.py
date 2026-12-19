"""Guards for the session-scoped architecture-linter cache (#4119, PERF-H6).

Owner: ``architecture-linter-performance`` (scripts/architecture_linter/session_cache.py).

* Guard 1 (transparency): every case's findings are byte-equal with and
  without the session. The always-on test covers the first owner case of
  each rule group; the full-matrix replay (~45 min serial) runs on demand
  with ``PYTEST_PERF=1 -m benchmark``. An explicit ``-m`` expression (as CI's
  integration lanes pass) overrides the default benchmark deselection, so
  the env gate keeps it out of the time-capped shards. The nightly lane
  splits the replay round-robin with ``APM_ARCH_CACHE_SHARD=INDEX/TOTAL``
  (0-based); the shards together replay every case exactly once (#5475).
* Guard 2 (parse once): replaying the full mutation matrix builds every
  ``(path, content)`` exactly once per session and walks the tree once. The
  matrix runs as ``_PARSE_ONCE_SLICES`` round-robin slices, one session each,
  so xdist spreads it over a shard's workers instead of one serial test that
  nearly fills the merge-time step cap; together the slices replay every case
  and every per-rule unmutated rerun exactly once.

Both guards replay every case except the two that mutate the cache's own
source: those prove the cache rules' teeth in the owner matrix, and replaying
them here would test a mutated cache with itself.
"""

from __future__ import annotations

import hashlib
import os
import signal
import subprocess
import sys
import time
from collections.abc import Sequence

import pytest

from scripts.architecture_linter.models import RunReport
from scripts.architecture_linter.runner import registered_rules, run_selected_rules
from scripts.architecture_linter.session_cache import linter_session
from tests.integration.test_architecture_owner_rule_mutations import (
    EXECUTABLE_MUTATIONS,
    ROOT,
    MutationCase,
    _mutate,
)
from tests.utils.measured_budget import measured_budget

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-OWN-architecture-linter-performance"),
]

_CACHE_GUARD_IDS = (
    "contracts-tooling-linter-cache-content-key",
    "contracts-tooling-linter-cache-parse-once",
)


def _findings_bytes(report: RunReport) -> bytes:
    return repr((report.violations, report.failures, report.exit_code)).encode("ascii")


_REPLAYED_CASES = tuple(
    case for case in EXECUTABLE_MUTATIONS if case.guard_id not in _CACHE_GUARD_IDS
)


def _shard_cases(cases: Sequence[MutationCase], spec: str | None) -> tuple[MutationCase, ...]:
    """Return shard ``INDEX/TOTAL`` (0-based, round-robin) of `cases`; all cases if unset."""
    if not spec:
        return tuple(cases)
    index_text, sep, total_text = spec.partition("/")
    if not (sep and index_text.isdigit() and total_text.isdigit()):
        raise ValueError(f"APM_ARCH_CACHE_SHARD must be INDEX/TOTAL, got {spec!r}")
    index, total = int(index_text), int(total_text)
    if not 0 <= index < total:
        raise ValueError(f"APM_ARCH_CACHE_SHARD index out of range: {spec!r}")
    return tuple(cases[index::total])


def _sample_cases() -> tuple[MutationCase, ...]:
    group_by_rule = {rule.id: rule.group for rule in registered_rules()}
    seen_groups: set[str] = set()
    sample: list[MutationCase] = []
    for case in _REPLAYED_CASES:
        group = group_by_rule[case.rule_id]
        if group not in seen_groups:
            seen_groups.add(group)
            sample.append(case)
    return tuple(sample)


def _assert_cache_transparent(cases: Sequence[MutationCase]) -> str:
    """Replay `cases` in one shared session and compare each to a cold run.

    Each rule first runs unmutated inside the session, so the mutated run
    must reuse every untouched file and rebuild only the overridden one.
    Returns the digest of the cached findings for evidence.
    """
    mismatches: list[str] = []
    digest = hashlib.sha256()
    cold_reports = [
        _findings_bytes(
            run_selected_rules(ROOT, (case.rule_id,), source_overrides={case.path: _mutate(case)})
        )
        for case in cases
    ]
    with linter_session():
        warmed: set[str] = set()
        for index, case in enumerate(cases):
            if case.rule_id not in warmed:
                run_selected_rules(ROOT, (case.rule_id,))
                warmed.add(case.rule_id)
            cached = _findings_bytes(
                run_selected_rules(
                    ROOT, (case.rule_id,), source_overrides={case.path: _mutate(case)}
                )
            )
            digest.update(cached)
            if cached != cold_reports[index]:
                mismatches.append(f"{case.guard_id}: {case.intent}")
    assert not mismatches, f"session cache changed findings for: {mismatches}"
    return digest.hexdigest()


@pytest.mark.parametrize("case", _sample_cases(), ids=lambda case: case.guard_id)
def test_session_cache_findings_match_uncached_runs_per_group(case: MutationCase) -> None:
    """Guard 1 (always-on sample): cached findings are byte-equal to cold runs.

    One test per rule group, so the groups spread over workers instead of one
    serial test.
    """
    _assert_cache_transparent((case,))


@pytest.mark.benchmark
@pytest.mark.skipif(
    os.environ.get("PYTEST_PERF") != "1",
    reason="full-matrix replay runs on demand: PYTEST_PERF=1 -m benchmark",
)
def test_session_cache_findings_match_uncached_runs_full_matrix() -> None:
    """Guard 1 (full matrix): every owner mutation case is byte-equal cached and cold."""
    spec = os.environ.get("APM_ARCH_CACHE_SHARD")
    cases = _shard_cases(_REPLAYED_CASES, spec)
    assert cases, f"shard {spec!r} selected no cases"
    digest = _assert_cache_transparent(cases)
    print(
        f"full-matrix cached findings sha256={digest} shard={spec or 'all'} "
        f"cases={len(cases)}/{len(_REPLAYED_CASES)}"
    )


_PARSE_ONCE_SLICES = 4

# Each parse-once slice runs inside a measured budget, not the shard-wide 600 s
# faulthandler_timeout (#7139). Measured on 2026-12-18/19 from the --durations call times
# of 17 Integration shard runs (-n 4, --cov), 68 slices: min 222 s, p50 424 s, p95 717 s,
# max 731 s, 18 of 68 over 600 s (slice0 p95 490 s; slices 1-3 p95 688-717 s). The budget
# is the pooled p95 x 1.25, rounded up. Eight slices instead of four do not lower it:
# each session re-parses the tree (~75 s locally), so the total work grew 30% while the
# heaviest slice shrank 4% (local, -n 4).
_SLICE_BUDGET_S = 896


def _parse_once_runs(
    cases: Sequence[MutationCase],
) -> list[tuple[MutationCase, dict[str, str] | None]]:
    """Each case's mutated run, then an unmutated rerun of each rule whose first case is here."""
    runs: list[tuple[MutationCase, dict[str, str] | None]] = [
        (case, {case.path: _mutate(case)}) for case in cases
    ]
    # An unmutated rerun of a rule reads the same contents: one per rule suffices.
    first = {case.rule_id: case for case in reversed(_REPLAYED_CASES)}
    runs += [(case, None) for case in cases if first[case.rule_id] is case]
    return runs


def test_full_matrix_shards_replay_every_case_exactly_once() -> None:
    """Sharding the nightly replay never drops or duplicates a case (#5475)."""
    for total in (1, 2, 4, 7):
        shards = [_shard_cases(_REPLAYED_CASES, f"{index}/{total}") for index in range(total)]
        replayed = sorted(id(case) for shard in shards for case in shard)
        assert replayed == sorted(map(id, _REPLAYED_CASES)), f"{total} shards"
    # Guard 2's slices together are its one-session run list (#6579 shard cap).
    whole = _parse_once_runs(_REPLAYED_CASES)
    sliced = [
        run
        for index in range(_PARSE_ONCE_SLICES)
        for run in _parse_once_runs(_shard_cases(_REPLAYED_CASES, f"{index}/{_PARSE_ONCE_SLICES}"))
    ]
    assert sorted((id(case), runs is None) for case, runs in sliced) == sorted(
        (id(case), runs is None) for case, runs in whole
    )
    for bad in ("4/4", "1", "a/2", "-1/2", "0/0"):
        with pytest.raises(ValueError):
            _shard_cases(_REPLAYED_CASES, bad)


@pytest.mark.parametrize("index", range(_PARSE_ONCE_SLICES), ids=lambda i: f"slice{i}")
def test_session_parses_each_file_content_at_most_once_over_full_matrix(
    index: int, pytestconfig: pytest.Config
) -> None:
    """Guard 2: one session builds each (path, content) once and walks once."""
    runs = _parse_once_runs(_shard_cases(_REPLAYED_CASES, f"{index}/{_PARSE_ONCE_SLICES}"))
    assert len(runs) > 1, f"slice {index} replays too few runs to prove reuse"
    with (
        measured_budget(
            pytestconfig,
            _SLICE_BUDGET_S,
            f"Parse-once slice {index}",
            issue="#7139",
            work="the slice's replay",
        ),
        linter_session() as session,
    ):
        for case, overrides in runs:
            report = run_selected_rules(ROOT, (case.rule_id,), source_overrides=overrides)
            if overrides is not None:
                assert report.exit_code != 0, f"{case.guard_id}: cached run missed its mutation"
            reparsed = sorted(key[0] for key, count in session.fact_builds.items() if count > 1)
            assert not reparsed, f"{case.guard_id}: session re-parsed {reparsed[:10]}"

    assert session.fact_builds, "the session built no facts"
    assert session.max_builds_per_content == 1
    assert session.fact_hits > 0
    assert session.inventory_builds == 1
    assert session.inventory_hits == len(runs) - 1


@pytest.mark.skipif(
    not hasattr(signal, "setitimer"),
    reason="the watchdog needs SIGALRM; elsewhere the budget is checked on return "
    "(tests/unit/scripts/test_measured_budget.py)",
)
def test_a_parse_once_slice_fails_at_its_budget_and_the_worker_lives_on(tmp_path) -> None:
    """#7139: a slice runs inside its measured budget. One that outlasts it (here a 60 s
    hang under a 2 s budget) fails at the budget, naming it and the issue, and the worker
    runs the next test; the shard's 1 s faulthandler timer moves past budget + margin, so
    it never dumps first. Control: a test with no budget dumps at the shard timeout."""
    probe = tmp_path / "test_probe.py"
    probe.write_text(
        "import time\n"
        "from tests.utils.measured_budget import measured_budget\n\n"
        "def test_hung_slice(pytestconfig):\n"
        "    with measured_budget(pytestconfig, 2, 'The probe slice', issue='#7139',\n"
        "                         work='the slice\\'s replay'):\n"
        "        time.sleep(60)\n\n"
        "def test_worker_alive():\n"
        "    print('WORKER-ALIVE')\n\n"
        "def test_no_budget():\n"
        "    time.sleep(2.5)\n",
        encoding="ascii",
    )
    started = time.monotonic()
    done = subprocess.run(
        [
            *(sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-p", "no:xdist"),
            *("-q", "-s", "-o", "faulthandler_timeout=1", "--rootdir", str(tmp_path)),
            str(probe),
        ],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        check=False,
        timeout=50,
        env={**os.environ, "PYTHONPATH": str(ROOT)},
    )
    said = done.stdout + done.stderr
    assert time.monotonic() - started < 45, said
    assert done.returncode == 1, said
    assert "The probe slice took 2 s, over its 2 s budget (#7139)" in said, said
    assert "or cut the slice's replay" in said, said
    assert "1 failed, 2 passed" in said, said
    assert "WORKER-ALIVE" in said, said
    assert "in test_no_budget" in said, said
    assert "in test_hung_slice" not in said, said
