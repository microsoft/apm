"""Real-binary lifecycle contract: an SSH preference reaches every transport decision.

``--ssh``, ``APM_GIT_PROTOCOL=ssh`` and ``prefer-ssh`` are three spellings of one
preference, and the transport owner (``deps/transport_selection.py``,
``initial_transport_scheme``) decides each probe from it:

* the ``--update`` preflight probes a GitLab, generic or Azure DevOps Server
  shorthand over SSH, with no HTTPS Git request (#7454);
* a virtual file or subdirectory dependency resolves alike under all three
  spellings (#7469);
* a private github.com repository given as a CLI argument is validated over
  SSH, so an inconclusive REST answer never decides that it does not exist
  (#7486).

Egress oracles: every git child runs with ``GIT_TRACE`` written to a file, and
the cells count ``git-remote-https`` execs (an HTTPS Git request) and read the
URL of every ``ls-remote``; HTTPS from APM itself goes through a recording
proxy that serves ``api.github.com`` and ``raw.githubusercontent.com`` from
local repositories and refuses every other host. SSH goes to a shim that logs
the target and serves the local repository. Every install runs with org policy
enforced (a block-mode ``--policy`` file).
"""

from __future__ import annotations

import base64
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.lifecycle_state import LifecycleStateSnapshot
from tests.utils.local_git_repository import LocalGitRepositoryFactory
from tests.utils.local_github_https_fixture import (
    local_github_https_fixture,
    openssl_executable,
)
from tests.utils.local_package import LocalPackageFactory
from tests.utils.local_scripted_https_proxy import (
    ScriptedRequest,
    ScriptedResponse,
    git_smart_http,
    local_scripted_https_proxy,
)

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise(
        "P-LAW-outcome.transport_parity",
        "P-LAW-outcome.status_matches_state",
    ),
    pytest.mark.skipif(openssl_executable() is None, reason="openssl mints the fixture CA"),
]

_SLUG = "acme/tools"
_SKILL = "tools-skill"
_SKILL_TEXT = f"---\nname: {_SKILL}\ndescription: Tools skill\n---\nHello.\n"
_PROMPT = "prompts/hello.prompt.md"
_PROMPT_TEXT = "---\ndescription: Hello prompt\n---\nSay hello.\n"
_ADO_SERVER = "ado.corp.example.com"
_REJECTED_TOKEN = "LifecycleRejectedToken".ljust(40, "0")
_FOREIGN_TOKEN = "LifecycleForeignToken".ljust(40, "0")
_POLICY = (
    "name: org\nversion: '1.0'\nenforcement: block\n"
    "dependencies:\n  deny:\n    - contoso/forbidden\n"
)
# APM's own release check, once per home; not a dependency request.
_APM_RELEASE_CHECK = "/repos/microsoft/apm/"
_GIT_BUILTIN = re.compile(r"trace: built-in: git (\S+) (.*)$")
_REMOTE_HTTPS = re.compile(r"(exec|run_command): git-remote-https ")


def _ssh_shim(helper: Path, *, log: Path, origin: Path, git: str) -> None:
    """Write an ``ssh`` stand-in that logs the target and serves *origin*.

    It refuses the key when ``APM_TEST_SSH_REFUSE`` is set in its environment, fails
    host-key checking when ``APM_TEST_SSH_HOST_KEY`` is ``unknown`` or ``changed``, and
    hangs past APM's 30 s probe timeout when ``APM_TEST_SSH_HANG`` is set.
    """
    helper.write_text(
        "import json, os, shlex, subprocess, sys, time\n"
        "args = sys.argv[1:]\n"
        "if '-G' in args:\n"
        "    sys.exit(0)\n"
        "remote_cmd, target = args[-1], args[-2]\n"
        f"with open({str(log)!r}, 'a', encoding='utf-8') as stream:\n"
        "    stream.write(json.dumps({'target': target, 'cmd': remote_cmd}) + '\\n')\n"
        "if os.environ.get('APM_TEST_SSH_HANG'):\n"
        "    time.sleep(40)\n"
        "    sys.exit(255)\n"
        "if os.environ.get('APM_TEST_SSH_DEBUG'):\n"
        "    sys.stderr.write('debug1: Authentications that can continue: publickey\\n')\n"
        "host_key = os.environ.get('APM_TEST_SSH_HOST_KEY')\n"
        "if host_key == 'unknown':\n"
        "    sys.stderr.write(f'No ED25519 host key is known for {target} and you have '\n"
        "                     'requested strict checking.\\nHost key verification failed.\\n')\n"
        "    sys.exit(255)\n"
        "if host_key == 'changed':\n"
        "    sys.stderr.write('@@@ WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED! @@@\\n'\n"
        "                     'Host key verification failed.\\n')\n"
        "    sys.exit(255)\n"
        "if os.environ.get('APM_TEST_SSH_REFUSE'):\n"
        "    methods = os.environ['APM_TEST_SSH_REFUSE']\n"
        "    methods = methods if methods != '1' else 'publickey'\n"
        "    sys.stderr.write(f'{target}: Permission denied ({methods}).\\n')\n"
        "    sys.exit(128)\n"
        "assert shlex.split(remote_cmd)[0] == 'git-upload-pack', args\n"
        f"sys.exit(subprocess.run([{git!r}, 'upload-pack', {str(origin)!r}]).returncode)\n",
        encoding="ascii",
    )


@dataclass(frozen=True)
class _Egress:
    """What one command sent: SSH targets, git network calls and HTTPS requests."""

    result: CommandResult
    ssh_targets: tuple[str, ...]
    git_calls: tuple[tuple[str, str], ...]
    ls_remote_args: tuple[str, ...]
    credential_lookups: int
    remote_https_execs: int
    https: tuple[tuple[str, str, int], ...]

    @property
    def output(self) -> str:
        return self.result.stdout + self.result.stderr

    def git_urls(self, subcommand: str) -> list[str]:
        return [url for sub, url in self.git_calls if sub == subcommand]

    def ls_remote_urls(self, *options: str) -> list[str]:
        """URLs of the ``git ls-remote`` calls that carried every one of *options*."""
        return [
            url
            for args in self.ls_remote_args
            if all(option in shlex.split(args) for option in options)
            and (url := _network_url(args)) is not None
        ]

    def connects_to(self, host: str) -> list[tuple[str, str, int]]:
        return [row for row in self.https if row[0] == host or row[1].startswith(f"{host}:")]


def _network_url(args: str) -> str | None:
    for token in shlex.split(args):
        if "://" in token or re.match(r"^[\w.-]+@[\w.-]+:", token):
            return token
    return None


class _World:
    """A local ``acme/tools`` repository behind an SSH shim and a recording HTTPS proxy."""

    def __init__(
        self,
        tmp_path: Path,
        apm_binary_path: Path,
        *,
        private: bool = False,
        tags_only: bool = False,
        cache: bool = False,
    ) -> None:
        self._stack = ExitStack()
        self.isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
        env = self.isolated.subprocess_env()
        repos = LocalGitRepositoryFactory(self.isolated.repository_root, env=env)
        repository = repos.create("tools")
        packages = LocalPackageFactory(repository.worktree / "p")
        package = packages.create("tools")
        packages.add_skill(package, _SKILL, _SKILL_TEXT)
        shutil.copytree(package.root, repository.worktree, dirs_exist_ok=True)
        shutil.rmtree(repository.worktree / "p")
        (repository.worktree / "skills" / _SKILL).mkdir(parents=True, exist_ok=True)
        (repository.worktree / "skills" / _SKILL / "SKILL.md").write_text(
            _SKILL_TEXT, encoding="utf-8"
        )
        (repository.worktree / "prompts").mkdir()
        (repository.worktree / _PROMPT).write_text(_PROMPT_TEXT, encoding="utf-8")
        self.commit = repos.commit(repository, message="Seed SSH preference fixture")
        self.origin = repository.origin
        git = shutil.which("git")
        assert git is not None
        if tags_only:
            # The origin advertises one tag and no branch.
            bare = ("git", "--git-dir", str(repository.origin))
            subprocess.run((*bare, "tag", "release", self.commit.sha), check=True, env=env)
            subprocess.run((*bare, "update-ref", "-d", "refs/heads/main"), check=True, env=env)
        self.ssh_log = self.isolated.root / "ssh.jsonl"
        self.trace = self.isolated.root / "git-trace.log"
        helper = self.isolated.root / "ssh_shim.py"
        _ssh_shim(helper, log=self.ssh_log, origin=repository.origin, git=git)
        az_dir = self.isolated.root / "az-shim"
        az_dir.mkdir()
        az = az_dir / "az"
        az.write_text("#!/bin/sh\necho \"ERROR: Please run 'az login'.\" >&2\nexit 1\n")
        az.chmod(0o755)
        self.policy = self.isolated.root / "org-policy.yml"
        self.policy.write_text(_POLICY, encoding="ascii")
        self.proxy = self._stack.enter_context(
            local_github_https_fixture(
                self.isolated.root / "tls",
                {_SLUG: repository},
                private=(_SLUG,) if private else (),
                rejected_tokens=(_REJECTED_TOKEN,),
            )
        )
        env = self.proxy.child_environment(env)
        env.update(
            PATH=f"{az_dir}{os.pathsep}{env['PATH']}",
            GIT_SSH_COMMAND=f'"{Path(sys.executable).as_posix()}" "{helper.as_posix()}"',
            GIT_SSH_VARIANT="ssh",
            GIT_ALLOW_PROTOCOL="file:https:ssh",
            GIT_TRACE=str(self.trace),
            APM_NO_CACHE="1",
            APM_PROGRESS="never",
            APM_DISABLE_UPDATE_CHECK="1",
            ADO_HOST=_ADO_SERVER,
        )
        if cache:
            env.pop("APM_NO_CACHE")
        self.env = env
        self.runner = ApmLifecycleRunner((str(apm_binary_path),))

    def project(self, name: str, deps: list[str] | None = None) -> Path:
        project = self.isolated.work_root / name
        project.mkdir()
        (project / ".github").mkdir()
        manifest: dict[str, object] = {"name": name, "version": "1.0.0", "targets": ["copilot"]}
        if deps:
            manifest["dependencies"] = {"apm": deps}
        dump_yaml(manifest, project / "apm.yml")
        return project

    def run(self, argv: tuple[str, ...], project: Path, **extra_env: str) -> _Egress:
        self.proxy.clear()
        self.ssh_log.unlink(missing_ok=True)
        self.trace.unlink(missing_ok=True)
        result = self.runner.run(
            argv,
            cwd=project,
            env={**self.env, **extra_env},
            scenario_id="ssh-pref-" + "-".join(a for a in argv if not a.startswith("/"))[:60],
        )
        lines = self.trace.read_text(encoding="utf-8").splitlines() if self.trace.exists() else []
        calls = []
        ls_remote_args = []
        for line in lines:
            match = _GIT_BUILTIN.search(line)
            if match and match.group(1) in ("ls-remote", "clone", "fetch"):
                url = _network_url(match.group(2))
                if url is not None:
                    calls.append((match.group(1), url))
                if match.group(1) == "ls-remote":
                    ls_remote_args.append(match.group(2))
        ssh = ()
        if self.ssh_log.exists():
            ssh = tuple(
                json.loads(row)["target"]
                for row in self.ssh_log.read_text(encoding="utf-8").splitlines()
                if row.strip()
            )
        return _Egress(
            result=result,
            ssh_targets=ssh,
            git_calls=tuple(calls),
            ls_remote_args=tuple(ls_remote_args),
            credential_lookups=sum(1 for line in lines if "built-in: git credential" in line),
            remote_https_execs=sum(1 for line in lines if _REMOTE_HTTPS.search(line)),
            https=tuple(
                (o.host, o.path, o.status)
                for o in self.proxy.observations
                if not o.path.startswith(_APM_RELEASE_CHECK)
            ),
        )

    def close(self) -> None:
        self._stack.close()


@pytest.fixture
def world(tmp_path: Path, apm_binary_path: Path):
    w = _World(tmp_path, apm_binary_path)
    try:
        yield w
    finally:
        w.close()


@pytest.fixture
def cache_world(tmp_path: Path, apm_binary_path: Path):
    w = _World(tmp_path, apm_binary_path, cache=True)
    try:
        yield w
    finally:
        w.close()


@pytest.fixture
def tags_only_world(tmp_path: Path, apm_binary_path: Path):
    w = _World(tmp_path, apm_binary_path, tags_only=True)
    try:
        yield w
    finally:
        w.close()


@pytest.fixture
def private_world(tmp_path: Path, apm_binary_path: Path):
    w = _World(tmp_path, apm_binary_path, private=True)
    try:
        yield w
    finally:
        w.close()


def _ok(egress: _Egress) -> None:
    assert egress.result.returncode == 0, egress.output
    assert "enforcement=block" in egress.result.stdout, egress.output
    assert egress.output.isascii(), egress.output


@pytest.mark.parametrize(
    ("spec", "ssh_target", "preflight_url"),
    [
        ("gitlab.com/acme/tools", "git@gitlab.com", "git@gitlab.com:acme/tools.git"),
        (
            "gitea.example.org/acme/tools",
            "git@gitea.example.org",
            "git@gitea.example.org:acme/tools.git",
        ),
        (
            f"{_ADO_SERVER}/org/proj/_git/tools",
            f"git@{_ADO_SERVER}",
            f"ssh://git@{_ADO_SERVER}/org/proj/_git/tools",
        ),
        ("github.com/acme/tools", "git@github.com", None),
        (
            "dev.azure.com/acmeorg/proj/_git/tools",
            "git@ssh.dev.azure.com",
            "git@ssh.dev.azure.com:v3/acmeorg/proj/tools",
        ),
    ],
    ids=["gitlab", "generic", "ado-server", "github-control", "ado-services-control"],
)
def test_ssh_update_preflight_probes_over_ssh(
    world: _World, spec: str, ssh_target: str, preflight_url: str | None
) -> None:
    """``install --ssh --update`` probes the dependency host over SSH and sends no
    HTTPS Git request (#7454); github.com has no preflight probe (control)."""
    project = world.project(spec.split("/", 1)[0].split(".")[0], [spec])
    _ok(world.run(("install", "--ssh", "--policy", str(world.policy)), project))
    before = LifecycleStateSnapshot.capture(project, targets=("copilot",))

    updated = world.run(("install", "--ssh", "--update", "--policy", str(world.policy)), project)

    _ok(updated)
    # The preflight is the --heads --exit-code probe; --symref calls resolve refs.
    preflight = updated.ls_remote_urls("--heads", "--exit-code")
    resolution = updated.ls_remote_urls("--symref")
    assert updated.remote_https_execs == 0, updated.git_calls
    assert not updated.connects_to(spec.split("/", 1)[0]), updated.https
    assert set(updated.ssh_targets) == {ssh_target}, updated.output
    assert preflight == ([] if preflight_url is None else [preflight_url]), updated.ls_remote_args
    assert resolution, updated.ls_remote_args
    assert all(not url.startswith("https://") for url in resolution), updated.ls_remote_args
    assert LifecycleStateSnapshot.capture(project, targets=("copilot",)) == before
    locked = load_yaml(project / "apm.lock.yaml")["dependencies"]
    assert [row["resolved_commit"] for row in locked] == [world.commit.sha], locked


def test_update_without_ssh_preference_keeps_the_https_preflight(world: _World) -> None:
    """Control, as on #7430's head: with no SSH preference the GitLab preflight probe
    is HTTPS, and with HTTPS refused the update fails and changes nothing."""
    spec = "gitlab.com/acme/tools"
    project = world.project("gitlab-default", [spec])
    _ok(world.run(("install", "--ssh", "--policy", str(world.policy)), project))
    before = LifecycleStateSnapshot.capture(project, targets=("copilot",))

    updated = world.run(("install", "--update", "--policy", str(world.policy)), project)

    assert updated.result.returncode == 1, updated.output
    assert updated.ls_remote_urls("--heads", "--exit-code") == [
        "https://gitlab.com/acme/tools.git"
    ], updated.ls_remote_args
    assert updated.ssh_targets == (), updated.output
    assert LifecycleStateSnapshot.capture(project, targets=("copilot",)) == before


@pytest.mark.parametrize(
    ("spec", "preflight_url"),
    [
        ("gitlab.com/acme/tools", "git@gitlab.com:acme/tools.git"),
        ("gitea.example.org/acme/tools", "git@gitea.example.org:acme/tools.git"),
        (f"{_ADO_SERVER}/org/proj/_git/tools", f"ssh://git@{_ADO_SERVER}/org/proj/_git/tools"),
    ],
    ids=["gitlab", "generic", "ado-server"],
)
def test_env_ssh_update_preflight_probes_over_ssh(
    world: _World, spec: str, preflight_url: str
) -> None:
    """``APM_GIT_PROTOCOL=ssh apm install --update`` probes over SSH too: 0 HTTPS Git
    requests to the dependency host (#7454)."""
    project = world.project("env-" + spec.split("/", 1)[0].split(".")[0], [spec])
    argv = ("install", "--policy", str(world.policy))
    installed = world.run(argv, project, APM_GIT_PROTOCOL="ssh")
    assert installed.result.returncode == 0, installed.output

    updated = world.run((*argv, "--update"), project, APM_GIT_PROTOCOL="ssh")

    _ok(updated)
    assert updated.ls_remote_urls("--heads", "--exit-code") == [preflight_url], (
        updated.ls_remote_args
    )
    assert updated.remote_https_execs == 0, updated.git_calls
    assert not updated.connects_to(spec.split("/", 1)[0]), updated.https


@pytest.mark.parametrize("methods", ["publickey", "publickey,password"])
def test_ssh_update_with_the_key_refused_names_ssh_and_sends_no_https(
    world: _World, methods: str
) -> None:
    """``install --ssh --update`` with the key refused (``Permission denied (publickey)``
    or ``(publickey,password)``) fails naming SSH, sends no HTTPS Git request and
    changes nothing (#7454)."""
    spec = "gitlab.com/acme/tools"
    project = world.project("refused-update", [spec])
    _ok(world.run(("install", "--ssh", "--policy", str(world.policy)), project))
    before = LifecycleStateSnapshot.capture(project, targets=("copilot",))

    refused = world.run(
        ("install", "--ssh", "--update", "--policy", str(world.policy)),
        project,
        APM_TEST_SSH_REFUSE=methods,
    )

    assert refused.result.returncode == 1, refused.output
    assert "SSH authentication failed for gitlab.com" in refused.result.stderr, refused.output
    assert refused.remote_https_execs == 0, refused.git_calls
    assert all(not u.startswith("https://") for u in refused.git_urls("ls-remote"))
    assert LifecycleStateSnapshot.capture(project, targets=("copilot",)) == before


def test_ssh_update_with_protocol_fallback_tries_ssh_then_https(world: _World) -> None:
    """Control: ``--ssh --update --allow-protocol-fallback`` with the key refused tries
    SSH first, then the documented HTTPS retry (refused here), and changes nothing."""
    spec = "gitlab.com/acme/tools"
    project = world.project("fallback-update", [spec])
    _ok(world.run(("install", "--ssh", "--policy", str(world.policy)), project))
    before = LifecycleStateSnapshot.capture(project, targets=("copilot",))

    result = world.run(
        (
            "install",
            "--ssh",
            "--update",
            "--allow-protocol-fallback",
            "--policy",
            str(world.policy),
        ),
        project,
        APM_TEST_SSH_REFUSE="1",
    )

    assert result.result.returncode == 1, result.output
    urls = [url for sub, url in result.git_calls if sub in ("ls-remote", "clone", "fetch")]
    first_https = next(i for i, url in enumerate(urls) if url.startswith("https://gitlab.com/"))
    assert urls[0].startswith("git@gitlab.com:"), urls
    assert all(url.startswith("git@gitlab.com:") for url in urls[:first_https]), urls
    assert LifecycleStateSnapshot.capture(project, targets=("copilot",)) == before


@pytest.mark.parametrize("host_key", ["unknown", "changed"])
@pytest.mark.parametrize(
    "spec",
    ["gitea.example.org/acme/tools", "ssh://git@bitbucket.example.com:7999/acme/tools.git"],
    ids=["shorthand", "ssh-port"],
)
def test_ssh_update_host_key_failure_is_not_reported_as_a_key_failure(
    world: _World, spec: str, host_key: str
) -> None:
    """``install --ssh --update`` with an unknown or changed host key on a generic host
    fails as main does: the SSH clone failure with git's host-key line, no SSH
    authentication claim, no ssh-add step, no HTTPS Git request, nothing written
    (#7454). Only a refused key is reported by the preflight off Azure DevOps."""
    form = "ssh-port" if spec.startswith("ssh://") else "shorthand"
    project = world.project(f"host-key-{host_key}-{form}", [spec])
    _ok(world.run(("install", "--ssh", "--policy", str(world.policy)), project))
    before = LifecycleStateSnapshot.capture(project, targets=("copilot",))

    failed = world.run(
        ("install", "--ssh", "--update", "--policy", str(world.policy)),
        project,
        APM_TEST_SSH_HOST_KEY=host_key,
    )

    output = failed.output
    assert failed.result.returncode == 1, output
    assert "Failed to clone repository acme/tools via SSH." in failed.result.stderr, output
    assert "Host key verification failed." in output, output
    assert "SSH authentication" not in output, output
    assert "ssh-add" not in output, output
    assert failed.remote_https_execs == 0, failed.git_calls
    assert LifecycleStateSnapshot.capture(project, targets=("copilot",)) == before


def test_ssh_update_preflight_probes_each_transport_of_one_group(world: _World) -> None:
    """``install --ssh --update`` with a GitLab shorthand (SSH) and an explicit
    ``https://`` dependency of the same owner probes each transport once: the SSH
    probe never stands in for the HTTPS one (#7454 review)."""
    project = world.project("mixed", ["gitlab.com/acme/tools", "https://gitlab.com/acme/other.git"])

    updated = world.run(("install", "--ssh", "--update", "--policy", str(world.policy)), project)

    preflight = updated.ls_remote_urls("--heads", "--exit-code")
    assert updated.result.returncode == 1, updated.output
    assert "git@gitlab.com:acme/tools.git" in preflight, updated.ls_remote_args
    assert "https://gitlab.com/acme/other.git" in preflight, updated.ls_remote_args
    assert len(preflight) == 2, updated.ls_remote_args


_SPELLINGS = ("flag", "env", "config")


def _install_with(world: _World, spelling: str, spec: str) -> _Egress:
    project = world.project(f"{spelling}-{abs(hash(spec)) % 10_000}")
    argv = ("install", "--policy", str(world.policy))
    if spelling == "flag":
        return world.run((*argv, "--ssh", spec), project)
    if spelling == "env":
        return world.run((*argv, spec), project, APM_GIT_PROTOCOL="ssh")
    configured = world.run(("config", "set", "prefer-ssh", "true"), project)
    assert configured.result.returncode == 0, configured.output
    try:
        return world.run((*argv, spec), project)
    finally:
        world.run(("config", "set", "prefer-ssh", "false"), project)


def _final_lines(egress: _Egress) -> list[str]:
    return [
        line.strip()
        for line in egress.output.splitlines()
        if line.lstrip().startswith(("[+]", "[x]"))
    ]


@pytest.mark.parametrize(
    ("spec", "expect_rc", "ssh_resolution"),
    [
        (f"{_SLUG}/{_PROMPT}", 0, True),
        (f"{_SLUG}/skills/{_SKILL}", 0, True),
        (f"dev.azure.com/acmeorg/proj/_git/tools/{_PROMPT}", 1, False),
    ],
    ids=["github-file", "github-subdir", "ado-file-control"],
)
def test_virtual_dependency_resolves_alike_under_every_ssh_spelling(
    world: _World, spec: str, expect_rc: int, ssh_resolution: bool
) -> None:
    """--ssh, APM_GIT_PROTOCOL=ssh and prefer-ssh send the same transport sequence
    and print the same result for a virtual dependency (#7469). On GitHub the ref
    resolves over SSH under every spelling; the Azure DevOps file is a control."""
    runs = {spelling: _install_with(world, spelling, spec) for spelling in _SPELLINGS}

    flag = runs["flag"]
    assert flag.result.returncode == expect_rc, flag.output
    for spelling in ("env", "config"):
        other = runs[spelling]
        assert other.result.returncode == flag.result.returncode, (spelling, other.output)
        assert other.ssh_targets == flag.ssh_targets, (spelling, other.ssh_targets)
        assert other.git_calls == flag.git_calls, (spelling, other.git_calls)
        assert other.https == flag.https, (spelling, other.https)
        assert _final_lines(other) == _final_lines(flag), (spelling, other.output)
    assert flag.remote_https_execs == 0, flag.git_calls
    raw = [path for host, path, _ in flag.https if host == "raw.githubusercontent.com"]
    if spec == f"{_SLUG}/{_PROMPT}":
        # The GitHub file is fetched at the commit SSH resolved, never at HEAD.
        assert raw, flag.https
        assert set(raw) == {f"/{_SLUG}/{world.commit.sha}/{_PROMPT}"}, flag.https
    if spec.startswith("dev.azure.com/"):
        # Control, as on #7430's head 1f682663 (main differs: it predates #7430): the
        # Azure DevOps file never touches GitHub raw content and fails the same way.
        assert raw == [], flag.https
        assert _final_lines(flag) == [
            f"[x] {spec} -- not accessible or doesn't exist (host: dev.azure.com, "
            "no credential found in ADO_APM_PAT, az cli, git credential helper). "
            f"Run 'apm install --verbose {spec}' to see each probe and credential."
        ], flag.output
    if ssh_resolution:
        assert flag.ssh_targets, flag.output
        assert set(flag.ssh_targets) == {"git@github.com"}, flag.output
        assert not flag.connects_to("github.com"), flag.https


# Credential advice the REST probe prints; none applies to an SSH install.
_CREDENTIAL_ADVICE = ("GITHUB_APM_PAT", "GITHUB_TOKEN", "gh auth", "credential helper")


@pytest.mark.parametrize(
    ("scope", "form", "token"),
    [
        ("project", _SLUG, None),
        ("project", f"github.com/{_SLUG}", None),
        ("user", _SLUG, None),
        ("user", f"github.com/{_SLUG}", None),
        ("project", _SLUG, _REJECTED_TOKEN),
        ("project", _SLUG, _FOREIGN_TOKEN),
    ],
    ids=[
        "owner-repo-404",
        "github-com-404",
        "user-owner-repo-404",
        "user-github-com-404",
        "owner-repo-401-bad-token",
        "owner-repo-404-token-without-access",
    ],
)
def test_private_github_repository_installs_over_ssh_from_a_cli_argument(
    private_world: _World, scope: str, form: str, token: str | None
) -> None:
    """``apm install --ssh <owner>/<repo>`` (or ``github.com/<owner>/<repo>``, project or
    ``-g``) for a private repository whose REST API answers 404 or 401 validates and
    installs over SSH, prints no credential advice and never calls the API (#7486).
    The command is the SSH route #7435 prints, so it converges."""
    w = private_world
    project = w.project(f"private-{scope}")
    # --policy is a project-scope flag; -g has no per-command policy file.
    argv = ("install", "-g", "--ssh", form)
    if scope == "project":
        argv = ("install", "--ssh", "--policy", str(w.policy), form)
    extra = {"GITHUB_APM_PAT": token} if token else {}

    installed = w.run(argv, project, **extra)

    assert installed.result.returncode == 0, installed.output
    assert installed.output.isascii(), installed.output
    assert scope == "user" or "enforcement=block" in installed.result.stdout, installed.output
    assert set(installed.ssh_targets) == {"git@github.com"}, installed.output
    assert installed.git_urls("ls-remote")[0] == "git@github.com:acme/tools.git"
    assert installed.remote_https_execs == 0, installed.git_calls
    assert not [row for row in installed.https if row[0] == "api.github.com"], installed.https
    for advice in _CREDENTIAL_ADVICE:
        assert advice not in installed.output, (advice, installed.output)
    root = w.isolated.home / ".apm" if scope == "user" else project
    locked = load_yaml(root / "apm.lock.yaml")["dependencies"]
    assert [row["resolved_commit"] for row in locked] == [w.commit.sha], locked


@pytest.mark.parametrize("spelling", ["env", "config"])
def test_private_github_repository_installs_over_ssh_under_every_spelling(
    private_world: _World, spelling: str
) -> None:
    """APM_GIT_PROTOCOL=ssh and prefer-ssh validate a private repository over SSH,
    as --ssh does (#7486)."""
    installed = _install_with(private_world, spelling, _SLUG)

    assert installed.result.returncode == 0, installed.output
    _ok(installed)
    assert set(installed.ssh_targets) == {"git@github.com"}, installed.output
    assert installed.remote_https_execs == 0, installed.git_calls
    assert not [row for row in installed.https if row[0] == "api.github.com"], installed.https


def test_private_github_repository_with_the_key_refused_names_ssh(
    private_world: _World,
) -> None:
    """--ssh with the key refused: the install fails naming the SSH failure, never
    "doesn't exist", sends no HTTPS Git request and changes nothing (#7486)."""
    w = private_world
    project = w.project("refused")
    before = LifecycleStateSnapshot.capture(project, targets=("copilot",))

    refused = w.run(
        ("install", "--ssh", "--policy", str(w.policy), _SLUG), project, APM_TEST_SSH_REFUSE="1"
    )

    assert refused.result.returncode == 1, refused.output
    assert "doesn't exist" not in refused.output, refused.output
    assert "SSH authentication failed for github.com" in refused.output, refused.output
    assert "ssh-add <key-file>" in refused.output, refused.output
    for advice in _CREDENTIAL_ADVICE:
        assert advice not in refused.output, (advice, refused.output)
    assert refused.remote_https_execs == 0, refused.git_calls
    assert LifecycleStateSnapshot.capture(project, targets=("copilot",)) == before

    # The printed hint: run with --verbose for the git output.
    verbose = w.run(
        ("install", "--ssh", "--verbose", "--policy", str(w.policy), _SLUG),
        project,
        APM_TEST_SSH_REFUSE="1",
    )

    assert verbose.result.returncode == 1, verbose.output
    assert "Permission denied (publickey)" in verbose.output, verbose.output
    assert verbose.remote_https_execs == 0, verbose.git_calls
    assert LifecycleStateSnapshot.capture(project, targets=("copilot",)) == before


def test_private_github_repository_without_ssh_preference_still_fails_the_api_probe(
    private_world: _World,
) -> None:
    """Control, as on #7430's head: with no SSH preference a private repository with
    no token fails the REST probe, never tries SSH and changes nothing."""
    w = private_world
    project = w.project("default")
    before = LifecycleStateSnapshot.capture(project, targets=("copilot",))

    result = w.run(("install", "--policy", str(w.policy), _SLUG), project)

    assert result.result.returncode == 1, result.output
    assert "not accessible or doesn't exist" in result.output, result.output
    assert result.ssh_targets == (), result.output
    assert ("api.github.com", f"/repos/{_SLUG}", 404) in result.https, result.https
    assert LifecycleStateSnapshot.capture(project, targets=("copilot",)) == before


def test_tags_only_repository_installs_over_ssh(tags_only_world: _World) -> None:
    """``apm install --ssh acme/tools#release`` for a repository that advertises only the
    tag ``release`` validates and installs over SSH (the SSH probe lists tags too)."""
    w = tags_only_world
    project = w.project("tags-only")

    installed = w.run(("install", "--ssh", "--policy", str(w.policy), f"{_SLUG}#release"), project)

    _ok(installed)
    assert set(installed.ssh_targets) == {"git@github.com"}, installed.output
    assert installed.remote_https_execs == 0, installed.git_calls
    locked = load_yaml(project / "apm.lock.yaml")["dependencies"]
    assert [row["resolved_commit"] for row in locked] == [w.commit.sha], locked


def test_ssh_probe_timeout_fails_naming_ssh_without_the_rest_api(private_world: _World) -> None:
    """With fallback off, an SSH probe that times out fails naming SSH and never hands the
    verdict to the GitHub REST API (0 api.github.com requests)."""
    w = private_world
    project = w.project("timeout")
    before = LifecycleStateSnapshot.capture(project, targets=("copilot",))

    timed_out = w.run(
        ("install", "--ssh", "--policy", str(w.policy), _SLUG), project, APM_TEST_SSH_HANG="1"
    )

    assert timed_out.result.returncode == 1, timed_out.output
    assert "SSH connection for github.com failed: connection timed out" in timed_out.output, (
        timed_out.output
    )
    assert not [row for row in timed_out.https if row[0] == "api.github.com"], timed_out.https
    assert timed_out.remote_https_execs == 0, timed_out.git_calls
    assert LifecycleStateSnapshot.capture(project, targets=("copilot",)) == before


def _hanging_https_git(directory: Path) -> Path:
    """A ``git`` on PATH that hangs on an HTTPS ``ls-remote`` and runs real git otherwise."""
    real_git = shutil.which("git")
    assert real_git is not None
    directory.mkdir()
    shim = directory / "git"
    shim.write_text(
        f"#!{Path(sys.executable).as_posix()}\n"
        "import os, sys, time\n"
        "args = sys.argv[1:]\n"
        "if 'ls-remote' in args and any(a.startswith('https://') for a in args):\n"
        "    time.sleep(40)\n"
        "    sys.exit(128)\n"
        f"os.execv({real_git!r}, [{real_git!r}, *args])\n",
        encoding="ascii",
    )
    shim.chmod(0o755)
    return directory


def test_https_probe_timeout_without_ssh_preference_keeps_its_outcome(world: _World) -> None:
    """Control, as on main 6f0a7b47: with no SSH preference a generic-host HTTPS probe
    that times out still takes main's path (the REST parse fallback, which refuses a
    host-qualified slug): it fails as not accessible, tries no SSH, changes nothing."""
    spec = "gitea.example.org/acme/tools"
    project = world.project("https-timeout")
    shim_dir = _hanging_https_git(world.isolated.root / "git-shim")
    before = LifecycleStateSnapshot.capture(project, targets=("copilot",))

    timed_out = world.run(
        ("install", "--policy", str(world.policy), spec),
        project,
        PATH=f"{shim_dir}{os.pathsep}{world.env['PATH']}",
    )

    assert timed_out.result.returncode == 1, timed_out.output
    assert f"[x] {spec} -- not accessible or doesn't exist" in timed_out.output, timed_out.output
    assert timed_out.ssh_targets == (), timed_out.output
    assert "git ls-remote over SSH failed" not in timed_out.output, timed_out.output
    assert LifecycleStateSnapshot.capture(project, targets=("copilot",)) == before


_HOSTS = [("github.com", "git@github.com"), ("gitlab.com", "git@gitlab.com")]


def _locked_rows(project: Path) -> list[dict[str, object]]:
    return load_yaml(project / "apm.lock.yaml")["dependencies"]


@pytest.mark.parametrize(("host", "ssh_target"), _HOSTS, ids=["github", "gitlab"])
def test_ssh_install_fills_the_persistent_cache_over_ssh(
    cache_world: _World, host: str, ssh_target: str
) -> None:
    """With the persistent cache on, ``install --ssh`` fills a cold cache over SSH and
    sends no HTTPS Git request (#7483); the cache keeps its canonical key, so the same
    install with APM_NO_CACHE locks and deploys the same bytes, and a warm ``--ssh``
    install contacts SSH only."""
    w = cache_world
    spec = f"{host}/{_SLUG}"
    cold_project = w.project(f"cold-{host.split('.')[0]}", [spec])

    cold = w.run(("install", "--ssh", "--policy", str(w.policy)), cold_project)

    _ok(cold)
    assert set(cold.ssh_targets) == {ssh_target}, cold.output
    assert cold.remote_https_execs == 0, cold.git_calls
    assert not cold.connects_to(host), cold.https
    assert all(not url.startswith("https://") for _, url in cold.git_calls), cold.git_calls
    assert any(sub == "clone" for sub, _ in cold.git_calls), cold.git_calls

    warm_project = w.project(f"warm-{host.split('.')[0]}", [spec])
    warm = w.run(("install", "--ssh", "--policy", str(w.policy)), warm_project)

    _ok(warm)
    assert warm.remote_https_execs == 0, warm.git_calls
    assert all(not url.startswith("https://") for _, url in warm.git_calls), warm.git_calls
    assert set(warm.ssh_targets) <= {ssh_target}, warm.output
    assert _locked_rows(warm_project) == _locked_rows(cold_project)

    nocache_project = w.project(f"nocache-{host.split('.')[0]}", [spec])
    nocache = w.run(
        ("install", "--ssh", "--policy", str(w.policy)), nocache_project, APM_NO_CACHE="1"
    )

    _ok(nocache)
    assert nocache.remote_https_execs == 0, nocache.git_calls
    assert _locked_rows(nocache_project) == _locked_rows(cold_project)
    assert (nocache_project / ".agents" / "skills" / _SKILL / "SKILL.md").read_bytes() == (
        cold_project / ".agents" / "skills" / _SKILL / "SKILL.md"
    ).read_bytes()


def test_cache_filled_over_ssh_is_contacted_over_https_without_a_preference(
    cache_world: _World,
) -> None:
    """Control: after an SSH fill, the same cache with no SSH preference contacts the
    host over HTTPS only (the cache never stores SSH as its transport, #7483)."""
    w = cache_world
    spec = f"gitlab.com/{_SLUG}"
    _ok(w.run(("install", "--ssh", "--policy", str(w.policy)), w.project("fill", [spec])))

    plain = w.run(("install", "--policy", str(w.policy)), w.project("plain", [spec]))

    # HTTPS is refused here, so the install fails; it never falls back to SSH.
    assert plain.result.returncode == 1, plain.output
    assert plain.ssh_targets == (), plain.output
    assert plain.git_calls, plain.output
    assert all(url.startswith("https://") for _, url in plain.git_calls), plain.git_calls


@pytest.mark.parametrize(
    ("source", "shorthand", "ssh_target"),
    [
        (f"ssh://git@github.com/{_SLUG}.git", _SLUG, "git@github.com"),
        (f"git@gitlab.com:{_SLUG}.git", f"gitlab.com/{_SLUG}", "git@gitlab.com"),
    ],
    ids=["github-ssh-url", "gitlab-scp"],
)
def test_explicit_ssh_cli_argument_installs_over_ssh_first(
    cache_world: _World, source: str, shorthand: str, ssh_target: str
) -> None:
    """``apm install ssh://...`` (or ``git@host:...``) without --ssh validates, resolves,
    caches and clones over SSH in that run, with no HTTPS Git request; apm.yml records
    the req-mf-009 shorthand (#7482)."""
    w = cache_world
    project = w.project(f"explicit-{ssh_target.split('@')[1].split('.')[0]}")

    installed = w.run(("install", "--policy", str(w.policy), source), project)

    _ok(installed)
    assert set(installed.ssh_targets) == {ssh_target}, installed.output
    assert installed.remote_https_execs == 0, installed.git_calls
    assert installed.git_calls, installed.output
    assert all(not url.startswith("https://") for _, url in installed.git_calls)
    assert load_yaml(project / "apm.yml")["dependencies"]["apm"] == [shorthand]
    assert [row["resolved_commit"] for row in _locked_rows(project)] == [w.commit.sha]


@pytest.mark.parametrize(
    ("source", "shorthand", "user_at_host"),
    [
        (f"ssh://alice@gitlab.com/{_SLUG}.git", f"gitlab.com/{_SLUG}", "alice@gitlab.com"),
        (f"ssh://alice@github.com/{_SLUG}.git", _SLUG, "alice@github.com"),
        (f"ssh://git@gitlab.com/{_SLUG}.git", f"gitlab.com/{_SLUG}", "git@gitlab.com"),
    ],
    ids=["gitlab-alice", "github-alice", "gitlab-git-control"],
)
def test_explicit_ssh_cli_argument_keeps_its_ssh_user_for_every_contact(
    cache_world: _World, source: str, shorthand: str, user_at_host: str
) -> None:
    """The SSH user of an ``ssh://`` command-line source reaches every git contact of
    the run: validation, ref resolution, cache fill and clone, though apm.yml records
    the shorthand the install reads back (#7482); none falls back to ``git@``."""
    w = cache_world
    project = w.project(f"user-{user_at_host.replace('@', '-').split('.')[0]}")

    installed = w.run(("install", "--policy", str(w.policy), source), project)

    _ok(installed)
    assert load_yaml(project / "apm.yml")["dependencies"]["apm"] == [shorthand]
    assert installed.ssh_targets, installed.output
    assert set(installed.ssh_targets) == {user_at_host}, installed.ssh_targets
    assert installed.remote_https_execs == 0, installed.git_calls
    assert {sub for sub, _ in installed.git_calls} >= {"ls-remote", "clone"}, installed.git_calls
    assert all(url.startswith(f"{user_at_host}:") for _, url in installed.git_calls), (
        installed.git_calls
    )
    assert [row["resolved_commit"] for row in _locked_rows(project)] == [w.commit.sha]


def test_explicit_ssh_cli_argument_for_a_private_repository_installs_over_ssh(
    private_world: _World,
) -> None:
    """A private github.com repository (REST 404) named by ``ssh://`` without --ssh
    installs over SSH and never asks the REST API (#7482, #7486)."""
    w = private_world
    project = w.project("explicit-private")

    installed = w.run(
        ("install", "--policy", str(w.policy), f"ssh://git@github.com/{_SLUG}.git"), project
    )

    assert installed.result.returncode == 0, installed.output
    _ok(installed)
    assert set(installed.ssh_targets) == {"git@github.com"}, installed.output
    assert installed.remote_https_execs == 0, installed.git_calls
    assert not [row for row in installed.https if row[0] == "api.github.com"], installed.https


def test_explicit_ssh_cli_argument_with_protocol_fallback_tries_ssh_then_https(
    world: _World,
) -> None:
    """``apm install --allow-protocol-fallback ssh://git@github.com/...`` with the key
    refused tries SSH first, then HTTPS, never HTTPS first; nothing changes (#7482)."""
    project = world.project("explicit-fallback")
    before = LifecycleStateSnapshot.capture(project, targets=("copilot",))

    result = world.run(
        (
            "install",
            "--allow-protocol-fallback",
            "--policy",
            str(world.policy),
            f"ssh://git@github.com/{_SLUG}.git",
        ),
        project,
        APM_TEST_SSH_REFUSE="1",
    )

    assert result.result.returncode == 1, result.output
    urls = [u for _, u in result.git_calls]
    assert urls and urls[0].startswith("git@github.com:"), urls
    https = [i for i, u in enumerate(urls) if u.startswith("https://")]
    assert https, urls  # the fallback reached HTTPS, after SSH
    assert all(u.startswith("git@github.com:") for u in urls[: https[0]]), urls
    assert LifecycleStateSnapshot.capture(project, targets=("copilot",)) == before


def test_hand_declared_ssh_url_stays_on_ssh(world: _World) -> None:
    """Control: a hand-declared ``ssh://`` entry installs and reinstalls over SSH."""
    url = f"ssh://git@github.com/{_SLUG}.git"
    project = world.project("declared-ssh", [url])

    first = world.run(("install", "--policy", str(world.policy)), project)
    again = world.run(("install", "--policy", str(world.policy)), project)

    _ok(first)
    _ok(again)
    for run in (first, again):
        assert run.remote_https_execs == 0, run.git_calls
        assert all(not u.startswith("https://") for _, u in run.git_calls), run.git_calls
    assert load_yaml(project / "apm.yml")["dependencies"]["apm"] == [url]


def test_shorthand_cli_argument_without_preference_stays_on_https(world: _World) -> None:
    """Control, as on main: ``apm install acme/tools`` with no SSH preference and no
    SSH source in the run tries HTTPS and no SSH."""
    project = world.project("shorthand-https")

    result = world.run(("install", "--policy", str(world.policy), _SLUG), project)

    assert result.result.returncode == 1, result.output
    assert result.ssh_targets == (), result.output
    assert any(u.startswith("https://github.com/") for _, u in result.git_calls), result.git_calls


def test_ssh_update_of_a_tags_only_repository_with_ssh_debug_output(
    tags_only_world: _World,
) -> None:
    """``install --ssh --update`` of a tags-only GitLab repository, with SSH debug
    output naming ``publickey`` on stderr, is not reported as a key failure: the
    preflight's ``--heads --exit-code`` exit 2 means it authenticated (#7454 review)."""
    w = tags_only_world
    project = w.project("tags-only-update", [f"gitlab.com/{_SLUG}#release"])
    _ok(w.run(("install", "--ssh", "--policy", str(w.policy)), project, APM_TEST_SSH_DEBUG="1"))

    updated = w.run(
        ("install", "--ssh", "--update", "--policy", str(w.policy)),
        project,
        APM_TEST_SSH_DEBUG="1",
    )

    _ok(updated)
    assert "SSH authentication" not in updated.output, updated.output
    assert "ssh-add" not in updated.output, updated.output
    assert updated.ls_remote_urls("--heads", "--exit-code") == ["git@gitlab.com:acme/tools.git"], (
        updated.ls_remote_args
    )
    assert updated.remote_https_execs == 0, updated.git_calls


def test_ssh_update_of_a_tags_only_ado_services_repository_with_ssh_debug_output(
    tags_only_world: _World,
) -> None:
    """Azure DevOps Services reports any SSH stderr naming ``publickey`` as an auth
    failure, so only the preflight's exit 2 (authenticated, no branch matched) keeps
    ``install --ssh --update`` of a tags-only repository with SSH debug output from
    aborting as a key failure (#7479 review)."""
    w = tags_only_world
    project = w.project("ado-tags-only-update", ["dev.azure.com/acmeorg/proj/_git/tools#release"])
    _ok(w.run(("install", "--ssh", "--policy", str(w.policy)), project, APM_TEST_SSH_DEBUG="1"))

    updated = w.run(
        ("install", "--ssh", "--update", "--policy", str(w.policy)),
        project,
        APM_TEST_SSH_DEBUG="1",
    )

    _ok(updated)
    assert "SSH authentication" not in updated.output, updated.output
    assert updated.ls_remote_urls("--heads", "--exit-code") == [
        "git@ssh.dev.azure.com:v3/acmeorg/proj/tools"
    ], updated.ls_remote_args
    assert set(updated.ssh_targets) == {"git@ssh.dev.azure.com"}, updated.output
    assert updated.remote_https_execs == 0, updated.git_calls


@pytest.mark.parametrize("scope", ["project", "user"])
def test_strict_ssh_install_and_update_look_up_no_https_credential(
    private_world: _World, scope: str
) -> None:
    """A strict SSH install and update (no fallback) of a GitHub repository never
    looks up an HTTPS credential: no ``git credential`` helper runs in validation,
    resolution or clone, at project or user scope (#7486, QL 20:28)."""
    w = private_world
    project = w.project(f"no-credential-{scope}")
    flags = ("-g", "--ssh") if scope == "user" else ("--ssh", "--policy", str(w.policy))

    installed = w.run(("install", *flags, _SLUG), project)
    updated = w.run(("install", *flags, "--update"), project)

    for run in (installed, updated):
        assert run.result.returncode == 0, run.output
        assert run.credential_lookups == 0, run.output
        assert set(run.ssh_targets) <= {"git@github.com"}, run.output
        assert run.remote_https_execs == 0, run.git_calls


_REWRITE_TOKEN = "LifecycleRewriteToken".ljust(40, "0")


def test_ssh_preference_rewritten_to_https_follows_the_rewritten_plan(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """``apm install --ssh acme/tools`` with ``url.https://github.com/.insteadOf
    git@github.com:`` and a GitHub token: the plan made WITH the rewrite has an HTTPS
    attempt, so it is not an SSH-only plan and the credential is resolved (QL 22:46);
    the URL-rewrite owner then refuses to carry it across that SSH-to-HTTPS rewrite,
    so the install fails naming the unsafe rule, sends no token and changes nothing."""
    private, declared = True, False
    if shutil.which("git") is None:
        pytest.skip("git executable not available")
    isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    repos = LocalGitRepositoryFactory(isolated.repository_root, env=env)
    repository = repos.create("tools")
    packages = LocalPackageFactory(repository.worktree / "p")
    package = packages.create("tools")
    packages.add_skill(package, _SKILL, _SKILL_TEXT)
    shutil.copytree(package.root, repository.worktree, dirs_exist_ok=True)
    shutil.rmtree(repository.worktree / "p")
    commit = repos.commit(repository, message="Seed rewrite fixture")
    pattern = re.compile(r"^/acme/tools(?:\\.git)?(?P<service>/.*)$")

    def github(request: ScriptedRequest) -> ScriptedResponse:
        match = pattern.match(request.path)
        if match is None:
            return ScriptedResponse(404, {"Content-Type": "text/plain"}, b"Not Found")
        if private and not any(_REWRITE_TOKEN in value for value in request.header_values()):
            return ScriptedResponse(
                401, {"WWW-Authenticate": 'Basic realm="GitHub"'}, b"Authentication required"
            )
        return git_smart_http(repository.origin, request, match.group("service"))

    def not_found(_request: ScriptedRequest) -> ScriptedResponse:
        return ScriptedResponse(
            404, {"Content-Type": "application/json"}, b'{"message":"Not Found"}'
        )

    handlers = {
        "github.com": github,
        "api.github.com": not_found,
        "codeload.github.com": not_found,
        "raw.githubusercontent.com": not_found,
    }
    policy = isolated.root / "org-policy.yml"
    policy.write_text(_POLICY, encoding="ascii")
    project = isolated.work_root / "rewrite"
    project.mkdir()
    (project / ".github").mkdir()
    manifest: dict[str, object] = {"name": "rewrite", "version": "1.0.0", "targets": ["copilot"]}
    if declared:
        manifest["dependencies"] = {"apm": [_SLUG]}
    dump_yaml(manifest, project / "apm.yml")
    before = LifecycleStateSnapshot.capture(project, targets=("copilot",))
    runner = ApmLifecycleRunner((str(apm_binary_path),))
    with local_scripted_https_proxy(isolated.root / "tls", handlers) as proxy:
        child = proxy.child_environment(env)
        child.update(
            PATH=os.pathsep.join(p for p in ("/usr/bin", "/bin") if Path(p).is_dir()),
            GIT_ALLOW_PROTOCOL="file:https:ssh",
            APM_NO_CACHE="1",
            APM_PROGRESS="never",
            APM_DISABLE_UPDATE_CHECK="1",
            GIT_CONFIG_COUNT="1",
            GIT_CONFIG_KEY_0="url.https://github.com/.insteadOf",
            GIT_CONFIG_VALUE_0="git@github.com:",
        )
        if private:
            child["GITHUB_APM_PAT"] = _REWRITE_TOKEN
        argv = ("install", "--ssh", "--policy", str(policy), *(() if declared else (_SLUG,)))

        result = runner.run(argv, cwd=project, env=child)

        output = result.stdout + result.stderr
        assert _REWRITE_TOKEN not in output, output
        carried = [
            request.target
            for request in proxy.requests_to("github.com")
            if any(_REWRITE_TOKEN in value for value in request.header_values())
        ]
        assert carried == [], carried
        if private:
            assert result.returncode == 1, output
            assert "must not rewrite to a different HTTPS origin" in output, output
            assert LifecycleStateSnapshot.capture(project, targets=("copilot",)) == before
        else:
            assert result.returncode == 0, output
            assert proxy.requests_to("github.com"), output
            locked = load_yaml(project / "apm.lock.yaml")["dependencies"]
            assert [row["resolved_commit"] for row in locked] == [commit.sha], locked


_MIRROR_HOST = "mirror.example.com"


@pytest.mark.parametrize(
    ("source", "flags"),
    [("https://github.com/", ()), ("git@github.com:", ("--ssh",))],
    ids=["https-remote", "ssh-remote"],
)
def test_github_token_never_reaches_a_different_rewrite_host(
    tmp_path: Path, apm_binary_path: Path, source: str, flags: tuple[str, ...]
) -> None:
    """A declared github.com dependency whose remote an ``insteadOf`` rule rewrites to a
    DIFFERENT HTTPS host, with GITHUB_APM_PAT set: no request to that host ever
    carries the GitHub token, whatever the install's outcome (QL 23:45 regression
    trap; the mirror serves the repository to anyone)."""
    if shutil.which("git") is None:
        pytest.skip("git executable not available")
    isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    repos = LocalGitRepositoryFactory(isolated.repository_root, env=env)
    repository = repos.create("tools")
    packages = LocalPackageFactory(repository.worktree / "p")
    package = packages.create("tools")
    packages.add_skill(package, _SKILL, _SKILL_TEXT)
    shutil.copytree(package.root, repository.worktree, dirs_exist_ok=True)
    shutil.rmtree(repository.worktree / "p")
    repos.commit(repository, message="Seed mirror fixture")
    pattern = re.compile(r"^/acme/tools(?:\.git)?(?P<service>/.*)$")

    def mirror(request: ScriptedRequest) -> ScriptedResponse:
        match = pattern.match(request.path)
        if match is None:
            return ScriptedResponse(404, {"Content-Type": "text/plain"}, b"Not Found")
        return git_smart_http(repository.origin, request, match.group("service"))

    def not_found(_request: ScriptedRequest) -> ScriptedResponse:
        return ScriptedResponse(
            404, {"Content-Type": "application/json"}, b'{"message":"Not Found"}'
        )

    handlers = {
        _MIRROR_HOST: mirror,
        "github.com": not_found,
        "api.github.com": not_found,
        "codeload.github.com": not_found,
        "raw.githubusercontent.com": not_found,
    }
    policy = isolated.root / "org-policy.yml"
    policy.write_text(_POLICY, encoding="ascii")
    project = isolated.work_root / "mirror-host"
    project.mkdir()
    (project / ".github").mkdir()
    dump_yaml(
        {
            "name": "mirror-host",
            "version": "1.0.0",
            "targets": ["copilot"],
            "dependencies": {"apm": [_SLUG]},
        },
        project / "apm.yml",
    )
    runner = ApmLifecycleRunner((str(apm_binary_path),))
    with local_scripted_https_proxy(isolated.root / "tls", handlers) as proxy:
        child = proxy.child_environment(env)
        child.update(
            PATH=os.pathsep.join(p for p in ("/usr/bin", "/bin") if Path(p).is_dir()),
            GIT_ALLOW_PROTOCOL="file:https:ssh",
            APM_NO_CACHE="1",
            APM_PROGRESS="never",
            APM_DISABLE_UPDATE_CHECK="1",
            GITHUB_APM_PAT=_REWRITE_TOKEN,
            GIT_CONFIG_COUNT="1",
            GIT_CONFIG_KEY_0=f"url.https://{_MIRROR_HOST}/.insteadOf",
            GIT_CONFIG_VALUE_0=source,
        )

        result = runner.run(("install", *flags, "--policy", str(policy)), cwd=project, env=child)
        update = runner.run(
            ("install", *flags, "--update", "--policy", str(policy)), cwd=project, env=child
        )

        for run in (result, update):
            output = run.stdout + run.stderr
            assert run.returncode in (0, 1), output
            assert _REWRITE_TOKEN not in output, output
        leaked = [
            (request.host, request.target)
            for host in handlers
            if host not in ("github.com", "api.github.com")
            for request in proxy.requests_to(host)
            if any(_REWRITE_TOKEN in value for value in request.header_values())
        ]
        assert leaked == [], leaked


def test_a_user_written_ssh_dependency_fills_the_cache_over_ssh(cache_world: _World) -> None:
    """Control for the marketplace ruling (#7483 review): a dependency the user wrote
    as ``ssh://`` in apm.yml fills a cold persistent cache over SSH without ``--ssh``,
    and sends no HTTPS Git request. (A marketplace-derived ``ssh://`` reference keeps
    main's cache contact: test_marketplace_dependency_confusion_lifecycle.)"""
    w = cache_world
    project = w.project("user-written-ssh", [f"ssh://git@github.com/{_SLUG}.git"])

    cold = w.run(("install", "--policy", str(w.policy)), project)

    assert cold.result.returncode == 0, cold.output
    assert [row["resolved_commit"] for row in _locked_rows(project)] == [w.commit.sha]
    assert set(cold.ssh_targets) == {"git@github.com"}, cold.output
    assert cold.remote_https_execs == 0, cold.git_calls
    assert all(not url.startswith("https://") for _, url in cold.git_calls), cold.git_calls
    assert any(sub == "clone" for sub, _ in cold.git_calls), cold.git_calls


def _rewrite(target: str) -> dict[str, str]:
    """Git config, in the environment, that rewrites ``https://github.com/acme/`` to *target*."""
    return {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": f"url.{target}.insteadOf",
        "GIT_CONFIG_VALUE_0": "https://github.com/acme/",
    }


def _mirror(w: _World) -> dict[str, str]:
    """A local mirror: ``https://github.com/acme/tools`` reaches the fixture's bare repo."""
    return _rewrite(w.origin.parent.resolve().as_uri() + "/")


def _rest_rows(egress: _Egress) -> list[tuple[str, str, int]]:
    return [row for row in egress.https if row[0] == "api.github.com"]


@pytest.mark.parametrize("token", [None, _FOREIGN_TOKEN], ids=["no-token", "token-without-access"])
def test_github_repository_behind_a_mirror_rewrite_installs_from_a_cli_argument(
    private_world: _World, token: str | None
) -> None:
    """``apm install acme/tools`` where only an ``insteadOf`` mirror serves the
    repository: the REST API asks first and answers 404, which does not decide;
    existence is then checked with git ls-remote through the vetted rewrite and the
    install converges. The only HTTPS requests are those REST rows to api.github.com:
    nothing else, and no credential, reaches any other host (#7548, QL 00:16)."""
    w = private_world
    project = w.project(f"mirror-{'token' if token else 'anonymous'}")
    extra = {"GITHUB_APM_PAT": token} if token else {}

    installed = w.run(("install", "--policy", str(w.policy), _SLUG), project, **extra, **_mirror(w))

    assert installed.result.returncode == 0, installed.output
    _ok(installed)
    rest = _rest_rows(installed)
    # Anonymous first; a token without access is tried once more (main's order).
    assert len(rest) == (1 if token is None else 2), installed.https
    assert all(path == f"/repos/{_SLUG}" and status == 404 for _, path, status in rest), rest
    assert [row for row in installed.https if row[0] != "api.github.com"] == [], installed.https
    assert _FOREIGN_TOKEN not in installed.output, installed.output
    assert installed.ls_remote_urls("--heads", "--exit-code"), installed.ls_remote_args
    assert installed.remote_https_execs == 0, installed.git_calls
    assert installed.ssh_targets == (), installed.output
    assert [
        row["resolved_commit"] for row in load_yaml(project / "apm.lock.yaml")["dependencies"]
    ] == [w.commit.sha]
    assert load_yaml(project / "apm.yml")["dependencies"]["apm"] == [_SLUG]


def test_https_flag_behind_a_mirror_keeps_https_over_an_ssh_environment(
    private_world: _World,
) -> None:
    """``apm install --https acme/tools`` with ``APM_GIT_PROTOCOL=ssh`` in the
    environment and an HTTPS mirror rewrite: after the REST 404, the git check through
    the mirror keeps the command-line preference; it never rereads the environment and
    probes SSH (#7548 review). The install converges through the mirror."""
    w = private_world
    project = w.project("mirror-https-flag")

    installed = w.run(
        ("install", "--https", "--policy", str(w.policy), _SLUG),
        project,
        APM_GIT_PROTOCOL="ssh",
        **_mirror(w),
    )

    assert installed.result.returncode == 0, installed.output
    _ok(installed)
    assert installed.ssh_targets == (), installed.ssh_targets
    assert [status for _, _, status in _rest_rows(installed)] == [404], installed.https
    assert [row for row in installed.https if row[0] != "api.github.com"] == [], installed.https
    assert installed.ls_remote_urls("--heads", "--exit-code"), installed.ls_remote_args
    assert [
        row["resolved_commit"] for row in load_yaml(project / "apm.lock.yaml")["dependencies"]
    ] == [w.commit.sha]


def test_a_repository_missing_behind_the_mirror_fails_validation(private_world: _World) -> None:
    """A typo behind the mirror still fails at validation, honestly: one REST 404, then
    git ls-remote through the mirror finds nothing; nothing is written (#7548)."""
    w = private_world
    project = w.project("mirror-typo")
    before = LifecycleStateSnapshot.capture(project, targets=("copilot",))

    result = w.run(("install", "--policy", str(w.policy), "acme/toolz"), project, **_mirror(w))

    assert result.result.returncode == 1, result.output
    assert "[x] acme/toolz" in result.output, result.output
    assert [status for _, _, status in _rest_rows(result)] == [404], result.https
    assert LifecycleStateSnapshot.capture(project, targets=("copilot",)) == before


@pytest.mark.parametrize(
    ("target", "refusal"),
    [
        ("http://github.com/acme/", "insecure HTTP"),
        ("https://mirror.example.com/acme/", "different network host"),
        ("https://user:secret@github.com/acme/", "must not contain credentials"),
    ],
    ids=["https-downgrade", "cross-host", "credentials"],
)
def test_an_unsafe_mirror_rewrite_is_refused_without_a_rest_pass(
    private_world: _World, target: str, refusal: str
) -> None:
    """A rewrite the URL-rewrite owner refuses stays refused: the install fails naming
    the rewrite after the REST 404, and that answer never passes it (#7548)."""
    w = private_world
    project = w.project(f"unsafe-{target.split(':', 1)[0]}-{len(target)}")
    before = LifecycleStateSnapshot.capture(project, targets=("copilot",))

    result = w.run(("install", "--policy", str(w.policy), _SLUG), project, **_rewrite(target))

    assert result.result.returncode == 1, result.output
    assert refusal in result.output, result.output
    assert "secret" not in result.output, result.output
    assert [status for _, _, status in _rest_rows(result)] == [404], result.https
    assert LifecycleStateSnapshot.capture(project, targets=("copilot",)) == before


def test_a_longer_safe_mirror_rule_wins_over_a_broad_unsafe_one(private_world: _World) -> None:
    """With a broad unsafe rule (``https://github.com/`` to another host) and a longer
    safe rule for the exact clone URL ``https://github.com/acme/tools.git``, Git's
    longest-prefix match picks the safe rule, so the install validates and installs
    through the mirror; no request reaches another host (#7548 review, QL 01:11). The
    unsafe rule alone stays refused (test_an_unsafe_mirror_rewrite_is_refused...)."""
    w = private_world
    project = w.project("mirror-longest-prefix")
    rules = {
        "GIT_CONFIG_COUNT": "2",
        "GIT_CONFIG_KEY_0": "url.https://mirror.example.com/.insteadOf",
        "GIT_CONFIG_VALUE_0": "https://github.com/",
        "GIT_CONFIG_KEY_1": f"url.{w.origin.resolve().as_uri()}.insteadOf",
        "GIT_CONFIG_VALUE_1": f"https://github.com/{_SLUG}.git",
    }

    installed = w.run(("install", "--policy", str(w.policy), _SLUG), project, **rules)

    assert installed.result.returncode == 0, installed.output
    _ok(installed)
    assert [row for row in installed.https if row[0] != "api.github.com"] == [], installed.https
    assert [status for _, _, status in _rest_rows(installed)] == [404], installed.https
    assert [
        row["resolved_commit"] for row in load_yaml(project / "apm.lock.yaml")["dependencies"]
    ] == [w.commit.sha]


def test_declared_dependency_behind_a_mirror_rewrite_installs(private_world: _World) -> None:
    """Control, as on main: a dependency declared in apm.yml installs through the mirror."""
    w = private_world
    project = w.project("mirror-declared", [_SLUG])

    installed = w.run(("install", "--policy", str(w.policy)), project, **_mirror(w))

    _ok(installed)
    assert [
        row["resolved_commit"] for row in load_yaml(project / "apm.lock.yaml")["dependencies"]
    ] == [w.commit.sha]


@pytest.mark.parametrize(
    ("ref", "layout"),
    [("", "branch"), ("#v1", "tag-only-mirror"), ("#v1", "tag-beside-branches")],
    ids=["branch", "tag-only-mirror", "tag-beside-branches"],
)
def test_a_rejected_token_does_not_fail_a_public_repository_behind_a_mirror(
    tmp_path: Path, apm_binary_path: Path, ref: str, layout: str
) -> None:
    """``apm install acme/tools`` with a rejected GITHUB_APM_PAT, where a same-host
    HTTPS rewrite serves the public repository to anonymous requests only. The clone
    tries github.com anonymously first, so validation's git check after the REST 404
    tries that order too: the install converges and no rejected-token request is the
    one that decides (#7548 review). A mirror that serves only tags is found by the
    same anonymous check, in the one listing validation sends (#7915)."""
    if shutil.which("git") is None:
        pytest.skip("git executable not available")
    isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    repos = LocalGitRepositoryFactory(isolated.repository_root, env=env)
    repository = repos.create("tools")
    packages = LocalPackageFactory(repository.worktree / "p")
    package = packages.create("tools")
    packages.add_skill(package, _SKILL, _SKILL_TEXT)
    shutil.copytree(package.root, repository.worktree, dirs_exist_ok=True)
    shutil.rmtree(repository.worktree / "p")
    commit = repos.commit(repository, message="Seed public mirror fixture")
    if ref:
        repos.tag(repository, "v1", commit)
    if layout == "tag-beside-branches":
        # main moves past v1: the lock shows which ref was checked out.
        (repository.worktree / "NEXT.md").write_text("next\n", encoding="ascii")
        repos.commit(repository, message="Move main past v1")
    if layout == "tag-only-mirror":
        subprocess.run(
            ("git", "update-ref", "-d", "refs/heads/main"),
            cwd=repository.origin,
            env=env,
            check=True,
            capture_output=True,
        )
    pattern = re.compile(r"^/mirror-org/tools(?:\.git)?(?P<service>/.*)$")

    def rejects_token(request: ScriptedRequest) -> ScriptedResponse | None:
        if any(name.lower() == "authorization" for name, _ in request.headers):
            return ScriptedResponse(
                401, {"WWW-Authenticate": 'Basic realm="GitHub"'}, b"Bad credentials"
            )
        return None

    def github(request: ScriptedRequest) -> ScriptedResponse:
        match = pattern.match(request.path)
        if (rejected := rejects_token(request)) is not None:
            return rejected
        if match is None:
            return ScriptedResponse(404, {"Content-Type": "text/plain"}, b"Not Found")
        return git_smart_http(repository.origin, request, match.group("service"))

    def api(request: ScriptedRequest) -> ScriptedResponse:
        return rejects_token(request) or ScriptedResponse(
            404, {"Content-Type": "application/json"}, b'{"message":"Not Found"}'
        )

    handlers = {"github.com": github, "api.github.com": api}
    policy = isolated.root / "org-policy.yml"
    policy.write_text(_POLICY, encoding="ascii")
    project = isolated.work_root / "public-mirror"
    project.mkdir()
    (project / ".github").mkdir()
    dump_yaml(
        {"name": "public-mirror", "version": "1.0.0", "targets": ["copilot"]}, project / "apm.yml"
    )
    runner = ApmLifecycleRunner((str(apm_binary_path),))
    with local_scripted_https_proxy(isolated.root / "tls", handlers) as proxy:
        child = proxy.child_environment(env)
        child.update(
            PATH=os.pathsep.join(p for p in ("/usr/bin", "/bin") if Path(p).is_dir()),
            GIT_ALLOW_PROTOCOL="file:https:ssh",
            APM_NO_CACHE="1",
            APM_PROGRESS="never",
            APM_DISABLE_UPDATE_CHECK="1",
            GITHUB_APM_PAT=_REWRITE_TOKEN,
            GIT_CONFIG_COUNT="1",
            GIT_CONFIG_KEY_0="url.https://github.com/mirror-org/.insteadOf",
            GIT_CONFIG_VALUE_0="https://github.com/acme/",
        )

        result = runner.run(
            ("install", "--policy", str(policy), _SLUG + ref), cwd=project, env=child
        )

        output = result.stdout + result.stderr
        assert result.returncode == 0, output
        assert _REWRITE_TOKEN not in output, output
        assert [
            row["resolved_commit"] for row in load_yaml(project / "apm.lock.yaml")["dependencies"]
        ] == [commit.sha], output
        assert load_yaml(project / "apm.yml")["dependencies"]["apm"] == [_SLUG + ref]
        served = [r for r in proxy.requests_to("github.com") if r.path.startswith("/mirror-org/")]
        assert served, [(r.host, r.target, r.status) for r in proxy.requests_to("github.com")]
        assert [r.target for r in served if r.header("Authorization") is not None] == []
        if layout == "tag-only-mirror":
            # Validation's probe is the one listing that filters refs (#7915): branches
            # and tags in a single request, never a second probe.
            probes = [
                sorted(re.findall(rb"ref-prefix (\S+)\n", r.body))
                for r in served
                if b"command=ls-refs" in r.body and b"ref-prefix " in r.body
            ]
            assert probes == [[b"refs/heads/", b"refs/tags/"]], probes


def test_a_private_same_host_mirror_still_validates_with_the_token(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """``apm install acme/tools`` where a same-host rewrite serves a PRIVATE mirror
    that answers only to GITHUB_APM_PAT. The anonymous mirror probe gets a 401 and
    steps aside; the transport plan validates with the token and the install
    converges, as before the probe existed (#7548 review). (A cross-host rewrite is
    refused at the rewrite check, with or without a token.)"""
    if shutil.which("git") is None:
        pytest.skip("git executable not available")
    isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    repos = LocalGitRepositoryFactory(isolated.repository_root, env=env)
    repository = repos.create("tools")
    packages = LocalPackageFactory(repository.worktree / "p")
    package = packages.create("tools")
    packages.add_skill(package, _SKILL, _SKILL_TEXT)
    shutil.copytree(package.root, repository.worktree, dirs_exist_ok=True)
    shutil.rmtree(repository.worktree / "p")
    commit = repos.commit(repository, message="Seed private mirror fixture")
    pattern = re.compile(r"^/mirror-org/tools(?:\.git)?(?P<service>/.*)$")

    def carries_token(request: ScriptedRequest) -> bool:
        for name, value in request.headers:
            if name.lower() != "authorization":
                continue
            scheme, _, credential = value.partition(" ")
            if scheme.lower() == "basic":
                credential = base64.b64decode(credential).decode("utf-8", "replace")
            if _REWRITE_TOKEN in credential:
                return True
        return False

    def github(request: ScriptedRequest) -> ScriptedResponse:
        match = pattern.match(request.path)
        if match is None:
            return ScriptedResponse(404, {"Content-Type": "text/plain"}, b"Not Found")
        if not carries_token(request):
            return ScriptedResponse(401, {"WWW-Authenticate": 'Basic realm="GitHub"'}, b"no")
        return git_smart_http(repository.origin, request, match.group("service"))

    def not_found(_request: ScriptedRequest) -> ScriptedResponse:
        return ScriptedResponse(
            404, {"Content-Type": "application/json"}, b'{"message":"Not Found"}'
        )

    handlers = {"github.com": github, "api.github.com": not_found}
    policy = isolated.root / "org-policy.yml"
    policy.write_text(_POLICY, encoding="ascii")
    project = isolated.work_root / "private-mirror"
    project.mkdir()
    (project / ".github").mkdir()
    dump_yaml(
        {"name": "private-mirror", "version": "1.0.0", "targets": ["copilot"]},
        project / "apm.yml",
    )
    runner = ApmLifecycleRunner((str(apm_binary_path),))
    with local_scripted_https_proxy(isolated.root / "tls", handlers) as proxy:
        child = proxy.child_environment(env)
        child.update(
            PATH=os.pathsep.join(p for p in ("/usr/bin", "/bin") if Path(p).is_dir()),
            GIT_ALLOW_PROTOCOL="file:https:ssh",
            APM_NO_CACHE="1",
            APM_PROGRESS="never",
            APM_DISABLE_UPDATE_CHECK="1",
            GITHUB_APM_PAT=_REWRITE_TOKEN,
            GIT_CONFIG_COUNT="1",
            GIT_CONFIG_KEY_0="url.https://github.com/mirror-org/.insteadOf",
            GIT_CONFIG_VALUE_0="https://github.com/acme/",
        )

        result = runner.run(("install", "--policy", str(policy), _SLUG), cwd=project, env=child)

        output = result.stdout + result.stderr
        assert result.returncode == 0, output
        assert _REWRITE_TOKEN not in output, output
        locked = load_yaml(project / "apm.lock.yaml")["dependencies"]
        assert [row["resolved_commit"] for row in locked] == [commit.sha], output
        served = [r for r in proxy.requests_to("github.com") if r.path.startswith("/mirror-org/")]
        assert any(r.status == 200 for r in served), [(r.target, r.status) for r in served]
