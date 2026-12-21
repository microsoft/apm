"""Real-binary lifecycle contract: Azure DevOps Services SSH transport (#7307).

An Azure DevOps Services dependency (``dev.azure.com/<org>/<project>/_git/<repo>``
or ``<org>.visualstudio.com/<project>/_git/<repo>``) installed with ``--ssh``,
``APM_GIT_PROTOCOL=ssh``, or ``prefer-ssh`` must validate, resolve, cache,
clone, update, and replay over SSH (``git@ssh.dev.azure.com:v3/...``) and never
send HTTPS requests to ``dev.azure.com`` or ``*.visualstudio.com``.

When SSH fails, strict mode reports the SSH failure and makes zero HTTPS
requests; ``--allow-protocol-fallback`` falls back to HTTPS as documented.
"""

from __future__ import annotations

import http.server
import json
import os
import shutil
import socketserver
import sys
import threading
from pathlib import Path
from typing import ClassVar

import pytest

from apm_cli.utils.path_security import safe_rmtree
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_git_repository import LocalGitRepositoryFactory
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise(
        "P-LAW-outcome.transport_parity",
        "P-LAW-outcome.status_matches_state",
    ),
]

_SKILL_NAME = "ado-ssh-skill"
_SKILL_TEXT = "---\nname: ado-ssh-skill\ndescription: ADO SSH skill\n---\nHello.\n"
_ORG = "acmeorg"
_PROJ = "proj"
_REPO = "tools"


class _RecordingProxyHandler(http.server.BaseHTTPRequestHandler):
    """Loopback proxy that records HTTPS CONNECT/GET requests and fails closed."""

    recorded: ClassVar[list[dict[str, str]]] = []
    lock: ClassVar[threading.Lock] = threading.Lock()

    def do_CONNECT(self) -> None:
        with self.lock:
            self.recorded.append({"method": "CONNECT", "target": self.path})
        self.send_error(502, "Recorded proxy refusal")

    def do_GET(self) -> None:
        with self.lock:
            self.recorded.append({"method": "GET", "target": self.path})
        self.send_error(502, "Recorded proxy refusal")

    def log_message(self, format: str, *args: object) -> None:
        return


class _ThreadingProxyServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


def _write_ado_ssh_shim(
    helper: Path,
    *,
    log: Path,
    origin: Path,
    git: str,
    fail: bool = False,
) -> None:
    """Write an ``ssh`` shim logging host/cmd and serving or failing ADO SSH."""
    helper.write_text(
        "import json, shlex, subprocess, sys\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        "if '-G' in args:\n"
        "    sys.exit(0)\n"
        "remote_cmd = args[-1]\n"
        "target = args[-2]\n"
        f"with Path({str(log)!r}).open('a', encoding='utf-8') as stream:\n"
        "    stream.write(json.dumps({'target': target, 'cmd': remote_cmd}) + '\\n')\n"
        f"if {fail!r}:\n"
        "    sys.stderr.write(f'{target}: Permission denied (publickey).\\n')\n"
        "    sys.exit(128)\n"
        "tokens = shlex.split(remote_cmd)\n"
        "assert tokens[0] == 'git-upload-pack', args\n"
        f"rc = subprocess.run([{git!r}, 'upload-pack', {str(origin)!r}]).returncode\n"
        "sys.exit(rc)\n",
        encoding="ascii",
    )


def _read_ssh_events(log: Path) -> list[dict[str, str]]:
    if not log.exists():
        return []
    return [
        json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


def _assert_ok(result: CommandResult) -> None:
    assert result.returncode == 0, f"{result.command}\n{result.stdout}\n{result.stderr}"


def _seed_ado_repo(isolated: IsolatedApmEnvironment, env: dict[str, str]):
    repos = LocalGitRepositoryFactory(isolated.repository_root, env=env)
    repository = repos.create("ado-repo")
    packages = LocalPackageFactory(repository.worktree / "p")
    pkg = packages.create("ado-repo")
    packages.add_skill(pkg, _SKILL_NAME, _SKILL_TEXT)
    shutil.copytree(pkg.root, repository.worktree, dirs_exist_ok=True)
    shutil.rmtree(repository.worktree / "p")
    subdir = repository.worktree / "skills" / _SKILL_NAME
    subdir.mkdir(parents=True, exist_ok=True)
    (subdir / "SKILL.md").write_text(_SKILL_TEXT, encoding="utf-8")
    commit = repos.commit(repository, message="Seed ADO SSH fixture")
    return repository, commit


def _proxy_targets() -> list[str]:
    return [r["target"] for r in _RecordingProxyHandler.recorded]


@pytest.mark.parametrize(
    ("mode", "spec", "extra_args"),
    [
        ("flag", f"dev.azure.com/{_ORG}/{_PROJ}/_git/{_REPO}", ("--ssh",)),
        ("env", f"dev.azure.com/{_ORG}/{_PROJ}/_git/{_REPO}", ()),
        ("config", f"dev.azure.com/{_ORG}/{_PROJ}/_git/{_REPO}", ()),
        ("visualstudio", f"{_ORG}.visualstudio.com/{_PROJ}/_git/{_REPO}", ("--ssh",)),
        ("subdir", f"dev.azure.com/{_ORG}/{_PROJ}/_git/{_REPO}/skills/{_SKILL_NAME}", ("--ssh",)),
    ],
)
def test_ado_shorthand_ssh_modes_clone_and_never_hit_https(
    tmp_path: Path,
    apm_binary_path: Path,
    mode: str,
    spec: str,
    extra_args: tuple[str, ...],
) -> None:
    """ADO Services deps use SSH across --ssh, env, prefer-ssh, update, audit, and subdirs."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "s", base_env=dict(os.environ))
    environment = isolated.subprocess_env()
    repository, commit = _seed_ado_repo(isolated, environment)
    git = shutil.which("git")
    assert git is not None
    ssh_log = isolated.root / "ssh.jsonl"
    helper = isolated.root / "ssh_shim.py"
    _write_ado_ssh_shim(helper, log=ssh_log, origin=repository.origin, git=git)

    _RecordingProxyHandler.recorded = []
    server = _ThreadingProxyServer(("127.0.0.1", 0), _RecordingProxyHandler)
    proxy_url = f"http://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        ssh_cmd = f'"{Path(sys.executable).as_posix()}" "{helper.as_posix()}"'
        environment.update(
            GIT_SSH_COMMAND=ssh_cmd,
            GIT_SSH_VARIANT="ssh",
            GIT_ALLOW_PROTOCOL="file:https:ssh",
            HTTPS_PROXY=proxy_url,
            https_proxy=proxy_url,
            APM_TEST_LOOPBACK_PORTS=str(server.server_address[1]),
            APM_PROGRESS="never",
            APM_DISABLE_UPDATE_CHECK="1",
        )
        if mode == "env":
            environment["APM_GIT_PROTOCOL"] = "ssh"

        project = isolated.work_root / "c"
        project.mkdir()
        (project / ".github").mkdir()
        dump_yaml({"name": "c", "version": "1.0.0", "targets": ["copilot"]}, project / "apm.yml")

        runner = ApmLifecycleRunner((str(apm_binary_path),))
        if mode == "config":
            _assert_ok(
                runner.run(
                    ("config", "set", "prefer-ssh", "true"),
                    cwd=project,
                    env=environment,
                    scenario_id="ado-prefer-ssh-cfg",
                )
            )

        installed = runner.run(
            ("install", "--target", "copilot", *extra_args, spec),
            cwd=project,
            env=environment,
            scenario_id=f"ado-ssh-{mode}",
        )
        _assert_ok(installed)

        events = _read_ssh_events(ssh_log)
        assert events, f"expected SSH clones for mode={mode}"
        assert {e["target"] for e in events} == {"git@ssh.dev.azure.com"}
        assert all(f"v3/{_ORG}/{_PROJ}/{_REPO}" in e["cmd"] for e in events)
        assert not any("dev.azure.com" in t or "visualstudio.com" in t for t in _proxy_targets()), (
            f"unexpected HTTPS attempt in mode={mode}: {_proxy_targets()}"
        )

        locked = load_yaml(project / "apm.lock.yaml")["dependencies"]
        assert len(locked) == 1
        assert locked[0]["resolved_commit"] == commit.sha

        if mode == "flag":
            ssh_log.unlink(missing_ok=True)
            _RecordingProxyHandler.recorded.clear()
            updated = runner.run(
                ("install", "--target", "copilot", "--update", "--ssh"),
                cwd=project,
                env=environment,
                scenario_id="ado-ssh-update",
            )
            _assert_ok(updated)
            assert _read_ssh_events(ssh_log), "expected SSH on --update"
            assert not any("dev.azure.com" in t for t in _proxy_targets()), _proxy_targets()

            safe_rmtree(project / "apm_modules", project)
            safe_rmtree(isolated.cache_root, isolated.root)
            isolated.cache_root.mkdir()
            ssh_log.unlink(missing_ok=True)
            _RecordingProxyHandler.recorded.clear()
            aud = runner.run(
                ("audit", "--ci"),
                cwd=project,
                env={**environment, "APM_GIT_PROTOCOL": "ssh"},
                scenario_id="ado-ssh-cold-audit",
            )
            _assert_ok(aud)
            assert _read_ssh_events(ssh_log), "expected SSH on cold audit --ci"
            assert not any("dev.azure.com" in t for t in _proxy_targets()), _proxy_targets()
    finally:
        server.shutdown()
        server.server_close()


def test_ado_ssh_failure_names_ssh_and_fallback_and_controls(
    tmp_path: Path,
    apm_binary_path: Path,
) -> None:
    """Strict SSH failure names SSH with zero HTTPS; fallback retries HTTPS; controls stay unchanged."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "k", base_env=dict(os.environ))
    environment = isolated.subprocess_env()
    repository, _ = _seed_ado_repo(isolated, environment)
    git = shutil.which("git")
    assert git is not None
    ssh_log = isolated.root / "ssh.jsonl"
    helper_fail = isolated.root / "ssh_fail.py"
    helper_ok = isolated.root / "ssh_ok.py"
    _write_ado_ssh_shim(helper_fail, log=ssh_log, origin=repository.origin, git=git, fail=True)
    _write_ado_ssh_shim(helper_ok, log=ssh_log, origin=repository.origin, git=git, fail=False)

    _RecordingProxyHandler.recorded = []
    server = _ThreadingProxyServer(("127.0.0.1", 0), _RecordingProxyHandler)
    proxy_url = f"http://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base_env = dict(environment)
        base_env.update(
            GIT_SSH_VARIANT="ssh",
            GIT_ALLOW_PROTOCOL="file:https:ssh",
            HTTPS_PROXY=proxy_url,
            https_proxy=proxy_url,
            APM_TEST_LOOPBACK_PORTS=str(server.server_address[1]),
            APM_NO_CACHE="1",
            APM_PROGRESS="never",
            APM_DISABLE_UPDATE_CHECK="1",
        )
        runner = ApmLifecycleRunner((str(apm_binary_path),))

        # 1. Strict SSH fail (CLI add): exits non-zero, names SSH, zero HTTPS attempts.
        p1 = isolated.work_root / "c1"
        p1.mkdir()
        (p1 / ".github").mkdir()
        dump_yaml({"name": "c1", "version": "1.0.0", "targets": ["copilot"]}, p1 / "apm.yml")
        fail_env = {
            **base_env,
            "GIT_SSH_COMMAND": f'"{Path(sys.executable).as_posix()}" "{helper_fail.as_posix()}"',
        }
        res_fail = runner.run(
            (
                "install",
                "--target",
                "copilot",
                "--ssh",
                f"dev.azure.com/{_ORG}/{_PROJ}/_git/{_REPO}",
            ),
            cwd=p1,
            env=fail_env,
            scenario_id="ado-ssh-fail-strict",
        )
        assert res_fail.returncode != 0
        combined = res_fail.stdout + res_fail.stderr
        assert "ssh" in combined.lower(), combined
        assert not any("dev.azure.com" in t for t in _proxy_targets()), _proxy_targets()

        # 2. Fallback enabled: SSH fails then HTTPS dev.azure.com is attempted.
        _RecordingProxyHandler.recorded.clear()
        res_fb = runner.run(
            (
                "install",
                "--target",
                "copilot",
                "--ssh",
                "--allow-protocol-fallback",
                f"dev.azure.com/{_ORG}/{_PROJ}/_git/{_REPO}",
            ),
            cwd=p1,
            env=fail_env,
            scenario_id="ado-ssh-fail-fallback",
        )
        assert res_fb.returncode != 0
        assert any("dev.azure.com" in t for t in _proxy_targets()), _proxy_targets()

        # 3. #7291 hint flow + default HTTPS control + GitHub/GitLab --ssh controls.
        _RecordingProxyHandler.recorded.clear()
        ssh_log.unlink(missing_ok=True)
        ok_env = {
            **base_env,
            "GIT_SSH_COMMAND": f'"{Path(sys.executable).as_posix()}" "{helper_ok.as_posix()}"',
        }
        refused_v3 = runner.run(
            (
                "install",
                "--target",
                "copilot",
                "--ssh",
                f"git@ssh.dev.azure.com:v3/{_ORG}/{_PROJ}/{_REPO}",
            ),
            cwd=p1,
            env=ok_env,
            scenario_id="ado-v3-refused",
        )
        assert refused_v3.returncode != 0
        hinted_ok = runner.run(
            (
                "install",
                "--target",
                "copilot",
                "--ssh",
                f"dev.azure.com/{_ORG}/{_PROJ}/_git/{_REPO}",
            ),
            cwd=p1,
            env=ok_env,
            scenario_id="ado-v3-hint-works",
        )
        _assert_ok(hinted_ok)
        assert not any("dev.azure.com" in t for t in _proxy_targets()), _proxy_targets()

        # Default (no --ssh) on ADO uses HTTPS, zero SSH calls.
        ssh_log.unlink(missing_ok=True)
        _RecordingProxyHandler.recorded.clear()
        p2 = isolated.work_root / "c2"
        p2.mkdir()
        (p2 / ".github").mkdir()
        dump_yaml({"name": "c2", "version": "1.0.0", "targets": ["copilot"]}, p2 / "apm.yml")
        res_default = runner.run(
            ("install", "--target", "copilot", f"dev.azure.com/{_ORG}/{_PROJ}/_git/{_REPO}"),
            cwd=p2,
            env=ok_env,
            scenario_id="ado-default-https",
        )
        assert res_default.returncode != 0
        assert _read_ssh_events(ssh_log) == []
        assert any("dev.azure.com" in t for t in _proxy_targets()), _proxy_targets()

        # Control: GitLab shorthand with --ssh uses SSH and makes no HTTPS requests.
        _RecordingProxyHandler.recorded.clear()
        ssh_log.unlink(missing_ok=True)
        _assert_ok(
            runner.run(
                ("install", "--target", "copilot", "--ssh", "gitlab.com/acme/tools"),
                cwd=p2,
                env=ok_env,
                scenario_id="gitlab-ssh-ctrl",
            )
        )
        assert _read_ssh_events(ssh_log)
        assert not any("gitlab.com" in t for t in _proxy_targets()), _proxy_targets()
    finally:
        server.shutdown()
        server.server_close()
