"""Run one repository lifecycle node at the target with git tracing, to attribute every listing to a git process."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(os.environ["RT_REPO"]).resolve()
NODES = ["tests/lifecycle/scenarios/test_throttled_ref_resolution.py::test_a_file_and_the_package_of_one_repo_share_one_listing"]


@pytest.mark.parametrize("node", NODES)
def test_LC_trace(node, tmp_path):
    trace = tmp_path / "git-trace.txt"
    env = dict(os.environ, GIT_TRACE=str(trace), GIT_TRACE_PACKET="0")
    for v in ("CI", "GITHUB_ACTIONS"):
        env.pop(v, None)
    cp = subprocess.run([sys.executable, "-m", "pytest", node, "-p", "no:xdist", "-q", "-p", "no:cacheprovider", "-rA"],
                        cwd=REPO, env=env, capture_output=True, text=True, timeout=900)
    lines = trace.read_text(errors="replace").splitlines() if trace.exists() else []
    cmds = [re.sub(r"^.*?(trace: (?:built-in|exec|run_command): )", r"\1", ln) for ln in lines
            if "built-in: git" in ln or "run_command: git" in ln or "exec: git" in ln]
    net = [c for c in cmds if re.search(r"git (ls-remote|fetch|clone|fetch-pack|remote-https|remote-http)\b", c)]
    print("TRACE-BEGIN")
    for c in net:
        print("  " + c[:300])
    print("TRACE-END", len(net))
    print(cp.stdout[-3000:])
    assert cp.returncode == 0, cp.stdout[-2000:] + cp.stderr[-1000:]
