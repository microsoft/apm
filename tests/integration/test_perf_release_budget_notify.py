"""The #6279 budget notify step echoes only a release-shaped tag into its bot comment."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tests.workflow_contracts import load_workflow, workflow_job

pytestmark = [pytest.mark.component, pytest.mark.promise("P-PERF-count-budgets")]

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"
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
