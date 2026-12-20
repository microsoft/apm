"""Cloud F cross-version harness (VER #7352 prep): two apm binaries on ONE hermetic world.

Run from a repo worktree as a lifecycle scenario (copied into tests/lifecycle/scenarios/):
  APM_LIFECYCLE_DRIVER=binary APM_BINARY_PATH=<new> XVER_OLD=<old apm> XVER_NEW=<new apm>
  XVER_LOG=<jsonl> [XVER_STEPS=<json file>] pytest tests/lifecycle/scenarios/test_xver_cloudf.py

Each step runs through Scenario.run (before/after observation, exit contract, I1-I9 and Law C
via check_cross_cutting) with APM_BINARY_PATH switched to that step's binary. rc, stdout and
stderr are logged apart, with the binary, its --version and the changed durable paths. Every
"Run '<apm ...>'" / "run '<apm ...>' again" hint is executed VERBATIM (shlex only, same cwd,
no added flag) under the same oracles; a hint that cannot reach its outcome is a B5 FAIL.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shlex
import subprocess
from pathlib import Path

import pytest

from tests.lifecycle import driver
from tests.lifecycle.oracles import check_cross_cutting
from tests.lifecycle.scenarios._kit import Scenario, StepModel, changed_paths
from tests.lifecycle.world import use_policy
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner

pytestmark = [pytest.mark.e2e, pytest.mark.requires_apm_binary, pytest.mark.home_harnesses]

OLD = os.environ.get("XVER_OLD", "")
NEW = os.environ.get("XVER_NEW", "")
LOG = os.environ.get("XVER_LOG", "")
_HINT = re.compile(r"[Rr]un '(apm .+?)'(?= again| to |, then|[.,;)]|\s*$)", re.M)
# Default legs: (actor, command line). "old"/"new" pick the binary. Override with XVER_STEPS.
_WRITE = ["install p-exec", "approve p-exec", "install"]
_READ = ["install", "install", "audit --ci"]
_READ_USER = ["install", "install", "list"]  # apm audit has no user-scope form


def _default(scope: str) -> dict[str, list[tuple[str, str]]]:
    read = _READ_USER if scope == "user" else _READ
    return {
        "up": [("old", s) for s in _WRITE] + [("new", s) for s in read],
        "down": [("new", s) for s in _WRITE] + [("old", s) for s in read],
    }


def _legs(scope: str) -> dict[str, list[tuple[str, str]]]:
    """XVER_STEPS: {"up": [[actor, line], ...], "down": [...]} or keyed by scope first."""
    path = os.environ.get("XVER_STEPS")
    if not path:
        return _default(scope)
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    data = data.get(scope, data)
    return {k: [tuple(step) for step in v] for k, v in data.items()}


@contextlib.contextmanager
def _binary(path: str):
    saved = os.environ.get("APM_BINARY_PATH")
    os.environ["APM_BINARY_PATH"] = path
    try:
        yield
    finally:
        if saved is None:
            os.environ.pop("APM_BINARY_PATH", None)
        else:
            os.environ["APM_BINARY_PATH"] = saved


def _version(path: str) -> str:
    out = subprocess.run([path, "--version"], capture_output=True, text=True, check=False)
    return out.stdout.strip().splitlines()[-1] if out.stdout.strip() else f"rc={out.returncode}"


def _log(record: dict) -> None:
    if LOG:
        with open(LOG, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, sort_keys=True) + "\n")


def _run_verbatim(scenario: Scenario, printed: str, label: str):
    """Run a printed hint exactly as printed, in the cwd of the command that printed it."""
    argv = shlex.split(printed)
    assert argv and argv[0] == "apm", printed
    args = tuple(argv[1:])
    op = scenario.operation(args)
    requested = scenario.requested(args)
    model = StepModel(requested, scenario.kinds, False, {}, scenario.expected_seen)
    before = scenario.observe()
    runner = ApmLifecycleRunner(driver.driver_command(), timeout_seconds=driver.TIMEOUT_SECONDS)
    cwd = driver.command_cwd(scenario.world, scenario.scope)
    result = runner.run(args, cwd=cwd, env=scenario.world.env)
    for hook in driver.OUTPUT_HOOKS:
        hook(args, result, scenario.scope)
    after = scenario.observe()
    check_cross_cutting(before, after, result, model, op)
    scenario._advance(op, args, requested, result)
    _log({"leg": label, "hint": printed, "argv": list(argv), "rc": result.returncode,
          "stdout": result.stdout, "stderr": result.stderr,
          "changed": sorted(changed_paths(before.artifacts, after.artifacts))})
    return result


@pytest.mark.parametrize("scope", ["project", "user"])
@pytest.mark.parametrize("direction", ["up", "down"])
def test_cross_version(lifecycle_world, direction: str, scope: str) -> None:
    assert OLD and NEW, "set XVER_OLD and XVER_NEW"
    assert os.geteuid() != 0, "run non-root"
    binaries = {"old": OLD, "new": NEW}
    versions = {k: _version(v) for k, v in binaries.items()}
    label = f"{direction}-{scope}"
    _log({"leg": label, "versions": versions})
    use_policy(lifecycle_world, "allow")
    scenario = Scenario(
        lifecycle_world, ["p-exec"], scope=scope, targets=("claude", "copilot"), policy="allow"
    )
    for actor, line in _legs(scope)[direction]:
        with _binary(binaries[actor]):
            step = scenario.run(line)
            result = step.result
            _log({"leg": label, "actor": actor, "version": versions[actor], "cmd": step.line,
                  "rc": result.returncode, "stdout": result.stdout, "stderr": result.stderr,
                  "changed": sorted(step.changed)})
            for printed in _HINT.findall(result.stdout + "\n" + result.stderr):
                _run_verbatim(scenario, printed, f"{label}/{actor}/hint")
    scenario.finish()
