"""Run one repository lifecycle node at the target with git tracing, to attribute every listing to a git process."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(os.environ["RT_REPO"]).resolve()
_F = "tests/lifecycle/scenarios/test_throttled_ref_resolution.py::"
# VF's protocol-level R-d nodes (ls-refs minus fetches): one listing per origin per run.
NODES = [_F + n for n in ("test_a_file_and_the_package_of_one_repo_share_one_listing",
                          "test_package_and_file_of_one_repository_list_once_per_run",
                          "test_gitlab_degraded_api_locks_the_commit_through_one_listing",
                          "test_ssh_remote_on_an_api_host_locks_through_one_listing")]


PLUGIN = r"""
import gzip, sys

def pytest_collection_modifyitems(session, config, items):
    for it in items:
        mod = it.module
        if hasattr(mod, "_install") and not getattr(mod, "_rt_wrapped", False):
            orig = mod._install
            def _install(world, *a, _o=orig, **k):
                world.env["GIT_TRACE"] = "@TRACE@"
                return _o(world, *a, **k)
            mod._install = _install
        if hasattr(mod, "_git_listings") and not getattr(mod, "_rt_wrapped", False):
            og = mod._git_listings
            def _git_listings(world, host, _o=og):
                for r in world.services.proxy.observations:
                    if r.host == host and r.method == "POST" and r.path.endswith("/git-upload-pack"):
                        b = gzip.decompress(r.body) if (r.header("Content-Encoding") or "").lower() == "gzip" else r.body
                        print("UPLOADPACK", r.path, "ls-refs" if b"command=ls-refs" in b else "",
                              "fetch" if b"command=fetch" in b else "", "done" if b"done\n" in b else "",
                              "want-count=%d" % b.count(b"want "), file=sys.stderr)
                return _o(world, host)
            mod._git_listings = _git_listings
        mod._rt_wrapped = True
"""


@pytest.mark.parametrize("node", NODES)
def test_LC_trace(node, tmp_path):
    trace = tmp_path / "git-trace.txt"
    plug = tmp_path / "rtlcplug.py"
    plug.write_text(PLUGIN.replace("@TRACE@", str(trace)))
    env = dict(os.environ, PYTHONPATH=str(tmp_path) + os.pathsep + os.environ.get("PYTHONPATH", ""))
    for v in ("CI", "GITHUB_ACTIONS"):
        env.pop(v, None)
    cp = subprocess.run([sys.executable, "-m", "pytest", node, "-p", "rtlcplug", "-s", "-p", "no:xdist", "-q", "-p", "no:cacheprovider", "-rA"],
                        cwd=REPO, env=env, capture_output=True, text=True, timeout=900)
    lines = trace.read_text(errors="replace").splitlines() if trace.exists() else []
    cmds = [re.sub(r"^.*?(trace: (?:built-in|exec|run_command): )", r"\1", ln) for ln in lines
            if "built-in: git" in ln or "run_command: git" in ln or "exec: git" in ln]
    net = [c for c in cmds if re.search(r"git (ls-remote|fetch|clone|fetch-pack|remote-https|remote-http)\b", c)]
    print("TRACE-BEGIN")
    for c in net:
        print("  " + c[:300])
    print("TRACE-END", len(net))
    print("\n".join(ln for ln in (cp.stdout + cp.stderr).splitlines() if ln.startswith("UPLOADPACK")))
    print(cp.stdout[-1500:])
    if "ERROR: not found" in cp.stdout + cp.stderr:
        pytest.skip("LIMITATION: node absent at this ref")
    assert cp.returncode == 0, cp.stdout[-2000:] + cp.stderr[-1000:]
