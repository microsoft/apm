"""merge_gate_wait.sh ignores a concurrency-cancelled duplicate when a live run exists."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = [pytest.mark.component, pytest.mark.promise("P-OWN-ci-validation-topology")]

_SCRIPT = Path(__file__).resolve().parents[2] / ".github" / "scripts" / "ci" / "merge_gate_wait.sh"


def _run(name: str, started: str, conclusion: str | None) -> dict:
    return {
        "name": name,
        "started_at": started,
        "status": "completed" if conclusion else "in_progress",
        "conclusion": conclusion,
        "html_url": f"https://example.invalid/{started}",
    }


@pytest.mark.parametrize(
    ("runs", "expected_rc"),
    [
        ([("2026-12-15T09:00:00Z", "success"), ("2026-12-15T09:01:00Z", "cancelled")], 0),
        ([("2026-12-15T09:00:00Z", "failure"), ("2026-12-15T09:01:00Z", "cancelled")], 1),
        ([("2026-12-15T09:00:00Z", "cancelled")], 1),
        ([("2026-12-15T09:00:00Z", "failure"), ("2026-12-15T09:01:00Z", "success")], 0),
        ([("2026-12-15T09:00:00Z", "success"), ("2026-12-15T09:01:00Z", "failure")], 1),
        ([("2026-12-15T09:00:00Z", "skipped"), ("2026-12-15T09:01:00Z", "cancelled")], 1),
    ],
    ids=[
        "cancelled-duplicate-over-success",
        "cancelled-duplicate-over-failure",
        "only-cancelled",
        "newest-success",
        "newest-failure-over-older-success",
        "skipped-never-replaces-cancelled",
    ],
)
def test_gate_prefers_newest_non_cancelled_run(tmp_path, runs, expected_rc):
    """A cancelled duplicate never decides the gate while another run exists."""
    if shutil.which("bash") is None or shutil.which("jq") is None:
        pytest.skip("bash and jq required")
    payload = {"check_runs": [_run("Build (Linux)", s, c) for s, c in runs]}
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    (tmp_path / "payload.json").write_text(json.dumps(payload), encoding="ascii")
    fake_gh = fake_bin / "gh"
    fake_gh.write_text(
        f"#!/usr/bin/env bash\ncat '{tmp_path / 'payload.json'}'\n", encoding="ascii"
    )
    fake_gh.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}",
        "GH_TOKEN": "x",
        "REPO": "o/r",
        "SHA": "0" * 40,
        "EXPECTED_CHECKS": "Build (Linux)",
        "POLL_SEC": "0",
        "TIMEOUT_MIN": "1",
    }
    result = subprocess.run(
        ["bash", str(_SCRIPT)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
        env=env,
    )
    assert result.returncode == expected_rc, result.stdout + result.stderr


@pytest.mark.parametrize(
    ("live_final", "expected_rc"),
    [("success", 0), ("failure", 1)],
    ids=["live-run-completes-success", "live-run-completes-failure"],
)
def test_gate_waits_for_live_run_beside_cancelled_duplicate(tmp_path, live_final, expected_rc):
    """A cancelled duplicate beside an in-progress live run: keep polling, then
    take the live run's eventual verdict (the #6370 / #6504 incident)."""
    if shutil.which("bash") is None or shutil.which("jq") is None:
        pytest.skip("bash and jq required")
    polling = {
        "check_runs": [
            _run("Build (Linux)", "2026-12-15T09:00:00Z", None),
            _run("Build (Linux)", "2026-12-15T09:01:00Z", "cancelled"),
        ]
    }
    done = {
        "check_runs": [
            _run("Build (Linux)", "2026-12-15T09:00:00Z", live_final),
            _run("Build (Linux)", "2026-12-15T09:01:00Z", "cancelled"),
        ]
    }
    (tmp_path / "first.json").write_text(json.dumps(polling), encoding="ascii")
    (tmp_path / "later.json").write_text(json.dumps(done), encoding="ascii")
    counter = tmp_path / "calls"
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_gh = fake_bin / "gh"
    fake_gh.write_text(
        "#!/usr/bin/env bash\n"
        f"n=$(cat '{counter}' 2>/dev/null || echo 0); n=$((n+1)); echo $n > '{counter}'\n"
        f"if [ $n -le 1 ]; then cat '{tmp_path / 'first.json'}'; "
        f"else cat '{tmp_path / 'later.json'}'; fi\n",
        encoding="ascii",
    )
    fake_gh.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}",
        "GH_TOKEN": "x",
        "REPO": "o/r",
        "SHA": "0" * 40,
        "EXPECTED_CHECKS": "Build (Linux)",
        "POLL_SEC": "0",
        "TIMEOUT_MIN": "1",
    }
    result = subprocess.run(
        ["bash", str(_SCRIPT)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
        env=env,
    )
    assert result.returncode == expected_rc, result.stdout + result.stderr
    assert "status=in_progress" in result.stdout
    assert int(counter.read_text(encoding="ascii").strip()) >= 2
