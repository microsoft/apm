"""Two harnesses sharing one user root outside HOME are refused before any write (#7543).

PROMISE: P-INV-I7 -- ``apm install -g`` refuses, writing nothing, when the Claude and
Copilot user roots (``CLAUDE_CONFIG_DIR``, ``COPILOT_HOME``) resolve to one folder
outside ``$HOME``: v1.0.0 never installed there. ``install -g --frozen`` and
``apm audit --ci`` give the same refusal (I3), and the printed way out converges.
A single root outside HOME, and a folder the two share inside HOME, install as before.
CELL: OP=install,audit SCOPE=user SRC=local PRIM=hook+skill+agent
ROOT={shared outside HOME, one outside HOME, shared inside HOME}
OWNER: integration/user_root_paths.py refuse_shared_root_outside_home
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.lifecycle import driver, law_c
from tests.lifecycle.world import World, use_policy

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.lifecycle_smoke,
    pytest.mark.skipif(os.name == "nt", reason="POSIX user roots"),
    pytest.mark.promise("P-INV-I7", "P-INV-I3", "P-INV-I9"),
]

_HOOK = (
    '{"hooks": {"PreToolUse": [{"matcher": "Bash", '
    '"hooks": [{"type": "command", "command": "bash ./scripts/p.sh"}]}]}}\n'
)
_REFUSAL = "a folder outside your home folder; two harnesses cannot share one user root there"


def _said(result) -> str:
    return " ".join(f"{result.stdout} {result.stderr}".split())


def _package(world: World) -> Path:
    """A hook, a skill and an agent, so each harness root would receive files."""
    root = world.root / "p-hooked"
    (root / ".apm/hooks/scripts").mkdir(parents=True)
    (root / ".apm/hooks/pre.json").write_text(_HOOK, encoding="ascii")
    (root / ".apm/hooks/scripts/p.sh").write_text("#!/bin/bash\nexit 0\n", "ascii")
    skill = root / ".apm/skills/p-hooked/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: p-hooked\ndescription: Hooked.\n---\n\nUse.\n", "ascii")
    agent = root / ".apm/agents/p-hooked.agent.md"
    agent.parent.mkdir(parents=True)
    agent.write_text("---\ndescription: Hooked agent.\n---\n\nAct.\n", "ascii")
    (root / "apm.yml").write_text("name: p-hooked\nversion: 1.0.0\n", encoding="ascii")
    return root


def _declare(world: World, package: Path) -> None:
    (world.apm_home / "apm.yml").write_text(
        "name: user\nversion: 1.0.0\ntargets: [claude, copilot]\n"
        f"dependencies:\n  apm:\n    - {package}\n"
        f"executables:\n  allow:\n    {package}: {{hooks: true}}\n",
        encoding="ascii",
    )


def _durable(roots: dict[str, Path]) -> dict[tuple[str, str], str]:
    """Every file under *roots* and its fingerprint, the per-process lock files excepted."""
    return {
        (root_id, entry.relative_path): entry.fingerprint
        for root_id, snapshot in law_c.capture(roots).items()
        for entry in snapshot.entries
        if Path(entry.relative_path).name not in law_c.PER_PROCESS_NAMES
    }


def _point(world: World, claude: Path, copilot: Path) -> None:
    for path in (claude, copilot):
        path.mkdir(parents=True, exist_ok=True)
    world.env["CLAUDE_CONFIG_DIR"] = str(claude)
    world.env["COPILOT_HOME"] = str(copilot)


def test_claude_and_copilot_sharing_a_root_outside_home_are_refused(
    lifecycle_world: World,
) -> None:
    """Installed with both roots in HOME, then both pointed at one folder outside it:
    install, --frozen and audit refuse with one line and write nothing; the printed way
    out (keep them inside the home folder) converges."""
    world = lifecycle_world
    use_policy(world, "allow")
    _declare(world, _package(world))
    installed = driver.run(world, ("install",), scope="user")
    assert installed.returncode == 0, _said(installed)
    shared = world.root / "outside" / "shared"
    _point(world, shared, shared)
    roots = {"home": world.home, "shared": shared}
    before = _durable(roots)

    refusals = [
        driver.run(world, ("install",), scope="user"),
        driver.run(world, ("install", "--frozen"), scope="user"),
        driver.run(world, ("audit", "--ci"), scope="apm-home"),
    ]
    for refused in refusals:
        text = _said(refused)
        assert refused.returncode == 1, text
        assert text.count(_REFUSAL) == 1, text  # I9: one line; I3: the same answer
        assert f"both point at {shared.resolve()}" in text, text
        assert "Point CLAUDE_CONFIG_DIR and COPILOT_HOME at different folders" in text, text
        assert _durable(roots) == before, text  # I7: nothing written

    # The printed way out (keep both roots inside the home folder), then the same command.
    del world.env["CLAUDE_CONFIG_DIR"], world.env["COPILOT_HOME"]
    again = driver.run(world, ("install",), scope="user")
    assert again.returncode == 0, _said(again)
    assert _durable(roots) == before, _said(again)  # I2: back where it was, no bytes moved
    frozen = driver.run(world, ("install", "--frozen"), scope="user")
    audited = driver.run(world, ("audit", "--ci"), scope="apm-home")
    assert (frozen.returncode, audited.returncode) == (0, 0), _said(frozen) + _said(audited)


@pytest.mark.parametrize("layout", ["one-outside", "shared-inside"])
def test_one_root_outside_home_or_a_root_shared_inside_installs_as_before(
    lifecycle_world: World, layout: str
) -> None:
    world = lifecycle_world
    use_policy(world, "allow")
    _declare(world, _package(world))
    if layout == "one-outside":
        _point(world, world.root / "outside" / "claude", world.home / ".copilot")
    else:
        shared = world.home / ".shared"
        _point(world, shared, shared)
    installed = driver.run(world, ("install",), scope="user")
    assert installed.returncode == 0, _said(installed)
    assert _REFUSAL not in _said(installed), _said(installed)
