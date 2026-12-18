"""The #6279 budget workflow steps, run as written against a fake ``gh``."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

from tests.workflow_contracts import load_workflow, workflow_job

pytestmark = [pytest.mark.component, pytest.mark.promise("P-PERF-count-budgets")]

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
_SPEC = importlib.util.spec_from_file_location(
    "release_budget_asset", ROOT / "scripts" / "perf" / "release_budget_asset.py"
)
release_budget_asset = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = release_budget_asset
_SPEC.loader.exec_module(release_budget_asset)
_NOTIFY = {"build-release.yml": "perf-budget-notify", "perf-release-budget-recovery.yml": "notify"}


@pytest.mark.parametrize("caller_file", sorted(_NOTIFY))
@pytest.mark.parametrize(
    ("tag", "shown"),
    [
        ("v1.2.3", "perf-budget v1.2.3:"),
        ("v1.2.3 [x](https://evil.example) <img>", "perf-budget (not a vX.Y.Z tag):"),
    ],
)
def test_notify_echoes_only_a_release_shaped_tag(caller_file, tag, shown, tmp_path: Path) -> None:
    notify = workflow_job(load_workflow(WORKFLOWS / caller_file), _NOTIFY[caller_file])
    fake = tmp_path / "gh"
    fake.write_text('#!/usr/bin/env bash\nprintf "%s\\n" "$@" > "$GH_ARGS"\n', encoding="utf-8")
    fake.chmod(0o755)
    env = {
        "PATH": f"{tmp_path}:/usr/bin:/bin",
        "GH_ARGS": str(tmp_path / "args"),
        "TAG": tag,
        "RUN": "https://github.com/o/r/actions/runs/1",
        "GITHUB_REPOSITORY": "o/r",
    }

    subprocess.run(["bash", "-c", notify["steps"][0]["run"]], env=env, check=True)

    body = (tmp_path / "args").read_text(encoding="utf-8").splitlines()[-1]
    assert body.startswith(f"[!] {shown}")
    assert "evil" not in body and "<img>" not in body


# -- a fake gh and a workspace holding only the asset script -------------------------

_FAKE_GH = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$GH_LOG"
case "$1 $2" in
  "api repos/o/r/releases") printf '%s\\n' $RELEASES ;;
  "api repos/o/r/actions/runs/41") echo completed ;;
  "release view") printf '%s\\n' $ASSETS ;;
  "release download")
    shift 2
    while [ $# -gt 0 ]; do
      case "$1" in
        --pattern) name=$2; shift ;;
        --output) out=$2; shift ;;
        --dir) dir=$2; shift ;;
      esac
      shift
    done
    [ -f "$PUBLISHED/$name" ] || exit 1
    cp "$PUBLISHED/$name" "${out:-$dir/$name}" ;;
  "release upload") exit 0 ;;
  *) exit 9 ;;
esac
"""


def _workspace(tmp_path: Path, **env: str) -> dict[str, str]:
    (tmp_path / "scripts" / "perf").mkdir(parents=True)
    script = ROOT / "scripts" / "perf" / "release_budget_asset.py"
    (tmp_path / "scripts" / "perf" / "release_budget_asset.py").symlink_to(script)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "gh").write_text(_FAKE_GH, encoding="utf-8")
    (bin_dir / "gh").chmod(0o755)
    (tmp_path / "published").mkdir()
    return {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "GH_LOG": str(tmp_path / "gh.log"),
        "PUBLISHED": str(tmp_path / "published"),
        "GITHUB_REPOSITORY": "o/r",
        "GITHUB_OUTPUT": str(tmp_path / "output"),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
        **env,
    }


def _run(script: str, cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", "-e", "-c", script], cwd=cwd, env=env, capture_output=True, text=True
    )


def _attempt1(tag: str, previous: str) -> dict:
    population = {"exit": 3, "instrument": {}, "release": {}, "budget": {"rerun": True}}
    return {
        "schema": release_budget_asset.SCHEMA,
        "tag": tag,
        "previous": previous,
        "attempt": 1,
        "run_id": "41",
        "populations": {p: dict(population) for p in release_budget_asset.REQUIRED_POPULATIONS},
    }


def test_the_rerun_keeps_attempt1s_baseline_when_a_newer_patch_shipped(tmp_path: Path) -> None:
    plan = workflow_job(load_workflow(WORKFLOWS / "perf-release-budget.yml"), "plan")
    env = _workspace(
        tmp_path,
        TAG="v0.43.0",
        PREVIOUS="",
        PRIOR="41",
        RELEASES="v0.43.0 v0.42.1 v0.42.0",
        ASSETS="perf-budget-v0.43.0.json perf-budget-v0.43.0.md",
    )
    published = tmp_path / "published" / "perf-budget-v0.43.0.json"
    published.write_text(json.dumps(_attempt1("v0.43.0", "0.42.0")), encoding="utf-8")

    result = _run(plan["steps"][1]["run"], tmp_path, env)

    assert result.returncode == 0, result.stdout + result.stderr
    output = (tmp_path / "output").read_text(encoding="utf-8").split()
    assert "previous=0.42.0" in output and "attempt=2" in output


def _upload(
    tmp_path: Path, caller_file: str, job: str, run_id: str = "77"
) -> tuple[subprocess.CompletedProcess, list[str]]:
    """The upload step and its env; the asset is built by run 77, this step runs in *run_id*."""
    step = workflow_job(load_workflow(WORKFLOWS / _UPLOAD_FILES[caller_file]), job)["steps"][2][
        "run"
    ]
    env = _workspace(tmp_path, TAG="v0.42.0", ATTEMPT="1", GITHUB_RUN_ID=run_id)
    results = tmp_path / "results" / "perf-budget-result-linux-pypi"
    results.mkdir(parents=True)
    meta = {"instrument": {"verdict": "VALID"}, "release": {}, "budget": {"cells": []}}
    (results / "result.json").write_text(json.dumps({"meta": meta}), encoding="utf-8")
    (results / "summary.md").write_text("| ok |\n", encoding="utf-8")
    (results / "exit-code").write_text("0\n", encoding="utf-8")
    release_budget_asset.build(
        "v0.42.0", "0.41.0", 1, "77", tmp_path / "results", tmp_path / "asset"
    )
    return env, step


# Caller file -> the file holding its upload job, and that job: the release uploads inside
# the chain workflow its lock-holding perf-budget job calls (#6920 review).
_UPLOAD_FILES = {
    "build-release.yml": "perf-release-budget-chain.yml",
    "perf-release-budget-recovery.yml": "perf-release-budget-recovery.yml",
}
_UPLOADERS = dict.fromkeys(_UPLOAD_FILES, "upload")
# The caller job whose outputs.published its scorecard reads.
_PUBLISHERS = {"build-release.yml": "perf-budget", "perf-release-budget-recovery.yml": "upload"}


@pytest.mark.parametrize("caller_file", sorted(_UPLOADERS))
def test_a_rerun_of_a_partial_upload_sends_only_the_missing_file(caller_file, tmp_path) -> None:
    env, step = _upload(tmp_path, caller_file, _UPLOADERS[caller_file])
    json_name = "perf-budget-v0.42.0.json"
    (tmp_path / "published" / json_name).write_bytes((tmp_path / "asset" / json_name).read_bytes())

    result = _run(step, tmp_path, env)

    assert result.returncode == 0, result.stdout + result.stderr
    uploads = [line for line in (tmp_path / "gh.log").read_text().splitlines() if "upload" in line]
    assert uploads == ["release upload v0.42.0 asset/perf-budget-v0.42.0.md --repo o/r"]


@pytest.mark.parametrize("caller_file", sorted(_UPLOADERS))
def test_an_upload_never_replaces_a_different_published_file(caller_file, tmp_path) -> None:
    env, step = _upload(tmp_path, caller_file, _UPLOADERS[caller_file])
    (tmp_path / "published" / "perf-budget-v0.42.0.json").write_text("{}", encoding="utf-8")

    result = _run(step, tmp_path, env)

    assert result.returncode != 0
    assert "upload" not in (tmp_path / "gh.log").read_text(encoding="utf-8")


_SCORECARDS = {
    "build-release.yml": "perf-budget-scorecard",
    "perf-release-budget-recovery.yml": "scorecard",
}


@pytest.mark.parametrize("caller_file", sorted(_UPLOADERS))
def test_a_run_that_published_nothing_writes_no_scorecard_row(caller_file, tmp_path) -> None:
    # Interleaving: another run (77) for this tag already attached the same two files,
    # so this run's (78) upload succeeds without publishing anything of its own.
    upload_job = _UPLOADERS[caller_file]
    env, step = _upload(tmp_path, caller_file, upload_job, run_id="78")
    for name in ("perf-budget-v0.42.0.json", "perf-budget-v0.42.0.md"):
        (tmp_path / "published" / name).write_bytes((tmp_path / "asset" / name).read_bytes())
    workflow = load_workflow(WORKFLOWS / caller_file)
    scorecard = workflow_job(workflow, _SCORECARDS[caller_file])

    result = _run(step, tmp_path, env)

    assert result.returncode == 0, result.stdout + result.stderr
    output = tmp_path / "output"
    assert "published=true" not in (output.read_text(encoding="utf-8") if output.exists() else "")
    assert "nothing published by this run" in (tmp_path / "summary").read_text(encoding="utf-8")
    assert f"needs.{_PUBLISHERS[caller_file]}.outputs.published == 'true'" in scorecard["if"]


@pytest.mark.parametrize("caller_file", sorted(_UPLOADERS))
def test_a_run_that_uploads_reports_published(caller_file, tmp_path) -> None:
    upload_job = _UPLOADERS[caller_file]
    env, step = _upload(tmp_path, caller_file, upload_job)
    job = workflow_job(load_workflow(WORKFLOWS / _UPLOAD_FILES[caller_file]), upload_job)

    result = _run(step, tmp_path, env)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "published=true" in (tmp_path / "output").read_text(encoding="utf-8").split()
    assert job["outputs"]["published"] == "${{ steps.upload.outputs.published }}"


@pytest.mark.parametrize("caller_file", sorted(_UPLOADERS))
def test_a_retried_upload_of_this_runs_files_keeps_the_scorecard_row(caller_file, tmp_path) -> None:
    # Both files reached the release, then the job failed before recording the output;
    # its retry in the same run (77) finds them identical and restores published=true.
    env, step = _upload(tmp_path, caller_file, _UPLOADERS[caller_file], run_id="77")
    for name in ("perf-budget-v0.42.0.json", "perf-budget-v0.42.0.md"):
        (tmp_path / "published" / name).write_bytes((tmp_path / "asset" / name).read_bytes())

    result = _run(step, tmp_path, env)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "published=true" in (tmp_path / "output").read_text(encoding="utf-8").split()
    assert "release upload" not in (tmp_path / "gh.log").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("on_release", "run_id", "attached"),
    [
        ((), "77", True),
        (("json", "md"), "78", True),
        (("json", "md"), "77", True),
        (("other",), "77", False),
    ],
    ids=["uploaded", "carried-by-another-run", "retried", "refused"],
)
def test_the_chain_reports_attached_only_when_the_upload_finished(
    on_release, run_id, attached, tmp_path
) -> None:
    # The release notify reads attached, not the chain's result (which carries the verdict).
    env, step = _upload(tmp_path, "build-release.yml", "upload", run_id=run_id)
    for kind in on_release:
        name = "perf-budget-v0.42.0.json" if kind == "other" else f"perf-budget-v0.42.0.{kind}"
        source = (tmp_path / "asset" / name).read_bytes() if kind != "other" else b"{}"
        (tmp_path / "published" / name).write_bytes(source)

    result = _run(step, tmp_path, env)

    output = tmp_path / "output"
    lines = output.read_text(encoding="utf-8").split() if output.exists() else []
    assert (result.returncode == 0) is attached, result.stdout + result.stderr
    assert ("attached=true" in lines) is attached
