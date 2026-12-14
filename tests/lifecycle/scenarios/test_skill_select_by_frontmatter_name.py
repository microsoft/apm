"""`--skill NAME` selects a skill by its frontmatter `name`, as `npx skills add` does (#5990).

PROMISE: P-INV-I7 -- `apm install PKG --skill NAME` deploys exactly the skill
whose SKILL.md `name:` (or folder name) is NAME; an unknown or ambiguous NAME
fails with nothing written; an internal skill (`metadata.internal: true`)
outside skills/ installs only when named explicitly, a skills/<name> one installs
as 0.40.1 did, and INSTALL_INTERNAL_SKILLS changes nothing (source: issue
#5990 record 7622853736 and its 0.40.3 parity rule; QL oracle SEL-1..6, AUD X4).
CELL: OP=install SRC=git PRIM=skill SCOPE=project GATE=policy-allow
SELECT={none, frontmatter, folder, repeated, unknown, ambiguous, internal}.
"""

from __future__ import annotations

import json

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
_SLUG = "acme/kit"
# folder -> (frontmatter name, internal)
_KIT = {
    "reviewer": ("code-review", False),
    "linter": ("linter", False),
    "hidden": ("hidden-helper", True),
}


def _skill(root, folder: str, name: str, *, internal: bool = False) -> None:
    path = root / "skills" / folder
    path.mkdir(parents=True)
    meta = "metadata:\n  internal: true\n" if internal else ""
    text = f"---\nname: {name}\ndescription: The {name} skill.\n{meta}---\n{folder}\n"
    (path / "SKILL.md").write_text(text, encoding="utf-8")


def _world(world: World, kit: dict[str, tuple[str, bool]] = _KIT) -> None:
    # An npx-style skills repository: no apm.yml, skills under skills/.
    package = world.project.parent / "kit"
    package.mkdir()
    for folder, (name, internal) in kit.items():
        _skill(package, folder, name, internal=internal)
    world.services.publish(_SLUG, package)
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["targets"] = ["claude"]
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    use_policy(world, "allow")


def _deployed(world: World) -> list[str]:
    root = world.project / _SKILLS
    return sorted(p.name for p in root.iterdir()) if root.is_dir() else []


def _snapshot(world: World) -> LifecycleStateSnapshot:
    return LifecycleStateSnapshot.capture(world.project, targets=("claude",))


def _lock(world: World) -> dict:
    return yaml.safe_load((world.project / "apm.lock.yaml").read_text(encoding="utf-8"))


def _lines(stdout: str) -> list[str]:
    return [line.strip() for line in stdout.splitlines()]


def test_sel1_no_skill_flag_installs_every_public_skill(lifecycle_world: World) -> None:
    world = lifecycle_world
    _world(world)
    world.env["INSTALL_INTERNAL_SKILLS"] = "1"  # D-X4: the npx variable changes nothing

    result = driver.run(world, ("install", _SLUG))
    assert result.returncode == 0, (result.stdout, result.stderr)
    # 0.40.1 parity (#5990, 0.40.3): the skills/ default reads no frontmatter, so the
    # internal skills/hidden installs as 0.40.1 installs it.
    assert _deployed(world) == ["hidden", "linter", "reviewer"]
    installed = _snapshot(world)
    again = driver.run(world, ("install",))
    assert again.returncode == 0, (again.stdout, again.stderr)
    assert _snapshot(world) == installed


@pytest.mark.parametrize(
    ("selectors", "expected"),
    [
        (("code-review",), ["reviewer"]),  # SEL-2: frontmatter name
        (("reviewer",), ["reviewer"]),  # SEL-3: folder name
        (("code-review", "linter"), ["linter", "reviewer"]),  # SEL-4: repeated
    ],
    ids=["sel2-frontmatter", "sel3-folder", "sel4-repeated"],
)
def test_skill_flag_selects_by_frontmatter_or_folder_name(
    lifecycle_world: World, selectors: tuple[str, ...], expected: list[str]
) -> None:
    world = lifecycle_world
    _world(world)
    args = ["install", _SLUG]
    for selector in selectors:
        args += ["--skill", selector]

    result = driver.run(world, tuple(args))
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert _deployed(world) == expected
    # One status marker on the mapping line, printed once, ASCII only (I6, I9).
    assert result.stdout.isascii(), result.stdout
    mapped = _lines(result.stdout).count("[i] --skill 'code-review' -> reviewer")
    assert mapped == ("code-review" in selectors), result.stdout
    # The selection replays: a clean frozen install deploys the same set.
    installed = _snapshot(world)
    for path in (world.project / _SKILLS).iterdir():
        for file in sorted(path.rglob("*"), reverse=True):
            file.unlink() if file.is_file() else file.rmdir()
        path.rmdir()
    frozen = driver.run(world, ("install", "--frozen"))
    assert frozen.returncode == 0, (frozen.stdout, frozen.stderr)
    assert _snapshot(world) == installed


def test_sel5_unknown_name_fails_names_the_skills_and_writes_nothing(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    _world(world)
    before = _snapshot(world)
    manifest = (world.project / "apm.yml").read_bytes()

    result = driver.run(world, ("install", _SLUG, "--skill", "nope"))
    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "nope" in output
    assert "code-review" in output, output
    # Path aliases match but are never listed as available (Z-ALIAS-LISTED).
    assert "reviewer" in output and "skills/reviewer" not in output, output
    assert (world.project / "apm.yml").read_bytes() == manifest
    assert not (world.project / "apm.lock.yaml").exists()
    assert _snapshot(world) == before
    by_path = driver.run(world, ("install", _SLUG, "--skill", "skills/linter"))
    assert by_path.returncode == 0, (by_path.stdout, by_path.stderr)
    assert _deployed(world) == ["linter"]


def test_sel6_a_name_two_skills_share_is_refused_naming_both(lifecycle_world: World) -> None:
    """D-P2a: two skills in one container share the frontmatter name: refused, both named."""
    world = lifecycle_world
    _world(world, {"first": ("dup", False), "second": ("dup", False)})
    before = _snapshot(world)

    result = driver.run(world, ("install", _SLUG, "--skill", "dup"))
    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "--skill 'dup' names more than one skill" in output, output
    assert "skills/first" in output and "skills/second" in output, output
    assert "matched no declared skills" not in output, output  # one canonical error (I9)
    assert not (world.project / "apm.lock.yaml").exists()
    assert _snapshot(world) == before
    # The printed hint, executed verbatim: pick one by its path.
    assert "Select one by its path, for example: --skill skills/first" in output, output
    pick = driver.run(world, ("install", _SLUG, "--skill", "skills/first"))
    assert pick.returncode == 0, (pick.stdout, pick.stderr)
    assert _deployed(world) == ["first"]


def test_x4_an_internal_skill_installs_only_when_named(lifecycle_world: World) -> None:
    world = lifecycle_world
    _world(world)

    result = driver.run(world, ("install", _SLUG, "--skill", "hidden-helper"))
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert _deployed(world) == ["hidden"]
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    (entry,) = manifest["dependencies"]["apm"]
    assert entry["skills"] == ["hidden"]  # B-2: the resolved folder, still explicit
    (locked,) = _lock(world)["dependencies"]
    assert locked["skill_subset"] == ["hidden"]
    assert "[i] --skill 'hidden-helper' -> hidden" in _lines(result.stdout), result.stdout
    assert any(p.startswith(f"{_SKILLS}/hidden/") for p in locked["deployed_files"])


def test_a_folder_name_two_skills_share_is_refused_naming_both(lifecycle_world: World) -> None:
    """AUD R3: skills/a/x and skills/b/x in one container: `--skill x` picks neither."""
    world = lifecycle_world
    _world(world, {"a/x": ("x-alpha", False), "b/x": ("x-beta", False)})
    before = _snapshot(world)

    result = driver.run(world, ("install", _SLUG, "--skill", "x"))
    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "--skill 'x' names more than one skill" in output, output
    assert "skills/a/x" in output and "skills/b/x" in output, output
    assert "matched no declared skills" not in output, output  # one canonical error (I9)
    assert not (world.project / "apm.lock.yaml").exists()
    assert _snapshot(world) == before
    # The hint: pick one by its path.
    pick = driver.run(world, ("install", _SLUG, "--skill", "skills/b/x"))
    assert pick.returncode == 0, (pick.stdout, pick.stderr)
    assert _deployed(world) == ["x"]
    skill = (world.project / _SKILLS / "x" / "SKILL.md").read_text(encoding="ascii")
    assert "x-beta" in skill


def _declare(world: World, skills: list[str]) -> None:
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    manifest.setdefault("dependencies", {})["apm"] = [{"git": _SLUG, "skills": skills}]
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")


def test_b1_a_frontmatter_name_is_recorded_as_its_folder_once(lifecycle_world: World) -> None:
    """B-1/B-4: the CLI name resolves once, apm.yml and the lock record the folder."""
    world = lifecycle_world
    _world(world)

    result = driver.run(world, ("install", _SLUG, "--skill", "code-review"))
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert _lines(result.stdout).count("[i] --skill 'code-review' -> reviewer") == 1, result.stdout
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    (entry,) = manifest["dependencies"]["apm"]
    assert entry["skills"] == ["reviewer"]
    (locked,) = _lock(world)["dependencies"]
    assert locked["skill_subset"] == ["reviewer"]
    # B-4: a converged re-run changes no byte and translates nothing.
    manifest_bytes = (world.project / "apm.yml").read_bytes()
    installed = _snapshot(world)
    again = driver.run(world, ("install",))
    assert again.returncode == 0, (again.stdout, again.stderr)
    assert "->" not in again.stdout
    assert (world.project / "apm.yml").read_bytes() == manifest_bytes
    assert _snapshot(world) == installed


def test_b3_a_hand_written_name_is_refused_by_frozen_and_audit_until_installed(
    lifecycle_world: World,
) -> None:
    """B-3: --frozen and audit --ci never translate; `apm install` records the folder."""
    world = lifecycle_world
    _world(world)
    _declare(world, ["reviewer"])
    first = driver.run(world, ("install",))
    assert first.returncode == 0, (first.stdout, first.stderr)
    _declare(world, ["code-review"])  # hand-written frontmatter name
    before = _snapshot(world)
    manifest_bytes = (world.project / "apm.yml").read_bytes()

    outputs = []
    for command in (("install", "--frozen"), ("audit", "--ci")):
        refused = driver.run(world, command)
        output = refused.stdout + refused.stderr
        assert refused.returncode == 1, (command, output)
        assert "apm install" in output, output
        assert (world.project / "apm.yml").read_bytes() == manifest_bytes
        assert _snapshot(world) == before
        outputs.append(output)

    # The hint: a plain install resolves the name once and records the folder.
    hint = driver.run(world, ("install",))
    assert hint.returncode == 0, (hint.stdout, hint.stderr)
    assert "[i] --skill 'code-review' -> reviewer" in _lines(hint.stdout), hint.stdout
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    assert manifest["dependencies"]["apm"][0]["skills"] == ["reviewer"]
    frozen = driver.run(world, ("install", "--frozen"))
    assert frozen.returncode == 0, (frozen.stdout, frozen.stderr)
    audit = driver.run(world, ("audit", "--ci"))
    assert audit.returncode == 0, (audit.stdout, audit.stderr)


def test_an_apm_package_answers_to_the_frontmatter_names_of_the_skills_it_deploys(
    lifecycle_world: World,
) -> None:
    """A package with apm.yml selects through its own layout, not the npx walk."""
    world = lifecycle_world
    package = world.project.parent / "apm-kit"
    reviewer = package / ".apm" / "skills" / "reviewer"
    reviewer.mkdir(parents=True)
    (package / "apm.yml").write_text("name: apm-kit\nversion: 1.0.0\n", encoding="ascii")
    (reviewer / "SKILL.md").write_bytes(_skill_text("code-review"))
    committed = package / ".github" / "skills" / "other"
    committed.mkdir(parents=True)
    (committed / "SKILL.md").write_bytes(_skill_text("other"))
    world.services.publish("acme/apm-kit", package)
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["targets"] = ["claude"]
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    use_policy(world, "allow")

    result = driver.run(world, ("install", "acme/apm-kit", "--skill", "code-review"))
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert _deployed(world) == ["reviewer"]
    assert "[i] --skill 'code-review' -> reviewer" in _lines(result.stdout), result.stdout


def _skill_text(name: str) -> bytes:
    return f"---\nname: {name}\ndescription: The {name} skill.\n---\nbody\n".encode("ascii")


def test_a_unique_alias_for_one_copy_of_a_shared_folder_keeps_which_copy(
    lifecycle_world: World,
) -> None:
    """group-a/review and group-b/review conflict; `--skill review-b` deploys group-b's copy."""
    world = lifecycle_world
    _world(world, {"group-a/review": ("review-a", False), "group-b/review": ("review-b", False)})

    result = driver.run(world, ("install", _SLUG, "--skill", "review-b"))
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert _deployed(world) == ["review"]
    skill = (world.project / _SKILLS / "review" / "SKILL.md").read_text(encoding="ascii")
    assert "name: review-b" in skill
    assert "[i] --skill 'review-b' -> skills/group-b/review" in _lines(result.stdout), result.stdout


def test_an_undeclared_plugin_skill_is_never_selectable_or_suggested_by_its_alias(
    lifecycle_world: World,
) -> None:
    """Z-ALIAS-WIDEN: aliases come only from skills the plugin declares."""
    world = lifecycle_world
    package = world.project.parent / "plugin"
    (package / ".claude-plugin").mkdir(parents=True)
    (package / ".claude-plugin/plugin.json").write_text(
        json.dumps({"name": "plugin", "skills": ["./skills/declared"]}), encoding="ascii"
    )
    _skill(package, "declared", "declared-alias")
    _skill(package, "undeclared", "secret-alias")
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["targets"] = ["claude"]
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    use_policy(world, "allow")
    before = _snapshot(world)

    refused = driver.run(world, ("install", "../plugin", "--skill", "secret-alias"))
    assert refused.returncode == 1, (refused.stdout, refused.stderr)
    assert _snapshot(world) == before
    unknown = driver.run(world, ("install", "../plugin", "--skill", "nope"))
    output = unknown.stdout + unknown.stderr
    assert unknown.returncode == 1, output
    assert "declared" in output and "secret-alias" not in output, output
    assert _snapshot(world) == before


def test_a_frontmatter_name_widens_a_declared_selection_by_its_folder(
    lifecycle_world: World,
) -> None:
    """A second `--skill <frontmatter name>` adds that skill's folder to the declared subset."""
    world = lifecycle_world
    _world(world)
    first = driver.run(world, ("install", _SLUG, "--skill", "linter"))
    assert first.returncode == 0, (first.stdout, first.stderr)
    second = driver.run(world, ("install", _SLUG, "--skill", "code-review"))
    assert second.returncode == 0, (second.stdout, second.stderr)
    assert _deployed(world) == ["linter", "reviewer"]
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    (entry,) = manifest["dependencies"]["apm"]
    assert sorted(entry["skills"]) == ["linter", "reviewer"]


def _paired_parents(world: World) -> None:
    """pkg-a pins kit's linter to claude and pkg-b its other to copilot: a pairing."""
    for slug, skill, target in (
        ("acme/pkg-a", "linter", "claude"),
        ("acme/pkg-b", "other", "copilot"),
    ):
        root = world.project.parent / slug.split("/")[1]
        root.mkdir()
        edge = {"git": _SLUG, "skills": [skill], "targets": [target]}
        manifest = {"name": root.name, "version": "1.0.0", "dependencies": {"apm": [edge]}}
        (root / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
        world.services.publish(slug, root)
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["targets"] = ["claude", "copilot"]
    manifest.setdefault("dependencies", {})["apm"] = ["acme/pkg-a", "acme/pkg-b"]
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")


def test_a_frontmatter_name_over_a_paired_dependency_records_its_folder_on_its_own_edge(
    lifecycle_world: World,
) -> None:
    """Z-CLI-NOXLATE: the CLI edge, per-edge checks and the lock pairing use the folder."""
    world = lifecycle_world
    kit = {
        "reviewer": ("code-review", False),
        "linter": ("linter", False),
        "other": ("other", False),
    }
    _world(world, kit)
    _paired_parents(world)
    assert driver.run(world, ("install",)).returncode == 0

    result = driver.run(world, ("install", _SLUG, "--skill", "code-review"))
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert _lines(result.stdout).count("[i] --skill 'code-review' -> reviewer") == 1, result.stdout
    claude, agents = world.project / _SKILLS, world.project / ".agents/skills"
    assert sorted(p.name for p in claude.iterdir()) == ["linter", "reviewer"]
    assert sorted(p.name for p in agents.iterdir()) == ["other", "reviewer"]
    (entry,) = [d for d in _lock(world)["dependencies"] if d["repo_url"] == _SLUG]
    assert entry["skill_subset"] == ["linter", "other", "reviewer"]
    # Exact (AUD Z2): code-review becomes its folder on its own edge only;
    # linter stays on claude and other on copilot; no projection widens.
    assert entry["subset_pairings"] == [
        {"skills": ["reviewer"]},
        {"skills": ["linter", "reviewer"], "targets": ["claude"]},
        {"skills": ["other", "reviewer"], "targets": ["copilot"]},
    ], entry["subset_pairings"]
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    assert {"git": _SLUG, "skills": ["reviewer"]} in [
        {k: v for k, v in d.items() if k in ("git", "skills")}
        for d in manifest["dependencies"]["apm"]
        if isinstance(d, dict)
    ], manifest

    # Converged (I2): a bare install, --frozen and audit --ci change no bytes.
    installed = _snapshot(world)
    for argv in (("install",), ("install", "--frozen"), ("audit", "--ci")):
        rerun = driver.run(world, argv)
        assert rerun.returncode == 0, (argv, rerun.stdout, rerun.stderr)
        assert _snapshot(world) == installed, argv


def _converged_bytes(world: World) -> dict[str, bytes]:
    roots = ("apm.yml", "apm.lock.yaml", _SKILLS, ".agents/skills")
    files = [p for r in roots for p in [world.project / r, *(world.project / r).rglob("*")]]
    return {p.relative_to(world.project).as_posix(): p.read_bytes() for p in files if p.is_file()}


def test_a_frontmatter_name_and_its_folder_converge_to_identical_bytes(
    lifecycle_world: World,
) -> None:
    """AUD: `--skill code-review` and `--skill reviewer` over a paired dependency, each
    from a fresh project on the same published commits, write byte-identical apm.yml,
    lock (subset_pairings included) and deployed trees."""
    import shutil

    world = lifecycle_world
    kit = {
        "reviewer": ("code-review", False),
        "linter": ("linter", False),
        "other": ("other", False),
    }
    _world(world, kit)
    _paired_parents(world)
    pristine = world.project.parent / "pristine"
    shutil.copytree(world.project, pristine, symlinks=True)

    converged = {}
    for selector in ("code-review", "reviewer"):
        shutil.rmtree(world.project)
        shutil.copytree(pristine, world.project, symlinks=True)
        assert driver.run(world, ("install",)).returncode == 0
        result = driver.run(world, ("install", _SLUG, "--skill", selector))
        assert result.returncode == 0, (selector, result.stdout, result.stderr)
        converged[selector] = _converged_bytes(world)
    assert "apm.lock.yaml" in converged["reviewer"]
    assert converged["code-review"] == converged["reviewer"]


def _fresh_install(world: World, pristine, *argv: str):
    import shutil

    shutil.rmtree(world.project)
    shutil.copytree(pristine, world.project, symlinks=True)
    return driver.run(world, ("install", _SLUG, *argv))


@pytest.mark.parametrize("selector", ["Code-Review", "CODE-REVIEW"])
def test_a_frontmatter_name_matches_without_regard_to_ascii_case(
    lifecycle_world: World, selector: str
) -> None:
    """D-SEL-CASE-ASCII: `--skill Code-Review` installs code-review's folder, as npx does,
    and records the folder, byte-identical to the lowercase run (I2, I3)."""
    import shutil

    world = lifecycle_world
    _world(world)
    pristine = world.project.parent / "pristine"
    shutil.copytree(world.project, pristine, symlinks=True)

    lower = _fresh_install(world, pristine, "--skill", "code-review")
    assert lower.returncode == 0, (lower.stdout, lower.stderr)
    expected = _converged_bytes(world)

    result = _fresh_install(world, pristine, "--skill", selector)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert _deployed(world) == ["reviewer"]
    assert f"[i] --skill '{selector}' -> reviewer" in _lines(result.stdout), result.stdout
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    (entry,) = manifest["dependencies"]["apm"]
    assert entry["skills"] == ["reviewer"], entry  # the folder, never the user's casing
    assert _converged_bytes(world) == expected

    installed = _snapshot(world)
    for argv in (("install",), ("install", "--frozen"), ("audit", "--ci")):
        rerun = driver.run(world, argv)
        assert rerun.returncode == 0, (argv, rerun.stdout, rerun.stderr)
        assert _snapshot(world) == installed, argv


def test_names_that_differ_only_in_ascii_case_are_refused_naming_both(
    lifecycle_world: World,
) -> None:
    """D-SEL-CASE-ASCII: Code-Review and code-review in one package: no first-wins."""
    world = lifecycle_world
    _world(world, {"first": ("Code-Review", False), "second": ("code-review", False)})
    before = _snapshot(world)

    result = driver.run(world, ("install", _SLUG, "--skill", "code-review"))
    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "--skill 'code-review' names more than one skill" in output, output
    assert "skills/first" in output and "skills/second" in output, output
    assert "matched no declared skills" not in output, output
    assert not (world.project / "apm.lock.yaml").exists()
    assert _snapshot(world) == before
    # The printed hint, executed verbatim.
    assert "Select one by its path, for example: --skill skills/first" in output, output
    pick = driver.run(world, ("install", _SLUG, "--skill", "skills/first"))
    assert pick.returncode == 0, (pick.stdout, pick.stderr)
    assert _deployed(world) == ["first"]


@pytest.mark.parametrize(
    ("kit", "selector"),
    [
        ({"kelvin": ("key", False)}, "\u212aey"),  # KELVIN SIGN folds to k in Unicode
        ({"umlaut": ("\u00dcber", False)}, "\u00fcber"),
        ({"reviewer": ("code-review", False)}, "Skills/Reviewer"),
        ({"reviewer": ("code-review", False)}, "REVIEWER"),
    ],
    ids=["kelvin-sign", "non-ascii-case", "path-case", "folder-case"],
)
def test_a_non_ascii_name_or_a_folder_or_path_matches_only_exactly(
    lifecycle_world: World, kit: dict[str, tuple[str, bool]], selector: str
) -> None:
    """D-SEL-CASE-ASCII and D-SEL-ALIAS: case folding is ASCII-only and frontmatter-only."""
    world = lifecycle_world
    _world(world, kit)
    before = _snapshot(world)

    result = driver.run(world, ("install", _SLUG, "--skill", selector))
    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "matched no declared skills" in output, output
    assert not (world.project / "apm.lock.yaml").exists()
    assert _snapshot(world) == before


def _case_sensitive(root) -> bool:
    probe = root / "CaseProbe"
    probe.mkdir()
    try:
        return not (root / "caseprobe").exists()
    finally:
        probe.rmdir()


@pytest.fixture(params=["none", "t4-case"])
def _t4_mutant(request, lifecycle_world):  # [mutant] #6105 do not merge
    lifecycle_world.env["APM_MUTANT"] = request.param
    return request.param


@pytest.mark.parametrize("selector", ["Review", "review"])
def test_two_folders_that_differ_only_in_case_are_refused_with_nothing_written(
    lifecycle_world: World, selector: str, _t4_mutant: str
) -> None:
    """D-SEL-ALIAS on a case-sensitive file system: two folders that differ only in
    case make `--skill Review` ambiguous, so the install is refused naming both
    folders before any write (discovery owner, #6005)."""
    world = lifecycle_world
    if not _case_sensitive(world.project.parent):
        pytest.skip("needs a case-sensitive file system")
    _world(world, {"Review": ("alpha", False), "review": ("beta", False)})
    before = _snapshot(world)

    result = driver.run(world, ("install", _SLUG, "--skill", selector))
    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "skills/Review" in output and "skills/review" in output, output
    assert not (world.project / "apm.lock.yaml").exists()
    assert _snapshot(world) == before


def test_a_folder_that_case_folds_to_another_skills_name_is_refused_naming_both(
    lifecycle_world: World,
) -> None:
    """D-SEL-CASE-ASCII: `review` is one skill's folder and, case-folded, another's
    frontmatter name (`Review`): no silent pick, both paths named, zero writes."""
    world = lifecycle_world
    _world(world, {"review": ("alpha", False), "x": ("Review", False)})
    before = _snapshot(world)

    result = driver.run(world, ("install", _SLUG, "--skill", "review"))
    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "--skill 'review' names more than one skill" in output, output
    assert "skills/review" in output and "skills/x" in output, output
    assert not (world.project / "apm.lock.yaml").exists()
    assert _snapshot(world) == before
    hint = output.split("Select one by its path, for example: --skill ", 1)[1].split()[0]
    pick = driver.run(world, ("install", _SLUG, "--skill", hint))
    assert pick.returncode == 0, (pick.stdout, pick.stderr)
    assert _deployed(world) == [hint.rsplit("/", 1)[-1]]


def _entries(world: World, section: str) -> list:
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    return [e for e in (manifest.get(section) or {}).get("apm") or [] if isinstance(e, dict)]


def _converges(world: World) -> None:
    installed = _snapshot(world)
    for argv in (("install",), ("install", "--frozen"), ("audit", "--ci")):
        rerun = driver.run(world, argv)
        assert rerun.returncode == 0, (argv, rerun.stdout, rerun.stderr)
        assert _snapshot(world) == installed, argv


def test_a_dev_dependency_records_the_folder_a_case_variant_names(lifecycle_world: World) -> None:
    """B1: `--dev --skill Code-Review` records `reviewer` in devDependencies (I1, I2, I3)."""
    world = lifecycle_world
    _world(world)

    result = driver.run(world, ("install", _SLUG, "--dev", "--skill", "Code-Review"))
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert _deployed(world) == ["reviewer"]
    (entry,) = _entries(world, "devDependencies")
    assert entry["skills"] == ["reviewer"], entry
    _converges(world)


def test_every_declaration_of_a_dependency_records_its_folders(lifecycle_world: World) -> None:
    """B1: a dependency declared in dependencies and devDependencies with frontmatter
    names: one install rewrites both entries to folders, then converges."""
    world = lifecycle_world
    _world(world)
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["dependencies"] = {"apm": [{"git": _SLUG, "skills": ["Code-Review"]}]}
    manifest["devDependencies"] = {"apm": [{"git": _SLUG, "skills": ["code-review", "linter"]}]}
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")

    result = driver.run(world, ("install",))
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert [e["skills"] for e in _entries(world, "dependencies")] == [["reviewer"]]
    assert [e["skills"] for e in _entries(world, "devDependencies")] == [["linter", "reviewer"]]
    _converges(world)


def test_a_manifest_folder_selector_stays_folder_first_across_reinstalls(
    lifecycle_world: World,
) -> None:
    """AUD: apm.yml `skills: [review]` names the review folder, even though another
    skill's frontmatter name is Review. A manifest selector never reaches the CLI
    refusal, so it is folder-first, deploys review and leaves apm.yml bytes alone."""
    import shutil

    world = lifecycle_world
    _world(world, {"review": ("alpha", False), "x": ("Review", False)})
    _declare(world, ["review"])
    manifest = (world.project / "apm.yml").read_bytes()

    for attempt in ("fresh", "relocked"):
        result = driver.run(world, ("install",))
        assert result.returncode == 0, (attempt, result.stdout, result.stderr)
        assert _deployed(world) == ["review"], attempt
        skill = (world.project / _SKILLS / "review" / "SKILL.md").read_text(encoding="ascii")
        assert "name: alpha" in skill, attempt
        assert (world.project / "apm.yml").read_bytes() == manifest, attempt
        (world.project / "apm.lock.yaml").unlink()
        shutil.rmtree(world.project / _SKILLS)
