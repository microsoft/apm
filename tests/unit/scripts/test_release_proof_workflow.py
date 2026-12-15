"""The release-proof path's security and release-path contract (#5752, QL and OPS rulings)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-ci-validation-topology")]

ROOT = Path(__file__).resolve().parents[3]
WORKFLOWS = ROOT / ".github" / "workflows"
RELEASE_JOBS = ("release-proof", "release-proof-attach", "release-proof-report")


def _load(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


REAL = _load("real-harness.yml")
BUILD = _load("build-release.yml")


@pytest.mark.parametrize("name", ["real-harness.yml", "build-release.yml"])
def test_no_secrets_are_inherited_and_the_top_level_is_read_only(name: str) -> None:
    text = (WORKFLOWS / name).read_text(encoding="utf-8")
    assert "secrets: inherit" not in text
    assert _load(name)["permissions"] == {"contents": "read"}


def test_every_real_harness_job_declares_read_only_permissions() -> None:
    for job, spec in REAL["jobs"].items():
        if job == "probe-copilot":
            # #6326: the one Copilot-capable job, main-gated, never on a tag or a PR.
            assert spec["permissions"] == {"contents": "read", "copilot-requests": "write"}
            # A tag-triggered workflow_call (release-proof) can never satisfy it.
            assert spec["if"] == (
                "${{ github.ref == 'refs/heads/main' && github.ref_type == 'branch' && "
                "github.event_name != 'pull_request' }}"
            )
        else:
            assert spec["permissions"] == {"contents": "read"}, job
    session_if = REAL["jobs"]["probe-copilot"]["if"].removeprefix("${{ ").removesuffix(" }}")
    assert REAL["jobs"]["probe-copilot-list"]["if"] == f"${{{{ !({session_if}) }}}}"


def test_harness_jobs_never_save_a_cache_a_release_build_could_restore() -> None:
    text = (WORKFLOWS / "real-harness.yml").read_text(encoding="utf-8")
    assert "actions/cache" not in text
    steps = REAL["jobs"]["probe"]["steps"]
    by_action = {step.get("uses", "").split("@")[0]: step for step in steps}
    assert by_action["astral-sh/setup-uv"]["with"]["enable-cache"] is False
    assert by_action["actions/setup-node"]["with"]["package-manager-cache"] is False


def test_release_proof_runs_after_the_release_and_nothing_waits_for_it() -> None:
    jobs = BUILD["jobs"]
    proof = jobs["release-proof"]
    assert proof["needs"] == ["create-release"]
    assert proof["if"] == "${{ !cancelled() && needs.create-release.result == 'success' }}"
    assert proof["uses"] == "./.github/workflows/real-harness.yml"
    assert proof["with"] == {"candidate": "${{ github.ref_name }}"}
    assert "secrets" not in proof
    # A uses: job's ceiling must cover the called workflow's main-gated Copilot job;
    # never contents: write, id-token or packages (QL).
    assert proof["permissions"] == {"contents": "read", "copilot-requests": "write"}
    waiting = {
        job
        for job, spec in jobs.items()
        if "release-proof" in (spec.get("needs") if isinstance(spec.get("needs"), list) else [])
    }
    assert waiting == {"release-proof-attach", "release-proof-report"}


def test_only_the_attach_job_writes_contents_and_it_runs_no_harness() -> None:
    attach = BUILD["jobs"]["release-proof-attach"]
    assert attach["permissions"] == {"contents": "write"}
    assert attach["timeout-minutes"] == 5
    steps = attach["steps"]
    checkout, download, verify, upload = steps
    assert checkout["with"] == {
        "ref": "${{ github.sha }}",
        "persist-credentials": False,
        "sparse-checkout": "scripts/real_harness",
    }
    assert download["with"]["name"] == "release-proof"
    assert "proof.py verify" in verify["run"] and '--tag "$TAG"' in verify["run"]
    assert re.fullmatch(
        r'gh release upload "\$TAG" "\$RUNNER_TEMP/proof/release-proof\.json" --clobber '
        r'--repo "\$GITHUB_REPOSITORY"',
        upload["run"],
    )
    report = BUILD["jobs"]["release-proof-report"]
    assert report["permissions"] == {"issues": "write"}
    assert "runs-on" in report and "uses" not in report


@pytest.mark.parametrize("name", ["real-harness.yml", "build-release.yml"])
def test_actions_in_the_proof_path_are_pinned_by_sha(name: str) -> None:
    workflow = _load(name)
    jobs = (
        workflow["jobs"]
        if name == "real-harness.yml"
        else {job: workflow["jobs"][job] for job in RELEASE_JOBS}
    )
    for job, spec in jobs.items():
        for step in spec.get("steps") or []:
            action = step.get("uses")
            if action:
                assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", action), (job, action)
