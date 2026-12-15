"""User-scope skills land once in a folder each selected harness reads (#5831).

PROMISE: P-INV-I5 -- `apm install -g` writes OpenCode skills to the shared
~/.agents/skills, which OpenCode reads, not to a separate
~/.config/opencode/skills copy; a copy an earlier version wrote there is removed
only when byte-identical, an edited one is kept and named; when one selected
harness reads a skill from two written folders, one informational line names
the harness and the folders (source: issue #5831 record 7679499537).
CELL: OP=install SRC=local PRIM=skill SCOPE=user GATE=policy-allow
TGT={claude+copilot+cursor+opencode, copilot+cursor}.
"""

from __future__ import annotations

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.world import use_policy
from tests.lifecycle.world.contract import World

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I1", "P-INV-I5"),
]

_ALL = ("claude", "copilot", "cursor", "opencode")
_OPENCODE = ".config/opencode/skills/p-skill/SKILL.md"
_SHARED = ".agents/skills/p-skill/SKILL.md"
_CLAUDE = ".claude/skills/p-skill/SKILL.md"
_OVERLAP = "[i] A harness reads the same skill from more than one folder:"


def _user(world: World, targets: tuple[str, ...]) -> str:
    use_policy(world, "allow")
    manifest = world.apm_home / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["targets"] = list(targets)
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    return world.packages["p-skill"].spec


def _install(world: World, *args: str):
    return driver.run(world, ("install", *args), scope="user")


def _overlap_lines(stdout: str) -> list[str]:
    return [line.strip() for line in stdout.splitlines() if line.strip().startswith(_OVERLAP)]


def _lock_text(world: World) -> str:
    return (world.apm_home / "apm.lock.yaml").read_text(encoding="utf-8")


def test_a_user_install_writes_skills_once_to_folders_each_harness_reads(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    spec = _user(world, _ALL)

    result = _install(world, spec)

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert not (world.home / _OPENCODE).exists(), result.stdout
    assert (world.home / _SHARED).is_file(), result.stdout
    assert (world.home / _CLAUDE).is_file(), result.stdout
    assert ".config/opencode/skills" not in _lock_text(world)
    lines = _overlap_lines(result.stdout)
    assert len(lines) == 1, result.stdout
    assert "cursor (~/.agents/skills, ~/.claude/skills)" in lines[0], lines
    assert "opencode (~/.agents/skills, ~/.claude/skills)" in lines[0], lines
    assert "copilot" not in lines[0] and "claude (" not in lines[0], lines


@pytest.mark.parametrize("targets", [("copilot", "cursor"), ("opencode",)], ids="+".join)
def test_no_overlap_line_prints_when_each_harness_reads_one_written_folder(
    lifecycle_world: World, targets: tuple[str, ...]
) -> None:
    world = lifecycle_world
    spec = _user(world, targets)

    result = _install(world, spec)

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert _overlap_lines(result.stdout) == [], result.stdout
    assert not (world.home / _OPENCODE).exists(), result.stdout


def test_a_reinstall_removes_an_identical_earlier_opencode_copy(lifecycle_world: World) -> None:
    world = lifecycle_world
    spec = _user(world, _ALL)
    earlier = _install(world, spec, "--legacy-skill-paths")
    assert earlier.returncode == 0, (earlier.stdout, earlier.stderr)
    assert (world.home / _OPENCODE).is_file(), earlier.stdout

    result = _install(world)

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert not (world.home / _OPENCODE).exists(), result.stdout
    assert (world.home / _SHARED).is_file(), result.stdout
    assert ".config/opencode/skills" not in _lock_text(world)


def test_a_reinstall_keeps_and_names_an_edited_earlier_opencode_copy(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    spec = _user(world, _ALL)
    earlier = _install(world, spec, "--legacy-skill-paths")
    assert earlier.returncode == 0, (earlier.stdout, earlier.stderr)
    edited = (world.home / _OPENCODE).read_text(encoding="utf-8") + "\nMy own note.\n"
    (world.home / _OPENCODE).write_text(edited, encoding="utf-8")

    result = _install(world)

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert (world.home / _OPENCODE).read_text(encoding="utf-8") == edited
    assert ".config/opencode/skills/p-skill" in output, output
    assert "[x]" not in output, output
    assert (world.home / _SHARED).is_file(), output


# #6254: a user-scope local bundle (p-pack carries one skill) is a side door past
# the install finalize phase and the regular stale cleanup.
_BUNDLE_TARGETS = ("--target", "claude,cursor,opencode")
_PACK_OPENCODE = ".config/opencode/skills/p-pack/SKILL.md"
_PACK_SHARED = ".agents/skills/p-pack/SKILL.md"


def _install_bundle(world: World, *args: str):
    use_policy(world, "allow")
    bundle = world.packages["p-pack:bundle"].spec
    return _install(world, bundle, *_BUNDLE_TARGETS, *args)


def test_a_user_bundle_install_names_a_harness_reading_a_skill_twice(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world

    result = _install_bundle(world)

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert (world.home / _PACK_SHARED).is_file(), result.stdout
    lines = _overlap_lines(result.stdout)
    assert len(lines) == 1, result.stdout
    assert "cursor (~/.agents/skills, ~/.claude/skills)" in lines[0], lines
    assert "opencode (~/.agents/skills, ~/.claude/skills)" in lines[0], lines


def test_a_user_bundle_reinstall_removes_an_identical_earlier_opencode_copy(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    earlier = _install_bundle(world, "--legacy-skill-paths")
    assert earlier.returncode == 0, (earlier.stdout, earlier.stderr)
    assert (world.home / _PACK_OPENCODE).is_file(), earlier.stdout

    result = _install_bundle(world)

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert not (world.home / _PACK_OPENCODE).exists(), result.stdout
    assert (world.home / _PACK_SHARED).is_file(), result.stdout
    assert ".config/opencode/skills" not in _lock_text(world)


def test_a_user_bundle_reinstall_keeps_and_names_an_edited_earlier_opencode_copy(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    earlier = _install_bundle(world, "--legacy-skill-paths")
    assert earlier.returncode == 0, (earlier.stdout, earlier.stderr)
    edited = (world.home / _PACK_OPENCODE).read_text(encoding="utf-8") + "\nMy own note.\n"
    (world.home / _PACK_OPENCODE).write_text(edited, encoding="utf-8")

    result = _install_bundle(world)

    output = result.stdout + result.stderr
    assert (world.home / _PACK_OPENCODE).read_text(encoding="utf-8") == edited
    assert ".config/opencode/skills/p-pack" in output, output
    assert (world.home / _PACK_SHARED).is_file(), output
