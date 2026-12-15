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


def test_every_job_is_least_privilege_and_only_upload_writes_contents() -> None:
    workflow = _budget()
    jobs = workflow["jobs"]

    assert workflow["permissions"] == {}
    assert {name: job["permissions"] for name, job in jobs.items()} == {
        "plan": _READ_ONLY,
        "bench": _READ_ONLY,
        "report": _READ_ONLY,
        "assemble": _READ_ONLY,
        "upload": {"contents": "write"},
        "notify": {"issues": "write"},
    }
    assert all("secrets" not in job for job in jobs.values())


def test_the_upload_job_only_validates_and_attaches_this_runs_asset() -> None:
    upload = workflow_job(_budget(), "upload")
    steps = upload["steps"]
    text = json.dumps(steps)

    assert upload["timeout-minutes"] == 5
    checkout = steps[0]["with"]
    assert checkout["sparse-checkout"] == "scripts/perf/release_budget_asset.py"
    assert checkout["persist-credentials"] is False
    download = steps[1]["with"]
    assert download == {"name": "perf-budget-asset", "path": "asset"}
    assert "ci_bench" not in text and "uv " not in text
    assert "release_budget_asset.py validate" in steps[2]["run"]
    assert 'gh release upload "$TAG" "${files[@]}" --clobber' in steps[2]["run"]
    assert "refs/heads/main" in upload["if"]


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


def test_the_release_pipeline_calls_it_non_gating_after_create_release() -> None:
    release = load_workflow(WORKFLOWS / "build-release.yml")
    caller = workflow_job(release, "perf-budget")

    assert caller["uses"] == "./.github/workflows/perf-release-budget.yml"
    assert caller["needs"] == ["create-release", "publish-pypi"]
    assert caller["if"] == (
        "${{ !cancelled() && needs.create-release.result == 'success' && "
        "needs.create-release.outputs.is_prerelease != 'true' }}"
    )
    assert caller["permissions"] == {"contents": "write", "issues": "write"}
    assert "secrets" not in caller
    needed: list[str] = []
    for job in release["jobs"].values():
        needs = job.get("needs") or []
        needed += [needs] if isinstance(needs, str) else needs
    assert "perf-budget" not in needed


def test_the_budget_timeouts_fit_the_release_ceiling() -> None:
    jobs = _budget()["jobs"]
    chain = ("plan", "bench", "report", "assemble", "upload", "notify")

    assert sum(jobs[name]["timeout-minutes"] for name in chain) <= 150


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
