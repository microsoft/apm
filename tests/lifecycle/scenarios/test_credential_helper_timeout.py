"""A git credential helper never outlives the command that started it (#5490).

PROMISE: P-LAW-auth.credential_helper_never_outlives -- when ``git credential
fill`` times out, APM stops git, the credential helper and every process the
helper started before the command exits (source:
src/apm_cli/core/token_manager.py run_credential_command).
PROMISE: P-INV-I8 -- the command still exits 1 with its no-credential remedy.

CELL: OP=auth HOST=github.com TOKEN=none GH=not-logged-in
HELPER=hangs-past-timeout(starts a grandchild) APM_GIT_CREDENTIAL_TIMEOUT=1.

POSIX only: the helper is a shell script. On Windows the same owner stops the
tree with ``taskkill /T /F`` on the timeout path.
"""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
import time

import pytest

from tests.lifecycle import driver

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-LAW-auth.credential_helper_never_outlives", "P-INV-I8"),
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell helper; Windows: taskkill /T"),
]

_HELPER = """#!/bin/sh
sleep 300 &
echo $! >> '{pids}'
echo $$ >> '{pids}'
sleep 300
"""


def _running(pid: int) -> bool:
    """True while *pid* exists and is not a zombie awaiting its reaper."""
    state = subprocess.run(
        ["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, check=False
    ).stdout.strip()
    return bool(state) and not state.startswith("Z")


def _add_command_config(env: dict[str, str], key: str, value: str) -> None:
    count = int(env.get("GIT_CONFIG_COUNT", "0") or "0")
    env["GIT_CONFIG_COUNT"] = str(count + 1)
    env[f"GIT_CONFIG_KEY_{count}"] = key
    env[f"GIT_CONFIG_VALUE_{count}"] = value


def test_a_timed_out_credential_helper_leaves_no_process_behind(lifecycle_world) -> None:
    """auth github.com with a hanging helper: exit 1, and helper and grandchild are gone."""
    world = lifecycle_world
    pids_file = world.root / "credential-helper.pids"
    helper = world.root / "git-credential-apmhang"
    helper.write_text(_HELPER.format(pids=pids_file.as_posix()), encoding="ascii")
    helper.chmod(0o755)
    for name in ("GITHUB_APM_PAT", "GITHUB_TOKEN", "GH_TOKEN"):
        world.env.pop(name, None)
    world.env["APM_GIT_CREDENTIAL_TIMEOUT"] = "1"
    _add_command_config(world.env, "credential.helper", helper.as_posix())

    result = driver.run(world, "auth github.com")

    pids = [int(line) for line in pids_file.read_text(encoding="ascii").split()]
    try:
        assert len(pids) == 2, "the helper never ran"
        output = f"{result.stdout}\n{result.stderr}"
        assert result.returncode == 1, output
        assert "github.com: no credential found." in output
        deadline = time.monotonic() + 5
        while any(map(_running, pids)) and time.monotonic() < deadline:
            time.sleep(0.05)
        survivors = [pid for pid in pids if _running(pid)]
        assert survivors == [], f"credential helper processes outlived apm: {survivors}"
    finally:
        for pid in pids:
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGKILL)
