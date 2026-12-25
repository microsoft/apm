"""Printed approve remedies for packages on a ported git host (#7566).

PROMISE: P-LAW-outcome.printed_remedy_converges -- every ``apm approve`` command
install and audit print runs as printed (exit 0); a key ``apm approve`` refuses (a
port-less name for a ported package) is never printed, and a blocking org dependency
policy never turns that refusal into a crash (Copilot 5054966304, 5054966324).

CELL: OP={install, audit --ci} SRC=git(ported generic host) GATE=content-blind grant
      POLICY=dependencies.deny (block) KEY={two ported packages, one ported package}
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._install_audit_replay_kit import ReplayWorld, hooks_package
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_git_repository import LocalGitRepositoryFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-outcome.printed_remedy_converges"),
]

_HOST = "git.example.invalid"
_PORT_BLIND = f"{_HOST}/acme/pkg"
_APPROVE = r"(apm approve (?:--user )?[^\s'\"`]+)"


def _ported_package(isolated, repositories, environment, port: int) -> str | dict:
    """A hooked package served at https://git.example.invalid:<port>/acme/pkg."""
    source = isolated.work_root / f"pkg-{port}"
    (source / ".apm" / "hooks").mkdir(parents=True)
    (source / "apm.yml").write_text("name: pkg\nversion: 1.0.0\n", encoding="ascii")
    hook = {"matcher": "Bash", "hooks": [{"type": "command", "command": f"echo port-{port}"}]}
    (source / ".apm" / "hooks" / "guard.json").write_text(
        json.dumps({"hooks": {"PreToolUse": [hook]}}) + "\n", encoding="ascii"
    )
    repository = repositories.create(f"pkg-{port}", source_tree=source)
    repositories.tag(repository, "v1.0.0", repositories.commit(repository, message="seed"))
    url = f"https://{_HOST}:{port}/acme/pkg"
    home_gitconfig = Path(environment["HOME"]) / ".gitconfig"
    # Generic-host preflight drops GIT_CONFIG_GLOBAL while clone keeps it: route both.
    for remote in (f"{url}.git", url):
        for where in (("--global",), ("--file", str(home_gitconfig))):
            subprocess.run(
                ("git", "config", *where, "--add", f"url.{repository.file_url}.insteadOf", remote),
                env=environment,
                capture_output=True,
                text=True,
                check=True,
                timeout=30,
            )
    if port == 8443:
        return f"{url}.git#v1.0.0"
    # Both would install to apm_modules/acme/pkg: the second gets its own directory.
    return {"git": f"{url}.git", "ref": "v1.0.0", "alias": f"pkg-{port}"}


@pytest.mark.parametrize("ports", [(8443, 9443), (8443,)], ids=["two-ports", "one-port"])
def test_a_port_less_grant_never_prints_an_approve_that_refuses_it(
    tmp_path: Path, apm_binary_path: Path, ports: tuple[int, ...]
) -> None:
    """A content-blind hooks grant names the package without its port. ``apm approve``
    never resolves that name to a ported package, so install and audit --ci print no
    ``apm approve git.example.invalid/acme/pkg``; under a blocking dependency deny list
    neither crashes, and every approve command they do print runs as printed. Red on
    fa0d6bc3: [two-ports] crashes (AttributeError on the ambiguity marker), [one-port]
    prints 'Pin: apm approve git.example.invalid/acme/pkg', which exits 1."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    environment = isolated.subprocess_env()
    repositories = LocalGitRepositoryFactory(isolated.repository_root, env=environment)
    dependencies = [_ported_package(isolated, repositories, environment, port) for port in ports]
    project = isolated.work_root / "consumer"
    project.mkdir()
    dump_yaml(
        {
            "name": "consumer",
            "version": "0.1.0",
            "targets": ["claude"],
            "dependencies": {"apm": dependencies},
            "executables": {"allow": {_PORT_BLIND: {"hooks": True}}},
        },
        project / "apm.yml",
    )
    policy = isolated.work_root / "org-policy.yml"
    policy.write_text(
        'name: org\nversion: "1.0"\nenforcement: block\n'
        "dependencies:\n  deny:\n    - contoso/forbidden\n",
        encoding="ascii",
    )
    env = {**environment, "APM_POLICY_SOURCE": str(policy)}
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)

    def apm(*args: str):
        return runner.run(args, cwd=project, env=env)

    first = apm("install")
    assert first.returncode == 0, first.stdout + first.stderr
    installed = apm("install")  # the hint judges what is installed
    audited = apm("audit", "--ci")

    printed: list[str] = []
    for name, result in (("install", installed), ("audit", audited)):
        said = " ".join((result.stdout + result.stderr).split())
        assert "Traceback" not in said and "AttributeError" not in said, (name, said)
        assert f"apm approve {_PORT_BLIND}" not in said, (name, said)
        printed += re.findall(_APPROVE, said)
    assert installed.returncode == 0, installed.stdout + installed.stderr
    for command in sorted(set(printed)):
        ran = apm(*shlex.split(command)[1:])
        assert ran.returncode == 0, (command, ran.stdout + ran.stderr)


def test_a_port_less_required_entry_is_refused_cleanly_under_a_dependency_policy(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Copilot 5054966304: org policy requires the executables of a port-less name two
    ported packages answer to and blocks dependencies by a deny list. The next install
    and audit --ci refuse with the cause (name it with its port), never a crash, and
    print no approve that refuses; every approve they print runs as printed. Red on
    fa0d6bc3: both fail with "'object' object has no attribute 'lock_key'"."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    environment = isolated.subprocess_env()
    repositories = LocalGitRepositoryFactory(isolated.repository_root, env=environment)
    dependencies = [_ported_package(isolated, repositories, environment, p) for p in (8443, 9443)]
    project = isolated.work_root / "consumer"
    project.mkdir()
    dump_yaml(
        {
            "name": "consumer",
            "version": "0.1.0",
            "targets": ["claude"],
            "dependencies": {"apm": dependencies},
            "executables": {},
        },
        project / "apm.yml",
    )
    policy = isolated.work_root / "org-policy.yml"
    policy.write_text(
        'name: org\nversion: "1.0"\nenforcement: block\n'
        f'executables:\n  require:\n    - "{_PORT_BLIND}"\n'
        "dependencies:\n  deny:\n    - contoso/forbidden\n",
        encoding="ascii",
    )
    env = {**environment, "APM_POLICY_SOURCE": str(policy)}
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)

    def apm(*args: str):
        return runner.run(args, cwd=project, env=env)

    first = apm("install")
    assert first.returncode == 0, first.stdout + first.stderr
    refused = apm("install")
    audited = apm("audit", "--ci")

    printed = re.findall(_APPROVE, " ".join((first.stdout + first.stderr).split()))
    for name, result in (("install", refused), ("audit", audited)):
        said = " ".join((result.stdout + result.stderr).split())
        assert result.returncode == 1, (name, said)
        assert "has no attribute" not in said and "Traceback" not in said, (name, said)
        assert "name it with its port" in said, (name, said)
        assert f"apm approve {_PORT_BLIND}" not in said, (name, said)
        printed += re.findall(_APPROVE, said)
    assert printed
    for command in sorted(set(printed)):
        ran = apm(*shlex.split(command)[1:])
        assert ran.returncode == 0, (command, ran.stdout + ran.stderr)


@pytest.mark.parametrize("denied", [False, True], ids=["approvable", "dependency-denied"])
def test_a_required_entry_in_another_case_prints_an_approve_that_pins_it(
    tmp_path: Path, apm_binary_path: Path, denied: bool
) -> None:
    """Copilot 5055371353: org policy requires a GitHub package's executables under
    another casing of its name; GitHub names are case-blind and the package has no port.
    ``apm approve`` resolves that spelling to the installed package, so audit --ci judges
    that package: it never gives a port cause, and every approve it prints runs as
    printed and pins it. When the org dependency policy denies the package, approve
    refuses it, so audit prints the denial and no approve. Red on ab095a1c: audit says
    'name it with its port' and prints no approve."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    world.publish("guard", hooks_package)
    dump_yaml(
        {
            "name": "proj",
            "version": "1.0.0",
            "targets": ["claude"],
            "dependencies": {"apm": ["test/guard"]},
            "executables": {},
        },
        world.project / "apm.yml",
    )
    policy = world.isolated.work_root / "org-policy.yml"
    rules = 'name: org\nversion: "1.0"\nenforcement: block\n'
    rules += 'executables:\n  require:\n    - "Test/Guard"\n'
    policy.write_text(rules, encoding="ascii")
    world.env = {**world.env, "APM_POLICY_SOURCE": str(policy)}
    world.apm("install")
    if denied:  # the org starts denying the installed package
        rules += 'dependencies:\n  deny:\n    - "github.com/test/guard"\n'
        policy.write_text(rules, encoding="ascii")

    audited = world.apm("audit", "--ci", "--no-fail-fast", expect=1)

    said = " ".join((audited.stdout + audited.stderr).split())
    assert "name it with its port" not in said and "Traceback" not in said, said
    printed = sorted(set(re.findall(_APPROVE, said)))
    assert bool(printed) is not denied, said
    assert ("denied by org policy" in said) is denied, said
    for command in printed:
        world.apm(*shlex.split(command)[1:])
    if not denied:
        allow = load_yaml(world.project / "apm.yml")["executables"]["allow"]
        assert list(allow) == ["test/guard"], allow  # the identity approve keys it by
        assert allow["test/guard"]["hooks"] not in (True, None), allow  # pinned to content
