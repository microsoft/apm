"""The count-budget table and its comparison (perf promise engine, layer 1).

Every budget row carries a reason and the PR that set it, and sits within the
slack of its measured count, so a budget only moves in an explicit, re-measured
PR. The comparison fails a counter over budget or without a row, and turns a
counter well under budget into a "tighten" note.
"""

from __future__ import annotations

import math
import os

import pytest

from tests.fixtures.perf.count_budgets import (
    AA_JITTER,
    JOURNEYS,
    SKILL_JOURNEYS,
    compare,
    flatten,
    load_budgets,
    readers,
    row_problems,
    slack,
)
from tests.fixtures.perf.counters import spawn_counter_module

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-PERF-count-budgets")]


def _row(measured: int, **extra) -> dict:
    return {
        "budget": measured + slack(measured),
        "measured": measured,
        "reason": "r",
        "pr": "#1",
    } | extra


def test_every_budget_row_has_a_reason_a_pr_and_a_budget_within_slack() -> None:
    assert row_problems(load_budgets()) == []


def test_a_row_without_reason_or_pr_or_beyond_its_slack_is_refused() -> None:
    journeys = {name: {"git.clone": _row(20)} for name in JOURNEYS}
    journeys["install-cold"] = {
        "git.clone": _row(20, reason=" "),
        "http.requests": _row(41, pr="5245"),
        "fs.stat_calls": _row(100, budget=200),
    }
    problems = row_problems(journeys)
    assert "install-cold git.clone: no reason" in problems
    assert "install-cold http.requests: pr must be '#<number>', got '5245'" in problems
    assert any(p.startswith("install-cold fs.stat_calls: budget 200 exceeds") for p in problems)
    assert row_problems({}) == [f"journey {name} has no budget rows" for name in JOURNEYS]
    # A journey present with no rows budgets nothing: refused like a missing one.
    empty = {name: {} for name in JOURNEYS}
    assert row_problems(empty) == [f"journey {name} has no budget rows" for name in JOURNEYS]


def test_slack_is_one_or_five_percent() -> None:
    assert [slack(n) for n in (0, 10, 20, 21, 1000)] == [1, 1, 1, 2, 50]


def test_a_jittering_counter_gets_its_aa_jitter_plus_one_as_slack() -> None:
    rows = {name: {"git.clone": _row(20)} for name in JOURNEYS}
    rows["outdated"] = {"fs.scandir_calls": _row(2, budget=6)}
    accepted = row_problems(rows)
    rows["outdated"] = {"fs.scandir_calls": _row(2, budget=7)}

    rejected = row_problems(rows)

    assert not any(p.startswith("outdated fs.scandir_calls") for p in accepted)
    assert any(
        p.startswith("outdated fs.scandir_calls: budget 7 exceeds measured 2 + slack 4")
        for p in rejected
    )


def test_an_exact_counter_keeps_the_standard_slack() -> None:
    rows = {name: {"git.clone": _row(20)} for name in JOURNEYS}
    rows["outdated"] = {"fs.realpath_calls": _row(2, budget=4)}

    problems = row_problems(rows)

    assert "fs.realpath_calls" not in AA_JITTER
    assert any(
        p.startswith("outdated fs.realpath_calls: budget 4 exceeds measured 2 + slack 1")
        for p in problems
    )


def test_a_jittering_counter_tightens_only_below_its_aa_jitter_slack() -> None:
    rows = {"fs.scandir_calls": _row(60, budget=64)}

    within = compare("uninstall", {"fs.scandir_calls": 56}, rows)
    below = compare("uninstall", {"fs.scandir_calls": 55}, rows)

    assert within == ([], [])
    assert below == (
        [],
        ["uninstall fs.scandir_calls: observed 55, budget 64: tighten to 59 in a PR"],
    )


def test_a_row_level_jitter_field_is_refused() -> None:
    rows = {name: {"git.clone": _row(20)} for name in JOURNEYS}
    rows["outdated"] = {"fs.scandir_calls": _row(2, budget=6, jitter=3)}

    problems = row_problems(rows)

    assert "outdated fs.scandir_calls: jitter is not a row field; AA_JITTER holds it" in problems


def test_over_budget_and_unbudgeted_counters_fail_with_the_diff() -> None:
    rows = {"git.clone": _row(20), "http.requests": _row(41)}
    over, tighten = compare(
        "install-cold", {"git.clone": 22, "http.requests": 41, "git.fetch": 3}, rows
    )
    assert over == [
        "install-cold git.clone: budget 21, observed 22 (+1); a regression, or a justified "
        "change that needs a budget row with reason and pr",
        "install-cold git.fetch: unbudgeted, observed 3 (+3); a regression, or a justified "
        "change that needs a budget row with reason and pr",
    ]
    assert tighten == []


def test_a_counter_well_under_budget_is_a_tighten_note_not_a_failure() -> None:
    over, tighten = compare("install-noop", {"fs.stat_calls": 900}, {"fs.stat_calls": _row(1000)})
    assert over == []
    assert tighten == [
        "install-noop fs.stat_calls: observed 900, budget 1050: tighten to 945 in a PR"
    ]
    # Within the slack of the measured count (run-to-run jitter): neither.
    for jitter in (1000, 960, 1049):
        rows = {"fs.stat_calls": _row(1000)}
        assert compare("install-noop", {"fs.stat_calls": jitter}, rows) == ([], []), jitter


def test_flatten_names_git_verbs_http_and_fs_counters() -> None:
    counts = {"git_verbs": {"clone": 2}, "fs": {"files_written": 7, "hashed_bytes": 9}}
    flat = flatten(counts, {"requests": 4, "connects": 1, "round_trips": 6})
    assert flat["git.clone"] == 2 and flat["http.requests"] == 4 and flat["http.connects"] == 1
    assert flat["fs.files_written"] == 7 and flat["fs.lockfile_reads"] == 0
    assert "http.round_trips" not in flat


def test_import_modules_is_budgeted_only_where_a_journey_carries_its_row() -> None:
    """``import.modules`` (#7116): flattened from the counters' ``modules``; a journey
    without its row reports it, one with a row is judged like any counter."""
    observed = flatten({"modules": 290}, {})
    row = {"budget": 280, "measured": 270, "reason": "r", "pr": "#7116"}

    assert observed["import.modules"] == 290
    assert compare("install-cold", observed, {}) == ([], [])
    over, _ = compare("install-noop-replay", observed, {"import.modules": row})
    assert over == [
        "install-noop-replay import.modules: budget 280, observed 290 (+10); a regression, "
        "or a justified change that needs a budget row with reason and pr"
    ]


@pytest.mark.parametrize("journey", SKILL_JOURNEYS)
@pytest.mark.parametrize("counter", ["fs.stat_calls", "fs.lstat_calls"])
def test_six_percent_over_v0_39_2_path_calls_fails_the_skill_budget(
    journey: str, counter: str
) -> None:
    """QL R198: the 50-skill rows hold v0.39.2's path calls, so +6% fails and +5% passes."""
    row = load_budgets()[journey][counter]
    assert "v0.39.2 7c7f7993" in row["reason"], row
    measured = int(row["measured"])

    over, _ = compare(journey, {counter: math.ceil(measured * 1.06)}, {counter: row})
    within, _ = compare(journey, {counter: measured + slack(measured)}, {counter: row})

    assert over and over[0].startswith(f"{journey} {counter}: budget "), over
    assert within == []


class _CountingDigest:
    """Counts the bytes a verdict digest is fed (its MAC and keyed tag see the same)."""

    def __init__(self) -> None:
        self.fed = 0

    def put(self, tag: str, data: bytes) -> None:
        self.fed += len(tag.encode()) + len(data)


def _body_bytes(issued: float, checked: float) -> int:
    from apm_cli.install import verdict_inputs, verdict_policy, verdict_record

    expiry = issued + verdict_policy._RECORD_MAX_AGE
    record = {
        "stdout": "",
        "stderr": "",
        "exit": 0,
        "issued_at": issued,
        "expires_at": min(expiry, checked + verdict_inputs._NOTICE_PERIOD),
        "kind": "local",
        "provenance": None,
    }
    digest = _CountingDigest()
    verdict_record._body(digest, record)
    return digest.fed


def test_the_pinned_clock_hashes_one_width_for_any_reading() -> None:
    """Rule (e): clock readings and update-check times of different repr() widths hash
    equal record bytes once pinned (old: 2 bytes per character apart, a flaky row)."""
    readings = (1765904178.5, 1765904178.1234567)
    assert len({len(repr(raw)) for raw in readings}) == 2  # the two widths
    for issued, checked in ((readings, (readings[0],) * 2), ((readings[0],) * 2, readings)):
        raw = [_body_bytes(issued[run], checked[run] - 60) for run in (0, 1)]
        assert raw[0] != raw[1], raw  # unpinned: the widths reach the hashed bytes
    pin = spawn_counter_module().whole_seconds
    pinned = [_body_bytes(pin(lambda r=r: r)(), pin(lambda r=r: r - 60)()) for r in readings]
    assert pinned[0] == pinned[1], pinned


def _startup_bytes(root, inode: int | None, monkeypatch: pytest.MonkeyPatch) -> int:
    """Bytes ``verdict_inputs.key_startup`` feeds for *root*, its inode read as *inode*.

    The machine policy-scripts folder it keys reads as an empty folder beside *root*
    (redirected at the directory-listing boundary), never the host's policy folder.
    """
    from apm_cli.core.lifecycle_scripts import _get_policy_scripts_dir
    from apm_cli.install import verdict_inputs

    machine = os.fspath(_get_policy_scripts_dir())
    policy = root.parent / "policy.d"
    policy.mkdir(exist_ok=True)
    scanned = []
    real_scandir = os.scandir

    def scandir(path="."):  # the I/O boundary: the machine policy folder only
        if os.fspath(path) == machine:
            scanned.append(path)
            return real_scandir(policy)
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", scandir)

    real = os.stat

    def stat(path, *args, **kwargs):  # the I/O boundary: the root's stat only
        info = real(path, *args, **kwargs)
        if inode is None or os.fspath(path) != os.fspath(root):
            return info
        fields = list(info[:10])
        fields[1] = inode
        return os.stat_result(fields)

    monkeypatch.setattr(os, "stat", stat)
    try:
        digest = _CountingDigest()
        verdict_inputs.key_startup(digest, root, "", [])
    finally:
        monkeypatch.setattr(os, "stat", real)
        monkeypatch.setattr(os, "scandir", real_scandir)
    assert scanned == [machine], scanned  # its one listing read the isolated folder
    return digest.fed


def test_one_project_root_hashes_one_identity_width(tmp_path, monkeypatch) -> None:
    """Rule (e): the root identity is a verdict input as decimal text, so two roots
    whose inodes differ in digits hash different bytes (the unpinned control). The
    host-env oracle therefore replays one root, whose identity hashes the same."""
    root = tmp_path / "project"
    root.mkdir()
    unpinned = [_startup_bytes(root, inode, monkeypatch) for inode in (99999, 100000)]
    assert unpinned[1] == unpinned[0] + 1, unpinned
    one_root = [_startup_bytes(root, None, monkeypatch) for _ in range(2)]
    assert one_root[0] == one_root[1], one_root


_CONNECTS_ROW = {
    "http.connects": {"budget": 4, "measured": 3, "reason": "r", "pr": "#1"},
    "http.requests": {"budget": 11, "measured": 10, "reason": "r", "pr": "#1"},
}


@pytest.mark.parametrize("connects", [1, 2, 3, 4])
def test_pooled_connections_inside_their_band_are_neither_over_nor_a_tighten_note(connects):
    """#6849: keep-alive connections vary with scheduling (CI: 3 or 2 on identical runs);
    inside 1..min(requests, budget) they pass, and a lucky schedule is no tighten note."""
    from tests.fixtures.perf.count_budgets import compare

    over, tighten = compare(
        "update", {"http.connects": connects, "http.requests": 10}, _CONNECTS_ROW
    )

    assert (over, tighten) == ([], [])


@pytest.mark.parametrize(
    ("connects", "requests"),
    [(5, 10), (3, 2), (0, 10)],
    ids=["over-budget", "more-connections-than-requests", "requests-without-a-connection"],
)
def test_pooled_connections_outside_their_band_are_over(connects, requests):
    from tests.fixtures.perf.count_budgets import compare

    over, _ = compare(
        "update", {"http.connects": connects, "http.requests": requests}, _CONNECTS_ROW
    )

    assert [line for line in over if "http.connects" in line] == [
        line for line in over if "pooled connections" in line
    ]
    assert any("pooled connections" in line for line in over), over


def test_an_over_budget_lockfile_read_count_names_who_read_the_lockfile() -> None:
    """A ``fs.lockfile_reads`` overage names each reader of apm.lock.yaml, so an extra read
    seen only on some runners is named by the red itself; the attribution is never a
    budgeted counter (Smoke 4 ``install-g-23-plugins-repass``, 26 against 25)."""
    counts = {
        "fs": {
            "lockfile_reads": 3,
            "lockfile_read_by.install/service.py:run": 2,
            "lockfile_read_by.deps/previous_user_state.py:capture": 1,
        }
    }
    observed = flatten(counts, {})
    rows = {"fs.lockfile_reads": {"budget": 2, "measured": 2, "reason": "r", "pr": "#1"}}

    over, tighten = compare("journey", observed, rows, readers=readers(counts))

    assert len(over) == 1, over
    assert over[0].startswith("journey fs.lockfile_reads: budget 2, observed 3 (+1)"), over
    assert over[0].endswith(
        "; read by: 2x install/service.py:run, 1x deps/previous_user_state.py:capture"
    ), over
    assert tighten == []
    # Attribution never becomes a counter: every flatten() key stays budgetable.
    assert not [key for key in observed if "lockfile_read_by" in key], sorted(observed)
