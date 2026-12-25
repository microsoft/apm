"""Real-binary lifecycle contract: a single-file dependency under an SSH preference (#7435).

A virtual-file dependency (one file from a GitHub or Azure DevOps repository) is
downloaded through the host's HTTPS file API even when SSH is selected
(``--ssh``, ``APM_GIT_PROTOCOL=ssh`` or ``prefer-ssh``). When that request
fails, the refusal names the HTTPS file fetch and prints the route that works
over SSH: declare the repository as a package. That printed command is run
verbatim. Without an SSH preference the refusal is unchanged (control).

Every install runs with org policy enforced (a block-mode ``--policy`` file).
HTTPS goes through a fail-closed recording proxy; SSH goes through a shim that
serves the seeded repository.
"""

from __future__ import annotations

import http.server
import json
import os
import re
import shlex
import shutil
import socketserver
import sys
import threading
from pathlib import Path
from typing import ClassVar

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.lifecycle_state import LifecycleStateSnapshot
from tests.utils.local_git_repository import LocalGitRepositoryFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-LAW-outcome.transport_parity", "P-INV-I7"),
]

_PROMPT = "---\ndescription: review\n---\n\nReview the change.\n"
_POLICY = (
    "name: org\nversion: '1.0'\nenforcement: block\n"
    "dependencies:\n  deny:\n    - contoso/forbidden\n"
)
_HTTPS_FILE_API = "HTTPS file API"
_PRINTED_COMMAND = re.compile(r"as a package: (apm install .+)$", re.MULTILINE)
# Seeded credentials: their values must never reach command output.
_SECRETS = {
    "GITHUB_APM_PAT": "ghp_" + "LifecycleVirtualFileSecret".ljust(36, "0"),
    "ADO_APM_PAT": "LifecycleVirtualFileAdoSecret".ljust(52, "0"),
}


class _RecordingProxyHandler(http.server.BaseHTTPRequestHandler):
    """Loopback proxy that records HTTPS CONNECT targets and refuses them."""

    recorded: ClassVar[list[str]] = []
    lock: ClassVar[threading.Lock] = threading.Lock()

    def do_CONNECT(self) -> None:
        with self.lock:
            self.recorded.append(self.path)
        self.send_error(502, "Recorded proxy refusal")

    def log_message(self, format: str, *args: object) -> None:
        return


class _ThreadingProxyServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


def _write_ssh_shim(helper: Path, *, log: Path, origin: Path, git: str) -> None:
    """An ``ssh`` that logs its target and serves *origin* for any repository."""
    helper.write_text(
        "import json, subprocess, sys\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        "if '-G' in args:\n"
        "    sys.exit(0)\n"
        f"with Path({str(log)!r}).open('a', encoding='utf-8') as stream:\n"
        "    stream.write(json.dumps({'target': args[-2]}) + '\\n')\n"
        f"sys.exit(subprocess.run([{git!r}, 'upload-pack', {str(origin)!r}]).returncode)\n",
        encoding="ascii",
    )


class _World:
    def __init__(self, tmp_path: Path, apm_binary_path: Path) -> None:
        self.isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
        env = self.isolated.subprocess_env()
        repos = LocalGitRepositoryFactory(self.isolated.repository_root, env=env)
        repository = repos.create("tools")
        tree = repository.worktree
        (tree / "apm.yml").write_text("name: tools\nversion: 1.0.0\n", encoding="ascii")
        for prompt in (
            tree / ".apm" / "prompts" / "review.prompt.md",
            tree / "prompts" / "review.prompt.md",
        ):
            prompt.parent.mkdir(parents=True, exist_ok=True)
            prompt.write_text(_PROMPT, encoding="ascii")
        repos.commit(repository, message="Seed virtual-file fixture")
        git = shutil.which("git")
        assert git is not None
        self.ssh_log = self.isolated.root / "ssh.jsonl"
        helper = self.isolated.root / "ssh_shim.py"
        _write_ssh_shim(helper, log=self.ssh_log, origin=repository.origin, git=git)
        az = self.isolated.root / "az-shim"
        az.mkdir()
        (az / "az").write_text("#!/bin/sh\nexit 1\n", encoding="ascii")
        (az / "az").chmod(0o755)
        self.policy = self.isolated.root / "org-policy.yml"
        self.policy.write_text(_POLICY, encoding="ascii")
        _RecordingProxyHandler.recorded = []
        self.server = _ThreadingProxyServer(("127.0.0.1", 0), _RecordingProxyHandler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        proxy = f"http://127.0.0.1:{self.server.server_address[1]}"
        env.update(
            PATH=f"{az}{os.pathsep}{env['PATH']}",
            GIT_SSH_COMMAND=f'"{Path(sys.executable).as_posix()}" "{helper.as_posix()}"',
            GIT_SSH_VARIANT="ssh",
            GIT_ALLOW_PROTOCOL="file:https:ssh",
            HTTPS_PROXY=proxy,
            https_proxy=proxy,
            APM_TEST_LOOPBACK_PORTS=str(self.server.server_address[1]),
            APM_NO_CACHE="1",
            APM_PROGRESS="never",
            APM_DISABLE_UPDATE_CHECK="1",
            **_SECRETS,
        )
        self.env = env
        self.runner = ApmLifecycleRunner((str(apm_binary_path),))

    def project(self, name: str) -> Path:
        project = self.isolated.work_root / name
        project.mkdir()
        (project / ".github").mkdir()
        dump_yaml({"name": name, "version": "1.0.0", "targets": ["copilot"]}, project / "apm.yml")
        return project

    def run(self, argv: tuple[str, ...], project: Path, env: dict[str, str], scenario: str):
        _RecordingProxyHandler.recorded.clear()
        self.ssh_log.unlink(missing_ok=True)
        return self.runner.run(argv, cwd=project, env=env, scenario_id=scenario)

    def ssh_targets(self) -> set[str]:
        if not self.ssh_log.exists():
            return set()
        lines = self.ssh_log.read_text(encoding="utf-8").splitlines()
        return {json.loads(line)["target"] for line in lines if line.strip()}

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def world(tmp_path: Path, apm_binary_path: Path):
    w = _World(tmp_path, apm_binary_path)
    try:
        yield w
    finally:
        w.close()


def _connects_to(host: str) -> bool:
    return any(t.rsplit(":", 1)[0] == host for t in _RecordingProxyHandler.recorded)


@pytest.mark.parametrize(
    ("spec", "host", "selector", "repository", "ssh_target"),
    [
        (
            "github.com/acme/tools/prompts/review.prompt.md#main",
            "github.com",
            "flag",
            "github.com/acme/tools#main",
            "git@github.com",
        ),
        (
            "github.com/acme/tools/prompts/review.prompt.md",
            "github.com",
            "env",
            "github.com/acme/tools",
            "git@github.com",
        ),
        (
            "dev.azure.com/acmeorg/proj/_git/tools/prompts/review.prompt.md",
            "dev.azure.com",
            "flag",
            "dev.azure.com/acmeorg/proj/tools",
            "git@ssh.dev.azure.com",
        ),
        (
            "dev.azure.com/acmeorg/proj/_git/tools/prompts/review.prompt.md",
            "dev.azure.com",
            "env",
            "dev.azure.com/acmeorg/proj/tools",
            "git@ssh.dev.azure.com",
        ),
        (
            "ssh.dev.azure.com/acmeorg/proj/_git/tools/prompts/review.prompt.md",
            "ssh.dev.azure.com",
            "flag",
            "ssh.dev.azure.com/acmeorg/proj/tools",
            "git@ssh.dev.azure.com",
        ),
    ],
    ids=["github-ssh-flag-ref", "github-env", "ado-ssh-flag", "ado-env", "ado-ssh-host"],
)
def test_ssh_virtual_file_failure_names_the_https_file_api_and_its_route(
    world: _World,
    spec: str,
    host: str,
    selector: str,
    repository: str,
    ssh_target: str,
) -> None:
    """Under an SSH preference a single-file dependency whose HTTPS file fetch fails
    is refused naming that fetch and the SSH route; nothing changes on disk. The
    printed route is run verbatim: it installs the repository over SSH."""
    project = world.project(f"{selector}-{host.split('.')[0]}")
    env = dict(world.env)
    argv: tuple[str, ...] = ("install", "--policy", str(world.policy), spec)
    if selector == "flag":
        argv = ("install", "--ssh", "--policy", str(world.policy), spec)
    else:
        env["APM_GIT_PROTOCOL"] = "ssh"
    before = LifecycleStateSnapshot.capture(project, targets=("copilot",))

    refused = world.run(argv, project, env, f"vfile-{selector}-{host}")

    output = refused.stdout + refused.stderr
    assert refused.returncode == 1, output
    assert f"[x] {spec} -- " in refused.stderr, output
    assert _HTTPS_FILE_API in refused.stderr, output
    assert f"package: apm install --ssh {shlex.quote(repository)}" in refused.stderr, output
    # The probe's own cause comes first, then the HTTPS file API sentence (QL (a)).
    cause = refused.stderr.find("not accessible or doesn't exist")
    assert 0 <= cause < refused.stderr.index(_HTTPS_FILE_API), output
    assert output.isascii(), output
    assert not [name for name, value in _SECRETS.items() if value in output], output
    assert LifecycleStateSnapshot.capture(project, targets=("copilot",)) == before

    printed = _PRINTED_COMMAND.findall(refused.stderr)
    assert printed == [f"apm install --ssh {shlex.quote(repository)}"], output
    hinted = world.run(tuple(shlex.split(printed[0]))[1:], project, env, f"vfile-route-{host}")
    output = hinted.stdout + hinted.stderr
    assert hinted.returncode == 0, output
    assert not [name for name, value in _SECRETS.items() if value in output], output
    assert world.ssh_targets() == {ssh_target}, output
    assert not _connects_to(host), _RecordingProxyHandler.recorded
    locked = load_yaml(project / "apm.lock.yaml")["dependencies"]
    assert [row["repo_url"] for row in locked] == [repository.split("/", 1)[1].split("#")[0]]
    assert (project / ".github" / "prompts" / "review.prompt.md").is_file(), output


def test_virtual_file_without_ssh_preference_keeps_its_refusal(world: _World) -> None:
    """Control, as on main: without an SSH preference the HTTPS refusal of a
    single-file dependency is unchanged."""
    spec = "github.com/acme/tools/prompts/review.prompt.md"
    project = world.project("default")

    refused = world.run(
        ("install", "--policy", str(world.policy), spec), project, world.env, "vfile-default"
    )

    output = refused.stdout + refused.stderr
    assert refused.returncode == 1, output
    assert _HTTPS_FILE_API not in output, output
    assert "--ssh" not in refused.stderr, output
    assert world.ssh_targets() == set(), output


def test_full_package_with_ssh_flag_installs_over_ssh_as_on_main(world: _World) -> None:
    """Control, as on main: the repository declared as a package with --ssh installs
    over SSH, sends nothing to github.com over HTTPS and prints no file-API note."""
    project = world.project("package")

    result = world.run(
        ("install", "--ssh", "--policy", str(world.policy), "github.com/acme/tools"),
        project,
        world.env,
        "package-ssh",
    )

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert world.ssh_targets() == {"git@github.com"}, output
    assert not _connects_to("github.com"), _RecordingProxyHandler.recorded
    assert _HTTPS_FILE_API not in output, output
    assert not [name for name, value in _SECRETS.items() if value in output], output
    assert (project / ".github" / "prompts" / "review.prompt.md").is_file(), output


def test_ado_route_with_a_space_in_the_project_is_shell_safe_and_keeps_the_ref(
    world: _World,
) -> None:
    """The printed route quotes an Azure DevOps project name with a space and keeps the
    ref; run verbatim, the shell passes it as one argument naming the same repository
    at the same ref (#7435). Installing it over SSH converges once Azure DevOps Services
    validation runs over SSH (#7430), on the composed train."""
    spec = "dev.azure.com/acmeorg/My Project/_git/tools/prompts/review.prompt.md#main"
    route = "apm install --ssh 'dev.azure.com/acmeorg/My Project/tools#main'"
    project = world.project("ado-space")

    refused = world.run(("install", "--ssh", spec), project, world.env, "ado-space")

    assert refused.returncode == 1, refused.stdout + refused.stderr
    assert _PRINTED_COMMAND.findall(refused.stderr) == [route], refused.stderr
    argv = tuple(shlex.split(route))[1:]
    assert argv == ("install", "--ssh", "dev.azure.com/acmeorg/My Project/tools#main")
    hinted = world.run(argv, project, world.env, "ado-space-route")
    output = hinted.stdout + hinted.stderr
    assert "dev.azure.com/acmeorg/My Project/tools#main" in output, output
    assert "Usage:" not in output, output


def test_ssh_inaccessible_repository_names_the_probe_cause_and_no_route(world: _World) -> None:
    """A pinned single file under --ssh whose repository SSH also refuses: the one SSH
    listing of the refusal path fails, so the refusal names the probe's own cause and
    prints no SSH route, which could not converge (QL (a), (ii))."""
    project = world.project("ssh-refused")
    refuse = world.isolated.root / "ssh_refuse.py"
    refuse.write_text(
        "import sys\n"
        "if '-G' in sys.argv:\n    sys.exit(0)\n"
        "sys.stderr.write('git@github.com: Permission denied (publickey).\\n')\n"
        "sys.exit(255)\n",
        encoding="ascii",
    )
    env = {
        **world.env,
        "GIT_SSH_COMMAND": f'"{Path(sys.executable).as_posix()}" "{refuse.as_posix()}"',
    }
    spec = "github.com/acme/tools/prompts/review.prompt.md#main"
    before = LifecycleStateSnapshot.capture(project, targets=("copilot",))

    refused = world.run(
        ("install", "--ssh", "--policy", str(world.policy), spec), project, env, "vfile-ssh-refused"
    )

    output = refused.stdout + refused.stderr
    assert refused.returncode == 1, output
    assert f"[x] {spec} -- " in refused.stderr, output
    assert _HTTPS_FILE_API not in output, output
    assert "declare its repository as a package" not in output, output
    assert _PRINTED_COMMAND.findall(output) == [], output
    assert LifecycleStateSnapshot.capture(project, targets=("copilot",)) == before


def test_wrong_file_path_in_a_repository_reached_over_ssh_names_the_cause_then_the_route(
    world: _World,
) -> None:
    """A wrong file path under --ssh in a repository SSH reaches (QL (a), (b)): the probe's
    cause comes first, then the hedged sentence (a wrong path, or a repository its HTTPS
    API does not serve) and the route. Run verbatim, the route installs the repository;
    no output claims the missing file exists."""
    project = world.project("wrong-path")
    spec = "github.com/acme/tools/prompts/missing.prompt.md#main"
    before = LifecycleStateSnapshot.capture(project, targets=("copilot",))

    refused = world.run(
        ("install", "--ssh", "--policy", str(world.policy), spec), project, world.env, "wrong-path"
    )

    output = refused.stdout + refused.stderr
    assert refused.returncode == 1, output
    cause = refused.stderr.find("not accessible or doesn't exist")
    hedge = refused.stderr.find("(a wrong path, or a repository its HTTPS API does not serve)")
    assert 0 <= cause < hedge, output
    route = shlex.quote("github.com/acme/tools#main")
    assert _PRINTED_COMMAND.findall(refused.stderr) == [f"apm install --ssh {route}"], output
    assert "[+]" not in output, output
    assert LifecycleStateSnapshot.capture(project, targets=("copilot",)) == before

    hinted = world.run(
        tuple(shlex.split(_PRINTED_COMMAND.findall(refused.stderr)[0]))[1:],
        project,
        world.env,
        "wrong-path-route",
    )

    output = hinted.stdout + hinted.stderr
    assert hinted.returncode == 0, output
    assert "missing.prompt.md" not in output, output
    assert world.ssh_targets() == {"git@github.com"}, output
    locked = load_yaml(project / "apm.lock.yaml")["dependencies"]
    assert [row["repo_url"] for row in locked] == ["acme/tools"], locked
    assert not list(project.rglob("missing.prompt.md")), output
