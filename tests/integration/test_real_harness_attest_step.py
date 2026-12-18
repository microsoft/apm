"""The real-harness attest job's merge step finds every records upload (#5752).

``actions/download-artifact`` with ``pattern:`` extracts a single match straight
into its path and several matches into one directory each. The step's own bash
runs here against both layouts, as the attest job runs it on Linux.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from scripts.real_harness import evidence_record as er

pytestmark = [pytest.mark.component, pytest.mark.promise("P-OWN-ci-validation-topology")]

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "real-harness.yml"
NOW = datetime(2026, 12, 16, 22, 0, tzinfo=UTC)
PINS = {"claude": "2.1.326", "copilot": "1.0.122"}


def _merge_step_script() -> str:
    steps = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["attest"]["steps"]
    (step,) = [s for s in steps if s.get("id") == "merge"]
    return step["run"]


def _probe_run(out: Path, harness: str, digest: str) -> None:
    """One packed project cell that loaded, as a probe job leaves it."""
    cell_id = f"{harness}-packed-project"
    cell = {
        "cell": cell_id,
        "harness": harness,
        "env": "packed",
        "scope": "project",
        "harness_version": PINS[harness],
        "verdict": "LOADS",
        "reason": "hook_fired",
        "signals": {"hook_fired": True},
        "evidence": {"artifact": {"name": "rh-probe", "sha256": digest, "format": "claude-plugin"}},
    }
    (out / cell_id).mkdir(parents=True)
    (out / cell_id / "cell.json").write_text(json.dumps(cell), encoding="utf-8")


@pytest.mark.skipif(
    not sys.platform.startswith("linux"),
    reason="the attest job runs its bash on Linux (macOS ships Bash 3.2, without mapfile)",
)
@pytest.mark.parametrize("uploads", [("claude",), ("claude", "copilot")])
def test_the_attest_step_finds_records_however_many_jobs_uploaded(
    tmp_path: Path, uploads: tuple[str, ...]
) -> None:
    """A run with one records upload attests it; it read "no evidence records to attest"."""
    expected = tmp_path / "expected.json"
    expected.write_text(json.dumps({"cells": {}}), encoding="utf-8")
    runner_temp = tmp_path / "runner"
    root = runner_temp / "records"
    for harness in uploads:
        out = tmp_path / harness / "rh"
        _probe_run(out, harness, ("d" if harness == "claude" else "e") * 64)
        er.write_bundle(
            out,
            root if len(uploads) == 1 else root / f"real-harness-records-{harness}",
            harness=harness,
            pin=PINS[harness],
            session=True,
            expected=expected,
            token="",
            now=NOW,
        )
    outputs = tmp_path / "github_output"
    env = {**os.environ, "RUNNER_TEMP": str(runner_temp), "GITHUB_OUTPUT": str(outputs)}

    result = subprocess.run(
        ["bash", "-e", "-c", _merge_step_script()],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "no evidence records to attest" not in result.stdout + result.stderr
    key, _, count = outputs.read_text(encoding="utf-8").strip().partition("=")
    assert (key, int(count)) == ("subjects", len(uploads))  # BSD wc pads the count
    subjects = (runner_temp / "attest" / "subjects.txt").read_text(encoding="utf-8")
    assert [line.split()[1] for line in subjects.splitlines()] == [
        f"{harness}-packed-project" for harness in uploads
    ]
