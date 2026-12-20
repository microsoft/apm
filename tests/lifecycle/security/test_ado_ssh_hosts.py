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

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.security.test_policy_discovery_remote_port import _output
from tests.lifecycle.security.test_ported_origin_requests import (
    _ADO_KIT,
    _ado_ssh_world,
)
from tests.lifecycle.world import World
from tests.lifecycle.world.services import ADO_HOST

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise("P-OWN-host-reference-coordinates"),
]

_SERVER = "ado.lifecycle.test"
_PROMPT = ".github/prompts/review.prompt.md"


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


def test_an_ado_server_ssh_dependency_clones_from_its_server(lifecycle_world: World) -> None:
    """#7288: red on main, where the clone went to git@ssh.dev.azure.com with no port.
    Here SSH goes to the declared server on port 2222, and nothing asks
    ssh.dev.azure.com."""
    world = lifecycle_world
    world.env["ADO_HOST"] = _SERVER
    log = _ado_ssh_world(world, f"ssh://git@{_SERVER}:2222/{_ADO_KIT.split('/')[0]}/proj/adokit")
    result = driver.run(world, ["install"])

    output = _output(result)
    calls = _ssh_calls(log)
    assert result.returncode == 0, output
    assert (world.project / _PROMPT).is_file(), output
    assert calls, output
    assert all(f"-p 2222 git@{_SERVER} " in f"{call} " for call in calls), calls
    assert not any("ssh.dev.azure.com" in call for call in calls), calls


def test_an_ado_services_ssh_dependency_still_clones_from_ssh_dev_azure_com(
    lifecycle_world: World,
) -> None:
    """Control, equal on main: an Azure DevOps Services dependency over SSH clones from
    ssh.dev.azure.com with its v3 path."""
    world = lifecycle_world
    log = _ado_ssh_world(world, f"ssh://git@{ADO_HOST}/{_ADO_KIT.split('/')[0]}/proj/adokit")
    result = driver.run(world, ["install"])

    output = _output(result)
    calls = _ssh_calls(log)
    assert result.returncode == 0, output
    assert calls, output
    assert all("git@ssh.dev.azure.com" in call for call in calls), calls


@pytest.mark.parametrize(
    "form",
    [
        "git@ssh.dev.azure.com:v3/lifecycle/proj/adokit",
        "ssh://git@ssh.dev.azure.com/v3/lifecycle/proj/adokit",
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
    working = "dev.azure.com/lifecycle/proj/_git/adokit"
    assert result.returncode != 0, output
    assert form in output, output
    assert f"apm install {working} --ssh" in output, output
    assert (world.project / "apm.yml").read_bytes() == manifest_before
    assert not (world.project / "apm_modules").exists(), output

    hinted = driver.run(world, ["install", working, "--ssh"])
    hinted_output = _output(hinted)
    assert hinted.returncode == 0, hinted_output
    assert (world.project / _PROMPT).is_file(), hinted_output
    assert any("ssh.dev.azure.com" in call for call in _ssh_calls(log)), hinted_output
    data = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    assert data["dependencies"]["apm"], data
