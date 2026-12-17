"""The #6279 per-release budget check: its release wiring and its asset gate."""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

from tests.workflow_contracts import load_workflow, workflow_job

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-PERF-count-budgets")]

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
_SPEC = importlib.util.spec_from_file_location(
    "release_budget_asset", ROOT / "scripts" / "perf" / "release_budget_asset.py"
)
release_budget_asset = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = release_budget_asset
_SPEC.loader.exec_module(release_budget_asset)

_PINNED = re.compile(r"^[\w.-]+/[\w.-]+(/[\w./-]+)?@[0-9a-f]{40}$")
_READ_ONLY = {"contents": "read"}


def _budget() -> dict:
    return load_workflow(WORKFLOWS / "perf-release-budget.yml")


def _uses(workflow: dict) -> list[str]:
    return [
        step["uses"]
        for job in workflow["jobs"].values()
        for step in job.get("steps", [])
        if "uses" in step
    ]


_RELEASE = "build-release.yml"
_RECOVERY = "perf-release-budget-recovery.yml"
_CHAIN_FILE = "perf-release-budget-chain.yml"
# Caller file -> (the job the scorecard and notify need, their separate write jobs).
_CALLERS = {
    _RELEASE: ("perf-budget", {"perf-budget-scorecard": "issues", "perf-budget-notify": "issues"}),
    _RECOVERY: ("budget", {"upload": "contents", "scorecard": "issues", "notify": "issues"}),
}
# Caller file -> (the file holding its upload job, that job, the budget job it needs, the
# caller job whose outputs.published the scorecard reads). The release uploads inside the
# chain workflow its lock-holding job calls (#6920 review).
_UPLOADS = {
    _RELEASE: (_CHAIN_FILE, "upload", "budget", "perf-budget"),
    _RECOVERY: (_RECOVERY, "upload", "budget", "upload"),
}


def _upload_job(caller_file: str) -> tuple[dict, str]:
    """(the upload job, the budget job it needs) for *caller_file*."""
    file, name, budget, _published = _UPLOADS[caller_file]
    return workflow_job(_load(file), name), budget


def _load(name: str) -> dict:
    return load_workflow(WORKFLOWS / name)


def test_the_reusable_budget_workflow_is_read_only() -> None:
    workflow = _budget()
    jobs = workflow["jobs"]

    assert set(workflow["on"]) == {"workflow_call"}
    assert workflow["permissions"] == {}
    assert {name: job["permissions"] for name, job in jobs.items()} == {
        "plan": _READ_ONLY,
        "bench": _READ_ONLY,
        "report": _READ_ONLY,
        "assemble": _READ_ONLY,
    }
    assert all("secrets" not in job for job in jobs.values())
    assert set(workflow["on"]["workflow_call"]["outputs"]) == {"asset", "attempt", "complete"}


@pytest.mark.parametrize("caller_file", sorted(_CALLERS))
def test_callers_grant_the_budget_read_only_and_write_in_separate_jobs(caller_file) -> None:
    workflow = _load(caller_file)
    budget_job, write_jobs = _CALLERS[caller_file]
    caller = workflow_job(workflow, budget_job)
    if caller_file == _RELEASE:  # the lock holder: its called chain splits read and write
        assert caller["uses"] == f"./.github/workflows/{_CHAIN_FILE}"
        assert caller["permissions"] == {"contents": "write"}
    else:
        assert caller["uses"] == "./.github/workflows/perf-release-budget.yml"
        assert caller["permissions"] == _READ_ONLY
    assert "secrets" not in caller
    assert workflow.get("permissions") in ({}, _READ_ONLY)
    for name, scope in write_jobs.items():
        job = workflow_job(workflow, name)
        assert job["permissions"] == {scope: "write"}, name
        assert budget_job in job["needs"] and "secrets" not in job and "uses" not in job
        assert job["timeout-minutes"] == 5
        assert all(_PINNED.match(u) for u in (s["uses"] for s in job["steps"] if "uses" in s))


@pytest.mark.parametrize("caller_file", sorted(_CALLERS))
def test_the_upload_job_only_validates_and_attaches_this_runs_asset(caller_file) -> None:
    upload, budget_job = _upload_job(caller_file)
    steps = upload["steps"]
    text = json.dumps(steps)

    checkout = steps[0]["with"]
    assert checkout["sparse-checkout"] == "scripts/perf/release_budget_asset.py"
    assert checkout["persist-credentials"] is False
    assert steps[1]["with"] == {"name": "perf-budget-asset", "path": "asset"}
    assert "ci_bench" not in text and "uv " not in text
    assert "release_budget_asset.py validate" in steps[2]["run"]
    assert "release_budget_asset.py pending" in steps[2]["run"]
    assert 'gh release upload "$TAG" "${todo[@]}" --repo' in steps[2]["run"]
    assert f"needs.{budget_job}.outputs.asset == 'true'" in upload["if"]


def test_recovery_writes_only_from_main() -> None:
    _budget_job, write_jobs = _CALLERS[_RECOVERY]
    workflow = _load(_RECOVERY)

    assert set(workflow["on"]) == {"workflow_dispatch"}
    for name in write_jobs:
        assert "github.ref == 'refs/heads/main'" in workflow_job(workflow, name)["if"]


_CHAIN_LOCK = "perf-release-budget-chain-"


def _holds_chain_lock(node: dict) -> bool:
    return _CHAIN_LOCK in str((node.get("concurrency") or {}).get("group", ""))


@pytest.mark.parametrize("caller_file", sorted(_CALLERS))
def test_one_holder_keeps_the_per_tag_lock_from_preflight_through_publication(caller_file) -> None:
    """#6920 review PRRT_kwDOPyZEpc7FfO51 (red at 0e3cfe49): build-release's budget job and
    its upload job each took the per-tag chain lock, so the lock was free between them and
    a queued recovery dispatch could pass preflight and publish its own attempt first. The
    lock is held by the whole recovery run, or by ONE release job whose called workflow
    runs the budget and then the upload."""
    workflow = _load(caller_file)
    if _holds_chain_lock(workflow):
        assert not [n for n, j in workflow["jobs"].items() if _holds_chain_lock(j)]
        return
    holders = [name for name, job in workflow["jobs"].items() if _holds_chain_lock(job)]

    assert len(holders) == 1, holders
    called = workflow["jobs"][holders[0]].get("uses", "")
    assert called.startswith("./.github/workflows/"), called
    inner = _load(called.rsplit("/", 1)[1])["jobs"]
    assert any(
        j.get("uses") == "./.github/workflows/perf-release-budget.yml" for j in inner.values()
    )
    scripts = [step.get("run", "") for job in inner.values() for step in job.get("steps", [])]
    assert any('gh release upload "$TAG"' in script for script in scripts)


def test_bench_jobs_cache_nothing_and_every_action_is_pinned() -> None:
    workflow = _budget()

    assert all(_PINNED.match(uses) for uses in _uses(workflow)), _uses(workflow)
    assert not [u for u in _uses(workflow) if u.startswith("actions/cache")]
    for name in ("bench", "report"):
        job = workflow_job(workflow, name)
        assert job["strategy"]["fail-fast"] is False
        setup_uv = next(s for s in job["steps"] if s.get("uses", "").startswith("astral-sh/"))
        assert setup_uv["with"]["enable-cache"] is False
    assert all("timeout-minutes" in job for job in workflow["jobs"].values())


def test_the_release_pipeline_calls_it_non_gating_after_a_published_release() -> None:
    release = _load(_RELEASE)
    caller = workflow_job(release, "perf-budget")
    ours = {"perf-budget", *_CALLERS[_RELEASE][1]}

    assert caller["needs"] == ["create-release", "publish-pypi"]
    assert caller["if"] == (
        "${{ !cancelled() && needs.create-release.result == 'success' && "
        "needs.publish-pypi.result == 'success' && "
        "needs.create-release.outputs.is_prerelease != 'true' }}"
    )
    needed: list[str] = []
    for name, job in release["jobs"].items():
        needs = job.get("needs") or []
        needed += [] if name in ours else [needs] if isinstance(needs, str) else needs
    assert not ours & set(needed)


def test_the_budget_timeouts_fit_the_release_ceiling() -> None:
    jobs = _budget()["jobs"]
    release = _load(_RELEASE)["jobs"]
    chain = sum(jobs[n]["timeout-minutes"] for n in ("plan", "bench", "report", "assemble"))
    upload, _budget_job = _upload_job(_RELEASE)
    writes = sum(release[n]["timeout-minutes"] for n in _CALLERS[_RELEASE][1])

    assert chain + upload["timeout-minutes"] + writes <= 150


# -- the upload gate ---------------------------------------------------------------


def _asset(tmp_path: Path, **overrides) -> Path:
    results = tmp_path / "results" / "perf-budget-result-linux-pypi"
    results.mkdir(parents=True)
    meta = {"instrument": {"verdict": "VALID"}, "release": {}, "budget": {"cells": []}}
    (results / "result.json").write_text(json.dumps({"meta": meta}), encoding="utf-8")
    (results / "summary.md").write_text(overrides.pop("summary", "| ok |\n"), encoding="utf-8")
    (results / "exit-code").write_text("0\n", encoding="utf-8")
    out = tmp_path / "asset"
    release_budget_asset.build("v0.42.0", "0.41.0", 1, "123", tmp_path / "results", out)
    return out


def _download(results: Path, artifacts: dict[str, dict[str, str]], *, merge_multiple: bool) -> None:
    """actions/download-artifact@9000827c (v8.0.2) src/download-artifact.ts:186-194: with
    merge-multiple, or when a pattern matches ONE artifact, it extracts into the path
    itself; otherwise each artifact gets a folder named after it."""
    for name, files in artifacts.items():
        target = results if merge_multiple or len(artifacts) == 1 else results / name
        for rel, text in files.items():
            (target / rel).parent.mkdir(parents=True, exist_ok=True)
            (target / rel).write_text(text, encoding="utf-8")


@pytest.mark.parametrize("judged", [["linux-pypi"], ["linux-pypi", "macos-binary"]])
def test_assemble_finds_every_judged_population_however_many_results_exist(
    tmp_path: Path, judged: list[str]
) -> None:
    """#6913 review (perf-release-budget.yml:292, red at 66dc7988): with one judged
    population, the pattern download extracted its files flat into results/, and build()
    reads only results/perf-budget-result-<pop>/, so every population went VOID. Each
    result artifact now carries its own folder and the download merges them."""
    workflow = _budget()
    upload = next(
        s
        for s in workflow_job(workflow, "report")["steps"]
        if "upload-artifact" in s.get("uses", "")
    )["with"]
    download = next(
        s
        for s in workflow_job(workflow, "assemble")["steps"]
        if "download-artifact" in s.get("uses", "")
    )["with"]
    # The artifact root is the upload path: the population folder itself, or its parent.
    carries_folder = not upload["path"].rstrip("/").endswith("}}")
    meta = {"instrument": {"verdict": "VALID"}, "release": {}, "budget": {"cells": []}}
    files = {
        "result.json": json.dumps({"meta": meta}),
        "summary.md": "| ok |\n",
        "exit-code": "0\n",
    }
    artifacts = {
        f"perf-budget-result-{pop}": {
            (f"perf-budget-result-{pop}/{name}" if carries_folder else name): text
            for name, text in files.items()
        }
        for pop in judged
    }
    _download(
        tmp_path / "results", artifacts, merge_multiple=download.get("merge-multiple") is True
    )

    missing = release_budget_asset.build(
        "v0.42.0", "0.41.0", 1, "123", tmp_path / "results", tmp_path / "asset"
    )

    assert download["pattern"] == "perf-budget-result-*"
    assert not set(judged) & set(missing), missing


def test_a_well_formed_asset_passes_the_gate(tmp_path: Path) -> None:
    paths = release_budget_asset.validate(_asset(tmp_path), "v0.42.0", 1)

    assert [p.name for p in paths] == ["perf-budget-v0.42.0.json", "perf-budget-v0.42.0.md"]


@pytest.mark.parametrize(
    ("summary", "message"),
    [
        ("token ghp_" + "a" * 36 + "\n", "credential"),
        ("Authorization: Bearer " + "x" * 30 + "\n", "credential"),
        ("caf\u00e9\n", "ASCII"),
        ("x" * (release_budget_asset.MAX_BYTES + 1), "bytes"),
    ],
    # Short ids: a value id of the oversize summary is a 512 KiB node id, past the
    # Windows environment limit for PYTEST_CURRENT_TEST, so the worker errors and stalls.
    ids=["github-token", "bearer-header", "non-ascii", "oversize"],
)
def test_the_gate_refuses_tokens_non_ascii_and_oversize(tmp_path, summary, message) -> None:
    asset = _asset(tmp_path, summary=summary)

    with pytest.raises(release_budget_asset.AssetError, match=message):
        release_budget_asset.validate(asset, "v0.42.0", 1)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d.update(extra=1),
        lambda d: d["populations"]["linux-pypi"].update(extra=1),
        lambda d: d.update(tag="v0.41.0"),
        lambda d: d["populations"].update({"windows-pypi": d["populations"]["linux-pypi"]}),
    ],
    ids=["unknown-top-key", "unknown-population-key", "other-tag", "unknown-population"],
)
def test_the_gate_refuses_unknown_keys_and_another_tag(tmp_path, mutate) -> None:
    asset = _asset(tmp_path)
    path = asset / "perf-budget-v0.42.0.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    mutate(document)
    path.write_text(json.dumps(document), encoding="utf-8")

    with pytest.raises(release_budget_asset.AssetError):
        release_budget_asset.validate(asset, "v0.42.0", 1)


def test_the_gate_refuses_an_extra_or_renamed_file(tmp_path: Path) -> None:
    asset = _asset(tmp_path)
    (asset / "apm-linux-x86_64.tar.gz").write_bytes(b"x")

    with pytest.raises(release_budget_asset.AssetError, match="files must be exactly"):
        release_budget_asset.validate(asset, "v0.42.0", 1)
    with pytest.raises(release_budget_asset.AssetError, match="files must be exactly"):
        release_budget_asset.validate(_asset(tmp_path / "b"), "v0.42.0", 2)


# -- the one rerun: refused before benchmarking, final assets immutable -------------


def _attempt1(rerun: dict[str, bool], run_id: str = "41") -> dict:
    return {
        "schema": release_budget_asset.SCHEMA,
        "tag": "v0.42.0",
        "previous": "0.41.0",
        "attempt": 1,
        "run_id": run_id,
        "populations": {
            name: {
                "exit": 3 if again else 0,
                "instrument": {"verdict": "VALID"},
                "release": {},
                "budget": {"attempt": 1, "rerun": again, "cells": []},
            }
            for name, again in rerun.items()
        }
        | {
            name: release_budget_asset._missing()
            for name in release_budget_asset.REQUIRED_POPULATIONS
            if name not in rerun
        },
    }


_ATTEMPT1 = {"perf-budget-v0.42.0.json", "perf-budget-v0.42.0.md"}
_RERUN = {"perf-budget-v0.42.0-rerun.json", "perf-budget-v0.42.0-rerun.md"}


def test_preflight_accepts_the_one_rerun_and_keeps_the_attempt1_baseline() -> None:
    previous = release_budget_asset.preflight(
        "v0.42.0", 2, _ATTEMPT1, "", "41", _attempt1({"linux-pypi": True})
    )

    assert previous == "0.41.0"


@pytest.mark.parametrize(
    ("attempt", "assets", "previous", "prior", "document", "message"),
    [
        (2, _ATTEMPT1 | _RERUN, "", "41", {"linux-pypi": True}, "attempt 2 is final"),
        (1, _ATTEMPT1, "0.41.0", "", None, "attempt 1 is final"),
        (2, set(), "", "41", {"linux-pypi": True}, "no published attempt-1"),
        (2, _ATTEMPT1, "", "99", {"linux-pypi": True}, "not the run that published"),
        (2, _ATTEMPT1, "0.40.3", "41", {"linux-pypi": True}, "baseline"),
        (2, _ATTEMPT1, "", "41", {"linux-pypi": False}, "a rerun is refused"),
    ],
    ids=[
        "second-rerun",
        "republish-attempt-1",
        "no-attempt-1",
        "other-run",
        "other-baseline",
        "nothing-inconclusive",
    ],
)
def test_preflight_refuses_before_any_benchmark(
    attempt, assets, previous, prior, document, message
) -> None:
    attempt1 = _attempt1(document) if document is not None else None

    with pytest.raises(release_budget_asset.AssetError, match=message):
        release_budget_asset.preflight("v0.42.0", attempt, assets, previous, prior, attempt1)


@pytest.mark.parametrize("caller_file", sorted(_CALLERS))
def test_a_published_attempt_is_never_clobbered(caller_file) -> None:
    script = _upload_job(caller_file)[0]["steps"][2]["run"]

    assert "gh release upload" in script and "--clobber" not in script


def test_the_plan_refuses_a_consumed_rerun_before_the_bench_starts() -> None:
    workflow = _budget()
    plan = workflow_job(workflow, "plan")
    script = plan["steps"][1]["run"]

    assert "release_budget_asset.py preflight" in script
    assert script.index("preflight") < script.index('"$GITHUB_OUTPUT"')
    assert workflow_job(workflow, "bench")["needs"] == ["plan"]


def test_a_partial_rerun_carries_settled_populations_and_judges_only_the_rest(
    tmp_path: Path,
) -> None:
    attempt1 = _attempt1({"linux-pypi": True, "linux-binary": False})
    settled, again = tmp_path / "settled", tmp_path / "again"

    modes = (
        release_budget_asset.carry(attempt1, "linux-binary", settled, tmp_path / "p1.json"),
        release_budget_asset.carry(attempt1, "linux-pypi", again, tmp_path / "p2.json"),
    )
    carried = json.loads((settled / "result.json").read_text(encoding="utf-8"))

    assert modes == ("carry", "rerun")
    assert carried["meta"]["budget"] == attempt1["populations"]["linux-binary"]["budget"]
    assert (settled / "exit-code").read_text(encoding="utf-8").strip() == "0"
    assert not (tmp_path / "p1.json").exists() and not again.exists()
    prior = json.loads((tmp_path / "p2.json").read_text(encoding="utf-8"))
    assert prior == {"meta": {"budget": attempt1["populations"]["linux-pypi"]["budget"]}}


# -- the #6272 scorecard row ---------------------------------------------------------


@pytest.mark.parametrize("caller_file", sorted(_CALLERS))
def test_the_scorecard_job_only_updates_its_own_comment_from_the_validated_asset(
    caller_file,
) -> None:
    budget_job, write_jobs = _CALLERS[caller_file]
    name = next(n for n in write_jobs if n.endswith("scorecard"))
    job = workflow_job(_load(caller_file), name)
    script = job["steps"][2]["run"]

    assert job["steps"][1]["with"] == {"name": "perf-budget-asset", "path": "asset"}
    assert job["steps"][0]["with"]["sparse-checkout"] == "scripts/perf/release_budget_asset.py"
    assert job["concurrency"]["group"] == "perf-budget-scorecard"
    assert release_budget_asset.SCORECARD_MARKER in script
    assert '.user.login == \\"github-actions[bot]\\"' in script
    assert "release_budget_asset.py scorecard" in script and "ci_bench" not in script
    assert f"needs.{budget_job}.outputs.asset == 'true'" in job["if"]


def _document(tag: str = "v0.42.0", attempt: int = 1, p50: float = 1.01) -> dict:
    cell = {"cell": "tree-10/install-cold/30", "t": 0.03, "p50": p50, "verdict": "PASS"}
    reported = {"cell": "tree-10/install-noop/30", "t": None, "p50": 1.0, "verdict": "REPORTED"}
    population = {"exit": 0, "instrument": {}, "release": {}, "budget": {"cells": [cell, reported]}}
    return {
        "schema": release_budget_asset.SCHEMA,
        "tag": tag,
        "previous": "0.41.0",
        "attempt": attempt,
        "run_id": "77",
        "populations": {"linux-pypi": population},
    }


_RUN = "https://github.com/microsoft/apm/actions/runs/77"


def test_the_scorecard_upserts_one_row_per_release_and_attempt() -> None:
    first = release_budget_asset.scorecard("", _document(), _RUN)
    again = release_budget_asset.scorecard(first, _document(p50=1.02), _RUN)
    both = release_budget_asset.scorecard(again, _document("v0.43.0"), _RUN)
    rerun = release_budget_asset.scorecard(both, _document("v0.43.0", 2), _RUN)
    rows = [line for line in rerun.splitlines() if line.startswith("| v")]

    assert first.startswith(release_budget_asset.SCORECARD_MARKER)
    assert again.count("| v0.42.0 vs 0.41.0 |") == 1 and "1.020" in again and "1.010" not in again
    assert [r.split(" | ")[0:2] for r in rows] == [
        ["| v0.43.0 vs 0.41.0", "1"],
        ["| v0.43.0 vs 0.41.0", "2"],
        ["| v0.42.0 vs 0.41.0", "1"],
    ]
    assert "linux-pypi PASS" in rows[2] and "install-cold 1.010 (T 3%) PASS" in first
    assert "install-noop" not in rows[2]


def test_the_scorecard_ignores_a_body_it_does_not_own() -> None:
    body = release_budget_asset.scorecard("| v9.9.9 vs 9.9.8 | 1 | forged |", _document(), _RUN)

    assert "v9.9.9" not in body


def test_the_scorecard_command_refuses_a_foreign_run_url(tmp_path: Path) -> None:
    asset = _asset(tmp_path)
    existing = tmp_path / "existing.md"
    existing.write_text("", encoding="utf-8")
    argv = ["scorecard", "--tag", "v0.42.0", "--attempt", "1", "--existing", str(existing)]

    assert (
        release_budget_asset.main([*argv, "--run-url", "https://evil.example/x", str(asset)]) == 1
    )
    assert release_budget_asset.main([*argv, "--run-url", _RUN, str(asset)]) == 0


def test_scorecard_cell_text_cannot_break_the_table_or_inject_markdown() -> None:
    document = _document()
    cell = document["populations"]["linux-pypi"]["budget"]["cells"][0]
    cell["verdict"] = "PASS | x | [y](https://evil.example) <img>\n| v9.9.9 vs 9.9.8 | 1 |"

    body = release_budget_asset.scorecard("", document, _RUN)
    row = next(line for line in body.splitlines() if line.startswith("| v0.42.0"))

    assert row.count(" | ") == 4
    assert "PASS \\| x \\| \\[y\\](https://evil.example) &lt;img&gt;" in row
    assert "v9.9.9" not in [line[:8] for line in body.splitlines()]


# -- every required population is visible ------------------------------------------


def test_a_missing_population_is_void_in_the_asset_and_the_row(tmp_path: Path, capsys) -> None:
    asset = _asset(tmp_path)
    document = json.loads((asset / "perf-budget-v0.42.0.json").read_text(encoding="utf-8"))
    row = release_budget_asset.scorecard_row(document, _RUN)

    assert set(document["populations"]) == set(release_budget_asset.REQUIRED_POPULATIONS)
    assert document["populations"]["macos-pypi"]["budget"] == {
        "missing": release_budget_asset.MISSING
    }
    assert "macos-pypi (VOID)" in (asset / "perf-budget-v0.42.0.md").read_text(encoding="utf-8")
    for name in ("linux-binary", "macos-binary", "macos-pypi"):
        assert f"{name} VOID (no judged result)" in row


def test_the_gate_refuses_an_asset_missing_a_required_population(tmp_path: Path) -> None:
    asset = _asset(tmp_path)
    path = asset / "perf-budget-v0.42.0.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    del document["populations"]["macos-pypi"]
    path.write_text(json.dumps(document), encoding="utf-8")

    with pytest.raises(release_budget_asset.AssetError, match="populations must be exactly"):
        release_budget_asset.validate(asset, "v0.42.0", 1)


def test_build_reports_an_incomplete_run(tmp_path: Path, capsys) -> None:
    _asset(tmp_path)
    argv = ["build", "--tag", "v0.42.0", "--attempt", "1", "--previous", "0.41.0"]
    argv += ["--run-id", "1", "--results", str(tmp_path / "results"), "--out", str(tmp_path / "o")]

    assert release_budget_asset.main(argv) == 0
    assert capsys.readouterr().out.strip() == "complete=false"


@pytest.mark.parametrize("caller_file", sorted(_CALLERS))
def test_an_incomplete_run_notifies_and_scorecard_updates_queue(caller_file) -> None:
    budget_job, write_jobs = _CALLERS[caller_file]
    workflow = _load(caller_file)
    notify = workflow_job(workflow, next(n for n in write_jobs if n.endswith("notify")))
    scorecard = workflow_job(workflow, next(n for n in write_jobs if n.endswith("scorecard")))

    assert f"needs.{budget_job}.outputs.complete != 'true'" in notify["if"]
    assert scorecard["concurrency"] == {
        "group": "perf-budget-scorecard",
        "cancel-in-progress": False,
        "queue": "max",
    }


# -- an incomplete measurement never publishes PASS ---------------------------------


def test_a_failed_population_report_is_never_pass_in_the_row() -> None:
    document = _document()
    document["populations"]["linux-pypi"]["exit"] = 1

    row = release_budget_asset.scorecard_row(document, _RUN)

    assert "linux-pypi PASS" not in row
    assert "linux-pypi VOID (report exit 1)" in row


# -- the gate reads decoded JSON, and a re-run upload never replaces a file ---------


@pytest.mark.parametrize(
    ("escaped", "message"),
    [
        ("\\u0067hp_" + "a" * 36, "credential"),
        ("Bearer\\u0020" + "x" * 30, "credential"),
        ("caf\\u00e9", "ASCII"),
    ],
    ids=["escaped-token", "escaped-space-bearer", "escaped-non-ascii"],
)
def test_the_gate_scans_every_decoded_json_string(tmp_path, escaped, message) -> None:
    asset = _asset(tmp_path)
    path = asset / "perf-budget-v0.42.0.json"
    path.write_text(path.read_text(encoding="utf-8").replace('"VALID"', f'"{escaped}"', 1))

    with pytest.raises(release_budget_asset.AssetError, match=message):
        release_budget_asset.validate(asset, "v0.42.0", 1)


def test_a_rerun_upload_sends_only_the_missing_file_and_never_replaces_one(tmp_path) -> None:
    files = release_budget_asset.validate(_asset(tmp_path), "v0.42.0", 1)
    published = tmp_path / "published"
    published.mkdir()
    (published / files[0].name).write_bytes(files[0].read_bytes())

    assert release_budget_asset.pending(files, published) == [files[1]]
    (published / files[1].name).write_bytes(b"another measurement")
    with pytest.raises(release_budget_asset.AssetError, match="already published"):
        release_budget_asset.pending(files, published)


# -- one per-tag lock from bench through publication --------------------------------

_CHAIN = {"cancel-in-progress": False, "queue": "max"}


def test_one_per_tag_lock_holds_the_chain_through_publication() -> None:
    recovery, release = _load(_RECOVERY), _load(_RELEASE)

    assert recovery["concurrency"] == {
        "group": "perf-release-budget-chain-${{ inputs.tag }}",
        **_CHAIN,
    }
    # One release job holds it; its called chain runs the budget, then the upload.
    assert workflow_job(release, "perf-budget")["concurrency"] == {
        "group": "perf-release-budget-chain-${{ github.ref_name }}",
        **_CHAIN,
    }


def test_the_chain_workflow_splits_read_and_write_inside_the_lock() -> None:
    chain = _load(_CHAIN_FILE)
    budget, upload = workflow_job(chain, "budget"), workflow_job(chain, "upload")

    assert set(chain["on"]) == {"workflow_call"} and chain["permissions"] == {}
    assert "concurrency" not in chain  # the caller job holds the per-tag lock
    assert budget["uses"] == "./.github/workflows/perf-release-budget.yml"
    assert budget["permissions"] == _READ_ONLY and "secrets" not in budget
    assert upload["permissions"] == {"contents": "write"} and upload["needs"] == ["budget"]
    assert "secrets" not in upload and "uses" not in upload and upload["timeout-minutes"] == 5
    assert all(_PINNED.match(u) for u in (s["uses"] for s in upload["steps"] if "uses" in s))
    outputs = chain["on"]["workflow_call"]["outputs"]
    assert {name: out["value"] for name, out in outputs.items()} == {
        "asset": "${{ jobs.budget.outputs.asset }}",
        "attempt": "${{ jobs.budget.outputs.attempt }}",
        "complete": "${{ jobs.budget.outputs.complete }}",
        "published": "${{ jobs.upload.outputs.published }}",
        "attached": "${{ jobs.upload.outputs.attached }}",
    }


def test_a_measured_red_budget_that_published_sends_no_missing_notice() -> None:
    # perf-budget's result also fails on a fully measured FAIL or INCONCLUSIVE verdict;
    # that row is in the scorecard, so only an unfinished upload counts as missing.
    notify = workflow_job(_load(_RELEASE), "perf-budget-notify")

    assert "needs.perf-budget.result == 'failure'" not in notify["if"]
    assert "needs.perf-budget.outputs.attached != 'true'" in notify["if"]


@pytest.mark.parametrize("caller_file", sorted(_CALLERS))
def test_the_row_only_shows_a_published_asset(caller_file) -> None:
    _budget_job, write_jobs = _CALLERS[caller_file]
    workflow = _load(caller_file)
    upload = _UPLOADS[caller_file][3]
    scorecard = workflow_job(workflow, next(n for n in write_jobs if n.endswith("scorecard")))

    assert upload in scorecard["needs"]
    assert f"needs.{upload}.outputs.published == 'true'" in scorecard["if"]
