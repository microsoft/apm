"""Real-binary lifecycle contract: the persistent cache follows ``--ssh`` (#7754).

A GitLab, generic Git host or Azure DevOps Server shorthand installed with
``--ssh`` and the persistent cache on must contact the host over SSH alone on
``--update``: no ``git credential fill``, no ``git-remote-https`` and no HTTPS
connection to the host, while the lock moves to the new commit. The cache key
stays the canonical URL, so without ``--ssh`` the same dependency keeps main's
HTTPS cache (control).
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import load_yaml
from tests.integration.test_ado_ssh_transport_lifecycle import (
    _assert_ok,
    _hermetic,
    _project,
    _proxy_env,
    _proxy_targets,
    _read_ssh_events,
    _RecordingProxyHandler,
    _seed_ado_repo,
    _ssh_command,
    _start_proxy,
    _write_ado_ssh_shim,
)
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-LAW-outcome.transport_parity"),
]

# One shorthand per host kind the issue measured, with the SSH user@host it reaches.
_HOSTS = {
    "gitlab": ("gitlab.com/acme/tools", "git@gitlab.com"),
    "generic": ("gitea.example.org/acme/tools", "git@gitea.example.org"),
    "ado-server": ("ado.corp.example.com/org/proj/_git/tools", "git@ado.corp.example.com"),
}


def _commit_and_push(worktree: Path, env: dict[str, str]) -> str:
    """Commit the worktree's changes and publish them to the origin's main branch."""
    for args in (("add", "--all"), ("commit", "-m", "Next"), ("push", "origin", "HEAD:main")):
        subprocess.run(("git", *args), cwd=worktree, env=env, check=True, capture_output=True)
    return subprocess.run(
        ("git", "rev-parse", "HEAD"),
        cwd=worktree,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _git_trace(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""


@pytest.mark.parametrize("host", sorted(_HOSTS))
def test_ssh_update_through_the_cache_makes_no_https_contact(
    tmp_path: Path, apm_binary_path: Path, host: str
) -> None:
    spec, ssh_target = _HOSTS[host]
    host_name = spec.split("/", 1)[0]
    isolated = IsolatedApmEnvironment.create(tmp_path / "c", base_env=dict(os.environ))
    environment = isolated.subprocess_env()
    repository, first = _seed_ado_repo(isolated, environment)
    git = shutil.which("git")
    assert git is not None
    ssh_log = isolated.root / "ssh.jsonl"
    shim = isolated.root / "ssh_shim.py"
    _write_ado_ssh_shim(shim, log=ssh_log, origin=repository.origin, git=git)
    policy = _hermetic(isolated, environment)
    trace = isolated.root / "git-trace.log"
    server = _start_proxy()
    try:
        # The persistent cache stays on (no APM_NO_CACHE): it is what contacted HTTPS.
        environment.update(_proxy_env(server), GIT_SSH_COMMAND=_ssh_command(shim))
        environment.pop("APM_NO_CACHE", None)
        if host == "ado-server":
            # Without it the host is generic Git, not an Azure DevOps Server.
            environment["ADO_HOST"] = host_name
        project = _project(isolated, host)
        runner = ApmLifecycleRunner((str(apm_binary_path),))
        _assert_ok(
            runner.run(
                ("install", "--ssh", "--policy", str(policy), spec),
                cwd=project,
                env=environment,
                scenario_id=f"ssh-cache-{host}-install",
            )
        )
        assert load_yaml(project / "apm.lock.yaml")["dependencies"][0]["resolved_commit"] == (
            first.sha
        )

        # A new commit on the default branch, then the update the issue measured.
        (repository.worktree / "NEXT.md").write_text("next\n", encoding="utf-8")
        second = _commit_and_push(repository.worktree, environment)
        ssh_log.unlink(missing_ok=True)
        _RecordingProxyHandler.recorded.clear()
        trace.unlink(missing_ok=True)
        updated = runner.run(
            ("install", "--ssh", "--update", "--policy", str(policy)),
            cwd=project,
            env={**environment, "GIT_TRACE": str(trace)},
            scenario_id=f"ssh-cache-{host}-update",
        )

        output = updated.stdout + updated.stderr
        _assert_ok(updated)
        traced = _git_trace(trace)
        assert "credential fill" not in traced, traced
        assert "remote-https" not in traced, traced
        assert not [t for t in _proxy_targets() if t.rsplit(":", 1)[0] == host_name], (
            _proxy_targets(),
            output,
        )
        assert {e["target"] for e in _read_ssh_events(ssh_log)} == {ssh_target}, output
        assert load_yaml(project / "apm.lock.yaml")["dependencies"][0]["resolved_commit"] == (
            second
        )
    finally:
        server.shutdown()
        server.server_close()
