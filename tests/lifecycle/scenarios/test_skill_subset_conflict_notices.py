"""`skill_subset` same-name notices follow the merged selection (#7728).

PROMISE: P-INV-I7 -- nothing is skipped silently: with a skill_subset, a
same-name conflict is reported only for a skill the merged selection
actually selects; an unselected conflict is not noise, and shrinking the
selection never adds a notice. Installed files and the exit code stay as
they are today.
CELL: OP=install SRC=local-path PRIM=skill SCOPE=project GATE=policy-allow
TGT=claude; two tier packages select from one toolbox with same-name
conflicts, one row per case in Daniel's #7728 table.
OWNER: src/apm_cli/integration/skill_discovery.py (conflict_messages).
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
    pytest.mark.promise("P-INV-I1", "P-INV-I2", "P-INV-I7"),
]

_SKILLS = ".claude/skills"


def _skill(root, relative: str) -> bytes:
    folder = root / relative
    folder.mkdir(parents=True)
    name = folder.name
    text = f"---\nname: {name}\ndescription: {name} skill.\n---\n{name}\n"
    (folder / "SKILL.md").write_bytes(text.encode("ascii"))
    return text.encode("ascii")


def _tier(world: World, name: str, skills: list[str]) -> None:
    tier = world.project.parent / name
    tier.mkdir(exist_ok=True)
    listed = ", ".join(skills)
    (tier / "apm.yml").write_text(
        "name: " + name + "\nversion: 1.0.0\ndependencies:\n  apm:\n"
        "    - path: ../toolbox\n      skills: [" + listed + "]\n",
        encoding="ascii",
    )


def _world(world: World, eng: list[str], corp: list[str]) -> dict[str, bytes]:
    toolbox = world.project.parent / "toolbox"
    toolbox.mkdir()
    sources = {
        "hammer": _skill(toolbox, "skills/hammer"),
        "lint-whisperer": _skill(toolbox, "skills/lint-whisperer"),
    }
    # Normal de-duplication: an identical second copy of a selected skill.
    _skill(toolbox, ".claude/skills/hammer")
    # Two ambiguous names nobody has to select.
    _skill(toolbox, "skills/a/doc-weaver")
    _skill(toolbox, "skills/b/doc-weaver")
    _skill(toolbox, "skills/c/quill")
    _skill(toolbox, "skills/d/quill")
    _tier(world, "tier-eng", eng)
    _tier(world, "tier-corp", corp)
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["targets"] = ["claude"]
    manifest["dependencies"] = {"apm": [{"path": "../tier-eng"}, {"path": "../tier-corp"}]}
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    use_policy(world, "allow")
    return sources


def _conflict_lines(output: str) -> list[str]:
    return [line for line in output.splitlines() if "appears more than once" in line]


def _dedup_info_lines(output: str) -> list[str]:
    return [
        line
        for line in output.splitlines()
        if "[i]" in line and "'hammer'" in line and "identical" in line
    ]


def _assert_installed(world: World, sources: dict[str, bytes]) -> None:
    deployed = sorted(p.name for p in (world.project / _SKILLS).iterdir())
    assert deployed == ["hammer", "lint-whisperer"]
    for name, expected in sources.items():
        actual = (world.project / _SKILLS / name / "SKILL.md").read_bytes()
        assert actual == expected  # byte-equal to the source skill


@pytest.mark.parametrize(
    ("eng", "corp", "notices"),
    [
        # Same valid skill selected by two tiers: 0 notices.
        (["hammer"], ["hammer", "lint-whisperer"], 0),
        # Ambiguous skill selected: exactly 1 [!], for that name only.
        (["hammer", "doc-weaver"], ["lint-whisperer"], 1),
        # Ambiguous skills unselected: 0 notices.
        (["hammer"], ["lint-whisperer"], 0),
    ],
    ids=["valid-two-tiers", "ambiguous-selected", "ambiguous-unselected"],
)
def test_skill_subset_conflict_notices_follow_the_selection(
    lifecycle_world: World, eng: list[str], corp: list[str], notices: int
) -> None:
    world = lifecycle_world
    sources = _world(world, eng, corp)

    result = driver.run(world, ("install",))
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    lines = _conflict_lines(output)
    assert len(lines) == notices, output
    if notices:
        assert "[!]" in lines[0] and "'doc-weaver'" in lines[0], output
        assert "quill" not in output, output
    # Normal de-duplication of the identical hammer copy is [i], never [!].
    # The doc-weaver [!] remedy legitimately names --skill skills/hammer (the
    # kept selection), so only a [!] line about hammer itself would fail this.
    assert len(_dedup_info_lines(output)) == 1, output
    assert not any(
        "[!]" in line and ("'hammer'" in line or "identical" in line)
        for line in output.splitlines()
    ), output
    _assert_installed(world, sources)


def test_shrinking_the_selection_never_adds_a_notice(lifecycle_world: World) -> None:
    world = lifecycle_world
    sources = _world(world, ["hammer", "doc-weaver"], ["lint-whisperer"])

    first = driver.run(world, ("install",))
    assert first.returncode == 0, first.stdout + first.stderr
    before = len(_conflict_lines(first.stdout + first.stderr))
    assert before == 1, first.stdout + first.stderr
    _assert_installed(world, sources)

    _tier(world, "tier-eng", ["hammer"])
    second = driver.run(world, ("install",))
    output = second.stdout + second.stderr
    assert second.returncode == 0, output
    assert len(_conflict_lines(output)) <= before, output
    assert _conflict_lines(output) == [], output
    assert len(_dedup_info_lines(output)) == 1, output
    _assert_installed(world, sources)


@pytest.mark.parametrize("scope", ["project", "user"], ids=["project", "global"])
def test_a_path_pin_over_a_shadow_prints_no_skill_step(lifecycle_world: World, scope: str) -> None:
    """#7770 review / #7802: with `skills:` pinning the kept copy by path, the
    differing-copy [i] line stays but prints no `--skill` step: `--skill` adds
    to the pinned selection, so the printed step would be refused. Project
    scope and `-g` alike."""
    world = lifecycle_world
    toolbox = world.project.parent / "toolbox"
    toolbox.mkdir()
    kept = _skill(toolbox, "skills/doc-weaver")
    folder = toolbox / ".claude/skills/doc-weaver"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_bytes(
        b"---\nname: doc-weaver\ndescription: doc-weaver skill.\nlicense: other\n---\ndoc-weaver\n"
    )
    manifest_path = (world.project if scope == "project" else world.apm_home) / "apm.yml"
    if scope == "project":
        manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    else:
        manifest = {"name": "user", "version": "1.0.0"}
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest["targets"] = ["claude"]
    manifest["dependencies"] = {"apm": [{"path": str(toolbox), "skills": ["skills/doc-weaver"]}]}
    manifest_path.write_text(yaml.safe_dump(manifest), encoding="ascii")
    use_policy(world, "allow")

    result = driver.run(world, ("install",), scope=scope)
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    lines = [
        line
        for line in output.splitlines()
        if "[i]" in line and "'doc-weaver'" in line and "differs" in line
    ]
    assert len(lines) == 1, output
    assert "--skill" not in lines[0], output
    root = world.project if scope == "project" else world.home
    assert (root / _SKILLS / "doc-weaver" / "SKILL.md").read_bytes() == kept


def _snapshot(root) -> dict[str, bytes]:
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


@pytest.mark.parametrize("scope", ["project", "user"], ids=["project-root", "global"])
def test_by_name_step_under_root_or_global_converges_where_it_ran(
    lifecycle_world: World, scope: str
) -> None:
    """#7770 review: a by-name selection's differing-copy [i] step must work
    as printed. Under `--root DIR` it prints no command (the step has no
    --root, so running it would write a second tree in the project); DIR
    converges on rerun and the project stays byte-same. With `-g` the
    printed step carries the scope, converges user scope, and likewise
    leaves the project byte-same."""
    world = lifecycle_world
    toolbox = world.project.parent / "toolbox"
    toolbox.mkdir()
    kept = _skill(toolbox, "skills/doc-weaver")
    folder = toolbox / ".claude/skills/doc-weaver"
    folder.mkdir(parents=True)
    differing = (
        b"---\nname: doc-weaver\ndescription: doc-weaver skill.\nlicense: other\n---\ndoc-weaver\n"
    )
    (folder / "SKILL.md").write_bytes(differing)
    manifest_path = (world.project if scope == "project" else world.apm_home) / "apm.yml"
    if scope == "project":
        manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    else:
        manifest = {"name": "user", "version": "1.0.0"}
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest["targets"] = ["claude"]
    manifest["dependencies"] = {"apm": [{"path": str(toolbox), "skills": ["doc-weaver"]}]}
    manifest_path.write_text(yaml.safe_dump(manifest), encoding="ascii")
    use_policy(world, "allow")
    project_before = _snapshot(world.project)

    if scope == "project":
        dest = world.project.parent / "rooted"
        for _ in range(2):  # rerun converges DIR, writes nothing in project
            result = driver.run(world, ("install", "--root", str(dest)))
            output = result.stdout + result.stderr
            assert result.returncode == 0, output
            lines = [
                line
                for line in output.splitlines()
                if "[i]" in line and "'doc-weaver'" in line and "differs" in line
            ]
            assert len(lines) == 1, output
            assert "--skill" not in lines[0], output
            assert (dest / _SKILLS / "doc-weaver" / "SKILL.md").read_bytes() == kept
            assert _snapshot(world.project) == project_before
    else:
        result = driver.run(world, ("install",), scope="user")
        output = result.stdout + result.stderr
        assert result.returncode == 0, output
        lines = [
            line
            for line in output.splitlines()
            if "[i]" in line and "'doc-weaver'" in line and "differs" in line
        ]
        assert len(lines) == 1, output
        command = lines[0][lines[0].index("apm install") :].split("' to install")[0]
        rerun = driver.run(world, command)
        rerun_output = rerun.stdout + rerun.stderr
        assert rerun.returncode == 0, rerun_output
        assert (world.home / _SKILLS / "doc-weaver" / "SKILL.md").read_bytes() == differing
        assert _snapshot(world.project) == project_before


def test_by_name_step_under_explicit_target_prints_no_command(
    lifecycle_world: World,
) -> None:
    """#7770 review: explicit ``--target`` behaves like ``--root``. With no
    declared targets, the differing-copy [i] line prints no command (the
    step carries no --target, so running it as printed would deploy the
    default tree beside the requested one); rerunning the same invocation
    converges the requested target and writes no second tree."""
    world = lifecycle_world
    toolbox = world.project.parent / "toolbox"
    toolbox.mkdir()
    kept = _skill(toolbox, "skills/doc-weaver")
    folder = toolbox / ".claude/skills/doc-weaver"
    folder.mkdir(parents=True)
    differing = (
        b"---\nname: doc-weaver\ndescription: doc-weaver skill.\nlicense: other\n---\ndoc-weaver\n"
    )
    (folder / "SKILL.md").write_bytes(differing)
    manifest_path = world.project / "apm.yml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest.pop("targets", None)
    manifest["dependencies"] = {"apm": [{"path": str(toolbox), "skills": ["doc-weaver"]}]}
    manifest_path.write_text(yaml.safe_dump(manifest), encoding="ascii")
    use_policy(world, "allow")

    for _ in range(2):  # rerun converges claude, writes no second tree
        result = driver.run(world, ("install", "--target", "claude"))
        output = result.stdout + result.stderr
        assert result.returncode == 0, output
        lines = [
            line
            for line in output.splitlines()
            if "[i]" in line and "'doc-weaver'" in line and "differs" in line
        ]
        assert len(lines) == 1, output
        assert "--skill" not in lines[0], output
        assert (world.project / _SKILLS / "doc-weaver" / "SKILL.md").read_bytes() == kept
        # .git/apm/notices.json is bookkeeping, not a deployed tree.
        tree = {k: v for k, v in _snapshot(world.project).items() if not k.startswith(".git/")}
        if _ == 0:
            after_first = tree
        else:
            assert tree == after_first
