"""The #6279 per-release budget check: its release wiring and its asset gate."""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest
import yaml

from tests.workflow_contracts import workflow_job

pytestmark = [pytest.mark.component, pytest.mark.promise("P-PERF-count-budgets")]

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


_BUDGET = "perf-release-budget.yml"


def _parse(text: str) -> dict:
    """A workflow's YAML, with YAML 1.1's boolean ``on`` key normalized."""
    loaded = yaml.safe_parse((WORKFLOWS / text).read_text(encoding="utf-8"))
    if True in loaded and "on" not in loaded:
        loaded["on"] = loaded.pop(True)
    return loaded


def _uses(workflow: dict) -> list[str]:
    return [
        step["uses"]
        for job in workflow["jobs"].values()
        for step in job.get("steps", [])
        if "uses" in step
    ]


_RELEASE = "build-release.yml"
_RECOVERY = "perf-release-budget-recovery.yml"
# Caller file -> (the read-only budget job, its separate write jobs).
_CALLERS = {
    _RELEASE: (
        "perf-budget",
        {
            "perf-budget-upload": "contents",
            "perf-budget-scorecard": "issues",
            "perf-budget-notify": "issues",
        },
    ),
    _RECOVERY: ("budget", {"upload": "contents", "scorecard": "issues", "notify": "issues"}),
}


def test_the_reusable_budget_workflow_is_read_only() -> None:
    workflow = _parse((WORKFLOWS / _BUDGET).read_text(encoding="utf-8"))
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
    workflow = _parse((WORKFLOWS / caller_file).read_text(encoding="utf-8"))
    budget_job, write_jobs = _CALLERS[caller_file]
    caller = workflow_job(workflow, budget_job)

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
    budget_job, write_jobs = _CALLERS[caller_file]
    name = next(n for n, scope in write_jobs.items() if scope == "contents")
    upload = workflow_job(_parse((WORKFLOWS / caller_file).read_text(encoding="utf-8")), name)
    steps = upload["steps"]
    text = json.dumps(steps)

    checkout = steps[0]["with"]
    assert checkout["sparse-checkout"] == "scripts/perf/release_budget_asset.py"
    assert checkout["persist-credentials"] is False
    assert steps[1]["with"] == {"name": "perf-budget-asset", "path": "asset"}
    assert "ci_bench" not in text and "uv " not in text
    assert "release_budget_asset.py validate" in steps[2]["run"]
    assert 'gh release upload "$TAG" "${files[@]}" --repo' in steps[2]["run"]
    assert f"needs.{budget_job}.outputs.asset == 'true'" in upload["if"]


def test_recovery_writes_only_from_main() -> None:
    _budget_job, write_jobs = _CALLERS[_RECOVERY]
    workflow = _parse((WORKFLOWS / _RECOVERY).read_text(encoding="utf-8"))

    assert set(workflow["on"]) == {"workflow_dispatch"}
    for name in write_jobs:
        assert "github.ref == 'refs/heads/main'" in workflow_job(workflow, name)["if"]


def test_bench_jobs_cache_nothing_and_every_action_is_pinned() -> None:
    workflow = _parse((WORKFLOWS / _BUDGET).read_text(encoding="utf-8"))

    assert all(_PINNED.match(uses) for uses in _uses(workflow)), _uses(workflow)
    assert not [u for u in _uses(workflow) if u.startswith("actions/cache")]
    for name in ("bench", "report"):
        job = workflow_job(workflow, name)
        assert job["strategy"]["fail-fast"] is False
        setup_uv = next(s for s in job["steps"] if s.get("uses", "").startswith("astral-sh/"))
        assert setup_uv["with"]["enable-cache"] is False
    assert all("timeout-minutes" in job for job in workflow["jobs"].values())


def test_the_release_pipeline_calls_it_non_gating_after_a_published_release() -> None:
    release = _parse((WORKFLOWS / _RELEASE).read_text(encoding="utf-8"))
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
    jobs = _parse((WORKFLOWS / _BUDGET).read_text(encoding="utf-8"))["jobs"]
    release = _parse((WORKFLOWS / _RELEASE).read_text(encoding="utf-8"))["jobs"]
    chain = sum(jobs[n]["timeout-minutes"] for n in ("plan", "bench", "report", "assemble"))

    assert chain + sum(release[n]["timeout-minutes"] for n in _CALLERS[_RELEASE][1]) <= 150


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


def test_a_well_formed_asset_passes_the_gate(tmp_path: Path) -> None:
    paths = release_budget_asset.validate(_asset(tmp_path), "v0.42.0", 1)

    assert [p.name for p in paths] == ["perf-budget-v0.42.0.json", "perf-budget-v0.42.0.md"]
    assert all(p.is_file() for p in paths)


@pytest.mark.parametrize(
    ("summary", "message"),
    [
        ("token ghp_" + "a" * 36 + "\n", "credential"),
        ("Authorization: Bearer " + "x" * 30 + "\n", "credential"),
        ("caf\u00e9\n", "ASCII"),
        ("x" * (release_budget_asset.MAX_BYTES + 1), "bytes"),
    ],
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


@pytest.mark.parametrize("caller_file", sorted(_CALLERS))
def test_a_published_attempt_is_never_clobbered(caller_file) -> None:
    _budget_job, write_jobs = _CALLERS[caller_file]
    name = next(n for n, scope in write_jobs.items() if scope == "contents")
    script = workflow_job(_parse((WORKFLOWS / caller_file).read_text(encoding="utf-8")), name)[
        "steps"
    ][2]["run"]

    assert "gh release upload" in script and "--clobber" not in script


def test_the_plan_refuses_a_consumed_rerun_before_the_bench_starts() -> None:
    workflow = _parse((WORKFLOWS / _BUDGET).read_text(encoding="utf-8"))
    plan = workflow_job(workflow, "plan")
    script = plan["steps"][1]["run"]

    assert "release_budget_asset.py preflight" in script
    assert script.index("preflight") < script.index('"$GITHUB_OUTPUT"')
    assert workflow_job(workflow, "bench")["needs"] == ["plan"]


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


_RUN = "https://github.com/microsoft/apm/actions/runs/77"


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
    job = workflow_job(_parse((WORKFLOWS / caller_file).read_text(encoding="utf-8")), name)
    script = job["steps"][2]["run"]

    assert job["steps"][1]["with"] == {"name": "perf-budget-asset", "path": "asset"}
    assert job["steps"][0]["with"]["sparse-checkout"] == "scripts/perf/release_budget_asset.py"
    assert job["concurrency"]["group"] == "perf-budget-scorecard"
    assert release_budget_asset.SCORECARD_MARKER in script
    assert '.user.login == \\"github-actions[bot]\\"' in script
    assert "release_budget_asset.py scorecard" in script and "ci_bench" not in script
    assert f"needs.{budget_job}.outputs.asset == 'true'" in job["if"]


def test_the_scorecard_command_refuses_a_foreign_run_url(tmp_path: Path, capsys) -> None:
    asset = _asset(tmp_path)
    existing = tmp_path / "existing.md"
    existing.write_text("", encoding="utf-8")
    argv = ["scorecard", "--tag", "v0.42.0", "--attempt", "1", "--existing", str(existing)]

    foreign = release_budget_asset.main([*argv, "--run-url", "https://evil.example/x", str(asset)])
    refused = capsys.readouterr()
    ours = release_budget_asset.main([*argv, "--run-url", _RUN, str(asset)])
    body = capsys.readouterr().out

    assert (foreign, ours) == (1, 0)
    assert refused.out == "" and "refusing run URL" in refused.err
    assert body.startswith(release_budget_asset.SCORECARD_MARKER)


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
    workflow = _parse((WORKFLOWS / caller_file).read_text(encoding="utf-8"))
    notify = workflow_job(workflow, next(n for n in write_jobs if n.endswith("notify")))
    scorecard = workflow_job(workflow, next(n for n in write_jobs if n.endswith("scorecard")))

    assert f"needs.{budget_job}.outputs.complete != 'true'" in notify["if"]
    assert scorecard["concurrency"] == {
        "group": "perf-budget-scorecard",
        "cancel-in-progress": False,
        "queue": "max",
    }
