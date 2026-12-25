"""`skills: {exclude: [...]}` keeps a collection except the named skills (#3203).

PROMISE: P-INV-I1 / P-INV-I2 / P-INV-I7 -- one effective selection decides what
deploys, what the lock records and what a frozen replay accepts; a bad
declaration fails with nothing written.
CELL: OP=install SRC=local-path PRIM=skill SCOPE=project GATE=policy-allow
SELECT=skills.exclude.
"""

from __future__ import annotations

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


def _skill(root, name: str) -> None:
    folder = root / ".apm" / "skills" / name
    folder.mkdir(parents=True)
    text = f"---\nname: {name}\ndescription: {name} skill.\n---\n{name}\n"
    (folder / "SKILL.md").write_text(text, encoding="ascii")


def _declare(world: World, skills: str) -> None:
    lib = world.project.parent / "lib"
    if not lib.exists():
        lib.mkdir()
        (lib / "apm.yml").write_text("name: lib\nversion: 1.0.0\n", encoding="ascii")
        for name in ("build", "lint", "review"):
            _skill(lib, name)
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["targets"] = ["claude"]
    manifest["dependencies"] = {"apm": [{"path": "../lib", "skills": yaml.safe_load(skills)}]}
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    use_policy(world, "allow")


def _deployed(world: World) -> list[str]:
    root = world.project / _SKILLS
    return sorted(p.name for p in root.iterdir()) if root.is_dir() else []


def _lock(world: World) -> dict:
    return yaml.safe_load((world.project / "apm.lock.yaml").read_text(encoding="utf-8"))


def _locked_lib(world: World) -> dict:
    (row,) = [d for d in _lock(world)["dependencies"] if "lib" in str(d.get("local_path", ""))]
    return row


def _snapshot(world: World) -> LifecycleStateSnapshot:
    return LifecycleStateSnapshot.capture(world.project, targets=("claude",))


def test_exclude_keeps_every_other_skill_and_records_intent(lifecycle_world: World) -> None:
    world = lifecycle_world
    _declare(world, "{exclude: [lint]}")

    result = driver.run(world, ("install",))
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert _deployed(world) == ["build", "review"]
    row = _locked_lib(world)
    assert row["skill_exclude"] == ["lint"]
    assert row["skill_subset"] == ["build", "review"]
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    assert manifest["dependencies"]["apm"][0]["skills"] == {"exclude": ["lint"]}

    installed = _snapshot(world)
    again = driver.run(world, ("install",))
    assert again.returncode == 0, (again.stdout, again.stderr)
    assert _snapshot(world) == installed

    frozen = driver.run(world, ("install", "--frozen"))
    assert frozen.returncode == 0, (frozen.stdout, frozen.stderr)
    assert _snapshot(world) == installed


def test_empty_exclude_deploys_everything(lifecycle_world: World) -> None:
    world = lifecycle_world
    _declare(world, "{exclude: []}")
    result = driver.run(world, ("install",))
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert _deployed(world) == ["build", "lint", "review"]
    assert _locked_lib(world)["skill_exclude"] == []


def test_excluding_every_skill_is_a_deliberate_zero(lifecycle_world: World) -> None:
    world = lifecycle_world
    _declare(world, "{exclude: [build, lint, review]}")
    result = driver.run(world, ("install",))
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert _deployed(world) == []
    row = _locked_lib(world)
    assert row["skill_exclude"] == ["build", "lint", "review"]
    # Kept as a name no older APM can match, so it refuses the row instead of reading "all".
    assert row["skill_subset"] == ["<no-skills>"]
    again = driver.run(world, ("install", "--frozen"))
    assert again.returncode == 0, (again.stdout, again.stderr)
    assert _deployed(world) == []
    audit = driver.run(world, ("audit", "--ci"))
    assert audit.returncode == 0, (audit.stdout, audit.stderr)


def test_unknown_excluded_name_fails_and_writes_nothing(lifecycle_world: World) -> None:
    world = lifecycle_world
    _declare(world, "{exclude: [nope]}")
    before = _snapshot(world)
    result = driver.run(world, ("install",))
    assert result.returncode != 0
    assert "nope" in result.stdout + result.stderr
    assert not (world.project / "apm.lock.yaml").exists()
    assert _snapshot(world) == before


@pytest.mark.parametrize(
    "skills", ["{}", "{include: [a]}", "{exclude: lint}", "{exclude: [a], x: 1}"]
)
def test_malformed_object_fails_and_writes_nothing(lifecycle_world: World, skills: str) -> None:
    world = lifecycle_world
    _declare(world, skills)
    result = driver.run(world, ("install",))
    assert result.returncode != 0
    assert "skills" in result.stdout + result.stderr
    assert _deployed(world) == []


def test_cli_skill_on_an_exclude_dependency_is_a_mode_change_error(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    _declare(world, "{exclude: [lint]}")
    assert driver.run(world, ("install",)).returncode == 0
    before = _snapshot(world)
    result = driver.run(world, ("install", "../lib", "--skill", "review"))
    assert result.returncode != 0
    assert "exclude" in (result.stdout + result.stderr)
    assert "apm.yml" in (result.stdout + result.stderr)
    assert _snapshot(world) == before


def test_editing_the_exclusion_is_replayed_by_update_install(lifecycle_world: World) -> None:
    world = lifecycle_world
    _declare(world, "{exclude: [lint]}")
    assert driver.run(world, ("install",)).returncode == 0
    _declare(world, "{exclude: [review]}")
    result = driver.run(world, ("install",))
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert _deployed(world) == ["build", "lint"]
    assert _locked_lib(world)["skill_exclude"] == ["review"]


def _installed(world: World, skills: str = "{exclude: [lint]}") -> None:
    _declare(world, skills)
    result = driver.run(world, ("install",))
    assert result.returncode == 0, (result.stdout, result.stderr)


def test_audit_ci_accepts_an_exclusion_and_flags_a_deleted_kept_skill(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    _installed(world)
    clean = driver.run(world, ("audit", "--ci"))
    assert clean.returncode == 0, (clean.stdout, clean.stderr)

    import shutil

    shutil.rmtree(world.project / _SKILLS / "build")
    broken = driver.run(world, ("audit", "--ci"))
    assert broken.returncode != 0, (broken.stdout, broken.stderr)
    assert "build" in broken.stdout + broken.stderr


def test_pack_ships_what_the_exclusion_kept(lifecycle_world: World) -> None:
    from tests.lifecycle.world.scopes import use_registry

    world = lifecycle_world
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    manifest.update(targets=["claude"], license="MIT", description="Consumer.")
    manifest["dependencies"] = {
        "apm": [{"id": "lifecycle/p-kit", "version": "1.0.0", "skills": {"exclude": ["p-kit"]}}]
    }
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    use_registry(world)
    use_policy(world, "allow")
    installed = driver.run(world, ("install",))
    assert installed.returncode == 0, (installed.stdout, installed.stderr)
    assert not (world.project / _SKILLS / "p-kit").exists()

    packed = driver.run(world, ("pack", "--format", "claude", "--output", "./build"))
    assert packed.returncode == 0, (packed.stdout, packed.stderr)
    shipped = [p.as_posix() for p in (world.project / "build").rglob("SKILL.md")]
    assert shipped == [], shipped


def test_uninstall_removes_exactly_the_kept_skills(lifecycle_world: World) -> None:
    world = lifecycle_world
    _installed(world)
    foreign = world.project / _SKILLS / "lint"
    foreign.mkdir(parents=True)
    (foreign / "SKILL.md").write_text("mine\n", encoding="ascii")
    result = driver.run(world, ("uninstall", "../lib"))
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert _deployed(world) == ["lint"]
    assert (foreign / "SKILL.md").read_text(encoding="ascii") == "mine\n"


def test_widening_the_exclusion_prunes_the_newly_excluded_skill(lifecycle_world: World) -> None:
    world = lifecycle_world
    _installed(world, "{exclude: []}")
    assert _deployed(world) == ["build", "lint", "review"]
    _declare(world, "{exclude: [lint, review]}")
    result = driver.run(world, ("install",))
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert _deployed(world) == ["build"]
    assert _locked_lib(world)["skill_subset"] == ["build"]


def test_narrowing_the_exclusion_deploys_the_released_skill(lifecycle_world: World) -> None:
    world = lifecycle_world
    _installed(world, "{exclude: [lint, review]}")
    _declare(world, "{exclude: [lint]}")
    result = driver.run(world, ("install",))
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert _deployed(world) == ["build", "review"]


def test_upstream_adding_a_skill_deploys_it_and_removing_an_excluded_one_fails(
    lifecycle_world: World,
) -> None:
    import shutil

    world = lifecycle_world
    _installed(world)
    lib = world.project.parent / "lib"
    _skill(lib, "extra")
    result = driver.run(world, ("install", "--update"))
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert _deployed(world) == ["build", "extra", "review"]
    assert _locked_lib(world)["skill_exclude"] == ["lint"]

    shutil.rmtree(lib / ".apm" / "skills" / "lint")
    gone = driver.run(world, ("install", "--update"))
    assert gone.returncode != 0
    assert "lint" in gone.stdout + gone.stderr
    assert _deployed(world) == ["build", "extra", "review"]


def _native(world: World, name: str, skills: str, scope: str = "project") -> None:
    root = world.project if scope == "project" else world.apm_home
    manifest = yaml.safe_load((root / "apm.yml").read_text(encoding="utf-8"))
    manifest["targets"] = ["claude" if "claude" in name else "codex"]
    manifest["dependencies"] = {
        "apm": [{"path": world.packages[name].spec, "skills": yaml.safe_load(skills)}]
    }
    (root / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    use_policy(world, "allow")


def test_claude_native_plugin_exclusion_matches_the_positive_selection_posture(
    lifecycle_world: World,
) -> None:
    """Project scope deploys the kept skills loose, as `skills: [..]` does today."""
    world = lifecycle_world
    _native(world, "p-native-claude", "{exclude: [nothing-here]}")
    bad = driver.run(world, ("install",))
    assert bad.returncode != 0
    assert "nothing-here" in bad.stdout + bad.stderr
    assert not (world.project / "apm.lock.yaml").exists()


def test_claude_native_plugin_at_user_scope_is_parked_not_filtered(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    _native(world, "p-native-claude", "{exclude: [p-native-claude]}", scope="user")
    result = driver.run(world, ("install", "-g"), scope="user")
    text = result.stdout + result.stderr
    assert "skills: selection cannot be honored" in text, text
    assert not (world.apm_home / ".claude" / "skills" / "p-native-claude").exists()


def test_codex_native_plugin_exclusion_is_refused_whole(lifecycle_world: World) -> None:
    world = lifecycle_world
    _native(world, "p-native-codex", "{exclude: [p-native-codex]}", scope="user")
    result = driver.run(world, ("install", "-g", "--target", "codex"), scope="user")
    text = result.stdout + result.stderr
    assert result.returncode != 0, text
    assert "native plugin" in text and "exclude" in text, text


def test_registry_route_applies_the_exclusion_and_replays_it(lifecycle_world: World) -> None:
    from tests.lifecycle.world.scopes import use_registry

    world = lifecycle_world
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["targets"] = ["claude"]
    manifest["dependencies"] = {
        "apm": [{"id": "lifecycle/p-kit", "version": "1.0.0", "skills": {"exclude": ["p-kit"]}}]
    }
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    use_registry(world)
    use_policy(world, "allow")
    result = driver.run(world, ("install",))
    text = result.stdout + result.stderr
    assert result.returncode == 0, text
    assert not (world.project / _SKILLS / "p-kit").exists()
    (row,) = [d for d in _lock(world)["dependencies"] if d.get("source") == "registry"]
    assert row["skill_exclude"] == ["p-kit"]
    # Kept as a name no older APM can match, so it refuses the row instead of reading "all".
    assert row["skill_subset"] == ["<no-skills>"]
    frozen = driver.run(world, ("install", "--frozen"))
    assert frozen.returncode == 0, (frozen.stdout, frozen.stderr)


def test_upstream_renaming_an_excluded_skill_fails_and_keeps_the_deployment(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    _installed(world)
    before = _snapshot(world)
    lib = world.project.parent / "lib"
    (lib / ".apm" / "skills" / "lint").rename(lib / ".apm" / "skills" / "linter")
    result = driver.run(world, ("install", "--update"))
    assert result.returncode != 0, (result.stdout, result.stderr)
    assert "lint" in result.stdout + result.stderr
    assert _snapshot(world) == before


def test_frozen_refuses_a_manifest_exclusion_that_differs_from_the_lock(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    _installed(world)
    _declare(world, "{exclude: [review]}")
    before = _snapshot(world)
    result = driver.run(world, ("install", "--frozen"))
    assert result.returncode != 0, (result.stdout, result.stderr)
    assert _snapshot(world) == before
    assert _deployed(world) == ["build", "review"]


def test_a_diamond_with_an_include_and_an_exclude_edge_fails_clearly(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    _declare(world, "{exclude: [lint]}")
    mid = world.project.parent / "mid"
    mid.mkdir()
    (mid / "apm.yml").write_text(
        "name: mid\nversion: 1.0.0\ndependencies:\n  apm:\n"
        "    - path: ../lib\n      skills: [review]\n",
        encoding="ascii",
    )
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["dependencies"]["apm"].append({"path": "../mid"})
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    before = _snapshot(world)
    result = driver.run(world, ("install",))
    text = result.stdout + result.stderr
    assert result.returncode != 0, text
    assert "Conflicting skills selections" in text, text
    assert not (world.project / "apm.lock.yaml").exists()
    assert _snapshot(world) == before


def test_two_identical_exclusion_edges_merge(lifecycle_world: World) -> None:
    world = lifecycle_world
    _declare(world, "{exclude: [lint]}")
    mid = world.project.parent / "mid"
    mid.mkdir()
    (mid / "apm.yml").write_text(
        "name: mid\nversion: 1.0.0\ndependencies:\n  apm:\n"
        "    - path: ../lib\n      skills: {exclude: [lint]}\n",
        encoding="ascii",
    )
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["dependencies"]["apm"].append({"path": "../mid"})
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    result = driver.run(world, ("install",))
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert _deployed(world) == ["build", "review"]


def test_user_scope_applies_the_exclusion(lifecycle_world: World) -> None:
    world = lifecycle_world
    lib = world.project.parent / "lib"
    lib.mkdir()
    (lib / "apm.yml").write_text("name: lib\nversion: 1.0.0\n", encoding="ascii")
    for name in ("build", "lint", "review"):
        _skill(lib, name)
    manifest = yaml.safe_load((world.apm_home / "apm.yml").read_text(encoding="utf-8"))
    manifest["targets"] = ["claude"]
    manifest["dependencies"] = {"apm": [{"path": str(lib), "skills": {"exclude": ["lint"]}}]}
    (world.apm_home / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    use_policy(world, "allow")
    result = driver.run(world, ("install", "-g"), scope="user")
    assert result.returncode == 0, (result.stdout, result.stderr)
    deployed = sorted(
        p.parent.name for p in world.root.rglob("SKILL.md") if ".claude/skills" in p.as_posix()
    )
    assert deployed == ["build", "review"], deployed


@pytest.mark.parametrize("flag", ["lint", "*"])
def test_cli_skill_without_a_package_is_refused_on_an_exclusion_manifest(
    lifecycle_world: World, flag: str
) -> None:
    world = lifecycle_world
    _installed(world)
    before = _snapshot(world)
    result = driver.run(world, ("install", "--skill", flag))
    text = result.stdout + result.stderr
    assert result.returncode != 0, text
    assert "exclude" in text and "apm.yml" in text, text
    assert _snapshot(world) == before


def test_uninstalling_another_dependency_keeps_an_exclusion_selection(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    _installed(world)
    other = world.project.parent / "other"
    other.mkdir()
    (other / "apm.yml").write_text("name: other\nversion: 1.0.0\n", encoding="ascii")
    _skill(other, "extra")
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["dependencies"]["apm"].append({"path": "../other"})
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    assert driver.run(world, ("install",)).returncode == 0
    assert _deployed(world) == ["build", "extra", "review"]
    kept = _locked_lib(world)

    result = driver.run(world, ("uninstall", "../other"))
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert _deployed(world) == ["build", "review"]
    row = _locked_lib(world)
    assert row["skill_exclude"] == ["lint"]
    assert row["skill_subset"] == kept["skill_subset"] == ["build", "review"]
    again = driver.run(world, ("install", "--frozen"))
    assert again.returncode == 0, (again.stdout, again.stderr)


def test_manifestless_agent_folder_bundle_replays_an_exclusion_frozen(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    bundle = world.project.parent / "npx-layout"
    for name in ("fmt", "lint", "review"):
        _skill_at(bundle / ".agents" / "skills" / name, name)
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["targets"] = ["claude"]
    manifest["dependencies"] = {"apm": [{"path": "../npx-layout", "skills": {"exclude": ["lint"]}}]}
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    use_policy(world, "allow")

    first = driver.run(world, ("install",))
    assert first.returncode == 0, (first.stdout, first.stderr)
    assert _deployed(world) == ["fmt", "review"]
    installed = _snapshot(world)

    frozen = driver.run(world, ("install", "--frozen"))
    assert frozen.returncode == 0, (frozen.stdout, frozen.stderr)
    assert _deployed(world) == ["fmt", "review"], "frozen must not widen the deployment"
    assert _snapshot(world) == installed

    manifest["dependencies"]["apm"][0]["skills"] = {"exclude": ["typo"]}
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    bad = driver.run(world, ("install", "--frozen"))
    assert bad.returncode != 0
    assert "typo" in bad.stdout + bad.stderr


def _skill_at(folder, name: str) -> None:
    folder.mkdir(parents=True)
    text = f"---\nname: {name}\ndescription: {name} skill.\n---\n{name}\n"
    (folder / "SKILL.md").write_text(text, encoding="ascii")


def test_pack_accepts_an_install_whose_every_skill_was_excluded(lifecycle_world: World) -> None:
    from tests.lifecycle.world.scopes import use_registry

    world = lifecycle_world
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    manifest.update(targets=["claude"], license="MIT", description="Consumer.")
    manifest["dependencies"] = {
        "apm": [{"id": "lifecycle/p-skill", "version": "1.0.0", "skills": {"exclude": ["p-skill"]}}]
    }
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    use_registry(world)
    use_policy(world, "allow")
    installed = driver.run(world, ("install",))
    assert installed.returncode == 0, (installed.stdout, installed.stderr)
    assert not (world.project / _SKILLS / "p-skill").exists()

    packed = driver.run(world, ("pack", "--format", "claude", "--output", "./build"))
    text = packed.stdout + packed.stderr
    assert packed.returncode == 0, text
    assert "stale or partial" not in text
    assert [p for p in (world.project / "build").rglob("SKILL.md")] == []


def test_audit_rejects_a_typo_in_a_matching_manifest_and_lock_exclusion(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    _installed(world, "{exclude: []}")
    assert driver.run(world, ("audit", "--ci")).returncode == 0
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["dependencies"]["apm"][0]["skills"] = {"exclude": ["typo"]}
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    lock = _lock(world)
    for row in lock["dependencies"]:
        if "lib" in str(row.get("local_path", "")):
            row["skill_exclude"] = ["typo"]
    (world.project / "apm.lock.yaml").write_text(yaml.safe_dump(lock), encoding="ascii")

    install = driver.run(world, ("install",))
    assert install.returncode != 0 and "typo" in install.stdout + install.stderr
    audit = driver.run(world, ("audit", "--ci"))
    text = audit.stdout + audit.stderr
    assert audit.returncode != 0, text
    assert "typo" in text, text


def test_apm_lock_then_frozen_install_and_audit_keep_the_exclusion(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    _declare(world, "{exclude: [lint]}")
    locked = driver.run(world, ("lock",))
    assert locked.returncode == 0, (locked.stdout, locked.stderr)
    row = _locked_lib(world)
    assert row["skill_exclude"] == ["lint"]
    assert row["skill_subset"] == ["build", "review"]

    # `apm lock` records no deployed files, so a frozen install needs one install first.
    installed = driver.run(world, ("install",))
    assert installed.returncode == 0, (installed.stdout, installed.stderr)
    assert _locked_lib(world)["skill_subset"] == ["build", "review"]
    frozen = driver.run(world, ("install", "--frozen"))
    assert frozen.returncode == 0, (frozen.stdout, frozen.stderr)
    assert _deployed(world) == ["build", "review"]
    audit = driver.run(world, ("audit", "--ci"))
    assert audit.returncode == 0, (audit.stdout, audit.stderr)


def _agent_plugin_world(world: World, skills: object) -> None:
    import json

    from apm_cli.agent_plugins import PLUGIN_SCHEMA_ID

    plugin = world.project.parent / "plug"
    plugin.mkdir()
    (plugin / "plugin.json").write_text(
        json.dumps({"$schema": PLUGIN_SCHEMA_ID, "name": "ap", "description": "d"}),
        encoding="ascii",
    )
    for name in ("one", "two"):
        folder = plugin / "skills" / name
        folder.mkdir(parents=True)
        text = f"---\nname: {name}\ndescription: {name} skill.\n---\n{name}\n"
        (folder / "SKILL.md").write_text(text, encoding="ascii")
    _declare(world, "{exclude: [lint]}")
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["dependencies"]["apm"].append({"path": "../plug", "skills": skills})
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")


def _plugin_row(world: World) -> dict:
    (row,) = [d for d in _lock(world)["dependencies"] if "plug" in str(d.get("local_path", ""))]
    return row


def test_an_agent_plugin_skipped_by_the_targets_still_locks_its_kept_skills(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    _agent_plugin_world(world, {"exclude": ["one"]})
    result = driver.run(world, ("install",))
    assert result.returncode == 0, (result.stdout, result.stderr)
    row = _plugin_row(world)
    assert row["skill_exclude"] == ["one"]
    assert row["skill_subset"] == ["two"]


def test_an_exclusion_on_a_natively_registered_agent_plugin_is_refused(
    lifecycle_world: World,
) -> None:
    """Native registration takes the whole plugin, so an exclusion would leave `one` enabled."""
    world = lifecycle_world
    _agent_plugin_world(world, {"exclude": ["one"]})
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["targets"] = ["copilot"]
    manifest["dependencies"]["apm"] = manifest["dependencies"]["apm"][1:]
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    before = _snapshot(world)
    result = driver.run(world, ("install",))
    text = result.stdout + result.stderr
    assert result.returncode != 0, text
    assert "exclude" in text and "native" in text, text
    assert not (world.project / ".agents" / "plugins" / "ap").exists()
    assert _snapshot(world) == before


@pytest.mark.xfail(
    strict=True,
    reason=(
        "pre-existing on upstream/main 6f0a7b476a, with a positive `skills: [two]` too: "
        "audit --ci reads the skipped Agent Plugin's skills through the deployment "
        "boundary and finds none (#7045 follow-up, not specific to exclusion)"
    ),
)
def test_audit_ci_on_a_target_skipped_agent_plugin_is_a_known_gap(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    _agent_plugin_world(world, ["two"])
    assert driver.run(world, ("install",)).returncode == 0
    audit = driver.run(world, ("audit", "--ci"))
    assert audit.returncode == 0, (audit.stdout, audit.stderr)
