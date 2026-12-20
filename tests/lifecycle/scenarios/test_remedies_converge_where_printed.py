"""A printed install remedy converges under CI (#7394).

A truthy ``CI`` makes a plain ``apm install`` frozen (req-lk-018), so every
install remedy printed there names ``--no-frozen``. ``apm approve``'s follow-up (one
package or ``--all``) and a frozen refusal's remedies, run as printed, reach a state
the next CI install accepts. Without ``CI`` the printed install is unchanged.
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.scenarios._kit import identity
from tests.lifecycle.world.contract import World
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-outcome.printed_remedy_converges", "P-INV-I8"),
]

_APPROVED = re.compile(r"Run '(apm install[^']*)' to deploy the approved executables")
_QUOTED = re.compile(r"'(apm [^']*)'")


def _output(result) -> str:
    return " ".join((result.stdout + result.stderr).split())


def _root(world: World, scope: str) -> Path:
    return world.apm_home if scope == "user" else world.project


def _declare(world: World, scope: str, *names: str) -> None:
    """Declare git packages *names* in the scope's apm.yml without installing them."""
    manifest = _root(world, scope) / "apm.yml"
    if manifest.is_file():
        data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
    else:
        project = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
        data = {"name": "user", "version": "1.0.0", "targets": project.get("targets")}
        manifest.parent.mkdir(parents=True, exist_ok=True)
    data.setdefault("dependencies", {})["apm"] = [world.packages[n].spec for n in names]
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")


def _run_verbatim(world: World, line: str, scope: str):
    """Run a printed command exactly as printed, from the scope's working directory
    (outside the driver, which would add its own scope flag)."""
    args = shlex.split(line)
    assert args[0] == "apm", line
    if scope == "user":
        driver.seed_world_homes(world)
    runner = ApmLifecycleRunner(driver.driver_command(), timeout_seconds=driver.TIMEOUT_SECONDS)
    return runner.run(
        tuple(args[1:]),
        cwd=driver.command_cwd(world, scope),
        env=driver.driver_env(world.env),
        scenario_id="lifecycle-printed-hint",
    )


def _parked(world: World, scope: str, *, ci: bool) -> None:
    """Install p-exec at *scope*: its executables park until approved."""
    if ci:
        world.env["CI"] = "1"
    _declare(world, scope, "p-exec:git")
    installed = driver.run(world, ["install"], scope=scope)
    assert installed.returncode == 0, _output(installed)
    assert (_root(world, scope) / "apm.lock.yaml").is_file(), _output(installed)


@pytest.mark.parametrize("ci", [True, False], ids=["ci", "no-ci"])
@pytest.mark.parametrize("which", ["package", "all"])
@pytest.mark.parametrize("scope", ["project", "user"])
def test_approve_prints_the_install_that_converges_in_its_environment(
    lifecycle_world: World, scope: str, which: str, ci: bool
) -> None:
    """Under CI approve's follow-up is the scoped `apm install --no-frozen`; run as
    printed it deploys, and the next CI install passes with nothing to do. Without CI
    the follow-up is the plain scoped install, as before. Red on main 6f0a7b47 under
    CI: the follow-up is `apm install`, which CI runs frozen and refuses."""
    world = lifecycle_world
    _parked(world, scope, ci=ci)
    target = ["--all"] if which == "all" else [identity(world, "p-exec:git")]

    approved = driver.run(world, ["approve", *target], scope=scope)

    output = _output(approved)
    assert approved.returncode == 0, output
    install = "apm install -g" if scope == "user" else "apm install"
    expected = f"{install} --no-frozen" if ci else install
    assert _APPROVED.findall(output) == [expected], output
    ran = _run_verbatim(world, expected, scope)
    assert ran.returncode == 0, _output(ran)
    again = driver.run(world, ["install"], scope=scope)
    assert again.returncode == 0, _output(again)
    assert "[x]" not in _output(again), _output(again)


@pytest.mark.parametrize("scope", ["project", "user"])
def test_every_remedy_of_a_ci_frozen_refusal_converges_as_printed(
    lifecycle_world: World, scope: str
) -> None:
    """Under CI the plain install after an approval is frozen and refused; every
    command the refusal prints, run as printed in order, converges, and the next CI
    install passes. A guard: it holds on main 6f0a7b47 too, and must keep holding now
    that every printed install takes its CI form."""
    world = lifecycle_world
    _parked(world, scope, ci=True)
    approved = driver.run(world, ["approve", identity(world, "p-exec:git")], scope=scope)
    assert approved.returncode == 0, _output(approved)

    refused = driver.run(world, ["install"], scope=scope)

    output = _output(refused)
    assert refused.returncode == 1, output
    advised = list(dict.fromkeys(_QUOTED.findall(output)))
    installs = [line for line in advised if line.startswith("apm install")]
    assert installs and all("--no-frozen" in shlex.split(line) for line in installs), advised
    for line in advised:
        ran = _run_verbatim(world, line, scope)
        assert ran.returncode == 0, (line, _output(ran))
    again = driver.run(world, ["install"], scope=scope)
    assert again.returncode == 0, _output(again)
