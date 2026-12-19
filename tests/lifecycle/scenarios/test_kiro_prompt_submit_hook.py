"""A Copilot prompt-submit hook runs in Kiro (#7090).

PROMISE: P-LAW-hooks.written_event_is_documented -- every hook event APM
writes for a harness is one that harness documents: a hook declared on
Copilot's ``userPromptSubmitted`` is written for Kiro with the
``UserPromptSubmit`` trigger, the event the Claude target already writes for
the same file, and install no longer skips it or warns about it.
CELL: OP=install SRC=local PRIM=hook TARGET=kiro SCOPE=project
"""

from __future__ import annotations

import json

import pytest

from tests.lifecycle import driver
from tests.lifecycle.world import World
from tests.utils.apm_lifecycle_runner import CommandResult
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise("P-LAW-hooks.written_event_is_documented"),
]

# Older releases wrote the raw event and warned; later ones skip the entry.
WARNINGS = ("may not be recognized", "not a Kiro hook event")


def _install_prompt_hook(world: World, event: str) -> CommandResult:
    """Install, approve and reinstall a package whose only hook is declared on *event*."""
    factory = LocalPackageFactory(world.root / "r7090-kiro")
    package = factory.create("t-kiro-hook", version="1.0.0")
    hooks = package.root / ".apm" / "hooks"
    hooks.mkdir(parents=True, exist_ok=True)
    scripts = package.root / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    (scripts / "check.sh").write_text("#!/bin/sh\nexit 0\n", encoding="ascii")
    declared = {
        "version": 1,
        "hooks": {event: [{"type": "command", "bash": "./scripts/check.sh"}]},
    }
    (hooks / "prompt.json").write_text(json.dumps(declared), encoding="ascii")
    for argv in (
        ["install", str(package.root), "--target", "kiro"],
        ["approve", str(package.root)],
    ):
        parked = driver.run(world, argv)
        assert parked.returncode == 0, parked.stdout + parked.stderr
    result = driver.run(world, ["install", "--target", "kiro"])
    assert result.returncode == 0, result.stdout + result.stderr
    return result


@pytest.mark.parametrize(
    "event",
    ["userPromptSubmitted", "UserPromptSubmit"],
    ids=["copilot-spelling", "claude-spelling"],
)
def test_a_prompt_submit_hook_is_written_with_the_kiro_trigger(
    lifecycle_world: World, event: str
) -> None:
    result = _install_prompt_hook(lifecycle_world, event)
    written = sorted((lifecycle_world.project / ".kiro" / "hooks").glob("*.json"))
    assert len(written) == 1, written
    triggers = [hook["trigger"] for hook in json.loads(written[0].read_text("utf-8"))["hooks"]]
    assert triggers == ["UserPromptSubmit"]
    output = result.stdout + result.stderr
    assert not [warning for warning in WARNINGS if warning in output], output
