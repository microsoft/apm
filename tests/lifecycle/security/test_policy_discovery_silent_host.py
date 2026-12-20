"""A policy host that never answers is waited on once per command (#7222).

PROMISE: P-OWN-policy-outcome-routing -- with no ``--policy`` and no
``APM_POLICY_SOURCE``, ``apm install`` discovers the org policy from the git
remote. When that host accepts connections but never answers, the command waits
for one policy fetch timeout, not one per discovery attempt, and then routes the
failed fetch as before: the existing warning and exit code 0 by default, or exit
code 1 under ``policy.fetch_failure_default: block``. A refused connection and an
answering host behave as before (source: the #7222 scope record).

CELL. OP=install x the policy host {silent, refusing, answering} x
fetch_failure_default {unset, block}. Every connection the CLI opens goes to a
local counting proxy (``tests/utils/counting_dead_proxy.py``); the daily update
check is pre-warmed so it is not counted.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest
import yaml

from apm_cli.policy._policy_http import POLICY_FETCH_TIMEOUT
from tests.lifecycle import driver
from tests.lifecycle.security.test_policy_source_selection import SOURCE_HOST, _document, _serve
from tests.lifecycle.world import World, use_policy
from tests.lifecycle.world.services import DENIED_PACKAGE
from tests.utils.apm_lifecycle_runner import CommandResult
from tests.utils.counting_dead_proxy import CountingDeadProxy
from tests.utils.host_split_proxy import HostSplitProxy

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise("P-OWN-policy-outcome-routing"),
]

_WARNING = (
    "[!] Could not fetch org policy from org:policy-allow/.github-private (Timeout fetching"
    " policy from policy-allow/.github-private); proceeding without policy enforcement."
)
_BLOCKED = (
    "Install blocked: no enforceable org policy was resolved (outcome=cache_miss_fetch_fail)"
    " and project apm.yml has policy.fetch_failure_default=block"
)


def _output(result: CommandResult) -> str:
    return result.stdout + result.stderr


def _installed_world(world: World, *, block: bool) -> None:
    """A project with an installed dependency whose org policy is discovered on github."""
    use_policy(world, "allow")
    world.env["APM_POLICY_DISABLE"] = "1"
    seeded = driver.run(world, ["install", world.packages["p-skill"].spec])
    del world.env["APM_POLICY_DISABLE"]
    assert seeded.returncode == 0, _output(seeded)
    if block:
        manifest = world.project / "apm.yml"
        data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
        data["policy"] = {"fetch_failure_default": "block"}
        manifest.write_text(yaml.safe_dump(data), encoding="utf-8")


def _route_through(world: World, proxy: CountingDeadProxy | HostSplitProxy) -> None:
    """Every connection of the next command goes to *proxy*; the update check is done."""
    stamp = Path(world.env["HOME"]) / ".cache" / "apm"
    stamp.mkdir(parents=True, exist_ok=True)
    (stamp / "last_version_check").touch()
    routed = proxy.child_environment(world.env)
    world.env.clear()
    world.env.update(routed)


def _install(world: World, proxy: CountingDeadProxy) -> tuple[CommandResult, float]:
    started = time.monotonic()
    result = driver.run(world, ["install"])
    return result, time.monotonic() - started


@pytest.mark.parametrize("block", [False, True], ids=["default", "fetch-failure-block"])
def test_a_silent_policy_host_is_waited_on_once_per_command(
    lifecycle_world: World, block: bool
) -> None:
    """Main asks the silent host 6 times (62 s) by default and 4 times (42 s) under block."""
    world = lifecycle_world
    _installed_world(world, block=block)
    proxy = CountingDeadProxy("silent")
    _route_through(world, proxy)
    try:
        first, first_elapsed = _install(world, proxy)
        first_contacts = proxy.connections
        second, second_elapsed = _install(world, proxy)
    finally:
        proxy.close()

    for result, elapsed in ((first, first_elapsed), (second, second_elapsed)):
        output = _output(result)
        assert elapsed < 2 * POLICY_FETCH_TIMEOUT, elapsed
        if block:
            assert result.returncode == 1, output
            assert _BLOCKED in output, output
        else:
            assert result.returncode == 0, output
            assert _WARNING in output, output
    # One contact per command: the second command asks the host again, once.
    assert first_contacts == 1, first_contacts
    assert proxy.connections == 2, proxy.connections


def test_a_refusing_policy_host_is_tried_as_before(lifecycle_world: World) -> None:
    """Control: a refused connection fails fast already; the attempts stay as on main (6)."""
    world = lifecycle_world
    _installed_world(world, block=False)
    proxy = CountingDeadProxy("closed")
    _route_through(world, proxy)
    try:
        result, _elapsed = _install(world, proxy)
    finally:
        proxy.close()

    output = _output(result)
    assert result.returncode == 0, output
    assert "(Connection error fetching policy from policy-allow/.github-private)" in output
    assert proxy.connections == 6, proxy.connections


def test_an_answering_policy_host_is_applied_as_before(lifecycle_world: World) -> None:
    """Control: an answering host's policy is fetched and enforced, as on main."""
    world = lifecycle_world
    use_policy(world, "deny-pkg")

    result = driver.run(world, ["install", world.packages[DENIED_PACKAGE].spec])

    assert result.returncode == 1, _output(result)
    assert "denied by pattern" in _output(result), _output(result)


@pytest.mark.parametrize("op", ["install-policy", "audit-policy-add"])
def test_an_answering_explicit_policy_applies_while_discovery_is_silent(
    lifecycle_world: World, op: str
) -> None:
    """Control (no fail-open): discovery's host B never answers while the explicit
    policy's host A answers. B is asked once, A's deny is enforced as on main, and the
    failed discovery is reported as on main."""
    world = lifecycle_world
    _installed_world(world, block=False)
    if op == "audit-policy-add":
        world.env["APM_POLICY_DISABLE"] = "1"
        seeded = driver.run(world, ["install", world.packages[DENIED_PACKAGE].spec])
        del world.env["APM_POLICY_DISABLE"]
        assert seeded.returncode == 0, _output(seeded)
    url = _serve(world, "deny.yml", _document("deny-pkg"))
    argv = {
        "install-policy": ["install", world.packages[DENIED_PACKAGE].spec, "--policy", url],
        "audit-policy-add": ["audit", "--ci", "--policy-add", url],
    }[op]
    proxy = HostSplitProxy(world.env["HTTPS_PROXY"], "api.github.com")
    _route_through(world, proxy)
    started = time.monotonic()
    try:
        result = driver.run(world, argv)
    finally:
        proxy.close()
    elapsed = time.monotonic() - started

    output = _output(result)
    # The lifecycle runner replays every read-only audit live (#4940): two commands.
    commands = 2 if op == "audit-policy-add" else 1
    assert proxy.silent_connections == commands, (proxy.silent_connections, output)
    assert elapsed < commands * 2 * POLICY_FETCH_TIMEOUT, elapsed
    assert result.returncode == 1, output
    assert any(e["host"] == SOURCE_HOST for e in world.services.egress_log()), "A never asked"
    assert ("denied by pattern" if op == "install-policy" else "dependency-denylist") in output
    assert "Timeout fetching policy from policy-allow/.github-private" in output, output
