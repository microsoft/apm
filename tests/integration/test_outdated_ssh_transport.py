"""Real-binary contract: ``apm outdated`` queries SSH-declared deps over SSH (#5954).

Self-hosted forges often serve git-over-SSH on a dedicated host that does not
listen on 443. A dependency declared with an SSH URL on such a host must be
checked over SSH, as ``apm install`` fetches it, never over HTTPS against the
SSH host. A logging SSH shim serves the origins, and a proxy logs (and
refuses) every HTTPS ``CONNECT``, so any HTTPS attempt is visible.
"""

from __future__ import annotations

import json
import shlex
import shutil
import socket
import sys
import threading
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_git_repository import LocalGitRepository, LocalGitRepositoryFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-OWN-git-transport-selection", "P-OWN-credential-origin-scope"),
]

_SSH_HOST = "ssh.gitlab.test"
_TOKENS = {
    "GITHUB_APM_PAT": "ghp_SENTINEL5954apmpat",
    "GITHUB_TOKEN": "ghp_SENTINEL5954token",
    "GITLAB_TOKEN": "glpat-SENTINEL5954",
    "ADO_APM_PAT": "adoSENTINEL5954",
}
_SCP = "git@ssh.gitlab.test:mygroup/{name}.git"
_URL = "ssh://git@ssh.gitlab.test/mygroup/{name}.git"


class _ConnectLog:
    """A proxy that records the request line of every connection and closes it."""

    def __init__(self) -> None:
        self.lines: list[str] = []
        self._server = socket.create_server(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{self._server.getsockname()[1]}"
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        while True:
            try:
                connection, _ = self._server.accept()
            except OSError:
                return
            with connection:
                connection.settimeout(5)
                try:
                    data = connection.recv(4096)
                except OSError:
                    data = b""
                self.lines.append(data.split(b"\r\n", 1)[0].decode("ascii", "replace"))

    def close(self) -> None:
        self._server.close()


def _write_ssh_shim(helper: Path, *, log: Path, origins: dict[str, Path], git: str) -> None:
    """Write an ``ssh`` stand-in that logs each connection and serves *origins*."""
    served = {f"mygroup/{name}.git": str(origin) for name, origin in origins.items()}
    helper.write_text(
        "import json, os, shlex, sys\n"
        "from pathlib import Path\n"
        "from urllib.parse import urlparse\n"
        "args = sys.argv[1:]\n"
        "if '-G' in args:\n"
        "    sys.exit(0)\n"
        "host = urlparse('ssh://' + args[-2])\n"
        "command = shlex.split(args[-1])\n"
        f"origin = {served!r}[command[1].lstrip('/')]\n"
        f"with Path({str(log)!r}).open('a', encoding='utf-8') as stream:\n"
        "    stream.write(json.dumps({'host': host.hostname, 'user': host.username}) + '\\n')\n"
        f"os.execv({git!r}, [{git!r}, command[0].removeprefix('git-'), origin])\n",
        encoding="ascii",
    )


def _ssh_events(log: Path) -> list[dict[str, str]]:
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def _release(
    repositories: LocalGitRepositoryFactory,
    repository: LocalGitRepository,
    manifest: dict,
) -> None:
    """Publish *manifest* as v1.0.0, then an unchanged-manifest v1.1.0."""
    skill = repository.worktree / ".apm" / "skills" / manifest["name"] / "SKILL.md"
    skill.parent.mkdir(parents=True)
    for tag in ("v1.0.0", "v1.1.0"):
        skill.write_text(
            f"---\nname: {manifest['name']}\ndescription: {tag}\n---\n{tag}\n", encoding="ascii"
        )
        dump_yaml({**manifest, "version": tag[1:]}, repository.worktree / "apm.yml")
        repositories.tag(repository, tag, repositories.commit(repository, message=tag))


def _row(stdout: str, name: str) -> list[str]:
    for line in stdout.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if cells and cells[0] == f"{_SSH_HOST}/mygroup/{name}":
            return cells
    raise AssertionError(f"no outdated row for {name}:\n{stdout}")


@pytest.mark.parametrize(
    ("root_form", "child_form"),
    [pytest.param(_SCP, _URL, id="scp-root"), pytest.param(_URL, _SCP, id="ssh-url-root")],
)
def test_outdated_checks_ssh_declared_deps_on_a_dedicated_ssh_host_over_ssh(
    tmp_path: Path, apm_binary_path: Path, root_form: str, child_form: str
) -> None:
    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env={})
    environment = isolated.subprocess_env()
    repositories = LocalGitRepositoryFactory(isolated.repository_root, env=environment)
    child = repositories.create("child")
    _release(repositories, child, {"name": "child"})
    parent = repositories.create("parent")
    _release(
        repositories,
        parent,
        {"name": "parent", "dependencies": {"apm": [child_form.format(name="child") + "#v1.0.0"]}},
    )

    git = shutil.which("git")
    assert git is not None
    ssh_log = isolated.root / "ssh.jsonl"
    helper = isolated.root / "ssh_shim.py"
    _write_ssh_shim(
        helper, log=ssh_log, origins={"child": child.origin, "parent": parent.origin}, git=git
    )
    proxy = _ConnectLog()
    environment.update(
        _TOKENS,
        GIT_SSH_COMMAND=shlex.join([sys.executable, str(helper)]),
        GIT_SSH_VARIANT="ssh",
        # HTTPS stays allowed so a wrong-transport attempt reaches the proxy log.
        GIT_ALLOW_PROTOCOL="file:ssh:https",
        HTTPS_PROXY=proxy.url,
        https_proxy=proxy.url,
        NO_PROXY="",
        no_proxy="",
        APM_PROGRESS="never",
        APM_DISABLE_UPDATE_CHECK="1",
    )
    project = isolated.work_root / "consumer"
    project.mkdir()
    dump_yaml(
        {
            "name": "consumer",
            "version": "1.0.0",
            "targets": ["claude"],
            "dependencies": {"apm": [root_form.format(name="parent") + "#v1.0.0"], "mcp": []},
        },
        project / "apm.yml",
    )
    runner = ApmLifecycleRunner((str(apm_binary_path),))
    try:
        installed = runner.run(
            ("install",), scenario_id="outdated-ssh-install", cwd=project, env=environment
        )
        assert installed.returncode == 0, f"{installed.stdout}\n{installed.stderr}"
        install_events = len(_ssh_events(ssh_log))
        connects_before = len(proxy.lines)
        lock_before = (project / "apm.lock.yaml").read_bytes()

        checked = runner.run(
            ("outdated",), scenario_id="outdated-ssh-check", cwd=project, env=environment
        )
    finally:
        proxy.close()

    assert checked.returncode == 0, f"{checked.stdout}\n{checked.stderr}"
    assert proxy.lines[connects_before:] == []
    events = _ssh_events(ssh_log)[install_events:]
    assert events
    assert all(event == {"host": _SSH_HOST, "user": "git"} for event in events)
    for name in ("parent", "child"):
        assert _row(checked.stdout, name)[1:4] == ["v1.0.0", "v1.1.0", "outdated"]
    output = checked.stdout + checked.stderr
    assert [token for token in _TOKENS.values() if token in output] == []
    assert (project / "apm.lock.yaml").read_bytes() == lock_before


def test_outdated_follows_the_ssh_declaration_install_selected_in_a_diamond(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Root [z, a]: z declares the child over SSH, a over HTTPS. Install selects z's
    declaration, while the lock names the lowest-key parent, a, as resolved_by. Outdated
    must read every installed parent, so the child is checked over SSH (#5954 review)."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env={})
    environment = isolated.subprocess_env()
    repositories = LocalGitRepositoryFactory(isolated.repository_root, env=environment)
    child = repositories.create("child")
    _release(repositories, child, {"name": "child"})
    origins = {"child": child.origin}
    for name, child_url in (
        ("z", _URL.format(name="child")),
        ("a", f"https://{_SSH_HOST}/mygroup/child.git"),
    ):
        parent = repositories.create(name)
        _release(
            repositories,
            parent,
            {"name": name, "dependencies": {"apm": [child_url + "#v1.0.0"]}},
        )
        origins[name] = parent.origin

    git = shutil.which("git")
    assert git is not None
    ssh_log = isolated.root / "ssh.jsonl"
    helper = isolated.root / "ssh_shim.py"
    _write_ssh_shim(helper, log=ssh_log, origins=origins, git=git)
    proxy = _ConnectLog()
    environment.update(
        _TOKENS,
        GIT_SSH_COMMAND=shlex.join([sys.executable, str(helper)]),
        GIT_SSH_VARIANT="ssh",
        GIT_ALLOW_PROTOCOL="file:ssh:https",
        HTTPS_PROXY=proxy.url,
        https_proxy=proxy.url,
        NO_PROXY="",
        no_proxy="",
        APM_PROGRESS="never",
        APM_DISABLE_UPDATE_CHECK="1",
    )
    project = isolated.work_root / "consumer"
    project.mkdir()
    dump_yaml(
        {
            "name": "consumer",
            "version": "1.0.0",
            "targets": ["claude"],
            "dependencies": {
                "apm": [_URL.format(name=name) + "#v1.0.0" for name in ("z", "a")],
                "mcp": [],
            },
        },
        project / "apm.yml",
    )
    runner = ApmLifecycleRunner((str(apm_binary_path),))
    try:
        installed = runner.run(
            ("install",), scenario_id="outdated-diamond-install", cwd=project, env=environment
        )
        assert installed.returncode == 0, f"{installed.stdout}\n{installed.stderr}"
        connects_before = len(proxy.lines)
        # Install never falls back to HTTPS on the SSH host; only the update check may connect.
        assert all(line.startswith("CONNECT api.github.com:443") for line in proxy.lines)
        lock_before = (project / "apm.lock.yaml").read_bytes()
        # The premise: the lock names the HTTPS-declaring parent.
        assert "resolved_by: mygroup/a\n" in lock_before.decode("utf-8")
        install_events = len(_ssh_events(ssh_log))

        checked = runner.run(
            ("outdated",), scenario_id="outdated-diamond-check", cwd=project, env=environment
        )
    finally:
        proxy.close()

    assert checked.returncode == 0, f"{checked.stdout}\n{checked.stderr}"
    assert proxy.lines[connects_before:] == []
    assert _ssh_events(ssh_log)[install_events:]
    assert _row(checked.stdout, "child")[1:4] == ["v1.0.0", "v1.1.0", "outdated"]
    assert (project / "apm.lock.yaml").read_bytes() == lock_before
