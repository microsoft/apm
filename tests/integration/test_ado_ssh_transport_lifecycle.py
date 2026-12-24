"""Real-binary lifecycle contract: Azure DevOps Services SSH transport (#7307).

An Azure DevOps Services dependency (``dev.azure.com/<org>/<project>/_git/<repo>``
or ``<org>.visualstudio.com/<project>/_git/<repo>``) installed with ``--ssh``,
``APM_GIT_PROTOCOL=ssh``, or ``prefer-ssh`` must validate, resolve, cache,
clone, update, and replay over SSH (``git@ssh.dev.azure.com:v3/...``) and never
send HTTPS requests to ``dev.azure.com`` or ``*.visualstudio.com``.

When SSH fails, strict mode reports the SSH failure and makes zero HTTPS
requests; ``--allow-protocol-fallback`` falls back to HTTPS as documented.
GitHub and GitLab shorthands with ``--ssh`` and an Azure DevOps shorthand
without an SSH preference keep their transport (controls).

Every install runs with org policy enforced (a block-mode ``--policy`` file).
The host's own ``az`` is replaced by one that is signed out, so no Azure CLI
traffic reaches the recording proxy.
"""

from __future__ import annotations

import http.server
import json
import os
import re
import shlex
import shutil
import socketserver
import subprocess
import sys
import threading
from pathlib import Path
from typing import ClassVar

import pytest

from apm_cli.utils.path_security import safe_rmtree
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.lifecycle_state import LifecycleStateSnapshot
from tests.utils.local_git_repository import LocalGitRepositoryFactory
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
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
_ADO_SPEC = f"dev.azure.com/{_ORG}/{_PROJ}/_git/{_REPO}"
# The HTTPS origins of the dependencies under test; nothing else counts as ADO egress.
_ADO_ORIGINS = frozenset({"dev.azure.com", f"{_ORG}.visualstudio.com"})
_POLICY = (
    "name: org\nversion: '1.0'\nenforcement: block\n"
    "dependencies:\n  deny:\n    - contoso/forbidden\n"
)
_ADO_PAT = "LifecycleAdoSshFallbackValue".ljust(52, "0")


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
    failure: str | None = None,
) -> None:
    """Write an ``ssh`` shim logging host/cmd and serving or failing ADO SSH.

    *fail* refuses the key; *failure* fails with that stderr line instead (exit 255).
    """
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
        f"if {failure!r} is not None:\n"
        f"    sys.stderr.write({failure!r} + '\\n')\n"
        "    sys.exit(255)\n"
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


def _ado_https_targets() -> list[str]:
    """CONNECT targets on an Azure DevOps HTTPS origin of the dependency."""
    return [t for t in _proxy_targets() if t.rsplit(":", 1)[0] in _ADO_ORIGINS]


def _hermetic(isolated: IsolatedApmEnvironment, environment: dict[str, str]) -> Path:
    """Sign the Azure CLI out and write the block policy; return the policy path."""
    shim = isolated.root / "az-shim"
    shim.mkdir()
    az = shim / "az"
    az.write_text(
        "#!/bin/sh\necho \"ERROR: Please run 'az login' to setup account.\" >&2\nexit 1\n",
        encoding="ascii",
    )
    az.chmod(0o755)
    environment["PATH"] = f"{shim}{os.pathsep}{environment['PATH']}"
    policy = isolated.root / "org-policy.yml"
    policy.write_text(_POLICY, encoding="ascii")
    # Policy enforcement is on for every command, hints run verbatim included.
    environment["APM_POLICY_SOURCE"] = str(policy)
    return policy


def _project(isolated: IsolatedApmEnvironment, name: str, deps: list[str] | None = None) -> Path:
    project = isolated.work_root / name
    project.mkdir()
    (project / ".github").mkdir()
    manifest: dict[str, object] = {"name": name, "version": "1.0.0", "targets": ["copilot"]}
    if deps:
        manifest["dependencies"] = {"apm": deps}
    dump_yaml(manifest, project / "apm.yml")
    return project


def _start_proxy() -> _ThreadingProxyServer:
    _RecordingProxyHandler.recorded = []
    server = _ThreadingProxyServer(("127.0.0.1", 0), _RecordingProxyHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _proxy_env(server: _ThreadingProxyServer) -> dict[str, str]:
    proxy_url = f"http://127.0.0.1:{server.server_address[1]}"
    return {
        "GIT_SSH_VARIANT": "ssh",
        "GIT_ALLOW_PROTOCOL": "file:https:ssh",
        "HTTPS_PROXY": proxy_url,
        "https_proxy": proxy_url,
        "APM_TEST_LOOPBACK_PORTS": str(server.server_address[1]),
        "APM_PROGRESS": "never",
        "APM_DISABLE_UPDATE_CHECK": "1",
    }


def _ssh_command(helper: Path) -> str:
    return f'"{Path(sys.executable).as_posix()}" "{helper.as_posix()}"'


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

    policy = _hermetic(isolated, environment)
    server = _start_proxy()
    try:
        environment.update(_proxy_env(server), GIT_SSH_COMMAND=_ssh_command(helper))
        if mode == "env":
            environment["APM_GIT_PROTOCOL"] = "ssh"

        project = _project(isolated, "c")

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
            ("install", "--target", "copilot", "--policy", str(policy), *extra_args, spec),
            cwd=project,
            env=environment,
            scenario_id=f"ado-ssh-{mode}",
        )
        _assert_ok(installed)
        assert "enforcement=block" in installed.stdout, installed.stdout

        events = _read_ssh_events(ssh_log)
        assert events, f"expected SSH clones for mode={mode}"
        assert {e["target"] for e in events} == {"git@ssh.dev.azure.com"}
        assert all(f"v3/{_ORG}/{_PROJ}/{_REPO}" in e["cmd"] for e in events)
        assert _ado_https_targets() == [], f"HTTPS attempt in mode={mode}: {_proxy_targets()}"

        locked = load_yaml(project / "apm.lock.yaml")["dependencies"]
        assert len(locked) == 1
        assert locked[0]["resolved_commit"] == commit.sha

        if mode == "flag":
            ssh_log.unlink(missing_ok=True)
            _RecordingProxyHandler.recorded.clear()
            updated = runner.run(
                ("install", "--target", "copilot", "--update", "--ssh", "--policy", str(policy)),
                cwd=project,
                env=environment,
                scenario_id="ado-ssh-update",
            )
            _assert_ok(updated)
            assert _read_ssh_events(ssh_log), "expected SSH on --update"
            assert _ado_https_targets() == [], _proxy_targets()

            safe_rmtree(project / "apm_modules", project)
            safe_rmtree(isolated.cache_root, isolated.root)
            isolated.cache_root.mkdir()
            ssh_log.unlink(missing_ok=True)
            _RecordingProxyHandler.recorded.clear()
            aud = runner.run(
                ("audit", "--ci", "--policy", str(policy)),
                cwd=project,
                env={**environment, "APM_GIT_PROTOCOL": "ssh"},
                scenario_id="ado-ssh-cold-audit",
            )
            _assert_ok(aud)
            assert _read_ssh_events(ssh_log), "expected SSH on cold audit --ci"
            assert _ado_https_targets() == [], _proxy_targets()
    finally:
        server.shutdown()
        server.server_close()


class _FailureWorld:
    """One seeded ADO repository, an SSH shim that refuses keys and one that serves."""

    def __init__(self, tmp_path: Path, apm_binary_path: Path) -> None:
        self.isolated = IsolatedApmEnvironment.create(tmp_path / "k", base_env=dict(os.environ))
        environment = self.isolated.subprocess_env()
        repository, _ = _seed_ado_repo(self.isolated, environment)
        self.origin = repository.origin
        git = shutil.which("git")
        assert git is not None
        self.ssh_log = self.isolated.root / "ssh.jsonl"
        refuse = self.isolated.root / "ssh_fail.py"
        serve = self.isolated.root / "ssh_ok.py"
        _write_ado_ssh_shim(refuse, log=self.ssh_log, origin=repository.origin, git=git, fail=True)
        _write_ado_ssh_shim(serve, log=self.ssh_log, origin=repository.origin, git=git)
        self.policy = _hermetic(self.isolated, environment)
        self.server = _start_proxy()
        environment.update(_proxy_env(self.server), APM_NO_CACHE="1")
        self.refusing = {**environment, "GIT_SSH_COMMAND": _ssh_command(refuse)}
        self.serving = {**environment, "GIT_SSH_COMMAND": _ssh_command(serve)}
        self.runner = ApmLifecycleRunner((str(apm_binary_path),))

    def run(self, argv: tuple[str, ...], project: Path, env: dict[str, str], scenario: str):
        _RecordingProxyHandler.recorded.clear()
        self.ssh_log.unlink(missing_ok=True)
        return self.runner.run(argv, cwd=project, env=env, scenario_id=scenario)

    def ssh_targets(self) -> set[str]:
        return {e["target"] for e in _read_ssh_events(self.ssh_log)}

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def failure_world(tmp_path: Path, apm_binary_path: Path):
    world = _FailureWorld(tmp_path, apm_binary_path)
    try:
        yield world
    finally:
        world.close()


_SSH_AUTH_FAILED = "[x] SSH authentication failed for dev.azure.com"
# HTTPS credential steps main printed for an SSH key failure (#7307 B5); none applies
# when no HTTPS request is allowed.
_HTTPS_CREDENTIAL_STEPS = (
    "az login",
    "ADO_APM_PAT",
    "Personal Access Token",
    "Git Credential Manager",
    "To fix:",
)
_SSH_CLONE_FAILED = f"Failed to clone repository {_ORG}/{_PROJ}/{_REPO} via SSH."


@pytest.mark.parametrize(
    ("declared", "extra_args", "failure_line"),
    [
        ("argument", (_ADO_SPEC,), _SSH_AUTH_FAILED),
        ("manifest", (), _SSH_CLONE_FAILED),
        ("update", ("--update",), _SSH_AUTH_FAILED),
    ],
    ids=["validation", "download", "update-preflight"],
)
def test_ado_strict_ssh_failure_names_ssh_and_sends_no_https(
    failure_world: _FailureWorld,
    declared: str,
    extra_args: tuple[str, ...],
    failure_line: str,
) -> None:
    """--ssh without fallback: SSH is refused, the install fails naming the SSH
    failure, no HTTPS request reaches Azure DevOps and nothing on disk changes."""
    w = failure_world
    deps = None if declared == "argument" else [_ADO_SPEC]
    project = _project(w.isolated, f"strict-{declared}", deps)
    before = LifecycleStateSnapshot.capture(project, targets=("copilot",))

    result = w.run(
        ("install", "--ssh", "--policy", str(w.policy), *extra_args),
        project,
        w.refusing,
        f"ado-ssh-strict-{declared}",
    )

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert failure_line in result.stderr, output
    for https_step in _HTTPS_CREDENTIAL_STEPS:
        assert https_step not in output, (https_step, output)
    assert "Permission denied (publickey)" in output, output
    assert w.ssh_targets() == {"git@ssh.dev.azure.com"}, output
    assert _ado_https_targets() == [], _proxy_targets()
    assert LifecycleStateSnapshot.capture(project, targets=("copilot",)) == before
    assert not (project / "apm.lock.yaml").exists()
    assert output.isascii(), output


@pytest.mark.parametrize(
    ("declared", "extra_args", "failure_line"),
    [
        ("argument", (_ADO_SPEC,), _SSH_AUTH_FAILED),
        ("manifest", (), _SSH_CLONE_FAILED),
        ("update", ("--update",), _SSH_AUTH_FAILED),
    ],
    ids=["validation", "download", "update-preflight"],
)
def test_ado_strict_ssh_key_failure_names_only_the_ssh_remedy_and_it_converges(
    failure_world: _FailureWorld,
    declared: str,
    extra_args: tuple[str, ...],
    failure_line: str,
) -> None:
    """--ssh with the key refused and az installed but signed out: every strict path
    prints the one SSH remedy that loads the key ('ssh-add <key-file>'), on its own
    line, and no HTTPS credential step or bare 'ssh-add -l' check. Once the key is
    loaded (the shim then accepts it), the same command installs over SSH."""
    w = failure_world
    deps = None if declared == "argument" else [_ADO_SPEC]
    project = _project(w.isolated, f"remedy-{declared}", deps)
    argv = ("install", "--ssh", *extra_args)
    before = LifecycleStateSnapshot.capture(project, targets=("copilot",))

    refused = w.run(argv, project, w.refusing, f"ado-ssh-remedy-refused-{declared}")

    output = refused.stdout + refused.stderr
    assert refused.returncode == 1, output
    assert failure_line in refused.stderr, output
    remedy = [line for line in output.splitlines() if "ssh-add <key-file>" in line]
    assert len(remedy) == 1, output
    assert remedy[0].lstrip().startswith(("SSH key authentication failed", "Verify that")), output
    assert "ssh-add -l" not in output, output
    for https_step in _HTTPS_CREDENTIAL_STEPS:
        assert https_step not in output, (https_step, output)
    assert _ado_https_targets() == [], _proxy_targets()
    assert LifecycleStateSnapshot.capture(project, targets=("copilot",)) == before

    converged = w.run(argv, project, w.serving, f"ado-ssh-remedy-converges-{declared}")

    output = converged.stdout + converged.stderr
    assert converged.returncode == 0, output
    assert "enforcement=block" in output, output
    assert w.ssh_targets() == {"git@ssh.dev.azure.com"}, output
    assert _ado_https_targets() == [], _proxy_targets()
    locked = load_yaml(project / "apm.lock.yaml")["dependencies"]
    assert [row["repo_url"] for row in locked] == [f"{_ORG}/{_PROJ}/{_REPO}"], locked


_HOST_KEY_HEADLINE = (
    "SSH connection for dev.azure.com failed: the host key for ssh.dev.azure.com is not "
    "trusted; verify it and add it to ~/.ssh/known_hosts (for example with 'ssh-keyscan "
    "ssh.dev.azure.com', checked against the provider's published fingerprints)"
)
_HOST_KEY_CHANGED_HEADLINE = (
    "SSH connection for dev.azure.com failed: the host key for ssh.dev.azure.com changed; "
    "verify the new key against the provider's published fingerprints, then replace the old "
    "entry in ~/.ssh/known_hosts (for example with 'ssh-keygen -R ssh.dev.azure.com', then "
    "'ssh-keyscan ssh.dev.azure.com')"
)
_SSH_CAUSES = {
    "host-key-unknown": ("Host key verification failed.", _HOST_KEY_HEADLINE),
    "host-key-changed": (
        "@@@ WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED! @@@\nHost key verification failed.",
        _HOST_KEY_CHANGED_HEADLINE,
    ),
    "refused": (
        "ssh: connect to host ssh.dev.azure.com port 22: Connection refused",
        "SSH connection for dev.azure.com failed: connection refused",
    ),
}


@pytest.mark.parametrize(
    ("declared", "extra_args"),
    [("argument", (_ADO_SPEC,)), ("manifest", ()), ("update", ("--update",))],
    ids=["validation", "download", "update-preflight"],
)
@pytest.mark.parametrize("cause", sorted(_SSH_CAUSES))
def test_ado_strict_ssh_failure_of_any_cause_names_it_and_no_https_step(
    failure_world: _FailureWorld,
    cause: str,
    declared: str,
    extra_args: tuple[str, ...],
) -> None:
    """A strict SSH failure that is not a key failure (host key, connection refused)
    names its cause, the host and git's error, with no az/PAT/credential-manager
    step and no 'ssh-add' key remedy; nothing changes on disk (#7307 B5)."""
    w = failure_world
    stderr_line, named = _SSH_CAUSES[cause]
    shim = w.isolated.root / f"ssh_{cause}.py"
    git = shutil.which("git")
    assert git is not None
    _write_ado_ssh_shim(shim, log=w.ssh_log, origin=w.isolated.root, git=git, failure=stderr_line)
    env = {**w.refusing, "GIT_SSH_COMMAND": _ssh_command(shim)}
    project = _project(
        w.isolated, f"{cause}-{declared}", None if declared == "argument" else [_ADO_SPEC]
    )
    before = LifecycleStateSnapshot.capture(project, targets=("copilot",))

    result = w.run(("install", "--ssh", *extra_args), project, env, f"{cause}-{declared}")

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert named in output, output
    assert stderr_line.splitlines()[-1] in output, output
    assert "SSH authentication failed" not in output, output
    # The validation probe and the --update host-key preflight scope the claim to their
    # probe; any other cause is deferred to the clone, which states it as made.
    preflight = declared == "argument" or (declared == "update" and cause != "refused")
    no_https = "this ssh probe made no https request" if preflight else "no https request was made"
    assert no_https in output.lower(), output
    assert "ssh-add" not in output, output
    for https_step in _HTTPS_CREDENTIAL_STEPS:
        assert https_step not in output, (https_step, output)
    assert _ado_https_targets() == [], _proxy_targets()
    assert LifecycleStateSnapshot.capture(project, targets=("copilot",)) == before


_TF401019 = (
    "remote: TF401019: The Git repository with name or identifier tools does not exist "
    "or you do not have permissions for the operation you are attempting.\n"
    "fatal: Could not read from remote repository."
)


@pytest.mark.parametrize(
    ("declared", "extra_args"),
    [("argument", (_ADO_SPEC,)), ("manifest", ())],
    ids=["validation", "download"],
)
def test_ado_strict_ssh_repository_not_found_keeps_the_not_found_path(
    failure_world: _FailureWorld, declared: str, extra_args: tuple[str, ...]
) -> None:
    """Strict SSH to a missing Azure DevOps repository (TF401019) takes the not-found
    path: no "SSH connection ... failed" headline, no HTTPS request."""
    w = failure_world
    shim = w.isolated.root / "ssh_tf401019.py"
    git = shutil.which("git")
    assert git is not None
    _write_ado_ssh_shim(shim, log=w.ssh_log, origin=w.isolated.root, git=git, failure=_TF401019)
    env = {**w.refusing, "GIT_SSH_COMMAND": _ssh_command(shim)}
    project = _project(w.isolated, f"tf401019-{declared}", None if extra_args else [_ADO_SPEC])

    result = w.run(("install", "--ssh", *extra_args), project, env, f"tf401019-{declared}")

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    not_found = {
        "argument": "git ls-remote over SSH failed",
        "manifest": "Repository acmeorg/proj/tools not found on dev.azure.com",
    }[declared]
    assert not_found in result.stderr, output
    assert "SSH connection for" not in output, output
    assert _ado_https_targets() == [], _proxy_targets()


def test_ado_fallback_plan_failing_on_both_transports_never_claims_no_https(
    failure_world: _FailureWorld,
) -> None:
    """With --allow-protocol-fallback the plan contacts HTTPS too: when both transports
    fail, the output never claims that no HTTPS request was made (#7307 B5)."""
    w = failure_world
    project = _project(w.isolated, "fallback-both")

    result = w.run(
        ("install", "--allow-protocol-fallback", _ADO_SPEC),
        project,
        {**w.refusing, "ADO_APM_PAT": _ADO_PAT},
        "fallback-both",
    )

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "dev.azure.com:443" in _ado_https_targets(), _proxy_targets()
    assert "no https request was made" not in output.lower(), output
    assert "made no https request" not in output.lower(), output
    assert "SSH connection for" not in output, output


def test_ado_ssh_failure_with_protocol_fallback_retries_https(
    failure_world: _FailureWorld,
) -> None:
    """--ssh --allow-protocol-fallback: SSH is tried first, then the documented HTTPS
    retry reaches dev.azure.com (the proxy refuses it, so the install fails)."""
    w = failure_world
    project = _project(w.isolated, "fallback")
    before = LifecycleStateSnapshot.capture(project, targets=("copilot",))

    result = w.run(
        ("install", "--ssh", "--allow-protocol-fallback", "--policy", str(w.policy), _ADO_SPEC),
        project,
        {**w.refusing, "ADO_APM_PAT": _ADO_PAT},
        "ado-ssh-fallback",
    )

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert w.ssh_targets() == {"git@ssh.dev.azure.com"}, output
    assert "dev.azure.com:443" in _ado_https_targets(), _proxy_targets()
    assert _ADO_PAT not in output
    assert LifecycleStateSnapshot.capture(project, targets=("copilot",)) == before


_PRINTED_COMMAND = re.compile(r"'(apm [^']+)'|`(apm [^`]+)`")


@pytest.mark.parametrize("cache", ["no-cache", "cache"])
def test_ado_v3_ssh_refusal_hint_runs_over_ssh(failure_world: _FailureWorld, cache: str) -> None:
    """The v3 SSH URL is refused with nothing changed (#7291). Every command the
    refusal prints is run verbatim, and the documented working form
    (``dev.azure.com/<org>/<project>/_git/<repo>`` with ``--ssh``) installs over SSH.
    The cache twin runs with the persistent cache on, where main contacts HTTPS."""
    w = failure_world
    project = _project(w.isolated, f"hint-{cache}")
    serving = dict(w.serving)
    if cache == "cache":
        serving.pop("APM_NO_CACHE")
    v3 = f"git@ssh.dev.azure.com:v3/{_ORG}/{_PROJ}/{_REPO}"
    before = LifecycleStateSnapshot.capture(project, targets=("copilot",))

    refused = w.run(("install", "--ssh", v3), project, serving, f"ado-v3-refused-{cache}")

    refused_output = refused.stdout + refused.stderr
    assert refused.returncode == 1, refused_output
    assert f"[x] {v3} -- " in refused.stderr, refused_output
    assert LifecycleStateSnapshot.capture(project, targets=("copilot",)) == before
    printed = [a or b for a, b in _PRINTED_COMMAND.findall(refused_output)]
    documented = f"apm install --ssh {_ADO_SPEC}"
    for hint in [*printed, documented]:
        argv = tuple(shlex.split(hint))[1:]
        hinted = w.run(argv, project, serving, f"ado-v3-hint-{cache}")
        output = hinted.stdout + hinted.stderr
        assert hinted.returncode == 0, (hint, output)
        assert w.ssh_targets() == {"git@ssh.dev.azure.com"}, (hint, output)
        assert _ado_https_targets() == [], (hint, _proxy_targets())
    locked = load_yaml(project / "apm.lock.yaml")["dependencies"]
    assert [row["repo_url"] for row in locked] == [f"{_ORG}/{_PROJ}/{_REPO}"], locked


def test_ado_without_ssh_preference_stays_on_https(failure_world: _FailureWorld) -> None:
    """Control, as on main: without an SSH preference the ADO shorthand is probed over
    HTTPS and ssh never runs."""
    w = failure_world
    project = _project(w.isolated, "default")

    result = w.run(
        ("install", "--policy", str(w.policy), _ADO_SPEC),
        project,
        {**w.serving, "ADO_APM_PAT": _ADO_PAT},
        "ado-default-https",
    )

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert _read_ssh_events(w.ssh_log) == [], output
    assert "dev.azure.com:443" in _ado_https_targets(), _proxy_targets()


@pytest.mark.parametrize(
    ("spec", "ssh_target"),
    [("gitlab.com/acme/tools", "git@gitlab.com"), ("github.com/acme/tools", "git@github.com")],
    ids=["gitlab", "github"],
)
def test_non_ado_ssh_flag_controls_clone_over_ssh(
    failure_world: _FailureWorld, spec: str, ssh_target: str
) -> None:
    """Control, as on main: GitLab and GitHub shorthands with --ssh clone over SSH and
    send nothing to Azure DevOps."""
    w = failure_world
    project = _project(w.isolated, ssh_target.split("@")[1].split(".")[0])

    result = w.run(
        ("install", "--ssh", "--policy", str(w.policy), spec),
        project,
        w.serving,
        f"ssh-control-{ssh_target}",
    )

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert "enforcement=block" in result.stdout, output
    assert w.ssh_targets() == {ssh_target}, output
    host = spec.split("/", 1)[0]
    assert not any(t.rsplit(":", 1)[0] == host for t in _proxy_targets()), _proxy_targets()
    assert _ado_https_targets() == []


_HOST_CREDENTIAL_STEPS = {
    "github.com": ("No token available", "GITHUB_APM_PAT", "gh auth login"),
    "gitlab.com": ("credential helper", "GITLAB_APM_PAT", "not accessible"),
}


@pytest.mark.parametrize(
    ("declared", "extra_args"),
    [("argument", None), ("manifest", ()), ("update", ("--update",))],
    ids=["validation", "download", "update-preflight"],
)
@pytest.mark.parametrize("host", ["github.com", "gitlab.com"])
def test_strict_ssh_key_failure_on_github_and_gitlab_names_only_the_ssh_remedy(
    failure_world: _FailureWorld,
    host: str,
    declared: str,
    extra_args: tuple[str, ...] | None,
) -> None:
    """--ssh with the key refused on GitHub or GitLab: the failure names SSH and
    prints the one SSH remedy that loads the key ('ssh-add <key-file>') on its own
    line, with no token or credential-helper step (#7448). Once the key is loaded
    (the shim then accepts it), the same command installs over SSH."""
    w = failure_world
    spec = f"{host}/acme/tools"
    project = _project(
        w.isolated, f"{host.split('.')[0]}-{declared}", None if extra_args is None else [spec]
    )
    argv = ("install", "--ssh", *(extra_args if extra_args is not None else (spec,)))
    before = LifecycleStateSnapshot.capture(project, targets=("copilot",))

    refused = w.run(argv, project, w.refusing, f"remedy-{host}-{declared}")

    output = refused.stdout + refused.stderr
    assert refused.returncode == 1, output
    assert (
        "via SSH." in refused.stderr or f"SSH authentication failed for {host}" in refused.stderr
    ), output
    remedy = [line for line in output.splitlines() if "ssh-add <key-file>" in line]
    assert len(remedy) == 1, output
    assert remedy[0].lstrip().startswith(("SSH key authentication failed", "Verify that")), output
    assert "ssh-add -l" not in output, output
    for https_step in (*_HTTPS_CREDENTIAL_STEPS, *_HOST_CREDENTIAL_STEPS[host]):
        assert https_step not in output, (https_step, output)
    assert LifecycleStateSnapshot.capture(project, targets=("copilot",)) == before

    converged = w.run(argv, project, w.serving, f"remedy-converges-{host}-{declared}")

    output = converged.stdout + converged.stderr
    assert converged.returncode == 0, output
    assert w.ssh_targets() == {f"git@{host}"}, output
    assert not any(t.rsplit(":", 1)[0] == host for t in _proxy_targets()), _proxy_targets()


_ADO_SERVER = "ado.corp.test"
_SERVER_UPLOAD = "git-upload-pack '/acmeorg/proj/_git/tools'"


@pytest.mark.parametrize(
    ("form", "deps", "args"),
    [
        ("validation", None, ("--ssh", f"{_ADO_SERVER}/acmeorg/proj/_git/tools")),
        ("download", [f"{_ADO_SERVER}/acmeorg/proj/_git/tools"], ("--ssh",)),
        ("ssh-url", [f"ssh://git@{_ADO_SERVER}/acmeorg/proj/tools"], ()),
    ],
    ids=["validation", "download", "ssh-url"],
)
def test_ado_server_strict_ssh_key_failure_names_only_the_ssh_remedy(
    failure_world: _FailureWorld, form: str, deps: list[str] | None, args: tuple[str, ...]
) -> None:
    """An Azure DevOps Server strict SSH key failure prints the one SSH remedy and no
    PAT, az or credential-manager step, and converges once the key is accepted.
    Transport control, byte-equal to #7430's head 6c70ff91: every SSH call asks
    git@ado.corp.test for /acmeorg/proj/_git/tools and no HTTPS reaches the server;
    only the message changes (#7448)."""
    w = failure_world
    project = _project(w.isolated, f"server-{form}", deps)
    argv = ("install", *args)
    server = {"ADO_HOST": _ADO_SERVER}

    refused = w.run(argv, project, {**w.refusing, **server}, f"server-refused-{argv}")

    output = refused.stdout + refused.stderr
    assert refused.returncode == 1, output
    assert len([line for line in output.splitlines() if "ssh-add <key-file>" in line]) == 1, output
    for https_step in (*_HTTPS_CREDENTIAL_STEPS, "Azure DevOps Server requires", "Create a PAT"):
        assert https_step not in output, (https_step, output)
    events = _read_ssh_events(w.ssh_log)
    assert events, output
    assert all(e == {"target": f"git@{_ADO_SERVER}", "cmd": _SERVER_UPLOAD} for e in events), events
    assert not any(t.rsplit(":", 1)[0] == _ADO_SERVER for t in _proxy_targets()), _proxy_targets()

    converged = w.run(argv, project, {**w.serving, **server}, f"server-converges-{argv}")

    output = converged.stdout + converged.stderr
    assert converged.returncode == 0, output
    assert w.ssh_targets() == {f"git@{_ADO_SERVER}"}, output


def test_explicit_ssh_url_key_failure_names_only_the_ssh_remedy_unless_fallback(
    failure_world: _FailureWorld,
) -> None:
    """A declared ssh:// dependency is a strict SSH plan without --ssh (#7253): its key
    failure prints only the SSH remedy and converges once the key is accepted. With
    --allow-protocol-fallback the output stays byte-equal to #7430's head 6c70ff91:
    the host's credential advice, then the SSH remedy after it on the same line."""
    w = failure_world
    spec = "ssh://git@gitlab.com/acme/tools.git"
    strict = _project(w.isolated, "ssh-url-strict", [spec])

    refused = w.run(("install",), strict, w.refusing, "ssh-url-strict")

    output = refused.stdout + refused.stderr
    assert refused.returncode == 1, output
    remedy = [line for line in output.splitlines() if "ssh-add <key-file>" in line]
    assert len(remedy) == 1 and remedy[0].lstrip().startswith("SSH key authentication"), output
    assert "credential helper" not in output, output
    converged = w.run(("install",), strict, w.serving, "ssh-url-converges")
    assert converged.returncode == 0, converged.stdout + converged.stderr
    assert w.ssh_targets() == {"git@gitlab.com"}

    fallback = _project(w.isolated, "ssh-url-fallback", [spec])
    result = w.run(("install", "--allow-protocol-fallback"), fallback, w.refusing, "fallback")

    stderr = result.stderr
    assert result.returncode == 1, result.stdout + stderr
    assert (
        "Failed to clone repository acme/tools using all available methods. For private "
        "repositories on gitlab.com, configure SSH keys or a git credential helper. APM "
        "delegates authentication to git for non-GitHub/ADO hosts. Last error:"
    ) in stderr, stderr


def _host_key_headline(host: str) -> str:
    return (
        f"SSH connection for {host} failed: the host key for {host} is not trusted; verify "
        f"it and add it to ~/.ssh/known_hosts (for example with 'ssh-keyscan {host}', "
        "checked against the provider's published fingerprints)"
    )


def _host_key_changed_headline(host: str) -> str:
    return (
        f"SSH connection for {host} failed: the host key for {host} changed; verify the new "
        "key against the provider's published fingerprints, then replace the old entry in "
        f"~/.ssh/known_hosts (for example with 'ssh-keygen -R {host}', then 'ssh-keyscan {host}')"
    )


_NON_ADO_CAUSES = {
    "host-key-unknown": ("Host key verification failed.", _host_key_headline),
    "host-key-changed": (
        "@@@ WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED! @@@\nHost key verification failed.",
        _host_key_changed_headline,
    ),
    "refused": (
        "ssh: connect to host {host} port 22: Connection refused",
        lambda host: f"SSH connection for {host} failed: connection refused",
    ),
}
_SERVER_SPEC = f"{_ADO_SERVER}/acmeorg/proj/_git/tools"
_NON_ADO_SPECS = {
    "github.com": "github.com/acme/tools",
    "gitlab.com": "gitlab.com/acme/tools",
    _ADO_SERVER: _SERVER_SPEC,
}


def _failing_env(w: _FailureWorld, name: str, stderr_line: str) -> dict[str, str]:
    shim = w.isolated.root / f"ssh_{name}.py"
    git = shutil.which("git")
    assert git is not None
    _write_ado_ssh_shim(shim, log=w.ssh_log, origin=w.isolated.root, git=git, failure=stderr_line)
    return {**w.refusing, "GIT_SSH_COMMAND": _ssh_command(shim)}


@pytest.mark.parametrize(
    ("declared", "extra_args"),
    [("argument", None), ("manifest", ()), ("update", ("--update",))],
    ids=["validation", "download", "update-preflight"],
)
@pytest.mark.parametrize("cause", sorted(_NON_ADO_CAUSES))
@pytest.mark.parametrize("host", sorted(_NON_ADO_SPECS))
def test_strict_ssh_failure_of_any_cause_on_other_hosts_names_it_and_converges(
    failure_world: _FailureWorld,
    host: str,
    cause: str,
    declared: str,
    extra_args: tuple[str, ...] | None,
) -> None:
    """GitHub, GitLab and Azure DevOps Server: a strict SSH failure that is not a key
    failure names its cause with the host (the host-key step names 'ssh-keyscan
    <host>'), with no ssh-add, token or credential-manager step and no HTTPS to the
    host (#7448, QL). Once SSH works again, the same command installs over SSH."""
    w = failure_world
    spec = _NON_ADO_SPECS[host]
    stderr_template, headline = _NON_ADO_CAUSES[cause]
    env = _failing_env(w, f"{host}-{cause}", stderr_template.format(host=host))
    extra = {"ADO_HOST": _ADO_SERVER} if host == _ADO_SERVER else {}
    deps = None if extra_args is None else [spec]
    project = _project(w.isolated, f"{host.split('.')[0]}-{cause}-{declared}", deps)
    argv = ("install", "--ssh", *(extra_args if extra_args is not None else (spec,)))

    result = w.run(argv, project, {**env, **extra}, f"{host}-{cause}-{declared}")

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert headline(host) in output, output
    assert "SSH authentication failed" not in output, output
    for step in ("ssh-add", *_HTTPS_CREDENTIAL_STEPS, "No token available", "gh auth login"):
        assert step not in output, (step, output)
    assert not any(t.rsplit(":", 1)[0] == host for t in _proxy_targets()), _proxy_targets()

    converged = w.run(argv, project, {**w.serving, **extra}, f"{host}-{cause}-{declared}-ok")

    assert converged.returncode == 0, converged.stdout + converged.stderr
    assert w.ssh_targets() == {f"git@{host}"}


@pytest.mark.parametrize("host", ["github.com", "gitlab.com"])
def test_non_strict_ssh_failure_keeps_mains_message(
    failure_world: _FailureWorld, host: str
) -> None:
    """Control: with --allow-protocol-fallback HTTPS is allowed, so a host-key SSH
    failure keeps main's message: no cause headline, no "no HTTPS" claim."""
    w = failure_world
    spec = f"ssh://git@{host}/acme/tools.git"
    env = _failing_env(w, f"{host}-fallback", "Host key verification failed.")
    project = _project(w.isolated, f"{host.split('.')[0]}-fallback-hk", [spec])

    result = w.run(("install", "--allow-protocol-fallback"), project, env, f"{host}-fallback")

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "SSH connection for" not in output, output
    assert "no https request was made" not in output.lower(), output


@pytest.mark.parametrize(
    ("host", "spec", "deps", "stderr_line"),
    [
        (
            "github.com",
            "github.com/acme/tools",
            True,
            "ERROR: Repository not found.\nfatal: Could not read from remote repository.",
        ),
        (
            "gitlab.com",
            "gitlab.com/acme/tools",
            False,
            "ERROR: The project you were looking for could not be found or you don't have "
            "permission to view it.\nfatal: Could not read from remote repository.",
        ),
        (
            "gitlab.com",
            "gitlab.com/acme/tools",
            True,
            "ERROR: The project you were looking for could not be found or you don't have "
            "permission to view it.",
        ),
    ],
    ids=["github-download", "gitlab-validation", "gitlab-download"],
)
def test_strict_ssh_repository_not_found_on_other_hosts_keeps_the_not_found_path(
    failure_world: _FailureWorld, host: str, spec: str, deps: bool, stderr_line: str
) -> None:
    """A missing repository over strict SSH is not an SSH connection failure."""
    w = failure_world
    env = _failing_env(w, f"{host}-not-found", stderr_line)
    project = _project(w.isolated, f"{host.split('.')[0]}-not-found", [spec] if deps else None)
    argv = ("install", "--ssh") if deps else ("install", "--ssh", spec)

    result = w.run(argv, project, env, f"{host}-not-found")

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "SSH connection for" not in output, output
    assert "ssh-add" not in output, output
    assert "  Last error" not in output, output
    # Only the SSH key was offered: no HTTPS credential source is named (#7448).
    assert "credential helper" not in output, output
    if deps:
        assert f"Repository acme/tools not found on {host} over SSH." in output, output


_HOST_KEY_LINE = (
    "Warning: the ECDSA host key for '{host}' differs from the key for the IP address "
    "'192.0.2.7'\nOffending key for IP in /home/dev/.ssh/known_hosts:{line}\n"
    "Host key verification failed."
)


@pytest.mark.parametrize(
    ("declared", "extra_args"),
    [("argument", None), ("manifest", ()), ("update", ("--update",))],
    ids=["validation", "download", "update-preflight"],
)
@pytest.mark.parametrize("line", [7, 200, 401, 403, 404])
@pytest.mark.parametrize("host", ["github.com", "gitlab.com"])
def test_strict_ssh_host_key_failure_names_the_host_key_whatever_the_known_hosts_line(
    failure_world: _FailureWorld,
    host: str,
    line: int,
    declared: str,
    extra_args: tuple[str, ...] | None,
) -> None:
    """OpenSSH names the known_hosts line it read ("known_hosts:404"); over SSH that
    number is no HTTP status, so the failure is the host key, never a missing
    repository (#7448)."""
    w = failure_world
    spec = f"{host}/acme/tools"
    env = _failing_env(w, f"{host}-kh{line}", _HOST_KEY_LINE.format(host=host, line=line))
    deps = None if extra_args is None else [spec]
    project = _project(w.isolated, f"{host.split('.')[0]}-kh{line}-{declared}", deps)
    argv = ("install", "--ssh", *(extra_args if extra_args is not None else (spec,)))

    result = w.run(argv, project, env, f"{host}-kh{line}-{declared}")

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert _host_key_headline(host) in output, output
    assert "not found on" not in output, output
    assert "ssh-add" not in output, output


def _one_host_failing_env(w: _FailureWorld, host: str, stderr_line: str) -> dict[str, str]:
    """An SSH shim that fails only for ``git@<host>`` and serves every other host."""
    shim = w.isolated.root / f"ssh_only_{host}.py"
    serve = (w.isolated.root / "ssh_ok.py").read_text(encoding="ascii")
    fail = (
        "import sys\n"
        f"if len(sys.argv) > 2 and sys.argv[-2] == 'git@{host}':\n"
        "    import json\n"
        "    from pathlib import Path\n"
        f"    with Path({str(w.ssh_log)!r}).open('a', encoding='utf-8') as log:\n"
        "        log.write(json.dumps({'target': sys.argv[-2], 'cmd': sys.argv[-1]}) + '\\n')\n"
        f"    sys.stderr.write({stderr_line!r} + '\\n')\n"
        "    sys.exit(255)\n"
    )
    shim.write_text(fail + serve, encoding="ascii")
    return {**w.refusing, "GIT_SSH_COMMAND": _ssh_command(shim)}


_NO_CONNECTION = {
    "refused": ("Connection refused", "connection refused"),
    "timeout": ("Connection timed out", "connection timed out"),
}


@pytest.mark.parametrize("cause", sorted(_NO_CONNECTION))
@pytest.mark.parametrize("host", ["github.com", "gitlab.com"])
def test_strict_ssh_connection_failure_rejects_only_that_package(
    failure_world: _FailureWorld, host: str, cause: str
) -> None:
    """install --ssh A B, where SSH cannot reach A's host: A is rejected with the SSH
    cause, B still installs, and the exit code is main's for the same inputs (#7448)."""
    w = failure_world
    other = "gitlab.com" if host == "github.com" else "github.com"
    ssh_error, named = _NO_CONNECTION[cause]
    env = _one_host_failing_env(w, host, f"ssh: connect to host {host} port 22: {ssh_error}")
    project = _project(w.isolated, f"only-{host.split('.')[0]}-{cause}")
    argv = ("install", "--ssh", f"{host}/acme/tools", f"{other}/acme/tools")

    result = w.run(argv, project, env, f"only-{host}-{cause}")

    output = result.stdout + result.stderr
    # Main exits 0 when one requested package is rejected and the others install.
    assert result.returncode == 0, output
    assert (
        f"[x] {host}/acme/tools -- SSH connection for {host} failed: {named}; "
        "this SSH probe made no HTTPS request"
    ) in output, output
    assert w.ssh_targets() == {f"git@{host}", f"git@{other}"}, output
    locked = load_yaml(project / "apm.lock.yaml")["dependencies"]
    assert [(d["host"], d["repo_url"]) for d in locked] == [(other, "acme/tools")], locked
    assert not any(t.rsplit(":", 1)[0] in (host, other) for t in _proxy_targets()), _proxy_targets()


@pytest.mark.parametrize(
    "stderr_line",
    [
        "git@gitlab.com: Permission denied (publickey,password).",
        "ERROR: The project you were looking for could not be found or you don't have "
        "permission to view it.",
    ],
    ids=["method-list", "not-found"],
)
def test_fallback_plan_method_list_refusal_keeps_mains_message(
    failure_world: _FailureWorld, stderr_line: str
) -> None:
    """Control (record v3: with fallback allowed, behaviour stays as it is): a GitLab
    shorthand with --allow-protocol-fallback tries HTTPS, then SSH, which refuses the
    key with a method list or says the project is not found. The message stays main's:
    no SSH remedy, no cause headline, no not-found reading of the SSH-only reply."""
    w = failure_world
    env = _failing_env(w, "gitlab-fallback", stderr_line)
    project = _project(w.isolated, "gitlab-fallback-ssh-reply", ["gitlab.com/acme/tools"])

    result = w.run(("install", "--allow-protocol-fallback"), project, env, "fallback-ssh-reply")

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert w.ssh_targets() == {"git@gitlab.com"}, output
    assert any(t.rsplit(":", 1)[0] == "gitlab.com" for t in _proxy_targets()), _proxy_targets()
    assert (
        "Failed to clone repository acme/tools using all available methods. For private "
        "repositories on gitlab.com, configure SSH keys or a git credential helper."
    ) in result.stderr, output
    assert "ssh-add" not in output, output
    assert "SSH connection for" not in output, output
    assert "no https request was made" not in output.lower(), output
    assert "not found on gitlab.com" not in output, output


_KNOWN_HOSTS_SSH = """import json, shlex, subprocess, sys
from pathlib import Path
args = sys.argv[1:]
if '-G' in args:
    sys.exit(0)
port = args[args.index('-p') + 1] if '-p' in args else '22'
target, remote_cmd = args[-2], args[-1]
host = target.split('@')[-1]
with Path(LOG).open('a', encoding='utf-8') as stream:
    stream.write(json.dumps({'target': target, 'cmd': remote_cmd, 'port': port}) + '\\n')
key = host if port == '22' else f'[{host}]:{port}'
known = Path(HOME) / '.ssh' / 'known_hosts'
lines = known.read_text(encoding='ascii').splitlines() if known.exists() else []
if not any(line.split(' ', 1)[0] == key for line in lines):
    sys.stderr.write('Host key verification failed.\\n')
    sys.exit(255)
rc = subprocess.run([GIT, 'upload-pack', ORIGIN]).returncode
sys.exit(rc)
"""
# OpenSSH's ssh-keyscan prints a nondefault port as "[host]:port" (the known_hosts key).
_KEYSCAN = """#!/bin/sh
port=22
if [ "$1" = "-p" ]; then port="$2"; shift 2; fi
if [ "$port" = "22" ]; then key="$1"; else key="[$1]:$port"; fi
echo "$key ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIFakeLifecycleHostKeyForKnownHostsOnly0000"
"""


@pytest.mark.parametrize("declared", ["argument", "manifest"], ids=["validation", "download"])
def test_strict_ssh_host_key_on_nondefault_port_prints_keyscan_with_port_and_converges(
    failure_world: _FailureWorld, declared: str
) -> None:
    """A strict ssh://git@gitlab.com:2222 dependency whose host key is unknown prints
    'ssh-keyscan -p 2222 gitlab.com' (known_hosts keys that endpoint as
    [gitlab.com]:2222). Running the printed command verbatim and appending its
    output to known_hosts lets the same install converge over SSH on port 2222."""
    w = failure_world
    home = Path(w.refusing["HOME"])
    git = shutil.which("git")
    assert git is not None
    log = w.isolated.root / f"ssh_port_{declared}.jsonl"
    helper = w.isolated.root / f"ssh_port_{declared}.py"
    origin = w.origin
    helper.write_text(
        f"LOG = {str(log)!r}\nHOME = {str(home)!r}\nGIT = {git!r}\nORIGIN = {str(origin)!r}\n"
        + _KNOWN_HOSTS_SSH,
        encoding="ascii",
    )
    bin_dir = w.isolated.root / "keyscan-bin"
    bin_dir.mkdir(exist_ok=True)
    keyscan = bin_dir / "ssh-keyscan"
    keyscan.write_text(_KEYSCAN, encoding="ascii")
    keyscan.chmod(0o755)
    env = {
        **w.refusing,
        "GIT_SSH_COMMAND": _ssh_command(helper),
        "PATH": f"{bin_dir}{os.pathsep}{w.refusing['PATH']}",
    }
    spec = "ssh://git@gitlab.com:2222/acme/tools.git"
    project = _project(
        w.isolated, f"port-hk-{declared}", [spec] if declared == "manifest" else None
    )
    argv = ("install",) if declared == "manifest" else ("install", spec)

    refused = w.run(argv, project, env, f"port-hk-{declared}")

    output = refused.stdout + refused.stderr
    assert refused.returncode == 1, output
    assert (
        "SSH connection for gitlab.com failed: the host key for gitlab.com is not trusted; "
        "verify it and add it to ~/.ssh/known_hosts (for example with 'ssh-keyscan -p 2222 "
        "gitlab.com', checked against the provider's published fingerprints)"
    ) in output, output
    assert "ssh-add" not in output, output
    printed = re.findall(r"'(ssh-keyscan [^']+)'", output)
    assert printed == ["ssh-keyscan -p 2222 gitlab.com"] * len(printed) and printed, output
    scanned = subprocess.run(
        shlex.split(printed[0]), env=env, capture_output=True, text=True, check=True
    )
    known = home / ".ssh" / "known_hosts"
    known.parent.mkdir(parents=True, exist_ok=True)
    with known.open("a", encoding="ascii") as stream:
        stream.write(scanned.stdout)

    converged = w.run(argv, project, env, f"port-hk-{declared}-ok")

    output = converged.stdout + converged.stderr
    assert converged.returncode == 0, output
    events = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert {(e["target"], e["port"]) for e in events} == {("git@gitlab.com", "2222")}, events
    assert not any(t.rsplit(":", 1)[0] == "gitlab.com" for t in _proxy_targets()), _proxy_targets()


def test_strict_ssh_empty_repository_is_a_validation_miss_as_on_main(
    failure_world: _FailureWorld, tmp_path: Path
) -> None:
    """--ssh on an empty GitHub repository: SSH works but ls-remote --exit-code finds
    no branch (exit 2). That is a validation miss as on main, never an SSH connection
    failure, and the other command-line package is still validated and installed."""
    w = failure_world
    git = shutil.which("git")
    assert git is not None
    empty = tmp_path / "empty.git"
    subprocess.run([git, "init", "-q", "--bare", str(empty)], env=w.refusing, check=True)
    helper = w.isolated.root / "ssh_empty.py"
    helper.write_text(
        "import subprocess, sys\n"
        "args = sys.argv[1:]\n"
        "if '-G' in args:\n    sys.exit(0)\n"
        f"origin = {str(empty)!r} if 'empty' in args[-1] else {str(w.origin)!r}\n"
        f"sys.exit(subprocess.run([{git!r}, 'upload-pack', origin]).returncode)\n",
        encoding="ascii",
    )
    env = {**w.refusing, "GIT_SSH_COMMAND": _ssh_command(helper)}
    project = _project(w.isolated, "empty-repo")

    result = w.run(
        ("install", "--ssh", "github.com/acme/empty", "github.com/acme/tools"),
        project,
        env,
        "empty-repo",
    )

    output = result.stdout + result.stderr
    assert "SSH connection for" not in output, output
    assert "no https request was made" not in output.lower(), output
    assert "acme/empty" in result.stderr, output
    locked = load_yaml(project / "apm.lock.yaml")["dependencies"]
    assert [row["repo_url"] for row in locked] == ["acme/tools"], locked


@pytest.mark.parametrize("declared", ["argument", "manifest"], ids=["validation", "download"])
def test_generic_host_strict_ssh_non_key_failure_keeps_mains_message(
    failure_world: _FailureWorld, declared: str
) -> None:
    """Control (record v3, G5): a strict SSH failure that is not a key failure on a
    Git host other than GitHub, GitLab or Azure DevOps keeps main's message, its
    host:port line included; only the key remedy extends to every host."""
    w = failure_world
    spec = "ssh://git@bitbucket.example.com:7999/project/repo.git"
    env = _failing_env(w, f"generic-{declared}", "Host key verification failed.")
    project = _project(
        w.isolated, f"generic-hk-{declared}", [spec] if declared == "manifest" else None
    )
    argv = ("install",) if declared == "manifest" else ("install", spec)

    result = w.run(argv, project, env, f"generic-hk-{declared}")

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "SSH connection for" not in output, output
    assert "no https request was made" not in output.lower(), output
    assert "ssh-keyscan" not in output, output
    if declared == "manifest":
        assert (
            "For private repositories on bitbucket.example.com:7999, configure SSH keys or "
            "a git credential helper. APM delegates authentication to git for "
            "non-GitHub/ADO hosts. Last error:"
        ) in result.stderr, output


def test_ado_services_shorthand_port_under_ssh_scans_the_default_ssh_port(
    failure_world: _FailureWorld,
) -> None:
    """``dev.azure.com:8443/...`` under --ssh connects to ssh.dev.azure.com on the
    default SSH port, so the host-key step scans ssh.dev.azure.com without -p."""
    w = failure_world
    env = _failing_env(w, "ado-port-hk", "Host key verification failed.")
    project = _project(w.isolated, "ado-port-hk")
    spec = f"dev.azure.com:8443/{_ORG}/{_PROJ}/_git/{_REPO}"

    result = w.run(("install", "--ssh", spec), project, env, "ado-port-hk")

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert _HOST_KEY_HEADLINE in output, output
    assert "ssh-keyscan -p" not in output, output
    assert w.ssh_targets() == {"git@ssh.dev.azure.com"}, output


def test_a_type_gitlab_self_managed_host_key_failure_names_its_cause(
    failure_world: _FailureWorld,
) -> None:
    """A self-managed GitLab declared with type: gitlab (no host-wide setting) gets the
    host-key cause and step on a strict SSH failure, not the generic host advice."""
    w = failure_world
    env = _failing_env(w, "type-gitlab-hk", "Host key verification failed.")
    deps = [{"git": "ssh://git@git.corp.example/acme/tools.git", "type": "gitlab"}]
    project = _project(w.isolated, "type-gitlab-hk", deps)

    result = w.run(("install",), project, env, "type-gitlab-hk")

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert _host_key_headline("git.corp.example") in output, output
    assert "For private repositories on" not in output, output
    assert "ssh-add" not in output, output


_CHANGED_KEY_SSH = """import json, subprocess, sys
from pathlib import Path
args = sys.argv[1:]
if '-G' in args:
    sys.exit(0)
port = args[args.index('-p') + 1] if '-p' in args else '22'
target, remote_cmd = args[-2], args[-1]
host = target.split('@')[-1]
with Path(LOG).open('a', encoding='utf-8') as stream:
    stream.write(json.dumps({'target': target, 'cmd': remote_cmd, 'port': port}) + '\\\\n')
name = host if port == '22' else f'[{host}]:{port}'
known = Path(HOME) / '.ssh' / 'known_hosts'
keys = [line.split(' ')[2] for line in (known.read_text(encoding='ascii').splitlines() if known.exists() else []) if line.split(' ', 1)[0] == name]
if keys and SERVER_KEY not in keys:
    sys.stderr.write('@@@ WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED! @@@\\\\nHost key verification failed.\\\\n')
    sys.exit(255)
if not keys:
    sys.stderr.write('Host key verification failed.\\\\n')
    sys.exit(255)
sys.exit(subprocess.run([GIT, 'upload-pack', ORIGIN]).returncode)
"""
_SERVER_KEY = "AAAAC3NzaC1lZDI1NTE5AAAAIFakeLifecycleHostKeyForKnownHostsOnly0000"
# ssh-keygen -R NAME against $HOME/.ssh/known_hosts only (never the user's real file).
_KEYGEN = """#!/usr/bin/env python3
import os, sys
from pathlib import Path
args = sys.argv[1:]
assert args[0] == '-R' and len(args) == 2, args
known = Path(os.environ['HOME']) / '.ssh' / 'known_hosts'
lines = known.read_text(encoding='ascii').splitlines(True) if known.exists() else []
known.write_text(''.join(l for l in lines if l.split(' ', 1)[0] != args[1]), encoding='ascii')
"""


@pytest.mark.parametrize("declared", ["argument", "manifest"], ids=["validation", "download"])
def test_a_changed_host_key_on_a_nondefault_port_prints_replace_steps_that_converge(
    failure_world: _FailureWorld, declared: str
) -> None:
    """A changed host key on ssh://git@gitlab.com:2222 prints the verify-then-replace
    steps for [gitlab.com]:2222. Run as printed (the old entry removed, the new key
    scanned and appended), the same install converges over SSH on port 2222."""
    w = failure_world
    home = Path(w.refusing["HOME"])
    known = home / ".ssh" / "known_hosts"
    known.parent.mkdir(parents=True, exist_ok=True)
    known.write_text("[gitlab.com]:2222 ssh-ed25519 OLDKEYsuperseded\n", encoding="ascii")
    git = shutil.which("git")
    assert git is not None
    log = w.isolated.root / f"ssh_changed_{declared}.jsonl"
    helper = w.isolated.root / f"ssh_changed_{declared}.py"
    helper.write_text(
        f"LOG = {str(log)!r}\nHOME = {str(home)!r}\nGIT = {git!r}\nORIGIN = {str(w.origin)!r}\n"
        f"SERVER_KEY = {_SERVER_KEY!r}\n" + _CHANGED_KEY_SSH,
        encoding="ascii",
    )
    bin_dir = w.isolated.root / f"changed-bin-{declared}"
    bin_dir.mkdir()
    for name, text in (("ssh-keyscan", _KEYSCAN), ("ssh-keygen", _KEYGEN)):
        (bin_dir / name).write_text(text, encoding="ascii")
        (bin_dir / name).chmod(0o755)
    env = {
        **w.refusing,
        "GIT_SSH_COMMAND": _ssh_command(helper),
        "PATH": f"{bin_dir}{os.pathsep}{w.refusing['PATH']}",
    }
    spec = "ssh://git@gitlab.com:2222/acme/tools.git"
    project = _project(
        w.isolated, f"changed-hk-{declared}", [spec] if declared == "manifest" else None
    )
    argv = ("install",) if declared == "manifest" else ("install", spec)

    refused = w.run(argv, project, env, f"changed-hk-{declared}")

    output = refused.stdout + refused.stderr
    assert refused.returncode == 1, output
    assert "the host key for gitlab.com changed; verify the new key" in output, output
    steps = re.findall(r"'(ssh-keygen -R [^']+)', then '(ssh-keyscan [^']+)'", output)
    assert steps and set(steps) == {
        ('ssh-keygen -R "[gitlab.com]:2222"', "ssh-keyscan -p 2222 gitlab.com")
    }, output
    remove, scan = steps[0]
    subprocess.run(shlex.split(remove), env=env, check=True)
    scanned = subprocess.run(shlex.split(scan), env=env, capture_output=True, text=True, check=True)
    with known.open("a", encoding="ascii") as stream:
        stream.write(scanned.stdout)
    assert "OLDKEY" not in known.read_text(encoding="ascii")

    converged = w.run(argv, project, env, f"changed-hk-{declared}-ok")

    assert converged.returncode == 0, converged.stdout + converged.stderr


def test_an_insteadof_rewrite_to_another_ssh_port_scans_that_port(
    failure_world: _FailureWorld,
) -> None:
    """A same-host insteadOf rewrite sends --ssh gitlab.com/acme/tools to port 2222: the
    host-key step names that port, and running it as printed converges (#7448)."""
    w = failure_world
    home = Path(w.refusing["HOME"])
    git = shutil.which("git")
    assert git is not None
    subprocess.run(
        [
            git,
            "config",
            "--file",
            w.refusing["GIT_CONFIG_GLOBAL"],
            "url.ssh://git@gitlab.com:2222/.insteadOf",
            "git@gitlab.com:",
        ],
        env=w.refusing,
        check=True,
    )
    log = w.isolated.root / "ssh_rewrite.jsonl"
    helper = w.isolated.root / "ssh_rewrite.py"
    helper.write_text(
        f"LOG = {str(log)!r}\nHOME = {str(home)!r}\nGIT = {git!r}\nORIGIN = {str(w.origin)!r}\n"
        + _KNOWN_HOSTS_SSH,
        encoding="ascii",
    )
    bin_dir = w.isolated.root / "rewrite-bin"
    bin_dir.mkdir()
    (bin_dir / "ssh-keyscan").write_text(_KEYSCAN, encoding="ascii")
    (bin_dir / "ssh-keyscan").chmod(0o755)
    env = {
        **w.refusing,
        "GIT_SSH_COMMAND": _ssh_command(helper),
        "PATH": f"{bin_dir}{os.pathsep}{w.refusing['PATH']}",
    }
    project = _project(w.isolated, "rewrite-port", ["gitlab.com/acme/tools"])

    refused = w.run(("install", "--ssh"), project, env, "rewrite-port")

    output = refused.stdout + refused.stderr
    assert refused.returncode == 1, output
    printed = re.findall(r"'(ssh-keyscan [^']+)'", output)
    assert printed and set(printed) == {"ssh-keyscan -p 2222 gitlab.com"}, output
    scanned = subprocess.run(
        shlex.split(printed[0]), env=env, capture_output=True, text=True, check=True
    )
    known = home / ".ssh" / "known_hosts"
    known.parent.mkdir(parents=True, exist_ok=True)
    with known.open("a", encoding="ascii") as stream:
        stream.write(scanned.stdout)

    converged = w.run(("install", "--ssh"), project, env, "rewrite-port-ok")

    assert converged.returncode == 0, converged.stdout + converged.stderr


_PORT_ROUTED_SSH = """import json, subprocess, sys
from pathlib import Path
args = sys.argv[1:]
if '-G' in args:
    sys.exit(0)
port = args[args.index('-p') + 1] if '-p' in args else '22'
target, remote_cmd = args[-2], args[-1]
with Path(LOG).open('a', encoding='utf-8') as stream:
    stream.write(json.dumps({'target': target, 'cmd': remote_cmd, 'port': port}) + '\\n')
if port != '2222':
    sys.stderr.write('ssh: connect to host gitlab.com port ' + port + ': Connection refused\\n')
    sys.exit(255)
sys.exit(subprocess.run([GIT, 'upload-pack', ORIGIN]).returncode)
"""


def test_strict_ssh_shorthand_resolves_past_a_refused_candidate(
    failure_world: _FailureWorld,
) -> None:
    """A path-specific insteadOf sends the deeper GitLab candidate acme/tools/skills to
    port 2222 while acme/tools (port 22) is refused: under a strict SSH probe the
    resolver keeps probing, as main did, and accepts the reachable candidate (#7448).
    APM_GIT_PROTOCOL=ssh makes the shorthand probe strict. The download of a resolved
    deep shorthand is outside this promise (main fetches it over HTTPS even with --ssh)."""
    w = failure_world
    git = shutil.which("git")
    assert git is not None
    work = w.isolated.root / "skills-work"
    subprocess.run([git, "clone", "-q", str(w.origin), str(work)], env=w.refusing, check=True)
    subprocess.run(
        [git, "-C", str(work), "mv", f"skills/{_SKILL_NAME}", _SKILL_NAME],
        env=w.refusing,
        check=True,
    )
    subprocess.run(
        [
            git,
            "-C",
            str(work),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.com",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            "skill at the root",
        ],
        env=w.refusing,
        check=True,
    )
    origin = w.isolated.root / "skills.git"
    subprocess.run(
        [git, "clone", "-q", "--bare", str(work), str(origin)], env=w.refusing, check=True
    )
    for source in (
        "ssh://git@gitlab.com/acme/tools/skills.git",
        "git@gitlab.com:acme/tools/skills.git",
    ):
        subprocess.run(
            [
                git,
                "config",
                "--file",
                w.refusing["GIT_CONFIG_GLOBAL"],
                "--add",
                "url.ssh://git@gitlab.com:2222/acme/tools/skills.git.insteadOf",
                source,
            ],
            env=w.refusing,
            check=True,
        )
    log = w.isolated.root / "ssh_port_routed.jsonl"
    helper = w.isolated.root / "ssh_port_routed.py"
    helper.write_text(
        f"LOG = {str(log)!r}\nGIT = {git!r}\nORIGIN = {str(origin)!r}\n" + _PORT_ROUTED_SSH,
        encoding="ascii",
    )
    env = {**w.refusing, "GIT_SSH_COMMAND": _ssh_command(helper), "APM_GIT_PROTOCOL": "ssh"}
    project = _project(w.isolated, "shorthand-port-routed")
    spec = f"gitlab.com/acme/tools/skills/{_SKILL_NAME}"

    result = w.run(("install", "--ssh", spec), project, env, "shorthand-port-routed")

    output = result.stdout + result.stderr
    assert f"[+] {spec}" in output, output
    assert "SSH connection for" not in output, output
    events = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert [(e["port"], e["cmd"]) for e in events[:2]] == [
        ("22", "git-upload-pack 'acme/tools.git'"),
        ("2222", "git-upload-pack '/acme/tools/skills.git'"),
    ], events
