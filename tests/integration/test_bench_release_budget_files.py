"""The release budget's bench harness (#6279) on real files.

Verified artifacts, no fallback to another apm, the abab command lines, and the
release-engagement table that ``ci_bench report --release`` prints from run JSON.
"""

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

from tests.benchmarks import ci_bench, journeys

pytestmark = [pytest.mark.component, pytest.mark.promise("P-PERF-count-budgets")]

_SPEC = importlib.util.spec_from_file_location(
    "fetch_release_apm_files",
    Path(__file__).resolve().parents[2] / "scripts" / "perf" / "fetch_release_apm.py",
)
fetch_release_apm = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = fetch_release_apm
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


def test_a_wheel_outside_files_pythonhosted_is_refused(tmp_path: Path) -> None:
    urls = _pypi(_WHEEL, hashlib.sha256(_WHEEL).hexdigest(), "https://mirror.example/w.whl")

    code = fetch_release_apm.main(["pypi", "0.40.3", "--dest", str(tmp_path)], urls.__getitem__)

    assert code == 2
    assert not (tmp_path / "dl").exists()


def test_a_version_with_a_trailing_newline_is_refused(tmp_path: Path) -> None:
    code = fetch_release_apm.main(["pypi", "0.40.3\n", "--dest", str(tmp_path)], {}.__getitem__)

    assert code == 2
    assert not any(tmp_path.iterdir())


# -- an explicit CLI is the build under test ---------------------------------------


def test_an_explicit_apm_that_does_not_exist_never_falls_back(tmp_path: Path) -> None:
    with pytest.raises(SystemExit, match="no fallback"):
        journeys.resolve_apm(str(tmp_path / "missing" / "apm"))


def test_an_explicit_apm_resolves_to_itself(tmp_path: Path) -> None:
    apm = tmp_path / "apm"
    apm.write_text("#!/bin/sh\n", encoding="utf-8")
    apm.chmod(0o755)  # the shared launcher runs only an executable apm (#6346)

    resolved = journeys.resolve_apm(str(apm))

    assert resolved == [str(apm.resolve())]
    assert Path(resolved[0]).read_text(encoding="utf-8") == "#!/bin/sh\n"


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


def test_the_default_run_keeps_the_parent_command_lines(tmp_path: Path, capsys) -> None:
    out = tmp_path.resolve()
    common = ["--fixtures", "tree-10", "--journeys", "install-noop", "--rtt", "30"]
    common += ["--rtt-journeys", "install-noop", "--runs", "1", "--counts"]
    load = ["--max-load", "1000000", "--load-wait-min", "0"]
    counted = str(Path(ci_bench.tempfile.gettempdir()) / "apm-bench-work-counts")

    calls = _abab_argvs(tmp_path)
    printed = capsys.readouterr().out

    assert calls == [
        ["run", "--apm", "B", *common, *load, "--work", str(out / "work" / "base"),
         "--out", str(out / "runs" / "base-00")],
        ["run", "--apm", "N", *common, *load, "--work", str(out / "work" / "new"),
         "--out", str(out / "runs" / "new-00")],
        ["run", "--apm", "B", *common, "--count-fs", "--serial-resolve", *load, "--work", counted,
         "--out", str(out / "runs" / "counts-base")],
        ["run", "--apm", "N", *common, "--count-fs", "--serial-resolve", *load, "--work", counted,
         "--out", str(out / "runs" / "counts-new")],
    ]  # fmt: skip
    assert "[>] work counts side new" in printed


def test_a_binary_release_run_traces_fresh_and_skips_the_counted_run(
    tmp_path: Path, capsys
) -> None:
    calls = _abab_argvs(tmp_path, trace_fresh=True, population="binary")
    printed = capsys.readouterr().out

    assert len(calls) == 2
    assert all(argv[-1] == "--trace-fresh" for argv in calls)
    assert "[>] pair 1/1 side base" in printed and "work counts" not in printed


def test_binary_timed_runs_do_not_ask_for_hook_counts(tmp_path: Path, capsys) -> None:
    binary = _abab_argvs(tmp_path / "b", population="binary")
    binary_printed = capsys.readouterr().out
    pip = _abab_argvs(tmp_path / "p", population="pypi")
    pip_printed = capsys.readouterr().out

    assert binary and all("--counts" not in argv for argv in binary)
    assert all("--counts" in argv for argv in pip)
    assert "work counts" not in binary_printed and "work counts" in pip_printed


# -- the release-engagement table that `ci_bench report --release` prints ------------


def _run_tree(
    root: Path, shard: str, *, pairs: int = 1, counted=("base", "new"), fs=None, copies: int = 1
) -> None:
    """Timed and counted run JSON for one runner, as the bench artifact lays it out."""
    record = {
        "fixture": "tree-10",
        "journey": "install-cold",
        "rtt_ms": 30,
        "cpu_p50_s": 1.0,
        "spawns": None,
        "modules": None,
        "samples": [{"replay": "attested"}],
    }
    for side in ("base", "new"):
        for pair in range(pairs):
            for copy in range(copies):
                timed = root / shard / f"{side}-{pair:02d}" / f"journeys-{copy + 1}.json"
                timed.parent.mkdir(parents=True, exist_ok=True)
                timed.write_text(json.dumps({"results": [record]}), encoding="utf-8")
    for side in counted:
        log = root / shard / f"counts-{side}" / "journeys-1.json"
        log.parent.mkdir(parents=True, exist_ok=True)
        count = {**record, "fs": {"stat_calls": 3} if fs is None else fs}
        log.write_text(json.dumps({"results": [count]}), encoding="utf-8")


def _report(root: Path, population: str, shards: int, pairs: int) -> int:
    argv = ["report", str(root), "--release", "--population", population]
    return ci_bench.main([*argv, "--shards", str(shards), "--pairs", str(pairs)])


def _release_row(printed: str) -> str:
    return next(line for line in printed.splitlines() if line.startswith("| tree-10 | install-cold | 30 | attested |"))  # fmt: skip


def test_binary_counts_are_not_applicable_and_pip_counts_need_a_counter_log(
    tmp_path: Path, capsys
) -> None:
    _run_tree(tmp_path, "shard-1", pairs=2, fs={})

    binary_code = _report(tmp_path, "binary", 1, 2)
    binary = _release_row(capsys.readouterr().out)
    pypi_code = _report(tmp_path, "pypi", 1, 2)
    pypi = _release_row(capsys.readouterr().out)

    assert (binary_code, pypi_code) == (0, 1)
    assert "| N/A: a frozen binary" in binary and binary.endswith("| VALID |")
    assert "| missing | VOID (empty or missing counter log) |" in pypi


def test_pip_counts_need_a_counter_log_for_both_sides_on_every_runner(
    tmp_path: Path, capsys
) -> None:
    _run_tree(tmp_path, "shard-1", counted=("base",))
    _run_tree(tmp_path, "shard-2", counted=())

    partial_code = _report(tmp_path, "pypi", 2, 1)
    partial = _release_row(capsys.readouterr().out)
    _run_tree(tmp_path, "shard-1", counted=("new",))
    _run_tree(tmp_path, "shard-2")
    complete_code = _report(tmp_path, "pypi", 2, 1)
    complete = _release_row(capsys.readouterr().out)

    assert (partial_code, complete_code) == (1, 0)
    assert "| missing | VOID" in partial
    assert complete.endswith("| 2 | measured | VALID |")


def test_the_report_renders_uncounted_spawns_as_not_applicable(tmp_path: Path, capsys) -> None:
    _run_tree(tmp_path, "shard-1", counted=())

    ci_bench.main(["report", str(tmp_path)])
    printed = capsys.readouterr().out
    row = next(line for line in printed.splitlines() if line.startswith("| tree-10 | install-cold"))

    assert row.split(" | ")[-3] == "N/A"


# -- a pooled rerun keeps each workflow run's identity ------------------------------


def test_two_pooled_runs_with_the_same_shard_names_pair_as_distinct(tmp_path: Path, capsys) -> None:
    _run_tree(tmp_path / "run-1", "perf-bench-shard-1")
    _run_tree(tmp_path / "run-2", "perf-bench-shard-1")
    cells = ci_bench._load(tmp_path)

    code = _report(tmp_path, "pypi", 1, 2)
    row = _release_row(capsys.readouterr().out)

    assert ci_bench._paired(cells[("tree-10", "install-cold", 30)], ci_bench._cpu) == 1.0
    assert code == 0
    assert row.endswith("| 2 | measured | VALID |")


def test_a_duplicate_inside_one_run_is_still_void(tmp_path: Path, capsys) -> None:
    _run_tree(tmp_path / "run-1", "perf-bench-shard-1", copies=2)
    _run_tree(tmp_path / "run-2", "perf-bench-shard-1")

    code = _report(tmp_path, "pypi", 1, 2)
    row = _release_row(capsys.readouterr().out)

    assert code == 1
    assert "duplicate pair labels (run-1/perf-bench-shard-1/00)" in row
    assert "| VOID (" in row


# -- the budget report exits on its verdict, with one rerun (#6279) ----------------

_KEY = "tree-10/install-cold/30"


def _other_release_cells(*measured: str) -> list[dict]:
    """A real release run measures every required cell (release_engagement.REQUIRED_CELLS);
    the ones a cell does not vary are measured unchanged."""
    from tests.benchmarks.release_engagement import RULES

    return [
        {
            "fixture": "tree-10",
            "journey": journey,
            "rtt_ms": 30,
            "cpu_p50_s": 1.0,
            "samples": [{"replay": RULES[journey][0]}],
        }
        for journey in RULES
        if journey not in measured
    ]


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
            ] + _other_release_cells("install-cold")
            run = root / "shard-1" / "runs" / f"{side}-{pair:02d}"
            run.mkdir(parents=True)
            (run / "journeys-1.json").write_text(json.dumps({"results": results}), encoding="utf-8")


def _budget_report(
    root: Path,
    budget: dict,
    prior: Path | None = None,
    pairs: int = 15,
    base: str = "0.41.0",
    new: str = "0.42.0",
) -> int:
    from tests.benchmarks.release_engagement import REQUIRED_CELLS

    # As the checked-in T files do: every required cell not gated is reported.
    reported = sorted({*budget["reported"], *(set(REQUIRED_CELLS) - set(budget["gated"]))})
    budget = {**budget, "reported": reported}
    (root / "T.json").write_text(json.dumps(budget), encoding="utf-8")
    argv = ["report", str(root), "--release", "--population", "binary", "--shards", "1"]
    argv += ["--base", base, "--new", new]
    argv += ["--pairs", str(pairs), "--control", "copy-14-plugins"]
    argv += ["--budget", str(root / "T.json"), "--json", str(root / "out.json")]
    return ci_bench.main(argv + (["--prior", str(prior)] if prior else []))


def test_the_budget_report_exits_on_its_verdict(tmp_path: Path) -> None:
    budget = {"population": "binary", "gated": {_KEY: 0.05}, "reported": []}
    passing, failing = tmp_path / "pass", tmp_path / "fail"
    _bench_root(passing, 1.04)
    _bench_root(failing, 1.06)

    assert _budget_report(passing, budget) == 0
    assert _budget_report(failing, budget) == 1
    verdicts = json.loads((failing / "out.json").read_text(encoding="utf-8"))
    gated = [c for c in verdicts["meta"]["budget"]["cells"] if c["cell"] == _KEY]
    assert [c["verdict"] for c in gated] == ["FAIL"]


def test_an_inconclusive_report_reruns_once_and_never_again(tmp_path: Path) -> None:
    budget = {"population": "binary", "gated": {_KEY: 0.02}, "reported": []}
    first, second, third = tmp_path / "a", tmp_path / "b", tmp_path / "c"
    _bench_root(first, [0.9, 1.0, 1.1])  # p50 1.0, band upper 1.1 > 1.03
    _bench_root(second, 1.0, pairs=30)
    _bench_root(third, 1.0, pairs=30)

    assert _budget_report(first, budget) == 3
    assert _budget_report(second, budget, first / "out.json", pairs=30) == 0
    assert _budget_report(third, budget, second / "out.json", pairs=30) == 2
    rerun = json.loads((second / "out.json").read_text(encoding="utf-8"))["meta"]["budget"]
    gated = [c["verdict"] for c in rerun["cells"] if c["cell"] == _KEY]
    assert (rerun["attempt"], gated) == (2, ["PASS"])


# -- a rerun never re-checks a cell settled in attempt 1 (#6279) --------------------

_REPLAY = "tree-10/install-noop-replay/30"
_OUTCOME = {
    "install-cold": "attested",
    "install-cold-auth": "attested",
    "install-noop": "recorded",
    "install-noop-replay": "hit",
    "copy-14-plugins": None,
}


def _bench_journeys(
    root: Path,
    ratios: dict,
    pairs: int,
    untraced: str = "",
    control_pairs: int | None = None,
    oracle_mismatch: str = "",
) -> None:
    for pair in range(pairs):
        for side in ("base", "new"):
            results = []
            for journey, ratio in ratios.items():
                if journey == "copy-14-plugins" and control_pairs is not None:
                    if pair >= control_pairs:
                        continue
                value = ratio[pair % len(ratio)] if isinstance(ratio, list) else ratio
                outcome = None if journey == untraced else _OUTCOME[journey]
                sample = {"replay": outcome} if outcome else {}
                record = {
                    "fixture": "tree-10",
                    "journey": journey,
                    "rtt_ms": 30,
                    "cpu_p50_s": value if side == "new" else 1.0,
                    "samples": [sample],
                }
                if journey == oracle_mismatch:
                    sample["oracle"] = {"deployed": 3 if side == "base" else 4}
                    record["oracle"] = sample["oracle"]
                results.append(record)
            results += _other_release_cells(*ratios)
            run = root / "shard-1" / "runs" / f"{side}-{pair:02d}"
            run.mkdir(parents=True)
            (run / "journeys-1.json").write_text(json.dumps({"results": results}), encoding="utf-8")


def test_a_rerun_ignores_a_settled_cells_new_samples(tmp_path: Path) -> None:
    budget = {"population": "binary", "gated": {_KEY: 0.05, _REPLAY: 0.05}, "reported": []}
    first, second = tmp_path / "a", tmp_path / "b"
    spread = [0.9, 1.0, 1.1]  # p50 1.0, band upper 1.1 > 1.06: INCONCLUSIVE
    _bench_journeys(
        first, {"install-cold": 1.0, "install-noop-replay": spread, "copy-14-plugins": 1.0}, 15
    )
    _bench_journeys(
        second,
        {"install-cold": 1.0, "install-noop-replay": 1.0, "copy-14-plugins": 1.0},
        30,
        untraced="install-cold",
    )

    assert _budget_report(first, budget) == 3
    assert _budget_report(second, budget, first / "out.json", pairs=30) == 0
    cells = json.loads((second / "out.json").read_text(encoding="utf-8"))["meta"]["budget"]["cells"]
    gated = {c["cell"]: c["verdict"] for c in cells if c["cell"] in (_KEY, _REPLAY)}
    assert gated == {_KEY: "PASS", _REPLAY: "PASS"}


def test_a_rerun_of_another_release_comparison_is_refused(tmp_path: Path) -> None:
    """Attempt 1 compared 0.42.0 with 0.41.0 (cold PASS, replay INCONCLUSIVE). A "rerun"
    of 0.42.0 against 0.40.0 must not carry that cold PASS over a cold regression."""
    budget = {"population": "binary", "gated": {_KEY: 0.05, _REPLAY: 0.05}, "reported": []}
    first, other = tmp_path / "a", tmp_path / "b"
    spread = [0.9, 1.0, 1.1]
    _bench_journeys(
        first, {"install-cold": 1.0, "install-noop-replay": spread, "copy-14-plugins": 1.0}, 15
    )
    _bench_journeys(
        other, {"install-cold": 1.3, "install-noop-replay": 1.0, "copy-14-plugins": 1.0}, 30
    )

    assert _budget_report(first, budget) == 3
    refused = _budget_report(other, budget, first / "out.json", pairs=30, base="0.40.0")

    assert refused == 2
    assert not (other / "out.json").exists()
    # Judged on its own, that comparison's cold cell is the regression it is.
    assert _budget_report(other, budget, pairs=30, base="0.40.0") == 1
    judged = json.loads((other / "out.json").read_text(encoding="utf-8"))["meta"]["budget"]
    assert {c["cell"]: c["verdict"] for c in judged["cells"]}[_KEY] == "FAIL"


@pytest.mark.parametrize(("control_pairs", "cold"), [(14, "VOID"), (15, "PASS")])
def test_an_incomplete_control_voids_every_cell_before_judging(
    control_pairs: int, cold: str, tmp_path: Path
) -> None:
    """14 of 15 control pairs: the instrument is unproven, so no cell is PASS or rerunnable.
    The complete control (15) is the negative control: the same cells still judge."""
    budget = {"population": "binary", "gated": {_KEY: 0.05, _REPLAY: 0.05}, "reported": []}
    first = tmp_path / "a"
    ratios = {"install-cold": 1.0, "install-noop-replay": [0.9, 1.0, 1.1], "copy-14-plugins": 1.0}
    _bench_journeys(first, ratios, 15, control_pairs=control_pairs)

    code = _budget_report(first, budget)

    judged = json.loads((first / "out.json").read_text(encoding="utf-8"))["meta"]["budget"]
    assert {c["cell"]: c["verdict"] for c in judged["cells"]}[_KEY] == cold
    assert judged["rerun"] is (cold == "PASS")
    assert code == (1 if cold == "VOID" else 3)


@pytest.mark.parametrize(("mismatch", "cold"), [("install-cold", "VOID"), ("", "PASS")])
def test_a_cell_whose_outputs_differ_is_void_never_a_carried_pass(
    mismatch: str, cold: str, tmp_path: Path
) -> None:
    """Copilot ci_bench:694: a cold oracle mismatch must not save cold=PASS that a rerun
    then carries. The cell is VOID and not rerunnable; the equal-output run still judges."""
    budget = {"population": "binary", "gated": {_KEY: 0.05, _REPLAY: 0.05}, "reported": []}
    first = tmp_path / "a"
    ratios = {"install-cold": 1.0, "install-noop-replay": [0.9, 1.0, 1.1], "copy-14-plugins": 1.0}
    _bench_journeys(first, ratios, 15, oracle_mismatch=mismatch)

    code = _budget_report(first, budget)

    judged = json.loads((first / "out.json").read_text(encoding="utf-8"))["meta"]["budget"]
    by_cell = {c["cell"]: c for c in judged["cells"]}
    assert by_cell[_KEY]["verdict"] == cold
    assert by_cell[_KEY]["rerunnable"] is False
    assert code == (1 if cold == "VOID" else 3)


def test_an_uncalibrated_budget_never_passes_without_the_required_cells(tmp_path: Path) -> None:
    """Copilot release_engagement:359: with the checked-in `gated: {}` T file, a run that
    measured only the control and the two reported journeys must not exit 0. Each missing
    required release cell is VOID; with every required cell measured, it judges."""
    from tests.benchmarks.release_engagement import REQUIRED_CELLS

    # The checked-in file is calibrated (#6279): judge the same roster with no T at all.
    t_file = {**_checked_in_budget("linux-binary"), "gated": {}}
    partial, full = tmp_path / "partial", tmp_path / "full"
    ratios = {"install-cold-auth": 1.0, "install-noop": 1.0, "copy-14-plugins": 1.0}
    _OUTCOME.setdefault("install-cold-auth", "attested")
    for pair in range(15):
        for side in ("base", "new"):
            results = [
                {
                    "fixture": "tree-10",
                    "journey": journey,
                    "rtt_ms": 30,
                    "cpu_p50_s": 1.0,
                    "samples": [{"replay": _OUTCOME[journey]} if _OUTCOME[journey] else {}],
                }
                for journey in ratios
            ]
            run = partial / "shard-1" / "runs" / f"{side}-{pair:02d}"
            run.mkdir(parents=True)
            (run / "journeys-1.json").write_text(json.dumps({"results": results}), encoding="utf-8")
    _bench_journeys(full, {"copy-14-plugins": 1.0}, 15)

    code = _report_with(partial, t_file)
    judged = json.loads((partial / "out.json").read_text(encoding="utf-8"))["meta"]["budget"]
    by_cell = {c["cell"]: c["verdict"] for c in judged["cells"]}

    assert code != 0
    missing = {"tree-10/install-cold/30", "tree-10/install-noop-replay/30"}
    assert {cell: by_cell[cell] for cell in missing} == dict.fromkeys(missing, "VOID")
    assert set(REQUIRED_CELLS) <= set(by_cell)
    # Every required cell measured, none calibrated: inconclusive, never a pass.
    assert _report_with(full, t_file) != 0


def _checked_in_budget(population: str) -> dict:
    path = Path(__file__).resolve().parents[2] / f"scripts/perf/budget/{population}.json"
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    ("replay", "verdict", "code"),
    [(1.0, "PASS", 0), (1.235, "FAIL", 1)],
    ids=["unchanged", "v1.0.0-replay-ratio"],
)
def test_the_calibrated_linux_binary_budget_judges_its_gated_cells(
    tmp_path: Path, replay: float, verdict: str, code: int
) -> None:
    """#6279: linux-binary's A/A calibration gates install-cold (T 2%) and
    install-noop-replay (T 3%), so a release run ends PASS or FAIL, never the
    calibration-pending INCONCLUSIVE; v1.0.0's measured replay ratio fails it."""
    t_file = _checked_in_budget("linux-binary")
    _bench_journeys(
        tmp_path, {"copy-14-plugins": 1.0, "install-cold": 1.0, "install-noop-replay": replay}, 15
    )

    exit_code = _report_with(tmp_path, t_file)

    judged = json.loads((tmp_path / "out.json").read_text(encoding="utf-8"))["meta"]["budget"]
    by_cell = {c["cell"]: c["verdict"] for c in judged["cells"]}
    assert by_cell["tree-10/install-cold/30"] == "PASS", by_cell
    assert by_cell["tree-10/install-noop-replay/30"] == verdict, by_cell
    assert exit_code == code, by_cell


def _report_with(root: Path, t_file: dict) -> int:
    (root / "T.json").write_text(json.dumps(t_file), encoding="utf-8")
    argv = ["report", str(root), "--release", "--population", "binary", "--shards", "1"]
    argv += ["--base", "0.41.0", "--new", "0.42.0", "--pairs", "15"]
    argv += ["--control", "copy-14-plugins", "--budget", str(root / "T.json")]
    return ci_bench.main([*argv, "--json", str(root / "out.json")])
