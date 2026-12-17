"""The git credential child's whole process tree is stopped (#5490).

PROMISE: P-LAW-auth.credential_helper_never_outlives -- when ``git credential
fill`` times out, or an interrupt arrives while its child starts, APM stops
git, the credential helper and every process the helper started (source:
src/apm_cli/core/token_manager.py run_credential_command).

The helper is a Python script, so the timeout cell runs on every OS: POSIX
stops the child's process group, Windows walks the tree with ``taskkill /T``.
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from apm_cli.core.token_manager import GitHubTokenManager

pytestmark = [
    pytest.mark.component,
    pytest.mark.windows_compat,
    pytest.mark.promise("P-LAW-auth.credential_helper_never_outlives"),
]

_HELPER = """
import os
import subprocess
import sys
import time

with open({pids!r}, "a", encoding="ascii") as out:
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
    out.write(f"{{child.pid}}\\n{{os.getpid()}}\\n")
time.sleep(300)
"""


def _running(pid: int) -> bool:
    """True while *pid* exists and has not exited (a zombie has exited)."""
    if os.name == "nt":
        listed = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            capture_output=True,
            text=True,
            check=False,
        ).stdout
        return str(pid) in listed.split()
    state = subprocess.run(
        ["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, check=False
    ).stdout.strip()
    return bool(state) and not state.startswith("Z")


def _survivors(pids: list[int]) -> list[int]:
    deadline = time.monotonic() + 10
    while any(map(_running, pids)) and time.monotonic() < deadline:
        time.sleep(0.1)
    return [pid for pid in pids if _running(pid)]


def _kill(pids: list[int]) -> None:
    for pid in pids:
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGTERM if os.name == "nt" else signal.SIGKILL)


def _helper_env(tmp_path: Path) -> tuple[dict[str, str], Path]:
    """An env whose only credential helper starts a grandchild and hangs."""
    pids = tmp_path / "helper.pids"
    script = tmp_path / "hanging_helper.py"
    script.write_text(_HELPER.format(pids=pids.as_posix()), encoding="ascii")
    env = dict(os.environ)
    count = int(env.get("GIT_CONFIG_COUNT", "0") or "0")
    env["GIT_CONFIG_COUNT"] = str(count + 1)
    env[f"GIT_CONFIG_KEY_{count}"] = "credential.helper"
    python = Path(sys.executable).as_posix()
    env[f"GIT_CONFIG_VALUE_{count}"] = f'!"{python}" "{script.as_posix()}"'
    return env, pids


def _recorded(pids: Path) -> list[int]:
    return [int(line) for line in pids.read_text(encoding="ascii").split()] if pids.exists() else []


def test_a_timed_out_credential_fill_leaves_no_helper_or_grandchild(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fill times out after 1s: no credential, and git's helper and grandchild are gone."""
    env, pids = _helper_env(tmp_path)
    monkeypatch.setenv("APM_GIT_CREDENTIAL_TIMEOUT", "1")

    credential = GitHubTokenManager.resolve_git_helper_credential("example.invalid", env=env)

    # The helper's own record of the processes it ran (durable state it leaves).
    recorded = [int(line) for line in pids.read_text(encoding="ascii").split()]
    try:
        assert credential is None
        assert len(recorded) == 2, "the helper never started its grandchild"
        assert _survivors(recorded) == [], f"credential helper processes outlived fill: {recorded}"
    finally:
        _kill(recorded)


@pytest.mark.skipif(os.name == "nt", reason="raise_signal(SIGINT) needs POSIX signal delivery")
def test_an_interrupt_while_the_credential_child_starts_leaves_no_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ctrl+C lands while Popen builds git's handle: the interrupt still reaches the
    caller, and git, its helper and the helper's grandchild are all stopped."""
    env, pids = _helper_env(tmp_path)
    monkeypatch.setenv("APM_GIT_CREDENTIAL_TIMEOUT", "30")
    started: list[int] = []
    real_popen = subprocess.Popen

    def _interrupted_popen(args, *pargs, **kwargs):
        process = real_popen(args, *pargs, **kwargs)
        if list(args)[-2:] == ["credential", "fill"]:
            started.append(process.pid)
            # git starts its helper once it has the request; then interrupt before
            # Popen returns the handle.
            process.stdin.write("protocol=https\nhost=example.invalid\n\n")
            process.stdin.flush()
            deadline = time.monotonic() + 10
            while len(_recorded(pids)) < 2 and time.monotonic() < deadline:
                time.sleep(0.05)
            signal.raise_signal(signal.SIGINT)
        return process

    monkeypatch.setattr(subprocess, "Popen", _interrupted_popen)

    with pytest.raises(KeyboardInterrupt):
        GitHubTokenManager.resolve_git_helper_credential("example.invalid", env=env)

    recorded = started + _recorded(pids)
    try:
        assert len(recorded) == 3, recorded
        assert _survivors(recorded) == [], f"processes outlived the interrupt: {recorded}"
    finally:
        _kill(recorded)


_PARALLEL_INSTALL = """
import json, sys, time
from concurrent.futures import ThreadPoolExecutor
from apm_cli.cli import _route_sigterm_to_interrupt
from apm_cli.core.token_manager import GitHubTokenManager

_route_sigterm_to_interrupt()
env = json.loads(sys.argv[1])
start = time.monotonic()
try:
    with ThreadPoolExecutor(max_workers=2) as pool:
        fills = [
            pool.submit(GitHubTokenManager.resolve_git_helper_credential, host, env=env)
            for host in ("one.example.invalid", "two.example.invalid")
        ]
        for fill in fills:
            fill.result()
except KeyboardInterrupt:
    print(f"interrupted after {time.monotonic() - start:.1f}s", flush=True)
    sys.exit(130)
sys.exit(3)
"""


@pytest.mark.skipif(os.name == "nt", reason="a terminal Ctrl+C signals a POSIX process group")
def test_ctrl_c_during_parallel_fills_stops_every_credential_tree_at_once(
    tmp_path: Path,
) -> None:
    """Two install workers each block in a credential helper that started a grandchild.
    A real SIGINT to APM's process group (a terminal Ctrl+C) never reaches the
    credential children, which run in their own sessions; APM's SIGINT handler stops
    every live credential tree, so the command exits 130 well inside the 60s helper
    timeout and no helper or grandchild survives it."""
    env, pids = _helper_env(tmp_path)
    env["APM_GIT_CREDENTIAL_TIMEOUT"] = "60"
    apm = subprocess.Popen(
        [sys.executable, "-c", _PARALLEL_INSTALL, json.dumps(env)],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        deadline = time.monotonic() + 30
        while len(_recorded(pids)) < 4 and time.monotonic() < deadline:
            time.sleep(0.05)
        assert len(_recorded(pids)) == 4, "both helpers never started their grandchildren"

        os.killpg(apm.pid, signal.SIGINT)
        try:
            stdout, stderr = apm.communicate(timeout=20)
        except subprocess.TimeoutExpired:
            stdout, stderr = "", "still waiting on the credential helpers 20s after Ctrl+C"

        recorded = [int(line) for line in pids.read_text(encoding="ascii").split()]
        assert apm.returncode == 130, (apm.returncode, stdout, stderr)
        assert "interrupted after" in stdout, stderr
        assert _survivors(recorded) == [], (
            f"credential helper processes outlived Ctrl+C: {recorded}"
        )
    finally:
        with contextlib.suppress(OSError):
            os.killpg(apm.pid, signal.SIGKILL)
        apm.wait()
        _kill(_recorded(pids))
