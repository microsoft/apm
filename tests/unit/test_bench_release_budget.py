"""The release budget's bench harness (#6279), pure logic: the VOID rules, no fallback."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.benchmarks import ci_bench, journeys, release_engagement

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-PERF-count-budgets")]

_SPEC = importlib.util.spec_from_file_location(
    "fetch_release_apm",
    Path(__file__).resolve().parents[2] / "scripts" / "perf" / "fetch_release_apm.py",
)
fetch_release_apm = importlib.util.module_from_spec(_SPEC)
sys.modules["fetch_release_apm"] = fetch_release_apm
_SPEC.loader.exec_module(fetch_release_apm)


# -- the published artifact or nothing ---------------------------------------------


def test_a_digest_asset_naming_another_file_is_refused() -> None:
    with pytest.raises(fetch_release_apm.ArtifactError) as raised:
        fetch_release_apm.release_digest(
            "0" * 64 + "  apm-darwin-arm64.tar.gz", "apm-linux-x86_64.tar.gz"
        )

    assert raised.value.code == 2


# -- an explicit CLI is the build under test ---------------------------------------


# -- install=sha keeps the exact harness command lines ------------------------------


def test_trace_fresh_adds_the_verdict_trace_to_fresh_journeys_only() -> None:
    on, off = SimpleNamespace(trace_fresh=True), SimpleNamespace(trace_fresh=False)

    assert journeys._REPLAY_TRACE[0] in journeys._journey("install-cold", on).env
    assert journeys._REPLAY_TRACE[0] in journeys._journey("install-cold-auth", on).env
    assert journeys._journey("install-warm", on) is journeys.JOURNEYS["install-warm"]
    assert journeys._journey("install-cold", off) is journeys.JOURNEYS["install-cold"]


# -- VOID unless every sample proves the shipped entrypoint ran ---------------------

# Pure logic only (no filesystem): the binary population never reads the run root,
# and the fake steps never run in their cwd. File-backed cases live in
# tests/integration/test_bench_release_budget_files.py.
_NO_ROOT = Path("never-read")


def _cells(journey: str, outcomes: list[str | None], shards=("s",), sides=("base", "new")) -> dict:
    def record(outcome: str | None) -> dict:
        return {"samples": [{"replay": outcome} if outcome is not None else {}]}

    return {
        ("tree-10", journey, 30): {
            side: [
                (f"{shard}/{i:02d}", record(o)) for shard in shards for i, o in enumerate(outcomes)
            ]
            for side in sides
        }
    }


@pytest.mark.parametrize(
    ("journey", "good", "bad"),
    [
        ("install-cold", "attested", None),
        ("install-cold", "attested", "attested miss (no record), hit"),
        ("install-noop-replay", "hit", "miss (expired), recorded"),
    ],
)
def test_a_sample_without_its_entrypoint_outcome_voids_the_cell(journey, good, bad) -> None:
    valid = release_engagement.evaluate(_cells(journey, [good, good]), _NO_ROOT, "binary", 2)
    void = release_engagement.evaluate(_cells(journey, [good, bad]), _NO_ROOT, "binary", 2)

    assert [c["verdict"] for c in valid] == ["VALID"]
    assert [c["verdict"] for c in void] == ["VOID"]


def test_too_few_samples_void_the_cell() -> None:
    cells = release_engagement.evaluate(_cells("install-cold", ["attested"]), _NO_ROOT, "binary", 2)

    assert cells[0]["verdict"] == "VOID"


def test_a_non_https_url_or_redirect_target_is_refused() -> None:
    with pytest.raises(fetch_release_apm.ArtifactError):
        fetch_release_apm.require_https("http://github.com/microsoft/apm/releases/x.tar.gz")

    assert fetch_release_apm.require_https("https://pypi.org/x") == "https://pypi.org/x"


def test_the_installed_version_must_match_as_a_whole_token() -> None:
    assert fetch_release_apm.names_version(
        "Agent Package Manager (APM) CLI version 0.40.3", "0.40.3"
    )
    assert not fetch_release_apm.names_version("apm 0.40.30", "0.40.3")


def test_a_missing_side_voids_the_cell_when_the_sample_count_is_unknown() -> None:
    cells = _cells("install-cold", ["attested"], sides=("base",))

    rows = release_engagement.evaluate(cells, _NO_ROOT, "binary", None)

    assert rows[0]["verdict"] == "VOID"
    assert any(reason.startswith("new: no samples") for reason in rows[0]["reasons"])


def test_an_untraced_step_of_a_multi_step_sample_voids_the_cell() -> None:
    tails = iter(["", f"{journeys._REPLAY_LINE}recorded"])
    world = SimpleNamespace(reset_traffic=lambda: None, traffic=dict)
    ctx = SimpleNamespace(
        world=world, spawn_log=None, timed_run=lambda argv, cwd: (0, next(tails), 0.1, 1)
    )
    journey = SimpleNamespace(steps=lambda _ctx: [(["install"], _NO_ROOT)] * 2, oracle=None)

    sample, _output = journeys._timed(ctx, journey)

    assert not release_engagement.engaged(sample.replay, "recorded")


# -- a frozen binary's hook-derived counts are N/A, never 0 (#6279) -----------------


def test_an_uncounted_sample_reports_no_spawn_counts() -> None:
    world = SimpleNamespace(reset_traffic=lambda: None, traffic=dict)
    ctx = SimpleNamespace(world=world, spawn_log=None, timed_run=lambda argv, cwd: (0, "", 0.1, 1))
    journey = SimpleNamespace(steps=lambda _ctx: [(["install"], _NO_ROOT)], oracle=None)

    sample, _output = journeys._timed(ctx, journey)

    assert (sample.spawns, sample.modules, sample.git_verbs) == (None, None, None)


def test_duplicated_records_of_one_pair_do_not_count_as_more_pairs() -> None:
    record = {"samples": [{"replay": "attested"}]}
    cells = {
        ("tree-10", "install-cold", 30): {
            side: [("shard-1/00", record)] * 3 for side in ("base", "new")
        }
    }

    rows = release_engagement.evaluate(cells, _NO_ROOT, "binary", 3)

    assert (rows[0]["pairs"], rows[0]["verdict"]) == (1, "VOID")


# -- each runner/pair label is one observation -------------------------------------


def _labelled(cpus: dict[str, list[float]]) -> dict:
    return {
        side: [(label, {"cpu_p50_s": cpu}) for label, values in cpus.items() for cpu in values]
        for side in ("base", "new")
    }


@pytest.mark.parametrize("side", ["base", "new"])
def test_a_duplicated_label_on_either_side_pairs_nothing_and_voids_the_cell(side) -> None:
    cells = _cells("install-cold", ["attested"] * 3)
    sides = cells[("tree-10", "install-cold", 30)]
    sides[side].append(sides[side][0])

    rows = release_engagement.evaluate(cells, _NO_ROOT, "binary", 3)

    assert ci_bench._ratios(sides, lambda r: 1.0) == []
    assert rows[0]["verdict"] == "VOID"
    assert f"{side}: duplicate pair labels (s/00)" in rows[0]["reasons"]


def test_identical_sides_with_repeated_labels_have_no_paired_median() -> None:
    spread = _labelled({"s/00": [1.0, 100.0], "s/01": [1.0, 100.0]})
    for _label, record in (*spread["base"], *spread["new"]):
        record["samples"] = [{"replay": "attested"}]

    rows = release_engagement.evaluate(
        {("tree-10", "install-cold", 30): spread}, _NO_ROOT, "binary", 2
    )

    assert ci_bench._paired(spread, ci_bench._cpu) is None
    assert rows[0]["verdict"] == "VOID"


@pytest.mark.parametrize("explicit", ["", "   "])
def test_an_explicit_empty_apm_never_falls_back(explicit, monkeypatch) -> None:
    monkeypatch.setenv("APM_BINARY_PATH", __file__)

    with pytest.raises(SystemExit, match="empty path"):
        journeys.resolve_apm(explicit)


# -- a pooled rerun keeps each workflow run's identity ------------------------------


# -- the budget judge: PASS / FAIL / INCONCLUSIVE against T (#6279) -------------

_KEY = "tree-10/install-cold/30"
_BUDGET = {"population": "pypi", "gated": {_KEY: 0.05}, "reported": []}


def _judge(p50, band, *, n=15, void=False, budget=_BUDGET, instrument="VALID", prior=None):
    row = {
        "fixture": "tree-10",
        "journey": "install-cold",
        "rtt_ms": 30,
        "paired_new_over_base": p50,
        "paired_band": band,
        "paired_n": n,
    }
    engaged_row = {
        "fixture": "tree-10",
        "journey": "install-cold",
        "rtt_ms": 30,
        "verdict": "VOID" if void else "VALID",
        "reasons": ["new: no samples"] if void else [],
    }
    return release_engagement.judge([row], [engaged_row], budget, instrument, "pypi", prior)


@pytest.mark.parametrize(
    ("p50", "band", "verdict", "rerun"),
    [
        (1.05, (1.0, 1.06), "PASS", False),
        (1.0501, (1.0, 1.06), "FAIL", False),
        (1.05, (1.0, 1.0601), "INCONCLUSIVE", True),
        (1.2, (1.0, 1.3), "FAIL", False),
    ],
)
def test_the_first_attempt_judges_p50_and_band_against_t(p50, band, verdict, rerun) -> None:
    result = _judge(p50, band)

    assert [c["verdict"] for c in result["cells"]] == [verdict]
    assert result["attempt"] == 1 and result["rerun"] is rerun


@pytest.mark.parametrize(
    ("kwargs", "verdict"),
    [
        ({"void": True}, "VOID"),
        ({"instrument": "VOID"}, "VOID"),
        ({"instrument": "UNCONTROLLED"}, "VOID"),
        ({"budget": {"population": "pypi", "gated": {}, "reported": []}}, "INCONCLUSIVE"),
        (
            {"budget": {"population": "binary", "gated": {_KEY: 0.05}, "reported": []}},
            "INCONCLUSIVE",
        ),
        ({"budget": {"population": "pypi", "gated": {_KEY: 0.16}, "reported": []}}, "REPORTED"),
        ({"budget": {"population": "pypi", "gated": {}, "reported": [_KEY]}}, "REPORTED"),
    ],
)
def test_a_void_cell_or_a_missing_t_is_never_pass_nor_rerun(kwargs, verdict) -> None:
    result = _judge(1.0, (0.99, 1.01), **kwargs)

    assert [c["verdict"] for c in result["cells"]] == [verdict]
    assert result["rerun"] is False


@pytest.mark.parametrize(
    ("first", "p50", "n", "verdict"),
    [
        ((1.05, (1.0, 1.07)), 1.05, 30, "PASS"),
        ((1.05, (1.0, 1.07)), 1.0501, 30, "FAIL"),
        ((1.05, (1.0, 1.07)), 1.0, 29, "VOID"),
        ((1.0, (0.99, 1.01)), 1.3, 30, "PASS"),
        ((1.2, (1.1, 1.3)), 1.0, 30, "FAIL"),
    ],
)
def test_the_one_rerun_is_final_on_p50_and_never_reopens_a_settled_cell(
    first, p50, n, verdict
) -> None:
    prior = _judge(*first)

    result = _judge(p50, (0.5, 2.0), n=n, prior=prior)

    assert [c["verdict"] for c in result["cells"]] == [verdict]
    assert result["attempt"] == 2 and result["rerun"] is False


@pytest.mark.parametrize(
    ("prior", "budget"),
    [
        (lambda: _judge(1.05, (1.0, 1.07), prior=_judge(1.05, (1.0, 1.07))), _BUDGET),
        (lambda: _judge(1.0, (0.99, 1.01)), _BUDGET),
        (
            lambda: _judge(1.05, (1.0, 1.07)),
            {"population": "pypi", "gated": {_KEY: 0.2}, "reported": []},
        ),
    ],
    ids=["second-rerun", "nothing-inconclusive", "changed-t"],
)
def test_a_rerun_is_refused_unless_it_is_the_one_rerun_of_an_inconclusive_run(
    prior, budget
) -> None:
    with pytest.raises(release_engagement.BudgetError):
        release_engagement.check_rerun(prior(), budget)


# The trace a fresh token install prints on 0.40.3 (perf-bench run 49455270182): its
# github-auth-first warning keeps the run from attesting, and the line still proves
# the shipped entrypoint ran.
_AUTH_OUTCOME = (
    "no attestation (printed: [!] github-auth-first is enabled: git credentials will be "
    "forwarded on the first)"
)


@pytest.mark.parametrize(
    ("journey", "outcome", "verdict"),
    [
        ("install-cold-auth", _AUTH_OUTCOME, "VALID"),
        ("install-cold-auth", "attested", "VALID"),
        ("install-cold-auth", "no attestation (printed: [!] something else is wrong)", "VOID"),
        ("install-cold-auth", None, "VOID"),
        ("install-cold-auth", "hit", "VOID"),
        ("install-cold-auth", "recorded", "VOID"),
        ("install-cold-auth", "miss (expired)", "VOID"),
        ("install-cold-auth", f"{_AUTH_OUTCOME}, hit", "VOID"),
        ("install-cold", _AUTH_OUTCOME, "VOID"),
        ("install-cold", "attested", "VALID"),
    ],
)
def test_only_the_token_install_may_end_without_attestation(journey, outcome, verdict) -> None:
    rows = release_engagement.evaluate(_cells(journey, [outcome] * 2), _NO_ROOT, "binary", 2)

    assert [r["verdict"] for r in rows] == [verdict]


# -- the roster: required, prior and measured cells; settled cells are immutable ----

_REPLAY = "tree-10/install-noop-replay/30"


def _row(journey: str, p50: float, band: tuple[float, float], n: int = 15) -> dict:
    cell = {"fixture": "tree-10", "journey": journey, "rtt_ms": 30}
    return {**cell, "paired_new_over_base": p50, "paired_band": band, "paired_n": n}


def _engaged(journey: str, verdict: str = "VALID") -> dict:
    reasons = [] if verdict == "VALID" else ["new: no samples"]
    return {
        "fixture": "tree-10",
        "journey": journey,
        "rtt_ms": 30,
        "verdict": verdict,
        "reasons": reasons,
    }


_TWO = {"population": "pypi", "gated": {_KEY: 0.05, _REPLAY: 0.05}, "reported": []}


def _two_judge(rows, engagement, prior=None) -> dict:
    return release_engagement.judge(rows, engagement, _TWO, "VALID", "pypi", prior)


def test_a_required_cell_without_a_measurement_is_void() -> None:
    result = _two_judge(
        [_row("install-noop-replay", 1.0, (0.99, 1.01))], [_engaged("install-noop-replay")]
    )

    verdicts = {c["cell"]: c["verdict"] for c in result["cells"]}
    assert verdicts == {_KEY: "VOID", _REPLAY: "PASS"}
    assert release_engagement.budget_exit(result) == 1


def test_a_rerun_measuring_only_the_inconclusive_cell_keeps_the_attempt1_fail() -> None:
    prior = _two_judge(
        [_row("install-cold", 1.2, (1.1, 1.3)), _row("install-noop-replay", 1.05, (1.0, 1.07))],
        [_engaged("install-cold"), _engaged("install-noop-replay")],
    )

    rerun = _two_judge(
        [_row("install-noop-replay", 1.0, (0.99, 1.01), n=30)],
        [_engaged("install-noop-replay")],
        prior,
    )

    verdicts = {c["cell"]: c["verdict"] for c in rerun["cells"]}
    assert verdicts == {_KEY: "FAIL", _REPLAY: "PASS"}
    assert release_engagement.budget_exit(rerun) == 1


@pytest.mark.parametrize(
    ("rerun_row", "rerun_engaged"),
    [
        (_row("install-cold", 1.3, (1.2, 1.4), n=30), "VALID"),
        (_row("install-cold", 1.0, (0.99, 1.01), n=30), "VOID"),
    ],
    ids=["new-numbers", "now-void"],
)
def test_a_settled_cell_keeps_its_attempt1_verdict_and_numbers(rerun_row, rerun_engaged) -> None:
    prior = _two_judge(
        [_row("install-cold", 1.0, (0.99, 1.01)), _row("install-noop-replay", 1.05, (1.0, 1.07))],
        [_engaged("install-cold"), _engaged("install-noop-replay")],
    )

    rerun = _two_judge(
        [rerun_row, _row("install-noop-replay", 1.0, (0.99, 1.01), n=30)],
        [_engaged("install-cold", rerun_engaged), _engaged("install-noop-replay")],
        prior,
    )

    cold = next(c for c in rerun["cells"] if c["cell"] == _KEY)
    assert (cold["verdict"], cold["p50"], cold["band"], cold["pairs"]) == (
        "PASS",
        1.0,
        (0.99, 1.01),
        15,
    )
    assert release_engagement.budget_exit(rerun) == 0


# -- a non-finite T or measurement never judges a cell PASS -------------------------


@pytest.mark.parametrize("t", ["NaN", "Infinity", "true"])
def test_a_non_finite_or_non_numeric_t_is_refused(t) -> None:
    data = json.loads(f'{{"population": "pypi", "gated": {{"{_KEY}": {t}}}}}')

    with pytest.raises(release_engagement.BudgetError, match="finite"):
        release_engagement.parse_budget(data)


@pytest.mark.parametrize("p50", [float("nan"), float("inf")])
def test_a_non_finite_measurement_is_void_on_either_attempt(p50) -> None:
    first = _judge(p50, (1.0, 1.06))
    rerun = _judge(p50, (1.0, 1.06), n=30, prior=_judge(1.05, (1.0, 1.07)))

    assert [c["verdict"] for c in first["cells"]] == ["VOID"]
    assert [c["verdict"] for c in rerun["cells"]] == ["VOID"]


@pytest.mark.parametrize("data", [[], None, "pypi"], ids=["list", "null", "string"])
def test_a_t_file_that_is_not_an_object_is_refused(data) -> None:
    with pytest.raises(release_engagement.BudgetError, match="JSON object"):
        release_engagement.parse_budget(data)


@pytest.mark.parametrize("entry", [None, 3, ["a"]], ids=["null", "number", "list"])
def test_a_reported_entry_that_is_not_a_cell_name_is_refused(entry) -> None:
    """Copilot release_engagement:232: a malformed entry is the budget refusal (exit 2),
    never a TypeError traceback."""
    data = {"population": "pypi", "gated": {}, "reported": [_KEY, entry]}

    with pytest.raises(release_engagement.BudgetError, match="reported"):
        release_engagement.parse_budget(data)
