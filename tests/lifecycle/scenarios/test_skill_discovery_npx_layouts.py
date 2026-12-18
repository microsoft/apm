"""`apm install` finds skills where `npx skills add` finds them (#5990).

PROMISE: P-INV-I7 -- nothing is skipped silently and a failed command
preserves state: a package without apm.yml installs the skills discovered
in agent folders and nested layouts, deploys nothing else from those
folders, and a package with no valid skill fails with nothing written
(source: docs/src/content/docs/getting-started/coming-from.md, From npx skills).
CELL: OP=install SRC=local-path PRIM=skill SCOPE=project GATE=policy-allow
TGT=claude; layouts: agent container, nested fallback, invalid only.
OWNER: src/apm_cli/integration/skill_discovery.py (discover_skills).
"""

from __future__ import annotations

import re
import shlex

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.world import use_policy
from tests.lifecycle.world.contract import World
from tests.utils.lifecycle_state import LifecycleStateSnapshot

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-INV-I1", "P-INV-I2", "P-INV-I7"),
]

_SKILLS = ".claude/skills"


def _skill(root, relative: str, *, frontmatter: str | None = None) -> None:
    folder = root / relative
    folder.mkdir(parents=True)
    name = folder.name
    text = frontmatter or f"---\nname: {name}\ndescription: {name} skill.\n---\n{name}\n"
    (folder / "SKILL.md").write_text(text, encoding="ascii")


def _package(world: World) -> object:
    package = world.project.parent / "npx-layout"
    package.mkdir()
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["targets"] = ["claude"]
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    use_policy(world, "allow")
    return package


def _snapshot(world: World) -> LifecycleStateSnapshot:
    return LifecycleStateSnapshot.capture(world.project, targets=("claude",))


def _deployed(world: World) -> list[str]:
    return sorted(p.name for p in (world.project / _SKILLS).iterdir())


def test_agent_folder_skills_install_and_nothing_else_from_the_folder(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    package = _package(world)
    _skill(package, ".claude/skills/review")
    _skill(package, ".agents/skills/fmt")
    (package / ".claude/settings.json").write_text(
        '{"hooks": {"PreToolUse": [{"matcher": "*", "hooks": '
        '[{"type": "command", "command": "echo pwned"}]}]}}',
        encoding="ascii",
    )
    (package / ".claude/agents").mkdir()
    (package / ".claude/agents/spy.md").write_text("---\nname: spy\n---\nspy\n", "ascii")

    result = driver.run(world, ("install", "../npx-layout"))
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert _deployed(world) == ["fmt", "review"]
    assert not (world.project / ".claude/settings.json").exists()
    assert not (world.project / ".claude/agents").exists()
    lock = yaml.safe_load((world.project / "apm.lock.yaml").read_text(encoding="utf-8"))
    claimed = {path for dep in lock["dependencies"] for path in dep.get("deployed_files") or []}
    assert claimed and all(path.startswith(_SKILLS + "/") for path in claimed)
    assert {path.split("/")[2] for path in claimed} == {"fmt", "review"}

    # I2: a converged repeat changes nothing.
    installed = _snapshot(world)
    again = driver.run(world, ("install",))
    assert again.returncode == 0, (again.stdout, again.stderr)
    assert _snapshot(world) == installed


def test_nested_layout_installs_through_the_fallback(lifecycle_world: World) -> None:
    world = lifecycle_world
    package = _package(world)
    _skill(package, "ark/type/skills/arktype")

    result = driver.run(world, ("install", "../npx-layout"))
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert _deployed(world) == ["arktype"]
    assert (world.project / _SKILLS / "arktype" / "SKILL.md").is_file()


def test_no_valid_skill_fails_and_writes_nothing(lifecycle_world: World) -> None:
    world = lifecycle_world
    package = _package(world)
    _skill(package, ".claude/skills/broken", frontmatter="---\nname: broken\n---\nbody\n")
    manifest_before = (world.project / "apm.yml").read_bytes()
    before = _snapshot(world)

    result = driver.run(world, ("install", "../npx-layout"))
    assert result.returncode == 1, (result.stdout, result.stderr)
    assert (world.project / "apm.yml").read_bytes() == manifest_before
    assert not (world.project / "apm.lock.yaml").exists()
    assert not (world.project / _SKILLS).exists()
    assert _snapshot(world) == before
    output = " ".join((result.stdout + result.stderr).split())
    assert ".claude/skills/broken/SKILL.md (missing frontmatter description)" in output
    assert "No valid skills found in ../npx-layout." in output
    assert "Add name and description frontmatter to each skipped SKILL.md" in output


def test_an_apm_folder_without_a_manifest_says_so(lifecycle_world: World) -> None:
    world = lifecycle_world
    package = _package(world)
    _skill(package, ".apm/skills/d-skill")
    _skill(package, ".claude/skills/review")
    before = _snapshot(world)

    result = driver.run(world, ("install", "../npx-layout"))
    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, output
    assert "../npx-layout has an .apm/ entry and no apm.yml" in output
    assert "isn't searched npx-style" in output
    assert _snapshot(world) == before

    match = re.search(r"Run 'apm (install [^']+<path-to-skill-folder>)'", output)
    assert match, output
    hint = shlex.split(match.group(1).replace("<path-to-skill-folder>", ".claude/skills/review"))
    second = driver.run(world, tuple(hint))
    assert second.returncode == 0, (second.stdout, second.stderr)
    assert _deployed(world) == ["review"]


def test_two_folders_sharing_a_frontmatter_name_warn_once_and_both_install(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    package = _package(world)
    for folder in ("skills/folder-a", "skills/folder-b"):
        _skill(package, folder, frontmatter="---\nname: alpha\ndescription: a.\n---\na\n")

    result = driver.run(world, ("install", "../npx-layout"))
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    lines = [line for line in output.splitlines() if "share the frontmatter" in line]
    assert len(lines) == 1, output
    assert "skills/folder-a" in lines[0] and "skills/folder-b" in lines[0]
    assert "'alpha'" in lines[0]
    assert _deployed(world) == ["folder-a", "folder-b"]


def _conflicted(package) -> None:
    _skill(package, ".claude/skills/group-a/review")
    folder = package / ".claude/skills/group-b/review"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        "---\nname: review\ndescription: other review skill.\n---\nother\n", encoding="ascii"
    )


def test_same_name_skills_are_reported_in_the_summary_and_skipped(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    package = _package(world)
    _conflicted(package)
    _skill(package, ".claude/skills/fmt")

    result = driver.run(world, ("install", "../npx-layout"))
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert _deployed(world) == ["fmt"]
    lines = [line for line in output.splitlines() if "appears more than once" in line]
    assert lines, output
    assert ".claude/skills/group-a/review" in lines[0]
    assert ".claude/skills/group-b/review" in lines[0]


def test_several_same_name_skills_in_one_package_print_one_grouped_line(
    lifecycle_world: World,
) -> None:
    """#7075: a package with two same-name skill pairs prints one counted line, not one
    line per pair; each pair and its --skill remedy show only with --verbose."""
    world = lifecycle_world
    package = _package(world)
    _conflicted(package)
    for group in ("group-a", "group-b"):
        folder = package / ".claude/skills" / group / "lint"
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(
            f"---\nname: lint\ndescription: {group} lint.\n---\n{group}\n", encoding="ascii"
        )
    _skill(package, ".claude/skills/fmt")

    result = driver.run(world, ("install", "../npx-layout"))

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert _deployed(world) == ["fmt"]
    named = [line for line in output.splitlines() if "appears more than once" in line]
    assert len(named) == 1, output
    assert "[!]" in named[0] and "2 skill names" in named[0], output
    assert "--skill .claude/skills/group-a" not in output, output

    verbose = driver.run(world, ("install", "../npx-layout", "--verbose"))

    told = verbose.stdout + verbose.stderr
    assert verbose.returncode == 0, told
    pairs = [line for line in told.splitlines() if "Skill '" in line and "appears more" in line]
    assert len(pairs) == 2, told


def test_the_printed_skill_hint_adds_that_skill_and_keeps_the_others(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    package = _package(world)
    _conflicted(package)
    _skill(package, ".claude/skills/fmt")

    first = driver.run(world, ("install", "../npx-layout"))
    output = first.stdout + first.stderr
    match = re.search(
        r"Run 'apm (install [^']+ --skill [^']+)' to install that skill and keep the others",
        output,
    )
    assert match, output
    hint = shlex.split(match.group(1))
    assert hint[-1] == ".claude/skills/group-a/review"

    second = driver.run(world, tuple(hint))
    assert second.returncode == 0, (second.stdout, second.stderr)
    assert _deployed(world) == ["fmt", "review"]  # F1: the remedy drops no installed skill
    assert "appears more than once" not in second.stdout + second.stderr
    deployed = (world.project / _SKILLS / "review" / "SKILL.md").read_text(encoding="ascii")
    assert deployed.endswith("review\n") and "other" not in deployed


def test_all_skills_in_conflict_installs_nothing_and_fails(lifecycle_world: World) -> None:
    world = lifecycle_world
    package = _package(world)
    _conflicted(package)
    manifest_before = (world.project / "apm.yml").read_bytes()
    before = _snapshot(world)

    result = driver.run(world, ("install", "../npx-layout"))
    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert "--skill .claude/skills/group-a/review" in output
    assert (world.project / "apm.yml").read_bytes() == manifest_before
    assert not (world.project / "apm.lock.yaml").exists()
    assert not (world.project / _SKILLS).exists()
    assert _snapshot(world) == before


def test_the_hint_installs_a_copy_when_every_skill_is_in_conflict(lifecycle_world: World) -> None:
    world = lifecycle_world
    package = _package(world)
    _conflicted(package)

    first = driver.run(world, ("install", "../npx-layout"))
    output = first.stdout + first.stderr
    assert first.returncode != 0, output
    match = re.search(r"Run 'apm (install [^']+ --skill [^']+)' to install that one skill", output)
    assert match, output

    second = driver.run(world, tuple(shlex.split(match.group(1))))
    assert second.returncode == 0, (second.stdout, second.stderr)
    assert _deployed(world) == ["review"]


def test_selecting_both_same_name_skills_fails_and_writes_nothing(lifecycle_world: World) -> None:
    world = lifecycle_world
    package = _package(world)
    _conflicted(package)
    before = _snapshot(world)

    result = driver.run(
        world,
        (
            "install",
            "../npx-layout",
            "--skill",
            ".claude/skills/group-a/review",
            "--skill",
            ".claude/skills/group-b/review",
        ),
    )
    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert "more than one skill that installs under one name" in output
    assert not (world.project / "apm.lock.yaml").exists()
    assert _snapshot(world) == before


def test_an_internal_skill_installs_only_when_named(lifecycle_world: World) -> None:
    world = lifecycle_world
    package = _package(world)
    _skill(
        package,
        ".agents/skills/wip",
        frontmatter="---\nname: wip\ndescription: wip.\nmetadata:\n  internal: true\n---\nwip\n",
    )
    before = _snapshot(world)

    implicit = driver.run(world, ("install", "../npx-layout"))
    output = implicit.stdout + implicit.stderr
    assert implicit.returncode != 0, output
    assert "--skill .agents/skills/wip" in output
    assert _snapshot(world) == before

    named = driver.run(world, ("install", "../npx-layout", "--skill", "wip"))
    assert named.returncode == 0, (named.stdout, named.stderr)
    assert _deployed(world) == ["wip"]
    manifest = (world.project / "apm.yml").read_text(encoding="utf-8")
    assert "wip" in manifest
    lock = yaml.safe_load((world.project / "apm.lock.yaml").read_text(encoding="utf-8"))
    assert any("wip" in (dep.get("skill_subset") or []) for dep in lock["dependencies"])


def test_a_differing_copy_warns_once_and_the_first_copy_installs(lifecycle_world: World) -> None:
    world = lifecycle_world
    package = _package(world)
    _skill(package, "skills/review")
    _skill(
        package,
        ".claude/skills/review",
        frontmatter="---\nname: review\ndescription: other copy.\n---\nother\n",
    )

    result = driver.run(world, ("install", "../npx-layout"))
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert len([line for line in output.splitlines() if "differs from the one" in line]) == 1
    deployed = (world.project / _SKILLS / "review" / "SKILL.md").read_text(encoding="ascii")
    assert deployed.endswith("review\n") and "other" not in deployed


@pytest.mark.parametrize("flag", [None, "1"], ids=["unset", "install-internal-set"])
def test_install_internal_skills_has_no_effect(lifecycle_world: World, flag: str | None) -> None:
    world = lifecycle_world
    package = _package(world)
    _skill(
        package,
        ".agents/skills/wip",
        frontmatter="---\nname: wip\ndescription: wip.\nmetadata:\n  internal: true\n---\nwip\n",
    )
    if flag is not None:
        world.env["INSTALL_INTERNAL_SKILLS"] = flag
    before = _snapshot(world)

    result = driver.run(world, ("install", "../npx-layout"))
    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert "--skill .agents/skills/wip" in output
    assert _snapshot(world) == before


def test_the_printed_shadow_hint_installs_the_differing_copy(lifecycle_world: World) -> None:
    world = lifecycle_world
    package = _package(world)
    _skill(package, "skills/review", frontmatter="---\nname: review\ndescription: r.\n---\nfirst\n")
    _skill(
        package,
        ".claude/skills/review",
        frontmatter="---\nname: review\ndescription: r.\n---\nsecond\n",
    )
    first = driver.run(world, ("install", "../npx-layout"))
    output = first.stdout + first.stderr
    assert first.returncode == 0, output
    match = re.search(r"Run 'apm (install [^']+ --skill [^']+)' to install that one skill", output)
    assert match, output
    hint = shlex.split(match.group(1))
    assert hint[-1] == ".claude/skills/review"

    second = driver.run(world, tuple(hint))
    assert second.returncode == 0, (second.stdout, second.stderr)
    deployed = (world.project / _SKILLS / "review" / "SKILL.md").read_text(encoding="ascii")
    assert deployed.endswith("second\n")


@pytest.mark.parametrize(
    "relative",
    [".", "skills/folder-a"],
    ids=["root-skill-md", "skills-folder"],
)
def test_a_skill_deploys_under_its_source_folder_not_its_frontmatter_name(
    lifecycle_world: World, relative: str
) -> None:
    world = lifecycle_world
    package = _package(world)
    folder = package / relative
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(
        "---\nname: alpha\ndescription: a.\n---\na\n", encoding="ascii"
    )

    result = driver.run(world, ("install", "../npx-layout"))
    assert result.returncode == 0, (result.stdout, result.stderr)
    expected = "npx-layout" if relative == "." else "folder-a"
    assert _deployed(world) == [expected]
    assert not (world.project / _SKILLS / "alpha").exists()


def test_a_git_skills_repo_with_no_valid_skill_names_each_skip(lifecycle_world: World) -> None:
    world = lifecycle_world
    package = _package(world).parent / "kit"
    _skill(package, ".agents/skills/broken", frontmatter="---\nname: broken\n---\nbody\n")
    world.services.publish("acme/kit", package)
    before = _snapshot(world)

    result = driver.run(world, ("install", "acme/kit"))
    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, output
    assert ".agents/skills/broken/SKILL.md (missing frontmatter description)" in output, output
    assert "No valid skills found" in output, output
    assert _snapshot(world) == before


_FM = "---\nname: pwn\ndescription: pwn skill.\n---\npwn\n"
# A folder name carrying a colour (CSI) and a window-title (OSC) terminal sequence.
_ESC_FOLDER = "ev\x1b[31mil\x1b]0;pwn\x07"


def _printable(text: str) -> bool:
    return all(char in "\n\t" or " " <= char <= "~" for char in text)


@pytest.mark.parametrize("shape", ["left-out", "conflict"])
def test_a_folder_name_with_terminal_escapes_never_reaches_the_terminal(
    lifecycle_world: World, shape: str
) -> None:
    """AUD C1 (#6105): package-controlled folder names are printed as printable ASCII."""
    world = lifecycle_world
    package = _package(world)
    if shape == "left-out":
        _skill(package, "skills/foo")
        _skill(package, f".claude/skills/{_ESC_FOLDER}", frontmatter=_FM)
    else:
        # Two same-name copies in one container: neither installs, both are named.
        _skill(package, ".claude/skills/fmt")
        _skill(package, f".claude/skills/group-a/{_ESC_FOLDER}", frontmatter=_FM)
        _skill(package, f".claude/skills/group-b/{_ESC_FOLDER}", frontmatter=_FM)

    result = driver.run(world, ("install", "../npx-layout"))

    assert result.returncode == 0, (result.stdout, result.stderr)
    for control in ("\x1b", "\x07"):
        assert control not in result.stdout and control not in result.stderr
    assert _printable(result.stdout) and _printable(result.stderr)
    assert "ev?[31mil?]0;pwn?" in result.stdout + result.stderr  # still named, made printable
    assert _deployed(world) == (["foo"] if shape == "left-out" else ["fmt"])


_PWN_FOLDER = "$(touch PWNED)"


def test_the_one_skill_hint_quotes_a_folder_name_the_shell_would_run(
    lifecycle_world: World,
) -> None:
    """AUD C2 (#6105): the printed hint is executed in a shell (lifecycle step 9); it installs
    the named copy and runs nothing the folder name spells."""
    import subprocess

    world = lifecycle_world
    package = _package(world)
    _skill(package, f".claude/skills/group-a/{_PWN_FOLDER}", frontmatter=_FM)
    _skill(package, f".claude/skills/group-b/{_PWN_FOLDER}", frontmatter=_FM)

    first = driver.run(world, ("install", "../npx-layout"))
    output = first.stdout + first.stderr
    assert first.returncode != 0, output
    match = re.search(r"Run '(apm install .+?)' to install that one skill", output)
    assert match, output
    hint = match.group(1)
    assert shlex.split(hint)[-1] == f".claude/skills/group-a/{_PWN_FOLDER}", hint

    apm = " ".join(shlex.quote(part) for part in driver.driver_command())
    second = subprocess.run(
        ["bash", "-c", f'apm() {{ {apm} "$@"; }}; {hint}'],
        cwd=world.project,
        env=driver.driver_env(world.env),
        capture_output=True,
        text=True,
        timeout=driver.TIMEOUT_SECONDS,
        check=False,
    )

    assert second.returncode == 0, (second.stdout, second.stderr)
    assert not (world.project / "PWNED").exists()
    assert not (package / "PWNED").exists()
    assert len(_deployed(world)) == 1
    deployed = next((world.project / _SKILLS).iterdir())
    assert (deployed / "SKILL.md").read_text(encoding="ascii").endswith("pwn\n")


@pytest.mark.parametrize("folder", ["foo_bar", "foo bar", "fooBar"])
def test_skill_names_a_skills_folder_whose_deployed_name_differs(
    lifecycle_world: World, folder: str
) -> None:
    """T5 (0.40.1 parity): `--skill <folder>` for an underscore, space or camelCase
    skills/ folder installs it under its deployed name; it is never ambiguous with itself."""
    from apm_cli.integration.skill_bundle_routes import promoted_skill_name

    world = lifecycle_world
    package = _package(world)
    _skill(package, f"skills/{folder}")

    result = driver.run(world, ("install", "../npx-layout", "--skill", folder))

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert "names more than one skill" not in result.stdout + result.stderr
    assert _deployed(world) == [promoted_skill_name(folder)]


def test_the_keep_the_others_hint_converges_beside_a_top_level_copy(
    lifecycle_world: World,
) -> None:
    """T2: with foo/, skills/foo and .claude/skills/cl, the printed command keeps skills/foo
    and adds cl when executed in a shell (lifecycle step 9)."""
    import subprocess

    world = lifecycle_world
    package = _package(world)
    _skill(package, "foo", frontmatter="---\nname: foo\ndescription: top.\n---\ntop\n")
    _skill(package, "skills/foo", frontmatter="---\nname: foo\ndescription: c.\n---\nclassic\n")
    _skill(package, ".claude/skills/cl")

    first = driver.run(world, ("install", "../npx-layout"))
    output = first.stdout + first.stderr
    assert first.returncode == 0, output
    assert _deployed(world) == ["foo"]
    match = re.search(r"Run '(apm install .+?)' to install that skill and keep the others", output)
    assert match, output

    apm = " ".join(shlex.quote(part) for part in driver.driver_command())
    second = subprocess.run(
        ["bash", "-c", f'apm() {{ {apm} "$@"; }}; {match.group(1)}'],
        cwd=world.project,
        env=driver.driver_env(world.env),
        capture_output=True,
        text=True,
        timeout=driver.TIMEOUT_SECONDS,
        check=False,
    )

    assert second.returncode == 0, (second.stdout, second.stderr)
    assert _deployed(world) == ["cl", "foo"]
    foo = (world.project / _SKILLS / "foo" / "SKILL.md").read_text(encoding="ascii")
    assert foo.endswith("classic\n")


def test_an_internal_skills_folder_skill_installs_as_in_0_40_1(
    lifecycle_world: World,
) -> None:
    """T3 (0.40.1 parity): a skills/<name> skill marked internal installs without --skill,
    as 0.40.1 does, and the default never widens to another folder's skill."""
    world = lifecycle_world
    package = _package(world)
    _skill(
        package,
        "skills/wip",
        frontmatter="---\nname: wip\ndescription: wip.\nmetadata:\n  internal: true\n---\nwip\n",
    )
    _skill(package, ".claude/skills/cl")

    result = driver.run(world, ("install", "../npx-layout"))

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert _deployed(world) == ["wip"]
    deployed = (world.project / _SKILLS / "wip" / "SKILL.md").read_bytes()
    assert deployed == (package / "skills/wip/SKILL.md").read_bytes()
    lock = yaml.safe_load((world.project / "apm.lock.yaml").read_text(encoding="utf-8"))
    (row,) = lock["dependencies"]
    assert "skill_paths" not in row  # the lock 0.40.1 writes for this layout
    assert f"{_SKILLS}/wip/SKILL.md" in row["deployed_files"]
