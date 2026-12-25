"""P-INV-I9: install names each missing context link once across targets (#7252).

CELL: OP=install SRC=local PRIM=instruction,agent SCOPE=project TGT=copilot,claude
"""

from __future__ import annotations

import hashlib

import pytest

from tests.lifecycle import driver
from tests.lifecycle.world import World
from tests.utils.lifecycle_state import LifecycleStateSnapshot
from tests.utils.local_package import LocalPackageFactory

pytestmark = [pytest.mark.e2e, pytest.mark.integration, pytest.mark.promise("P-INV-I9")]

_TARGETS = ("copilot", "claude")
_LINK = "[ctx](../context/missing.context.md)"
_RULE = "---\ndescription: rules\napplyTo: '**'\n---\n"
_AGENT = "---\nname: helper\ndescription: helper\n---\n"


def test_install_reports_each_source_link_once_even_on_reinstall(lifecycle_world: World) -> None:
    world = lifecycle_world
    factory = LocalPackageFactory(world.root / "context-links")
    package = factory.create("shared")
    body = (
        f"`[example](../context/missing.context.md)` then {_LINK} and {_LINK}\n"
        "[guide](../README.md) [anchor](gone.context.md#part) [query](gone.context.md?v=1)\n"
    )
    agent = _AGENT + "[caf\u00e9](../context/missing.context.md)\n"
    factory.add_instruction(package, "rules", _RULE + body)
    factory.add_agent(package, "helper", agent)
    expected = {
        ".github/instructions/rules.instructions.md": _RULE + body,
        ".claude/rules/rules.md": '---\npaths:\n  - "**"\n---\n\n' + body,
        ".github/agents/helper.agent.md": agent,
        ".claude/agents/helper.md": agent,
    }
    argv = ["install", str(package.root), "--target", ",".join(_TARGETS)]
    before = LifecycleStateSnapshot.capture(world.project, targets=_TARGETS)
    assert not before.deployment_records
    for flags in ([], ["--verbose"]):
        result = driver.run(world, [*argv, *flags])
        output = result.stdout + result.stderr
        assert result.returncode == 0, output
        warnings = [line for line in output.splitlines() if "Referenced file not found" in line]
        assert len(warnings) == len(set(warnings)) == 3, output
        assert sum("rules.instructions.md" in line for line in warnings) == 2
        assert sum("helper.agent.md" in line for line in warnings) == 1
        assert all(line.isascii() for line in warnings)
        assert all(
            "Referenced file not found: ../context/missing.context.md" in line for line in warnings
        )
        assert sum("(in link 'ctx')" in line for line in warnings) == 2
        assert sum("occurrence 2" in line for line in warnings) == 1
        assert any("(in link 'caf?')" in line for line in warnings)
        after = LifecycleStateSnapshot.capture(world.project, targets=_TARGETS)
        if flags:
            assert after.lockfile_bytes == before.lockfile_bytes
            assert after.files == before.files
        before = after

    assert {row.locator.value: row.content_hash for row in after.deployment_records} == {
        path: "sha256:" + hashlib.sha256(text.encode()).hexdigest()
        for path, text in expected.items()
    }
    for path, text in expected.items():
        assert (world.project / path).read_bytes() == text.encode()
    audit = driver.run(world, "audit --ci")
    assert audit.returncode == 0, audit.stdout + audit.stderr
    assert "missing.context.md" not in audit.stdout + audit.stderr

    # Once the author ships the target the warning disappears.
    target = package.root / ".apm" / "context" / "missing.context.md"
    target.parent.mkdir(exist_ok=True)
    target.write_text("# Found\n", encoding="ascii")
    fixed = driver.run(world, argv)
    assert fixed.returncode == 0, fixed.stdout + fixed.stderr
    assert "Referenced file not found" not in fixed.stdout + fixed.stderr
    repaired = LifecycleStateSnapshot.capture(world.project, targets=_TARGETS)
    assert repaired.lockfile_bytes != after.lockfile_bytes
    assert all(
        b"](../context/missing.context.md)" not in (world.project / path).read_bytes()
        for path in expected
    )
