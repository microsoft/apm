"""APMLifecycle: an SSH preference clones an Azure DevOps Services dependency over SSH (#7307).

PROMISE: install docs "Transport selection" -- a shorthand dependency installed
with ``--ssh``, ``APM_GIT_PROTOCOL=ssh`` or ``prefer-ssh`` uses SSH, one
transport per dependency and no silent switch. For Azure DevOps Services
(``dev.azure.com/<org>/<project>/_git/<repo>`` and ``<org>.visualstudio.com``)
that is ``git@ssh.dev.azure.com:v3/<org>/<project>/<repo>``: no HTTPS request
reaches ``dev.azure.com``. With SSH failing the install fails naming SSH and
makes no HTTPS request, unless ``--allow-protocol-fallback`` admits HTTPS.
CELL: OP=install SRC=git(ado-services) NET={ssh-ok, ssh-refused}
      PREF={--ssh, APM_GIT_PROTOCOL=ssh, prefer-ssh, none} FORM={dev.azure.com, visualstudio.com}
OWNER: the transport plan (deps/transport_selection.py TransportSelector) that
every probe of the dependency must follow, as the clone does.

Red on main 9168c1d9: the package-exists probe of an Azure DevOps dependency
(deps/github_downloader_validation.py) always runs over HTTPS.

A logging SSH stand-in serves the origin, and a proxy logs (and refuses) every
HTTPS ``CONNECT``, so any HTTPS attempt is visible.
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
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_git_repository import LocalGitRepositoryFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-OWN-git-transport-selection", "P-OWN-credential-origin-scope"),
]

_ADO_PATH = "v3/contoso/tools/skills"
_FORMS = {
    "dev.azure.com": "dev.azure.com/contoso/tools/_git/skills",
    "visualstudio.com": "contoso.visualstudio.com/tools/_git/skills",
}
_PAT = "adoSENTINEL7307pat"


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


def _write_ssh_shim(helper: Path, *, log: Path, origin: Path, git: str) -> None:
    """An ``ssh`` stand-in: logs each connection; serves *origin*, or refuses the key
    when ``SHIM_REFUSE`` is set (``Permission denied (publickey)``, exit 255)."""
    helper.write_text(
        "import json, os, shlex, sys\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        "if '-G' in args:\n"
        "    sys.exit(0)\n"
        "target, command = args[-2], shlex.split(args[-1])\n"
        f"with Path({str(log)!r}).open('a', encoding='utf-8') as stream:\n"
        "    stream.write(json.dumps({'target': target, 'path': command[1]}) + '\\n')\n"
        "if os.environ.get('SHIM_REFUSE'):\n"
        "    sys.stderr.write('git@ssh.dev.azure.com: Permission denied (publickey).\\n')\n"
        "    sys.exit(255)\n"
        f"if command[1].lstrip('/') != {_ADO_PATH!r}:\n"
        "    sys.stderr.write('fatal: repository not found\\n')\n"
        "    sys.exit(128)\n"
        f"os.execv({git!r}, [{git!r}, command[0].removeprefix('git-'), {str(origin)!r}])\n",
        encoding="ascii",
    )


class _World:
    def __init__(self, tmp_path: Path, binary: Path) -> None:
        self.isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env={})
        self.env = self.isolated.subprocess_env()
        repositories = LocalGitRepositoryFactory(self.isolated.repository_root, env=self.env)
        repository = repositories.create("skills")
        skill = repository.worktree / ".apm" / "skills" / "ado-skill" / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text("---\nname: ado-skill\ndescription: d\n---\nADO.\n", encoding="ascii")
        dump_yaml({"name": "skills", "version": "1.0.0"}, repository.worktree / "apm.yml")
        repositories.commit(repository, message="v1")
        git = shutil.which("git")
        assert git is not None
        self.ssh_log = self.isolated.root / "ssh.jsonl"
        helper = self.isolated.root / "ssh_shim.py"
        _write_ssh_shim(helper, log=self.ssh_log, origin=repository.origin, git=git)
        self.proxy = _ConnectLog()
        self.env.update(
            ADO_APM_PAT=_PAT,
            GIT_SSH_COMMAND=shlex.join([sys.executable, str(helper)]),
            GIT_SSH_VARIANT="ssh",
            # HTTPS stays allowed so a wrong-transport attempt reaches the proxy log.
            GIT_ALLOW_PROTOCOL="file:ssh:https",
            HTTPS_PROXY=self.proxy.url,
            https_proxy=self.proxy.url,
            NO_PROXY="",
            no_proxy="",
            APM_PROGRESS="never",
            APM_DISABLE_UPDATE_CHECK="1",
        )
        self.project = self.isolated.work_root / "consumer"
        self.project.mkdir()
        dump_yaml(
            {"name": "consumer", "version": "1.0.0", "targets": ["claude"]},
            self.project / "apm.yml",
        )
        self.runner = ApmLifecycleRunner((str(binary),), timeout_seconds=180)

    def apm(self, *args: str, **env: str) -> CommandResult:
        return self.runner.run(
            args, scenario_id=" ".join(args), cwd=self.project, env={**self.env, **env}
        )

    def ssh_paths(self) -> list[str]:
        if not self.ssh_log.exists():
            return []
        lines = self.ssh_log.read_text(encoding="utf-8").splitlines()
        return [json.loads(line)["path"].lstrip("/") for line in lines]

    def https_to(self, host: str) -> list[str]:
        return [line for line in self.proxy.lines if f" {host}:" in f" {line}"]

    def deployed(self) -> bool:
        return (self.project / ".claude" / "skills" / "ado-skill" / "SKILL.md").is_file()


def _evidence(result: CommandResult) -> str:
    return f"exit={result.returncode}\nstdout={result.stdout!r}\nstderr={result.stderr!r}"


def _no_https(world: _World, result: CommandResult) -> None:
    assert world.proxy.lines == [], (world.proxy.lines, _evidence(result))
    assert _PAT not in result.stdout + result.stderr


_PREFERENCES = {
    "flag": (("--ssh",), {}),
    "env": ((), {"APM_GIT_PROTOCOL": "ssh"}),
    "config": ((), {}),
}


@pytest.mark.parametrize("form", sorted(_FORMS))
@pytest.mark.parametrize("preference", sorted(_PREFERENCES))
def test_an_ssh_preference_installs_an_azure_devops_dependency_over_ssh_only(
    tmp_path: Path, apm_binary_path: Path, preference: str, form: str
) -> None:
    world = _World(tmp_path, apm_binary_path)
    flags, env = _PREFERENCES[preference]
    try:
        if preference == "config":
            configured = world.apm("config", "set", "prefer-ssh", "true")
            assert configured.returncode == 0, _evidence(configured)
        result = world.apm("install", *flags, _FORMS[form], **env)
    finally:
        world.proxy.close()

    assert result.returncode == 0, _evidence(result)
    assert world.deployed(), _evidence(result)
    assert world.ssh_paths() and set(world.ssh_paths()) == {_ADO_PATH}, world.ssh_paths()
    _no_https(world, result)
    lock = (world.project / "apm.lock.yaml").read_text(encoding="utf-8")
    assert "dev.azure.com" in lock or "visualstudio.com" in lock, lock


def test_a_refused_ssh_key_fails_the_install_naming_ssh_without_https(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _World(tmp_path, apm_binary_path)
    try:
        result = world.apm("install", "--ssh", _FORMS["dev.azure.com"], SHIM_REFUSE="1")
    finally:
        world.proxy.close()

    assert result.returncode != 0, _evidence(result)
    assert "ssh" in (result.stdout + result.stderr).lower(), _evidence(result)
    assert world.ssh_paths(), _evidence(result)
    _no_https(world, result)
    assert not world.deployed()


def test_protocol_fallback_admits_https_after_a_refused_ssh_key(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """With --allow-protocol-fallback the refused SSH attempt is followed by HTTPS, as
    documented (here the proxy refuses it too, so the install still fails)."""
    world = _World(tmp_path, apm_binary_path)
    try:
        result = world.apm(
            "install",
            "--ssh",
            "--allow-protocol-fallback",
            _FORMS["dev.azure.com"],
            SHIM_REFUSE="1",
        )
    finally:
        world.proxy.close()

    assert world.ssh_paths(), _evidence(result)
    assert world.https_to("dev.azure.com"), (world.proxy.lines, _evidence(result))
    assert _PAT not in result.stdout + result.stderr


def test_without_an_ssh_preference_an_azure_devops_dependency_uses_https(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control (as on main): no SSH preference, HTTPS to dev.azure.com, no SSH."""
    world = _World(tmp_path, apm_binary_path)
    try:
        result = world.apm("install", _FORMS["dev.azure.com"])
    finally:
        world.proxy.close()

    assert world.ssh_paths() == [], _evidence(result)
    assert world.https_to("dev.azure.com"), (world.proxy.lines, _evidence(result))
    assert _PAT not in result.stdout + result.stderr
