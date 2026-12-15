"""A journey hint runs the command the CLI printed as one argv per word (#6575)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from tests.lifecycle import driver
from tests.lifecycle.journeys.test_journeys import JourneyRun

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-remediation-advice")]


@pytest.mark.parametrize(
    "path",
    [r"C:\Users\runner\home\.codex\AGENTS.md", "/home/runner/.codex/AGENTS.md"],
    ids=["windows", "posix"],
)
def test_a_hint_keeps_a_printed_path_as_one_argument(path: str) -> None:
    """A native C:\\ path survives the runner's POSIX shlex split intact."""
    printed = f"WARNING user_root_context: -- run 'apm audit --file {path}' to inspect\n"
    command = SimpleNamespace(result=SimpleNamespace(stdout=printed, stderr=""))
    stub = SimpleNamespace(outputs={1: [command]})
    stub._printed = lambda n: JourneyRun._printed(stub, n)
    hint = {"from": 1, "advice": "apm audit --file <path>", "values": {"<path>": "x"}}
    line, missing = JourneyRun._hint(stub, hint)
    assert missing == ""
    assert driver.command_args(line) == ("audit", "--file", path)
