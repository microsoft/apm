"""The release budget's bench harness (#6279): verified artifacts, no fallback, VOID proof."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import sys
import tarfile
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

_WHEEL = b"the published apm-cli wheel"
_WHEEL_NAME = "apm_cli-0.40.3-py3-none-any.whl"


_WHEEL_URL = "https://files.pythonhosted.org/packages/w.whl"


def _pypi(wheel_bytes: bytes, digest: str | None, url: str = _WHEEL_URL) -> dict[str, bytes]:
    entry = {"packagetype": "bdist_wheel", "filename": _WHEEL_NAME, "url": url}
    entry["digests"] = {"sha256": digest} if digest else {}
    return {
        fetch_release_apm.PYPI_JSON.format(version="0.40.3"): json.dumps(
            {"urls": [entry]}
        ).encode(),
        url: wheel_bytes,
    }


def test_a_tampered_wheel_fails_before_it_is_installed(tmp_path: Path) -> None:
    published = hashlib.sha256(_WHEEL).hexdigest()
    urls = _pypi(b"a tampered wheel", published)

    code = fetch_release_apm.main(["pypi", "0.40.3", "--dest", str(tmp_path)], urls.__getitem__)

    assert code == 3
    assert not (tmp_path / "dl" / _WHEEL_NAME).exists()
    assert not (tmp_path / ".venv").exists()


def test_a_wheel_without_a_published_digest_fails(tmp_path: Path) -> None:
    code = fetch_release_apm.main(
        ["pypi", "0.40.3", "--dest", str(tmp_path)], _pypi(_WHEEL, None).__getitem__
    )

    assert code == 2
    assert not (tmp_path / ".venv").exists()


def _bundle(content: bytes) -> bytes:
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as tar:
        info = tarfile.TarInfo("apm-linux-x86_64/apm")
        info.size = len(content)
        tar.addfile(info, io.BytesIO(content))
    return data.getvalue()


def test_a_tampered_binary_bundle_fails_before_it_is_extracted(tmp_path: Path) -> None:
    asset = "apm-linux-x86_64.tar.gz"
    published = hashlib.sha256(_bundle(b"published binary")).hexdigest()
    urls = {
        fetch_release_apm.RELEASE_ASSET.format(version="0.40.3", name=f"{asset}.sha256"): (
            f"{published}  {asset}\n".encode()
        ),
        fetch_release_apm.RELEASE_ASSET.format(version="0.40.3", name=asset): _bundle(b"tampered"),
    }

    with pytest.raises(fetch_release_apm.ArtifactError) as raised:
        fetch_release_apm.install_binary("0.40.3", tmp_path, urls.__getitem__, "apm-linux-x86_64")

    assert raised.value.code == 3
    assert not (tmp_path / "apm-linux-x86_64").exists()


def test_a_digest_asset_naming_another_file_is_refused() -> None:
    with pytest.raises(fetch_release_apm.ArtifactError) as raised:
        fetch_release_apm.release_digest(
            "0" * 64 + "  apm-darwin-arm64.tar.gz", "apm-linux-x86_64.tar.gz"
        )

    assert raised.value.code == 2


# -- an explicit CLI is the build under test ---------------------------------------


def test_an_explicit_apm_that_does_not_exist_never_falls_back(tmp_path: Path) -> None:
    with pytest.raises(SystemExit, match="no fallback"):
        journeys.resolve_apm(str(tmp_path / "missing" / "apm"))


def test_an_explicit_apm_resolves_to_itself(tmp_path: Path) -> None:
    apm = tmp_path / "apm"
    apm.write_text("#!/bin/sh\n", encoding="utf-8")

    assert journeys.resolve_apm(str(apm)) == [str(apm.resolve())]


# -- install=sha keeps the exact harness command lines ------------------------------


def _abab_argvs(tmp_path: Path, **extra) -> list[list[str]]:
    calls: list[list[str]] = []
    args = SimpleNamespace(
        out=str(tmp_path),
        base_apm="B",
        new_apm="N",
        profile=False,
        pairs=1,
        fixtures="tree-10",
        journeys="install-noop",
        rtt="30",
        work_counts=True,
        **extra,
    )
    ci_bench.abab(args, run=lambda argv: calls.append(argv) or 0)
    return calls


def test_the_default_run_keeps_the_parent_command_lines(tmp_path: Path) -> None:
    out = tmp_path.resolve()
    common = ["--fixtures", "tree-10", "--journeys", "install-noop", "--rtt", "30"]
    common += ["--rtt-journeys", "install-noop", "--runs", "1", "--counts"]
    load = ["--max-load", "1000000", "--load-wait-min", "0"]
    counted = str(Path(ci_bench.tempfile.gettempdir()) / "apm-bench-work-counts")

    assert _abab_argvs(tmp_path) == [
        ["run", "--apm", "B", *common, *load, "--work", str(out / "work" / "base"),
         "--out", str(out / "runs" / "base-00")],
        ["run", "--apm", "N", *common, *load, "--work", str(out / "work" / "new"),
         "--out", str(out / "runs" / "new-00")],
        ["run", "--apm", "B", *common, "--count-fs", "--serial-resolve", *load, "--work", counted,
         "--out", str(out / "runs" / "counts-base")],
        ["run", "--apm", "N", *common, "--count-fs", "--serial-resolve", *load, "--work", counted,
         "--out", str(out / "runs" / "counts-new")],
    ]  # fmt: skip


def test_a_binary_release_run_traces_fresh_and_skips_the_counted_run(tmp_path: Path) -> None:
    calls = _abab_argvs(tmp_path, trace_fresh=True, population="binary")

    assert len(calls) == 2
    assert all(argv[-1] == "--trace-fresh" for argv in calls)


def test_trace_fresh_adds_the_verdict_trace_to_fresh_journeys_only() -> None:
    on, off = SimpleNamespace(trace_fresh=True), SimpleNamespace(trace_fresh=False)

    assert journeys._REPLAY_TRACE[0] in journeys._journey("install-cold", on).env
    assert journeys._REPLAY_TRACE[0] in journeys._journey("install-cold-auth", on).env
    assert journeys._journey("install-warm", on) is journeys.JOURNEYS["install-warm"]
    assert journeys._journey("install-cold", off) is journeys.JOURNEYS["install-cold"]


# -- VOID unless every sample proves the shipped entrypoint ran ---------------------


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
def test_a_sample_without_its_entrypoint_outcome_voids_the_cell(
    journey, good, bad, tmp_path
) -> None:
    valid = release_engagement.evaluate(_cells(journey, [good, good]), tmp_path, "binary", 2)
    void = release_engagement.evaluate(_cells(journey, [good, bad]), tmp_path, "binary", 2)

    assert [c["verdict"] for c in valid] == ["VALID"]
    assert [c["verdict"] for c in void] == ["VOID"]


def test_too_few_samples_void_the_cell(tmp_path: Path) -> None:
    cells = release_engagement.evaluate(_cells("install-cold", ["attested"]), tmp_path, "binary", 2)

    assert cells[0]["verdict"] == "VOID"


def test_binary_counts_are_not_applicable_and_pip_counts_need_a_counter_log(tmp_path: Path) -> None:
    cells = _cells("install-cold", ["attested", "attested"])
    for side in ("base", "new"):
        run = tmp_path / f"counts-{side}"
        run.mkdir()
        record = {"fixture": "tree-10", "journey": "install-cold", "rtt_ms": 30, "fs": {}}
        (run / "journeys-1.json").write_text(json.dumps({"results": [record]}), encoding="utf-8")

    binary = release_engagement.evaluate(cells, tmp_path, "binary", 2)
    pypi = release_engagement.evaluate(cells, tmp_path, "pypi", 2)

    assert binary[0]["counts"].startswith("N/A") and binary[0]["verdict"] == "VALID"
    assert pypi[0]["counts"] == "missing" and pypi[0]["verdict"] == "VOID"


def test_a_non_https_url_or_redirect_target_is_refused() -> None:
    with pytest.raises(fetch_release_apm.ArtifactError):
        fetch_release_apm.require_https("http://github.com/microsoft/apm/releases/x.tar.gz")

    assert fetch_release_apm.require_https("https://pypi.org/x") == "https://pypi.org/x"


def test_a_wheel_outside_files_pythonhosted_is_refused(tmp_path: Path) -> None:
    urls = _pypi(_WHEEL, hashlib.sha256(_WHEEL).hexdigest(), "https://mirror.example/w.whl")

    code = fetch_release_apm.main(["pypi", "0.40.3", "--dest", str(tmp_path)], urls.__getitem__)

    assert code == 2
    assert not (tmp_path / "dl").exists()


def test_a_version_with_a_trailing_newline_is_refused(tmp_path: Path) -> None:
    code = fetch_release_apm.main(["pypi", "0.40.3\n", "--dest", str(tmp_path)], {}.__getitem__)

    assert code == 2


def test_the_installed_version_must_match_as_a_whole_token() -> None:
    assert fetch_release_apm.names_version(
        "Agent Package Manager (APM) CLI version 0.40.3", "0.40.3"
    )
    assert not fetch_release_apm.names_version("apm 0.40.30", "0.40.3")


def _count_log(root: Path, shard: str, side: str, fs: dict) -> None:
    run = root / shard / "runs" / f"counts-{side}"
    run.mkdir(parents=True)
    record = {"fixture": "tree-10", "journey": "install-cold", "rtt_ms": 30, "fs": fs}
    (run / "journeys-1.json").write_text(json.dumps({"results": [record]}), encoding="utf-8")


def test_pip_counts_need_a_counter_log_for_both_sides_on_every_runner(tmp_path: Path) -> None:
    cells = _cells("install-cold", ["attested"], shards=("shard-1", "shard-2"))
    _count_log(tmp_path, "shard-1", "base", {"stat": 3})

    partial = release_engagement.evaluate(cells, tmp_path, "pypi", 2)
    for shard, side in (("shard-1", "new"), ("shard-2", "base"), ("shard-2", "new")):
        _count_log(tmp_path, shard, side, {"stat": 3})
    complete = release_engagement.evaluate(cells, tmp_path, "pypi", 2)

    assert (partial[0]["counts"], partial[0]["verdict"]) == ("missing", "VOID")
    assert (complete[0]["counts"], complete[0]["verdict"]) == ("measured", "VALID")


def test_a_missing_side_voids_the_cell_when_the_sample_count_is_unknown(tmp_path: Path) -> None:
    cells = _cells("install-cold", ["attested"], sides=("base",))

    rows = release_engagement.evaluate(cells, tmp_path, "binary", None)

    assert rows[0]["verdict"] == "VOID"
    assert any(reason.startswith("new: no samples") for reason in rows[0]["reasons"])


def test_an_untraced_step_of_a_multi_step_sample_voids_the_cell(tmp_path: Path) -> None:
    tails = iter(["", f"{journeys._REPLAY_LINE}recorded"])
    world = SimpleNamespace(reset_traffic=lambda: None, traffic=dict)
    ctx = SimpleNamespace(
        world=world, spawn_log=None, timed_run=lambda argv, cwd: (0, next(tails), 0.1, 1)
    )
    journey = SimpleNamespace(steps=lambda _ctx: [(["install"], tmp_path)] * 2, oracle=None)

    sample, _output = journeys._timed(ctx, journey)

    assert not release_engagement.engaged(sample.replay, "recorded")


# -- a frozen binary's hook-derived counts are N/A, never 0 (#6279) -----------------


def test_binary_timed_runs_do_not_ask_for_hook_counts(tmp_path: Path) -> None:
    binary = _abab_argvs(tmp_path / "b", population="binary")
    pip = _abab_argvs(tmp_path / "p", population="pypi")

    assert binary and all("--counts" not in argv for argv in binary)
    assert all("--counts" in argv for argv in pip)


def test_an_uncounted_sample_reports_no_spawn_counts(tmp_path: Path) -> None:
    world = SimpleNamespace(reset_traffic=lambda: None, traffic=dict)
    ctx = SimpleNamespace(world=world, spawn_log=None, timed_run=lambda argv, cwd: (0, "", 0.1, 1))
    journey = SimpleNamespace(steps=lambda _ctx: [(["install"], tmp_path)], oracle=None)

    sample, _output = journeys._timed(ctx, journey)

    assert (sample.spawns, sample.modules, sample.git_verbs) == (None, None, None)


def test_the_report_renders_uncounted_spawns_as_not_applicable(tmp_path: Path) -> None:
    for side in ("base", "new"):
        run = tmp_path / "shard-1" / "runs" / f"{side}-00"
        run.mkdir(parents=True)
        record = {
            "fixture": "tree-10",
            "journey": "install-cold",
            "rtt_ms": 30,
            "cpu_p50_s": 1.0,
            "spawns": None,
            "modules": None,
            "samples": [{}],
        }
        (run / "journeys-1.json").write_text(json.dumps({"results": [record]}), encoding="utf-8")
    rows = ci_bench.summarize(tmp_path)

    text = ci_bench.render(rows, {"instrument": None})
    row = next(line for line in text.splitlines() if line.startswith("| tree-10 | install-cold"))

    assert row.split(" | ")[-3] == "N/A"


def test_duplicated_records_of_one_pair_do_not_count_as_more_pairs(tmp_path: Path) -> None:
    record = {"samples": [{"replay": "attested"}]}
    cells = {
        ("tree-10", "install-cold", 30): {
            side: [("shard-1/00", record)] * 3 for side in ("base", "new")
        }
    }

    rows = release_engagement.evaluate(cells, tmp_path, "binary", 3)

    assert (rows[0]["pairs"], rows[0]["verdict"]) == (1, "VOID")


# -- each runner/pair label is one observation -------------------------------------


def _labelled(cpus: dict[str, list[float]]) -> dict:
    return {
        side: [(label, {"cpu_p50_s": cpu}) for label, values in cpus.items() for cpu in values]
        for side in ("base", "new")
    }


@pytest.mark.parametrize("side", ["base", "new"])
def test_a_duplicated_label_on_either_side_pairs_nothing_and_voids_the_cell(side, tmp_path) -> None:
    cells = _cells("install-cold", ["attested"] * 3)
    sides = cells[("tree-10", "install-cold", 30)]
    sides[side].append(sides[side][0])

    rows = release_engagement.evaluate(cells, tmp_path, "binary", 3)

    assert ci_bench._ratios(sides, lambda r: 1.0) == []
    assert rows[0]["verdict"] == "VOID"
    assert f"{side}: duplicate pair labels (s/00)" in rows[0]["reasons"]


def test_identical_sides_with_repeated_labels_have_no_paired_median(tmp_path) -> None:
    spread = _labelled({"s/00": [1.0, 100.0], "s/01": [1.0, 100.0]})
    for _label, record in (*spread["base"], *spread["new"]):
        record["samples"] = [{"replay": "attested"}]

    rows = release_engagement.evaluate(
        {("tree-10", "install-cold", 30): spread}, tmp_path, "binary", 2
    )

    assert ci_bench._paired(spread, ci_bench._cpu) is None
    assert rows[0]["verdict"] == "VOID"


@pytest.mark.parametrize("explicit", ["", "   "])
def test_an_explicit_empty_apm_never_falls_back(explicit, monkeypatch) -> None:
    monkeypatch.setenv("APM_BINARY_PATH", __file__)

    with pytest.raises(SystemExit, match="empty path"):
        journeys.resolve_apm(explicit)


# -- a pooled rerun keeps each workflow run's identity ------------------------------


def _pooled_run(root: Path, run: str, *, duplicate: bool = False) -> None:
    record = {
        "fixture": "tree-10",
        "journey": "install-cold",
        "rtt_ms": 30,
        "cpu_p50_s": 1.0,
        "samples": [{"replay": "attested"}],
    }
    shard = root / run / "perf-bench-shard-1"
    for side in ("base", "new"):
        files = ["journeys-1.json", "journeys-2.json"] if duplicate else ["journeys-1.json"]
        for name in files:
            timed = shard / f"{side}-00" / name
            timed.parent.mkdir(parents=True, exist_ok=True)
            timed.write_text(json.dumps({"results": [record]}), encoding="utf-8")
        counted = shard / f"counts-{side}" / "journeys-1.json"
        counted.parent.mkdir(parents=True, exist_ok=True)
        counted.write_text(
            json.dumps({"results": [{**record, "fs": {"stat_calls": 3}}]}), encoding="utf-8"
        )


def test_two_pooled_runs_with_the_same_shard_names_pair_as_distinct(tmp_path: Path) -> None:
    _pooled_run(tmp_path, "run-1")
    _pooled_run(tmp_path, "run-2")
    cells = ci_bench._load(tmp_path)

    rows = release_engagement.evaluate(cells, tmp_path, "pypi", 2)

    assert ci_bench._paired(cells[("tree-10", "install-cold", 30)], ci_bench._cpu) == 1.0
    assert (rows[0]["pairs"], rows[0]["counts"], rows[0]["verdict"]) == (2, "measured", "VALID")


def test_a_duplicate_inside_one_run_is_still_void(tmp_path: Path) -> None:
    _pooled_run(tmp_path, "run-1", duplicate=True)
    _pooled_run(tmp_path, "run-2")

    rows = release_engagement.evaluate(ci_bench._load(tmp_path), tmp_path, "pypi", 2)

    assert rows[0]["verdict"] == "VOID"
    assert any(
        "duplicate pair labels (run-1/perf-bench-shard-1/00)" in r for r in rows[0]["reasons"]
    )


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


def _bench_root(root: Path, new_cpu: float | list[float], pairs: int = 15) -> None:
    for pair in range(pairs):
        for side in ("base", "new"):
            ratio = new_cpu[pair % len(new_cpu)] if isinstance(new_cpu, list) else new_cpu
            cpu = ratio if side == "new" else 1.0
            results = [
                {
                    "fixture": "tree-10",
                    "journey": journey,
                    "rtt_ms": 30,
                    "cpu_p50_s": cpu if journey == "install-cold" else 1.0,
                    "samples": [{"replay": "attested"}],
                }
                for journey in ("install-cold", "copy-14-plugins")
            ]
            run = root / "shard-1" / "runs" / f"{side}-{pair:02d}"
            run.mkdir(parents=True)
            (run / "journeys-1.json").write_text(json.dumps({"results": results}), encoding="utf-8")


def _report(root: Path, budget: dict, prior: Path | None = None, pairs: int = 15) -> int:
    (root / "T.json").write_text(json.dumps(budget), encoding="utf-8")
    argv = ["report", str(root), "--release", "--population", "binary", "--shards", "1"]
    argv += ["--pairs", str(pairs), "--control", "copy-14-plugins"]
    argv += ["--budget", str(root / "T.json"), "--json", str(root / "out.json")]
    return ci_bench.main(argv + (["--prior", str(prior)] if prior else []))


def test_the_budget_report_exits_on_its_verdict(tmp_path: Path) -> None:
    budget = {"population": "binary", "gated": {_KEY: 0.05}, "reported": []}
    passing, failing = tmp_path / "pass", tmp_path / "fail"
    _bench_root(passing, 1.04)
    _bench_root(failing, 1.06)

    assert _report(passing, budget) == 0
    assert _report(failing, budget) == 1
    verdicts = json.loads((failing / "out.json").read_text(encoding="utf-8"))
    assert [c["verdict"] for c in verdicts["meta"]["budget"]["cells"]] == ["FAIL"]


def test_an_inconclusive_report_reruns_once_and_never_again(tmp_path: Path) -> None:
    budget = {"population": "binary", "gated": {_KEY: 0.02}, "reported": []}
    first, second, third = tmp_path / "a", tmp_path / "b", tmp_path / "c"
    _bench_root(first, [0.9, 1.0, 1.1])  # p50 1.0, band upper 1.1 > 1.03
    _bench_root(second, 1.0, pairs=30)
    _bench_root(third, 1.0, pairs=30)

    assert _report(first, budget) == 3
    assert _report(second, budget, first / "out.json", pairs=30) == 0
    assert _report(third, budget, second / "out.json", pairs=30) == 2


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
def test_only_the_token_install_may_end_without_attestation(
    journey, outcome, verdict, tmp_path
) -> None:
    rows = release_engagement.evaluate(_cells(journey, [outcome] * 2), tmp_path, "binary", 2)

    assert [r["verdict"] for r in rows] == [verdict]
