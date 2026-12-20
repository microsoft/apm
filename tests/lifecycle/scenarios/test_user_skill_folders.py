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

import re

import pytest
import yaml

from apm_cli.utils.path_security import is_link_stat
from tests.lifecycle import driver
from tests.lifecycle.oracles import removals_through_links
from tests.lifecycle.world import use_policy
from tests.lifecycle.world.contract import World
from tests.utils.artifact_snapshot import ArtifactSnapshotSet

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


def _home(world: World) -> ArtifactSnapshotSet:
    return ArtifactSnapshotSet.capture({"home": world.home})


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
    before = _home(world)

    result = _install(world)

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert not (world.home / _OPENCODE).exists(), result.stdout
    assert (world.home / _SHARED).is_file(), result.stdout
    assert ".config/opencode/skills" not in _lock_text(world)
    # Negative control of I10 (#6453): a plain legacy copy is removed, through no link.
    assert removals_through_links(before, _home(world)) == []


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
# the install finalize phase and the regular stale cleanup. Claude loads a packed
# bundle natively (#7186), so the side door runs for the other harnesses.
_BUNDLE_TARGETS = ("--target", "copilot,cursor,opencode")
_PACK_OPENCODE = ".config/opencode/skills/p-pack/SKILL.md"
_PACK_SHARED = ".agents/skills/p-pack/SKILL.md"


def _install_bundle(world: World, *args: str):
    use_policy(world, "allow")
    bundle = world.packages["p-pack:bundle"].spec
    return _install(world, bundle, *_BUNDLE_TARGETS, *args)


def test_a_user_bundle_install_for_claude_writes_its_skill_to_one_folder(
    lifecycle_world: World,
) -> None:
    """Claude reads the packed bundle as a plugin, so no harness reads the skill twice.

    A loose copy in ~/.claude/skills beside ~/.agents/skills was read twice by
    cursor and opencode (#6254); with Claude loading the bundle natively (#7186)
    the skill is written once and no overlap is named. Not yet approved, the bundle
    takes main's route: the loose copy is written and that real overlap is named
    once. Approved, the install loads the plugin, retires the loose copy as it
    closes and names no overlap; a rerun changes no byte under HOME, ~/.apm included.
    """
    world = lifecycle_world
    use_policy(world, "allow")
    bundle = world.packages["p-pack:bundle"].spec
    targets = ("--target", "claude,cursor,opencode")
    held = _install(world, bundle, *targets)
    assert held.returncode == 0, (held.stdout, held.stderr)
    assert (world.home / ".claude" / "skills" / "p-pack").is_dir(), held.stdout
    assert len(_overlap_lines(held.stdout)) == 1, held.stdout
    (key,) = set(re.findall(r"apm approve -g '([^']+)'", held.stdout))
    approved = driver.run(world, ("approve", "-g", key), scope="user")
    assert approved.returncode == 0, (approved.stdout, approved.stderr)

    result = _install(world, bundle, *targets)

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert (world.home / _PACK_SHARED).is_file(), result.stdout
    assert not (world.home / ".claude" / "skills" / "p-pack").exists(), result.stdout
    assert _overlap_lines(result.stdout) == [], result.stdout
    before = _home(world)
    again = _install(world, bundle, *targets)
    assert again.returncode == 0, (again.stdout, again.stderr)
    assert _overlap_lines(again.stdout) == [], again.stdout
    rerun = before.snapshot("home").diff(_home(world).snapshot("home"))
    changed = sorted(rerun.added | rerun.removed | rerun.changed)
    assert changed == [], (changed, again.stdout)  # ~/.apm included (#7273)


def test_an_ungated_user_bundle_install_converges_in_one_run(lifecycle_world: World) -> None:
    """Control (gate off, also green before #7273): the first install -g loads the plugin.

    No loose route runs first, so there is no handover: the rerun changes no byte
    under HOME, ~/.apm included, and no run names a file kept for another local
    bundle. It guards the plain path against the converge fix.
    """
    world = lifecycle_world
    use_policy(world, "allow")
    manifest = world.apm_home / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data.pop("executables", None)
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    bundle = world.packages["p-pack:bundle"].spec
    targets = ("--target", "claude,cursor,opencode")

    first = _install(world, bundle, *targets)

    assert first.returncode == 0, (first.stdout, first.stderr)
    assert (world.home / _PACK_SHARED).is_file(), first.stdout
    assert not (world.home / ".claude" / "skills" / "p-pack").exists(), first.stdout
    before = _home(world)
    again = _install(world, bundle, *targets)
    assert again.returncode == 0, (again.stdout, again.stderr)
    rerun = before.snapshot("home").diff(_home(world).snapshot("home"))
    changed = sorted(rerun.added | rerun.removed | rerun.changed)
    assert changed == [], (changed, again.stdout)
    assert "another local bundle" not in first.stdout + again.stdout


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


# #6254 QL: the user-scope reach of legacy retirement removes a legacy folder only
# when it is no link, holds only files APM wrote, each byte-identical to the
# verified canonical copy, inside its legacy root, under -g; it names each removal
# by absolute path, and a dry run lists them and removes nothing.
_PACK_FOLDER = ".config/opencode/skills/p-pack"


def _legacy_bundle(world: World) -> None:
    earlier = _install_bundle(world, "--legacy-skill-paths")
    assert earlier.returncode == 0, (earlier.stdout, earlier.stderr)
    assert (world.home / _PACK_OPENCODE).is_file(), earlier.stdout


@pytest.mark.parametrize(
    "reinstall_targets",
    ["copilot,cursor,opencode", "claude,cursor,opencode"],
    ids=["loose", "native"],
)
def test_a_user_bundle_reinstall_keeps_a_legacy_folder_holding_a_user_file(
    lifecycle_world: World, reinstall_targets: str
) -> None:
    """The same legacy folder keeps the same whole-folder rule on both install routes.

    With a Claude target the bundle reinstalls as a native plugin (#7186); the
    legacy copy it leaves behind is retired by the same per-folder rule.
    """
    world = lifecycle_world
    _legacy_bundle(world)
    before = (world.home / _PACK_OPENCODE).read_bytes()
    (world.home / _PACK_FOLDER / "my-notes.md").write_text("mine\n", encoding="utf-8")

    bundle = world.packages["p-pack:bundle"].spec
    result = _install(world, bundle, "--target", reinstall_targets)

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert (world.home / _PACK_OPENCODE).read_bytes() == before, output
    assert (world.home / _PACK_FOLDER / "my-notes.md").read_text(encoding="utf-8") == "mine\n"
    said = " ".join(output.split())
    kept = f"Kept {world.home / _PACK_FOLDER}: it holds files APM did not write there."
    assert said.count(kept) == 1, output


def test_a_user_bundle_reinstall_never_removes_through_a_linked_legacy_folder(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    _legacy_bundle(world)
    elsewhere = world.home / "my-skills" / "p-pack"
    elsewhere.parent.mkdir()
    (world.home / _PACK_FOLDER).rename(elsewhere)
    (world.home / _PACK_FOLDER).symlink_to(elsewhere, target_is_directory=True)
    before = (elsewhere / "SKILL.md").read_bytes()

    result = _install_bundle(world)

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert (world.home / _PACK_FOLDER).is_symlink(), output
    assert (elsewhere / "SKILL.md").read_bytes() == before, output
    said = " ".join(output.split())
    assert f"Kept {world.home / _PACK_FOLDER}: it is a link to {elsewhere}." in said, output
    assert "Remove it yourself if it is APM's." in said, output


def test_a_same_named_skill_folder_outside_the_legacy_roots_survives(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    _legacy_bundle(world)
    planted = world.home / "other" / "skills" / "p-pack" / "SKILL.md"
    planted.parent.mkdir(parents=True)
    planted.write_bytes((world.home / _PACK_OPENCODE).read_bytes())

    result = _install_bundle(world)

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert not (world.home / _PACK_OPENCODE).exists(), result.stdout
    assert planted.is_file(), result.stdout


def test_a_user_bundle_reinstall_names_each_removal_and_a_dry_run_removes_nothing(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    use_policy(world, "allow")
    bundle = world.packages["p-pack:bundle"].spec
    # OpenCode only: no hooked Markdown is deployed, so only the skill speaks.
    earlier = _install(world, bundle, "--target", "opencode", "--legacy-skill-paths")
    assert earlier.returncode == 0, (earlier.stdout, earlier.stderr)
    assert (world.home / _PACK_OPENCODE).is_file(), earlier.stdout
    removed = str(world.home / _PACK_OPENCODE)

    preview = _install(world, bundle, "--target", "opencode", "--dry-run")

    assert preview.returncode == 0, (preview.stdout, preview.stderr)
    assert f"Would remove {removed}" in preview.stdout, preview.stdout
    assert (world.home / _PACK_OPENCODE).is_file(), preview.stdout

    result = _install(world, bundle, "--target", "opencode")

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert f"removed {removed}" in result.stdout, result.stdout
    assert not (world.home / _PACK_OPENCODE).exists(), result.stdout
    assert (world.home / _PACK_SHARED).is_file(), result.stdout


def test_a_project_bundle_install_never_reaches_a_user_legacy_copy(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    _legacy_bundle(world)
    before = (world.home / _PACK_OPENCODE).read_bytes()

    result = driver.run(
        world,
        ("install", world.packages["p-pack:bundle"].spec, *_BUNDLE_TARGETS),
        scope="project",
    )

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert (world.project / _PACK_SHARED).is_file(), result.stdout
    assert (world.home / _PACK_OPENCODE).read_bytes() == before, result.stdout


# #6453: the plain `apm install -g` legacy migration (#5830) keeps a linked legacy
# folder with the same check and kept line as the bundle path above. Control: a
# plain legacy copy is still retired (test_a_reinstall_removes_an_identical_earlier_
# opencode_copy).
_SKILL_FOLDER = ".config/opencode/skills/p-skill"
_LEGACY_ROOT = ".config/opencode/skills"


def _junction(link, target) -> None:
    import subprocess
    import sys

    if sys.platform != "win32":
        pytest.skip("junctions exist on Windows only")
    made = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, check=False
    )
    if made.returncode != 0:
        pytest.skip(f"cannot create a junction here: {made.stderr!r}")


@pytest.mark.parametrize("link", ["folder", "parent", "junction"])
def test_a_reinstall_never_removes_through_a_linked_legacy_skill_folder(
    lifecycle_world: World, link: str
) -> None:
    world = lifecycle_world
    spec = _user(world, _ALL)
    earlier = _install(world, spec, "--legacy-skill-paths")
    assert earlier.returncode == 0, (earlier.stdout, earlier.stderr)
    moved = _SKILL_FOLDER if link != "parent" else _LEGACY_ROOT
    linked = world.home / moved
    elsewhere = world.home / "dotfiles" / linked.name
    elsewhere.parent.mkdir()
    linked.rename(elsewhere)
    if link == "junction":
        _junction(linked, elsewhere)
    else:
        linked.symlink_to(elsewhere, target_is_directory=True)
    folder = elsewhere if link != "parent" else elsewhere / "p-skill"
    (folder / "sentinel.md").write_text("mine\n", encoding="utf-8")
    before = {p.name: p.read_bytes() for p in folder.iterdir()}
    tree = _home(world)

    result = _install(world)

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert removals_through_links(tree, _home(world)) == [], output  # I10 (#6453)
    assert is_link_stat(linked.lstat()), output
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == before, output
    assert (world.home / _SHARED).is_file(), output
    said = " ".join(output.split())
    where = "it" if link != "parent" else str(linked)
    kept = f"Kept {world.home / _SKILL_FOLDER}: {where} is a link to {elsewhere}."
    assert said.count(kept) == 1, output
    assert said.count(f"Kept {world.home / _SKILL_FOLDER}") == 1, output
    assert "Remove it yourself if it is APM's." in said, output
    # The kept copy keeps its lock claim until the user removes the link (I1).
    assert f"{_SKILL_FOLDER}/SKILL.md" in _lock_text(world), output


@pytest.mark.parametrize("link", ["folder", "parent"])
def test_removing_the_dependency_never_removes_through_a_linked_legacy_skill_folder(
    lifecycle_world: World, link: str
) -> None:
    """#6453: orphan cleanup keeps a linked legacy folder too (the dependency left apm.yml)."""
    world = lifecycle_world
    spec = _user(world, _ALL)
    earlier = _install(world, spec, "--legacy-skill-paths")
    assert earlier.returncode == 0, (earlier.stdout, earlier.stderr)
    moved = _SKILL_FOLDER if link == "folder" else _LEGACY_ROOT
    linked = world.home / moved
    elsewhere = world.home / "dotfiles" / linked.name
    elsewhere.parent.mkdir()
    linked.rename(elsewhere)
    linked.symlink_to(elsewhere, target_is_directory=True)
    folder = elsewhere if link == "folder" else elsewhere / "p-skill"
    before = {p.name: p.read_bytes() for p in folder.iterdir()}
    manifest = world.apm_home / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"] = {"apm": []}
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    tree = _home(world)

    result = _install(world)

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert removals_through_links(tree, _home(world)) == [], output  # I10 (#6453)
    assert is_link_stat(linked.lstat()), output
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == before, output
    assert not (world.home / _SHARED).exists(), output


@pytest.mark.parametrize("link", ["folder", "parent"])
def test_a_root_local_reinstall_never_removes_through_a_linked_legacy_skill_folder(
    lifecycle_world: World, link: str
) -> None:
    """#6453: a ~/.apm/skills root-local skill, its legacy -g copy later a link the user
    owns: a flagless reinstall (no external dependency) keeps the link target."""
    world = lifecycle_world
    _user(world, _ALL)
    skill = world.home / ".apm" / "skills" / "demo" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: demo\ndescription: Demo\n---\nBody\n", encoding="utf-8")
    earlier = _install(world, "--legacy-skill-paths")
    assert earlier.returncode == 0, (earlier.stdout, earlier.stderr)
    folder = world.home / ".config" / "opencode" / "skills" / "demo"
    assert (folder / "SKILL.md").is_file(), (earlier.stdout, earlier.stderr)
    linked = folder if link == "folder" else folder.parent
    elsewhere = world.home / "dotfiles" / linked.name
    elsewhere.parent.mkdir()
    linked.rename(elsewhere)
    linked.symlink_to(elsewhere, target_is_directory=True)
    kept = elsewhere if link == "folder" else elsewhere / "demo"
    before = {p.name: p.read_bytes() for p in kept.iterdir()}
    tree = _home(world)

    result = _install(world)

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert removals_through_links(tree, _home(world)) == [], output  # I10 (#6453)
    assert is_link_stat(linked.lstat()), output
    assert {p.name: p.read_bytes() for p in kept.iterdir()} == before, output
