"""A user root outside HOME audits clean right after install (#7543).

PROMISE: P-INV-I3 -- after a clean ``apm install -g``, ``apm install -g --frozen``
and ``apm audit --ci`` agree and pass, whichever user-root variable the targets
honour points outside ``$HOME`` (``CLAUDE_CONFIG_DIR``, ``COPILOT_HOME``, ...), in
separate folders or one folder Claude and Copilot share. After narrowing the
targets, frozen installs write nothing and audit agrees (source: #7543 record v2).
CELL: OP=install,audit SCOPE=user SRC=local PRIM=hook+skill
ROOT={each USER_ROOT_VARIABLES variable outside HOME} x {separate, shared}, inside
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from apm_cli.integration.user_root_paths import USER_ROOT_VARIABLES
from tests.lifecycle import driver, law_c
from tests.lifecycle.known import KnownFailure
from tests.lifecycle.world import World, use_policy

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.lifecycle_smoke,
    pytest.mark.skipif(os.name == "nt", reason="POSIX user roots"),
    pytest.mark.promise("P-INV-I3", "P-INV-I2", "P-INV-I7"),
]

_HOOK = (
    '{"hooks": {"PreToolUse": [{"matcher": "Bash", '
    '"hooks": [{"type": "command", "command": "bash ./scripts/p.sh"}]}]}}\n'
)


def _said(result) -> str:
    return " ".join(f"{result.stdout} {result.stderr}".split())


def _package(world: World) -> Path:
    """A hook, a skill and an agent: every user root receives at least one file."""
    root = world.root / "p-hooked"
    (root / ".apm" / "hooks" / "scripts").mkdir(parents=True)
    (root / ".apm" / "hooks" / "pre.json").write_text(_HOOK, encoding="ascii")
    (root / ".apm" / "hooks" / "scripts" / "p.sh").write_text("#!/bin/bash\nexit 0\n", "ascii")
    skill = root / ".apm" / "skills" / "p-hooked" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: p-hooked\ndescription: Hooked.\n---\n\nUse.\n", "ascii")
    agent = root / ".apm" / "agents" / "p-hooked.agent.md"
    agent.parent.mkdir(parents=True)
    agent.write_text("---\ndescription: Hooked agent.\n---\n\nAct.\n", "ascii")
    (root / "apm.yml").write_text("name: p-hooked\nversion: 1.0.0\n", encoding="ascii")
    return root


def _declare(world: World, package: Path, targets: list[str]) -> None:
    listed = ", ".join(targets)
    (world.apm_home / "apm.yml").write_text(
        f"name: user\nversion: 1.0.0\ntargets: [{listed}]\n"
        f"dependencies:\n  apm:\n    - {package}\n"
        f"executables:\n  allow:\n    {package}: {{hooks: true}}\n",
        encoding="ascii",
    )


def _outside(world: World, target: str, folder: str) -> Path:
    """Point *target*'s user-root variable at *folder* outside HOME."""
    variable = USER_ROOT_VARIABLES[target]
    root = world.root / "outside" / folder
    root.mkdir(parents=True, exist_ok=True)
    world.env[variable.env_var] = str(root)
    return root / variable.xdg_subdir if variable.xdg_subdir else root


def _agree(world: World, roots: dict[str, Path]) -> None:
    """frozen writes nothing and passes; audit --ci passes; a repeat is a byte no-op."""
    before = law_c.capture(roots)
    frozen = driver.run(world, ("install", "--frozen"), scope="user")
    audited = driver.run(world, ("audit", "--ci"), scope="apm-home")
    assert frozen.returncode == 0, _said(frozen)
    assert audited.returncode == 0, _said(audited)
    assert law_c.capture(roots) == before, _said(frozen)
    again = driver.run(world, ("install",), scope="user")
    assert again.returncode == 0, _said(again)
    assert law_c.capture(roots) == before, _said(again)


@pytest.mark.parametrize("target", sorted(USER_ROOT_VARIABLES))
def test_a_user_root_outside_home_audits_clean(lifecycle_world: World, target: str) -> None:
    world = lifecycle_world
    use_policy(world, "allow")
    package = _package(world)
    root = _outside(world, target, target)
    _declare(world, package, [target])
    installed = driver.run(world, ("install",), scope="user")
    assert installed.returncode == 0, _said(installed)
    assert any(path.is_file() for path in root.rglob("*")), _said(installed)

    _agree(world, {"home": world.home, "outside": root})


_SHARED_ROOT_ATTRIBUTION = KnownFailure(
    "#7524",
    "audit reads Copilot's per-file hook in a folder Claude shares as a Claude hook",
    r"shared root: only content-integrity fails",
    kind="bug",
)


def _roots(world: World, layout: str) -> dict[str, Path]:
    if layout == "inside":
        return {"home": world.home}
    claude = _outside(world, "claude", "claude" if layout == "separate" else "shared")
    copilot = _outside(world, "copilot", "copilot" if layout == "separate" else "shared")
    return {"home": world.home, "claude": claude, "copilot": copilot}


def _narrow_to_copilot(world: World, package: Path, roots: dict[str, Path]) -> None:
    """After narrowing to Copilot, two frozen installs write nothing and audit agrees."""
    _declare(world, package, ["copilot"])
    narrowed = driver.run(world, ("install",), scope="user")
    assert narrowed.returncode == 0, _said(narrowed)
    before = law_c.capture(roots)
    for _ in range(2):
        frozen = driver.run(world, ("install", "--frozen"), scope="user")
        assert frozen.returncode == 0, _said(frozen)
        assert law_c.capture(roots) == before, _said(frozen)
    audited = driver.run(world, ("audit", "--ci"), scope="apm-home")
    assert audited.returncode == frozen.returncode, _said(audited)


@pytest.mark.parametrize("layout", ["separate", "inside"])
def test_claude_and_copilot_roots_outside_home_agree(lifecycle_world: World, layout: str) -> None:
    """Separate folders outside HOME, and the inside-HOME control: after a clean install
    and after narrowing to Copilot, frozen and audit agree and write nothing."""
    world = lifecycle_world
    use_policy(world, "allow")
    package = _package(world)
    roots = _roots(world, layout)
    _declare(world, package, ["claude", "copilot"])
    installed = driver.run(world, ("install",), scope="user")
    assert installed.returncode == 0, _said(installed)
    _agree(world, roots)
    _narrow_to_copilot(world, package, roots)


@_SHARED_ROOT_ATTRIBUTION.mark()
def test_claude_and_copilot_sharing_a_root_outside_home_agree(lifecycle_world: World) -> None:
    """One folder Claude and Copilot share outside HOME: drift is clean and frozen agrees
    (#7543). The only failure left is #7524's content-integrity reading of Copilot's
    per-file hook as a Claude hook; any other failing check makes this cell red."""
    world = lifecycle_world
    use_policy(world, "allow")
    package = _package(world)
    roots = _roots(world, "shared")
    _declare(world, package, ["claude", "copilot"])
    installed = driver.run(world, ("install",), scope="user")
    assert installed.returncode == 0, _said(installed)
    before = law_c.capture(roots)
    frozen = driver.run(world, ("install", "--frozen"), scope="user")
    assert frozen.returncode == 0, _said(frozen)
    assert law_c.capture(roots) == before, _said(frozen)

    audited = driver.run(world, ("audit", "--ci", "-f", "json", "--no-fail-fast"), scope="apm-home")

    report = json.loads(audited.stdout)
    failing = {check["name"]: check for check in report["checks"] if not check["passed"]}
    if failing:  # exactly #7524's one line; anything else is red, not a known failure
        assert set(failing) == {"content-integrity"}, failing
        (detail,) = failing["content-integrity"]["details"]
        assert detail.startswith("incomplete-coverage: claude:hooks/p-hooked-pre.json "), detail
        assert "requires nested handlers" in detail, detail
    assert audited.returncode == 0, f"shared root: only content-integrity fails: {failing}"


_SHARED_ROOT_NARROWED = KnownFailure(
    "#7556",
    "the first frozen re-keys the receipt until #7556 lands",
    r"shared root narrowed: the first frozen re-keys the receipt",
    kind="bug",
)


@_SHARED_ROOT_NARROWED.mark()
def test_narrowing_a_shared_root_outside_home_to_copilot_agrees(lifecycle_world: World) -> None:
    """One folder Claude and Copilot share outside HOME, narrowed to Copilot: frozen and
    audit --ci agree (#7543, QL 19:32). The one write left (#7556): the receipt still
    files Copilot's hook rows under Claude until the first frozen re-keys them; any
    other write, or a second-run write, makes this cell red. #7556 fixes it."""
    world = lifecycle_world
    use_policy(world, "allow")
    package = _package(world)
    roots = _roots(world, "shared")
    _declare(world, package, ["claude", "copilot"])
    installed = driver.run(world, ("install",), scope="user")
    assert installed.returncode == 0, _said(installed)
    _declare(world, package, ["copilot"])
    narrowed = driver.run(world, ("install",), scope="user")
    assert narrowed.returncode == 0, _said(narrowed)
    before = law_c.capture(roots)
    first = driver.run(world, ("install", "--frozen"), scope="user")
    assert first.returncode == 0, _said(first)
    settled = law_c.capture(roots)
    rekeyed = law_c.writes(before, settled)
    assert all(
        root == "home" and path.startswith(".apm/deployment-receipts/") and path.endswith(".json")
        for root, path, _ in rekeyed
    ), rekeyed
    second = driver.run(world, ("install", "--frozen"), scope="user")
    assert second.returncode == 0, _said(second)
    assert law_c.capture(roots) == settled, _said(second)

    audited = driver.run(world, ("audit", "--ci", "-f", "json", "--no-fail-fast"), scope="apm-home")

    report = json.loads(audited.stdout)
    failing = {check["name"]: check for check in report["checks"] if not check["passed"]}
    assert audited.returncode == second.returncode, failing
    assert not rekeyed, f"shared root narrowed: the first frozen re-keys the receipt {rekeyed}"
