"""Org policy discovery reaches the git remote's exact origin, port included (#7236).

PROMISE: P-OWN-policy-outcome-routing -- with no ``--policy`` and no
``APM_POLICY_SOURCE``, ``apm install`` and ``apm audit --ci`` discover the org
policy from the git remote. A GitHub Enterprise Server remote on a non-default
HTTPS port (``https://host:8443/...``) is asked on that port and never on 443,
so its policy is found and enforced, and every request for that host stays on
that exact origin. A default-port remote makes the same contacts as before (source: the
#7236 scope record).

CELL. OP {install, audit --ci} x remote port {8443, default} x
fetch_failure_default {unset, block}, plus the #7231 silent-origin memo on the
ported origin. Every connection goes through a local front proxy that records
each CONNECT target with its port and refuses ``host:443``, as a GHES that
serves only 8443 does.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.world import World, use_policy
from tests.lifecycle.world.services import CHAIN_DENY, DENIED_PACKAGE, HOST_ALIASES, policy_org
from tests.utils.apm_lifecycle_runner import CommandResult
from tests.utils.host_split_proxy import HostSplitProxy

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise("P-OWN-policy-outcome-routing"),
]

_GHES = HOST_ALIASES["ghes"][0]
_PORTED = f"{_GHES}:8443"
_DEFAULT = f"{_GHES}:443"
# Main's contacts for a default-port GHES remote (measured on edcf0b0b; unchanged).
_DEFAULT_PORT_CONTACTS = 2
_SENTINEL = "ghp_" + "LifecyclePortedOriginSentinel".ljust(36, "0")


def _output(result: CommandResult) -> str:
    return result.stdout + result.stderr


def _ghes_remote(world: World, variant: str, port: str) -> None:
    """Make *variant* govern the project through a GHES remote (``:port`` or none)."""
    use_policy(world, variant)
    remote = f"https://{_GHES}{port}/{policy_org(variant)}/consumer.git"
    git = ("git", "-C", str(world.project), "remote", "set-url", "origin", remote)
    subprocess.run(git, env=world.env, check=True)


def _route_through(world: World, proxy: HostSplitProxy) -> None:
    """Every connection of the next command goes to *proxy*; the update check is done."""
    stamp = Path(world.env["HOME"]) / ".cache" / "apm"
    stamp.mkdir(parents=True, exist_ok=True)
    (stamp / "last_version_check").touch()
    routed = proxy.child_environment(world.env)
    world.env.clear()
    world.env.update(routed)


def _seed(world: World, spec: str) -> None:
    world.env["APM_POLICY_DISABLE"] = "1"
    seeded = driver.run(world, ["install", spec])
    del world.env["APM_POLICY_DISABLE"]
    assert seeded.returncode == 0, _output(seeded)


def _ghes_targets(proxy: HostSplitProxy) -> list[str]:
    return [target for target in proxy.targets if target.startswith(f"{_GHES}:")]


@pytest.mark.parametrize("op", ["install", "audit-ci"])
def test_a_ported_remote_finds_its_org_policy_on_that_port(lifecycle_world: World, op: str) -> None:
    """Red on main: discovery asked host:443 (install 4 contacts, audit 1) and the policy
    was never found. Here it asks host:8443 only, and the org's deny is enforced."""
    world = lifecycle_world
    _ghes_remote(world, "deny-pkg", ":8443")
    denied = world.packages[DENIED_PACKAGE].spec
    if op == "audit-ci":
        _seed(world, denied)
    argv = ["install", denied] if op == "install" else ["audit", "--ci"]
    proxy = HostSplitProxy(world.env["HTTPS_PROXY"], "", refused=(_DEFAULT,))
    _route_through(world, proxy)
    try:
        result = driver.run(world, argv)
    finally:
        proxy.close()

    output = _output(result)
    assert _DEFAULT not in proxy.targets, proxy.targets
    assert _PORTED in proxy.targets, proxy.targets
    assert result.returncode == 1, output
    assert ("denied by pattern" if op == "install" else "dependency-denylist") in output, output
    assert "proceeding without policy enforcement" not in output, output


def test_a_ported_policy_satisfies_fetch_failure_block(lifecycle_world: World) -> None:
    """Red on main (exit 1, nothing resolved): under fetch_failure_default: block an
    install succeeds once the :8443 policy is reachable."""
    world = lifecycle_world
    _ghes_remote(world, "deny-pkg", ":8443")
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["policy"] = {"fetch_failure_default": "block"}
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    proxy = HostSplitProxy(world.env["HTTPS_PROXY"], "", refused=(_DEFAULT,))
    _route_through(world, proxy)
    try:
        result = driver.run(world, ["install", world.packages["p-skill"].spec])
    finally:
        proxy.close()

    output = _output(result)
    assert result.returncode == 0, output
    assert "Install blocked" not in output, output
    assert set(_ghes_targets(proxy)) == {_PORTED}, proxy.targets
    assert (world.project / "apm.lock.yaml").is_file()


def test_a_default_port_remote_makes_the_same_contacts(lifecycle_world: World) -> None:
    """Control, equal on main: a remote with no port is asked on 443, once per
    policy candidate it looks up, and its deny is enforced as before."""
    world = lifecycle_world
    _ghes_remote(world, "deny-pkg", "")
    proxy = HostSplitProxy(world.env["HTTPS_PROXY"], "")
    _route_through(world, proxy)
    try:
        result = driver.run(world, ["install", world.packages[DENIED_PACKAGE].spec])
    finally:
        proxy.close()

    output = _output(result)
    assert result.returncode == 1, output
    assert "denied by pattern" in output, output
    assert _ghes_targets(proxy) == [_DEFAULT] * len(_ghes_targets(proxy)), proxy.targets
    assert len(_ghes_targets(proxy)) == _DEFAULT_PORT_CONTACTS, proxy.targets


def test_a_silent_ported_origin_is_waited_on_once(lifecycle_world: World) -> None:
    """The #7231 silent-origin memo holds on the ported origin: host:8443 never answers,
    the install asks it once, warns as before and exits 0."""
    world = lifecycle_world
    _ghes_remote(world, "allow", ":8443")
    proxy = HostSplitProxy(world.env["HTTPS_PROXY"], _PORTED, refused=(_DEFAULT,))
    _route_through(world, proxy)
    try:
        result = driver.run(world, ["install", world.packages["p-skill"].spec])
    finally:
        proxy.close()

    output = _output(result)
    assert result.returncode == 0, output
    assert "proceeding without policy enforcement" in output, output
    assert proxy.silent_connections == 1, proxy.targets
    assert _DEFAULT not in proxy.targets, proxy.targets


def test_every_request_for_the_ported_host_stays_on_its_origin(lifecycle_world: World) -> None:
    """Red on main: host:443 answers here, and main sent the policy request, as built
    for that host, there. Here nothing reaches host:443, and the request APM builds
    for the host arrives whole on :8443."""
    world = lifecycle_world
    _ghes_remote(world, "deny-pkg", ":8443")
    world.env["GITHUB_APM_PAT"] = _SENTINEL
    world.env["GITHUB_HOST"] = _GHES
    world.services.reset()
    proxy = HostSplitProxy(world.env["HTTPS_PROXY"], "")
    _route_through(world, proxy)
    try:
        result = driver.run(world, ["install", world.packages[DENIED_PACKAGE].spec])
    finally:
        proxy.close()

    output = _output(result)
    assert result.returncode == 1, output
    assert set(_ghes_targets(proxy)) == {_PORTED}, proxy.targets
    sent = [
        value for request in world.services.proxy.requests_to(_GHES) for _, value in request.headers
    ]
    assert any(_SENTINEL in value for value in sent), sent
    elsewhere = [
        request.host
        for request in world.services.proxy.observations
        if request.host != _GHES and any(_SENTINEL in value for _, value in request.headers)
    ]
    assert elsewhere == [], elsewhere
    assert _SENTINEL not in output


def test_a_ported_leaf_reads_its_extends_parent_on_the_same_origin(lifecycle_world: World) -> None:
    """Red on main: the leaf's shorthand ``extends:`` parent was read on host:443. Here
    the parent is read on host:8443 too, its deny applies, and nothing reaches 443."""
    world = lifecycle_world
    _ghes_remote(world, CHAIN_DENY, ":8443")
    world.env["GITHUB_APM_PAT"] = _SENTINEL
    world.env["GITHUB_HOST"] = _GHES
    world.services.reset()
    proxy = HostSplitProxy(world.env["HTTPS_PROXY"], "")
    _route_through(world, proxy)
    try:
        result = driver.run(world, ["install", world.packages[DENIED_PACKAGE].spec])
    finally:
        proxy.close()

    output = _output(result)
    assert result.returncode == 1, output
    assert "denied by pattern" in output, output
    assert set(_ghes_targets(proxy)) == {_PORTED}, proxy.targets
    paths = [request.path for request in world.services.proxy.requests_to(_GHES)]
    assert any(f"/{policy_org('deny-pkg')}/" in path for path in paths), paths
    elsewhere = [
        request.host
        for request in world.services.proxy.observations
        if request.host != _GHES and any(_SENTINEL in value for _, value in request.headers)
    ]
    assert elsewhere == [], elsewhere


_GITLAB = HOST_ALIASES["gitlab"][0]
_ADO = HOST_ALIASES["ado"][0]


@pytest.mark.parametrize(
    ("remote", "refused", "origin"),
    [
        (
            f"ssh://git@{_GITLAB}:2222/{HOST_ALIASES['gitlab'][1]}/consumer.git",
            f"{_GITLAB}:2222",
            f"{_GITLAB}:443",
        ),
        (
            f"ssh://git@{_ADO}:2222/{HOST_ALIASES['ado'][1]}/consumer",
            f"{_ADO}:2222",
            f"{_ADO}:443",
        ),
        (
            f"ssh://git@{_GHES}:2222/{policy_org('allow')}/consumer.git",
            f"{_GHES}:2222",
            _DEFAULT,
        ),
        (
            f"https://{_GITLAB}:8443/{HOST_ALIASES['gitlab'][1]}/consumer.git",
            f"{_GITLAB}:443",
            f"{_GITLAB}:8443",
        ),
    ],
    ids=["gitlab-ssh", "azure-devops-ssh", "ghes-ssh-control", "gitlab-https-control"],
)
def test_a_remote_policy_is_read_on_its_https_origin(
    lifecycle_world: World, remote: str, refused: str, origin: str
) -> None:
    """Org policy discovery reads policy on the remote's HTTPS origin for every host
    family: an ``ssh://host:2222`` remote's port is an SSH port, so policy is read on
    host:443, and an ``https://host:8443`` remote keeps 8443. Every configured value
    for the host reaches only that origin. The GitLab and Azure DevOps SSH cases are
    red on 362045b4 and on main; the GHES SSH and GitLab https cases are controls."""
    world = lifecycle_world
    world.env["GITHUB_APM_PAT"] = _SENTINEL
    world.env["GITLAB_APM_PAT"] = _SENTINEL
    world.env["ADO_APM_PAT"] = _SENTINEL
    use_policy(world, "deny-pkg")  # a git project with an origin, then this remote
    git = ("git", "-C", str(world.project), "remote", "set-url", "origin", remote)
    subprocess.run(git, env=world.env, check=True)
    host = origin.split(":", 1)[0]
    proxy = HostSplitProxy(world.env["HTTPS_PROXY"], "", refused=(refused,))
    _route_through(world, proxy)
    try:
        result = driver.run(world, ["install", world.packages["p-skill"].spec])
    finally:
        proxy.close()

    output = _output(result)
    contacted = {target for target in proxy.targets if target.startswith(f"{host}:")}
    assert contacted <= {origin}, (proxy.targets, output)
    assert refused not in proxy.targets, (proxy.targets, output)
    assert result.returncode == 0, output
    assert world.services.proxy.hosts_receiving(_SENTINEL) - {"github.com", "api.github.com"} <= {
        host
    }
    assert _SENTINEL not in output
