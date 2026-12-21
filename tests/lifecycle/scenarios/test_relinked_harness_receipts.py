"""After a layout change, the next install writes its final state; --frozen writes nothing (#7537).

PROMISE: P-LAW-lockfile.frozen_preserves_bytes -- after a harness folder is
reached under a new spelling (``~/.claude`` moved into a dotfiles folder and
linked back, ``CLAUDE_CONFIG_DIR`` naming it) or targets narrow on a folder two
harnesses share, the ``apm install -g`` that follows records one spelling per
deployed file, and ``apm install -g --frozen`` changes no byte, with
``apm audit --ci`` agreeing (I2, I3).
CELL: OP=install FROZEN SRC=local PRIM=skill+hook SCOPE=user TGT=claude,copilot
OWNER: src/apm_cli/install/respelled_claims.py, src/apm_cli/core/receipt_frozen.py

Every cell runs under an org policy with ``enforcement: block``.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.world import World
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-INV-I2", "P-INV-I3", "P-LAW-lockfile.frozen_preserves_bytes"),
]

_POLICY = (
    'name: org\nversion: "1.0"\nenforcement: block\n'
    "compilation:\n  target:\n    allow:\n      - claude\n      - copilot\n"
)
_SKILL = "---\nname: t-plain\ndescription: Plain.\n---\n\nNo links here.\n"
_HOOK = {
    "hooks": {
        "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "echo guard"}]}]
    }
}
_VERIFIED = "verified against apm.lock.yaml"


def _text(result) -> str:
    return f"{result.stdout}\n{result.stderr}"


def _tree(root: Path) -> dict[str, bytes]:
    """Every regular file's bytes under *root*, followed through no link."""
    files = {}
    for dirpath, _dirs, names in os.walk(root):
        for name in names:
            path = Path(dirpath) / name
            if not path.is_symlink():
                files[path.as_posix()] = path.read_bytes()
    return files


def _ok(world: World, argv: list[str], scope: str = "user") -> str:
    result = driver.run(world, argv, scope=scope)
    output = _text(result)
    assert result.returncode == 0, f"{argv}: {output}"
    assert "no enforcement applied" not in output, output
    return output


def _declare(world: World, targets: list[str], *, hooked: bool) -> None:
    world.env.pop("APM_HOME", None)
    policy = world.root / "org-policy.yml"
    policy.write_text(_POLICY, encoding="utf-8")
    _ok(world, ["config", "set", "policy-source", str(policy)], "project")
    factory = LocalPackageFactory(world.root / "relink-packages")
    package = factory.create("t-plain", version="1.0.0")
    factory.add_skill(package, "t-plain", _SKILL)
    if hooked:
        factory.add_hook(package, "guard", _HOOK)
    world.apm_home.mkdir(parents=True, exist_ok=True)
    _manifest(world, targets, package.root)


def _manifest(world: World, targets: list[str], package: Path | None = None) -> None:
    path = world.apm_home / "apm.yml"
    if package is None:
        package = Path(yaml.safe_load(path.read_text(encoding="utf-8"))["dependencies"]["apm"][0])
    manifest = {
        "name": "user",
        "version": "1.0.0",
        "targets": targets,
        "dependencies": {"apm": [package.as_posix()]},
    }
    path.write_text(yaml.safe_dump(manifest), encoding="utf-8")


def _claimed(world: World) -> list[str]:
    lock = yaml.safe_load((world.apm_home / "apm.lock.yaml").read_text(encoding="utf-8"))
    return sorted(
        path for dep in lock.get("dependencies", []) for path in dep.get("deployed_files", [])
    )


@pytest.mark.parametrize("layout", ["relinked", "unmoved", "no-config-dir"])
def test_a_relinked_claude_folder_keeps_one_spelling_and_frozen_writes_nothing(
    lifecycle_world: World, layout: str
) -> None:
    """Red on main 6f0a7b47 for "relinked": the install after the move keeps the old
    ``.claude/...`` claims beside ``dotfiles/claude/...`` ones, and the next --frozen
    rewrites a deployment receipt. "unmoved" and "no-config-dir" are controls."""
    world = lifecycle_world
    if layout == "no-config-dir":
        world.env.pop("CLAUDE_CONFIG_DIR", None)
    else:
        world.env["CLAUDE_CONFIG_DIR"] = str(world.home / ".claude")
    _declare(world, ["claude"], hooked=False)
    _ok(world, ["install"])
    if layout != "unmoved":
        real = world.home / "dotfiles" / "claude"
        real.parent.mkdir(parents=True)
        shutil.move(world.home / ".claude", real)
        os.symlink(real, world.home / ".claude")
    _ok(world, ["install"])

    skill = world.home / ".claude" / "skills" / "t-plain" / "SKILL.md"
    reaching = [path for path in _claimed(world) if path.endswith("/SKILL.md")]
    assert [(world.home / path).resolve() for path in reaching] == [skill.resolve()], reaching
    before = _tree(world.home)
    for _ in range(2):  # --frozen writes no byte, twice (I2)
        frozen = driver.run(world, ["install", "--frozen"], scope="user")
        assert frozen.returncode == 0, _text(frozen)
        assert _VERIFIED in frozen.stdout + frozen.stderr, _text(frozen)
        assert _tree(world.home) == before, _text(frozen)
    audit = driver.run(world, ["audit", "--ci"], scope="apm-home")
    assert audit.returncode == 0, _text(audit)  # I3


@pytest.mark.parametrize("folders", ["shared", "separate"])
def test_narrowing_targets_on_a_shared_folder_leaves_frozen_nothing_to_write(
    lifecycle_world: World, folders: str
) -> None:
    """CLAUDE_CONFIG_DIR == COPILOT_HOME, a hooked dependency, [claude, copilot] then
    [copilot]: red on main 6f0a7b47 for "shared" (the first --frozen rewrites a
    receipt, re-keying it from claude to copilot). "separate" is the control."""
    world = lifecycle_world
    shared = world.home / ".shared"
    claude = shared if folders == "shared" else world.home / ".claude-own"
    copilot = shared if folders == "shared" else world.home / ".copilot-own"
    for folder in {claude, copilot}:
        folder.mkdir(parents=True, exist_ok=True)
    world.env.update({"CLAUDE_CONFIG_DIR": str(claude), "COPILOT_HOME": str(copilot)})
    _declare(world, ["claude", "copilot"], hooked=True)
    _ok(world, ["install"])
    _manifest(world, ["copilot"])
    _ok(world, ["install"])

    before = _tree(world.home)
    for _ in range(2):  # --frozen writes no byte, twice (I2)
        frozen = driver.run(world, ["install", "--frozen"], scope="user")
        assert frozen.returncode == 0, _text(frozen)
        assert _VERIFIED in frozen.stdout + frozen.stderr, _text(frozen)
        assert _tree(world.home) == before, _text(frozen)
    audit = driver.run(world, ["audit", "--ci"], scope="apm-home")
    assert audit.returncode == 0, _text(audit)  # I3


def test_a_first_frozen_deploy_records_what_it_wrote(lifecycle_world: World) -> None:
    """Mutant guard (green on main by design, not a red-first trap): a fresh checkout
    (lock committed, nothing deployed, no receipt on this machine) --frozen deploys and
    records the files it wrote, so a later install that brings new package bytes
    overwrites them with no "Kept" line. Red under a receipt writer that persists
    nothing under --frozen."""
    world = lifecycle_world
    policy = world.root / "org-policy.yml"
    policy.write_text(_POLICY, encoding="utf-8")
    _ok(world, ["config", "set", "policy-source", str(policy)], "project")
    factory = LocalPackageFactory(world.root / "fresh-packages")
    package = factory.create("t-plain", version="1.0.0")
    source = factory.add_skill(package, "t-plain", _SKILL)
    manifest = {
        "name": "project",
        "version": "1.0.0",
        "targets": ["claude"],
        "dependencies": {"apm": [package.root.as_posix()]},
    }
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    (world.project / ".claude").mkdir(exist_ok=True)
    _ok(world, ["install"], "project")
    skill = world.project / ".claude" / "skills" / "t-plain" / "SKILL.md"
    assert skill.is_file()

    shutil.rmtree(world.project / ".claude" / "skills")
    shutil.rmtree(world.apm_home / "deployment-receipts")
    _ok(world, ["install", "--frozen"], "project")
    assert skill.is_file()

    changed = _SKILL + "\nA newer line.\n"
    source.write_text(changed, encoding="utf-8")
    output = _ok(world, ["install"], "project")
    assert "Kept" not in output, output
    assert skill.read_text(encoding="utf-8") == changed, output


def test_a_harness_folder_swapped_for_a_link_to_a_copy_leaves_frozen_nothing_to_write(
    lifecycle_world: World,
) -> None:
    """~/.agents replaced after the install by a link to a byte-identical copy (a
    dotfiles move): --frozen writes nothing. Red on main 3b47f627: the first frozen
    run rewrites a deployment receipt. Audit under a linked harness folder is #7481."""
    world = lifecycle_world
    _declare(world, ["copilot"], hooked=False)
    _ok(world, ["install"])
    agents = world.home / ".agents"
    copy = world.home / "dots-b" / "agents"
    copy.parent.mkdir()
    shutil.copytree(agents, copy, symlinks=True)
    shutil.rmtree(agents)
    os.symlink(copy, agents)

    before = _tree(world.home)
    for _ in range(2):  # --frozen writes no byte, twice (I2)
        frozen = driver.run(world, ["install", "--frozen"], scope="user")
        assert frozen.returncode == 0, _text(frozen)
        assert _VERIFIED in frozen.stdout + frozen.stderr, _text(frozen)
        assert _tree(world.home) == before, _text(frozen)
