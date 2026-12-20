"""Azure DevOps SSH remotes clone from the host they name (#7288, #7291).

PROMISE: P-OWN-host-reference-coordinates -- an Azure DevOps Server dependency
declared over SSH (``ssh://git@server:2222/Collection/Project/repo``, with
``ADO_HOST`` naming the server) is cloned from that server on its declared port;
``ssh.dev.azure.com`` serves only Azure DevOps Services (source: the #7288 scope
record).
PROMISE: an Azure DevOps Services SSH clone URL with a ``v3/`` path is refused as
a dependency with the input echoed as typed and the working form named, and the
printed hint installs over SSH (source: the #7291 scope record).

CELL. OP install x SRC {ADO Server ssh:2222, ADO Services ssh, ADO v3 forms} x
TRANSPORT ssh. The world has no SSH server: an ``ssh`` on PATH records the host and
port git asks for and serves the world's repository.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.world import World
from tests.lifecycle.world.services import ADO_HOST
from tests.utils.apm_lifecycle_runner import CommandResult

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise("P-OWN-host-reference-coordinates"),
]

_SERVER = "ado.lifecycle.test"
_PROMPT = ".github/prompts/review.prompt.md"
_ADO_KIT = "lifecycle7288/adokit"
_ADO_TOKEN = "LifecycleAdoSshHostsValue".ljust(52, "0")


def _output(result: CommandResult) -> str:
    return result.stdout + result.stderr


def _serve_over_ssh(world: World, bare: Path) -> Path:
    """Answer ``ssh`` from *bare*; return the call log.

    The world has no SSH server: an ``ssh`` on PATH records its arguments (the
    host and port git asked for) and runs ``git upload-pack`` on *bare*.
    """
    shim = world.root / "ssh-shim"
    shim.mkdir()
    log = world.root / "ssh-calls.log"
    log.write_text("", encoding="ascii")
    script = shim / "ssh"
    lines = [
        "#!/bin/sh",
        f"printf '%s\\n' \"$*\" >> '{log}'",
        "for last; do :; done",
        'case "$last" in',
        f"  git-upload-pack*) exec git upload-pack '{bare}' ;;",
        "esac",
        "exit 1",
    ]
    script.write_text("\n".join(lines) + "\n", encoding="ascii")
    script.chmod(0o755)
    world.env["PATH"] = f"{shim}{os.pathsep}{world.env['PATH']}"
    world.env["GIT_ALLOW_PROTOCOL"] = "file:https:ssh"
    return log


def _ado_ssh_world(world: World, entry: object) -> Path:
    """Serve ``_ADO_KIT`` over the SSH shim and declare *entry*; return the ssh call log."""
    tree = world.root / "ado-kit"
    prompt = tree / "prompts" / "review.prompt.md"
    prompt.parent.mkdir(parents=True)
    prompt.write_text("---\ndescription: review\n---\n\nReview the change.\n", encoding="ascii")
    (tree / "apm.yml").write_text("name: adokit\nversion: 1.0.0\n", encoding="ascii")
    packaged = tree / ".apm" / "prompts" / "review.prompt.md"
    packaged.parent.mkdir(parents=True)
    packaged.write_text(prompt.read_text(encoding="ascii"), encoding="ascii")
    world.services.publish(_ADO_KIT, tree)
    world.env["ADO_APM_PAT"] = _ADO_TOKEN
    log = _serve_over_ssh(world, world.services.served_repository(_ADO_KIT))
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"]["apm"] = [entry]
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    return log


def _serve_without_declaring(world: World):
    """Serve the ADO kit over the SSH shim with no dependency declared yet."""
    log = _ado_ssh_world(world, "placeholder/placeholder")
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"]["apm"] = []
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    return log


def _ssh_calls(log) -> list[str]:
    return [line for line in log.read_text(encoding="ascii").splitlines() if line.strip()]


_ORG = _ADO_KIT.split("/")[0]


@pytest.mark.parametrize(
    ("entry", "port"),
    [
        (f"ssh://git@{_SERVER}:2222/{_ORG}/proj/adokit", "2222"),
        (f"ssh://git@{_SERVER}/{_ORG}/proj/adokit", None),
        (f"git@{_SERVER}:{_ORG}/proj/adokit", None),
    ],
    ids=["url-port", "url", "scp"],
)
def test_an_ado_server_ssh_dependency_clones_from_its_server(
    lifecycle_world: World, entry: str, port: str | None
) -> None:
    """#7288: red on main, where the clone went to git@ssh.dev.azure.com with no port.
    Here every SSH call goes to the declared server (on its declared port), and none
    to ssh.dev.azure.com."""
    world = lifecycle_world
    world.env["ADO_HOST"] = _SERVER
    log = _ado_ssh_world(world, entry)
    result = driver.run(world, ["install"])

    output = _output(result)
    calls = _ssh_calls(log)
    assert result.returncode == 0, output
    assert (world.project / _PROMPT).is_file(), output
    assert calls, output
    expected = f"-p {port} git@{_SERVER} " if port else f"git@{_SERVER} "
    assert all(expected in f"{call} " for call in calls), calls
    if port is None:
        assert not any("-p " in call for call in calls), calls
    assert not any("ssh.dev.azure.com" in call for call in calls), calls


def test_an_ado_services_ssh_dependency_still_clones_from_ssh_dev_azure_com(
    lifecycle_world: World,
) -> None:
    """Control, equal on main: an Azure DevOps Services dependency over SSH clones from
    ssh.dev.azure.com with its v3 path."""
    world = lifecycle_world
    log = _ado_ssh_world(world, f"ssh://git@{ADO_HOST}/{_ORG}/proj/adokit")
    result = driver.run(world, ["install"])

    output = _output(result)
    calls = _ssh_calls(log)
    assert result.returncode == 0, output
    assert calls, output
    assert all("git@ssh.dev.azure.com" in call for call in calls), calls


@pytest.mark.parametrize(
    "form",
    [
        f"git@ssh.dev.azure.com:v3/{_ORG}/proj/adokit",
        f"ssh://git@ssh.dev.azure.com/v3/{_ORG}/proj/adokit",
    ],
    ids=["scp", "url"],
)
def test_an_ado_v3_ssh_form_names_the_working_form(lifecycle_world: World, form: str) -> None:
    """#7291: the v3 form is still refused (rc and tree as on main), but the message
    echoes the input as typed and names the working form; running that printed hint
    installs over SSH."""
    world = lifecycle_world
    log = _serve_without_declaring(world)
    manifest_before = (world.project / "apm.yml").read_bytes()
    result = driver.run(world, ["install", form])

    output = _output(result)
    working = f"dev.azure.com/{_ORG}/proj/_git/adokit"
    # The console masks URL userinfo (credential_rendering), so a URL input is echoed
    # without its user; the suggested form carries none and prints whole.
    shown = form.replace("ssh://git@", "ssh://", 1)
    message = (
        f"'{shown}' is an Azure DevOps SSH clone URL, not a dependency form APM accepts. "
        f"Declare it as '{working}' and install it over SSH with: apm install {working} --ssh"
    )
    assert result.returncode != 0, output
    assert message in " ".join(output.split()), output
    assert (world.project / "apm.yml").read_bytes() == manifest_before
    assert not (world.project / "apm_modules").exists(), output

    hinted = driver.run(world, ["install", working, "--ssh"])
    hinted_output = _output(hinted)
    assert hinted.returncode == 0, hinted_output
    assert (world.project / _PROMPT).is_file(), hinted_output
    assert any("ssh.dev.azure.com" in call for call in _ssh_calls(log)), hinted_output
    data = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    assert data["dependencies"]["apm"], data
