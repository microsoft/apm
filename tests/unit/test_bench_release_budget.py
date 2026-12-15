"""The release budget's bench harness (#6279), pure logic: the VOID rules, no fallback."""

from __future__ import annotations

import importlib.util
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
