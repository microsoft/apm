"""A tool guard declared with Claude tool names runs on Gemini CLI's tools.

PROMISE: P-LAW-hooks.translatable_guard_kept -- a hook guard with a documented
native rendering runs on the target for exactly the documented tools: a
``PreToolUse`` guard on ``Bash`` is written for Gemini as a ``BeforeTool``
guard on ``run_shell_command``, the name Gemini CLI gives its shell tool, and
a ``|``-separated matcher is translated name by name.
CELL: OP=install SRC=local PRIM=hook TARGET=gemini SCOPE=project
"""

from __future__ import annotations

import json

import pytest

from tests.lifecycle import driver
from tests.lifecycle.world import World
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise("P-LAW-hooks.translatable_guard_kept"),
]


def _install_guard(world: World, event: str, matcher: str) -> None:
    """Install, approve and reinstall a package whose only hook guards *matcher*."""
    factory = LocalPackageFactory(world.root / "gemini-matchers")
    package = factory.create("t-gemini-guard", version="1.0.0")
    hooks = package.root / ".apm" / "hooks"
    hooks.mkdir(parents=True, exist_ok=True)
    scripts = package.root / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    (scripts / "check.sh").write_text("#!/bin/sh\nexit 0\n", encoding="ascii")
    declared = {
        "hooks": {
            event: [
                {
                    "matcher": matcher,
                    "hooks": [{"type": "command", "command": "./scripts/check.sh"}],
                }
            ]
        }
    }
    (hooks / "guard.json").write_text(json.dumps(declared), encoding="ascii")
    for argv in (
        ["install", str(package.root), "--target", "gemini"],
        ["approve", str(package.root)],
    ):
        parked = driver.run(world, argv)
        assert parked.returncode == 0, parked.stdout + parked.stderr
    result = driver.run(world, ["install", "--target", "gemini"])
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    ("event", "matcher", "native_event", "expected"),
    [
        ("PreToolUse", "Bash", "BeforeTool", "run_shell_command"),
        ("PostToolUse", "Edit|Write", "AfterTool", "replace|write_file"),
        ("PreToolUse", "run_shell_command", "BeforeTool", "run_shell_command"),
    ],
    ids=["claude-shell-name", "claude-alternatives", "gemini-name-unchanged"],
)
def test_a_tool_guard_is_written_with_gemini_tool_names(
    lifecycle_world: World, event: str, matcher: str, native_event: str, expected: str
) -> None:
    _install_guard(lifecycle_world, event, matcher)
    settings = lifecycle_world.project / ".gemini" / "settings.json"
    written = json.loads(settings.read_text("utf-8"))["hooks"]
    assert sorted(written) == [native_event], written
    assert [entry["matcher"] for entry in written[native_event]] == [expected]
