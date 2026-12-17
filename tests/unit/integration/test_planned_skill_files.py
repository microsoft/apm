"""The sibling-skill link plan mirrors skill deployment for one target (#5523)."""

from pathlib import Path

import pytest

from apm_cli.install.deployable_source_plan import DeployableSourcePlan
from apm_cli.integration.skill_preflight import planned_skill_files
from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.models.apm_package import APMPackage, PackageInfo, PackageType
from apm_cli.models.dependency import DependencyReference

pytestmark = [pytest.mark.component, pytest.mark.promise("P-OWN-skills-root-derivation")]


def _package(tmp_path: Path) -> PackageInfo:
    root = tmp_path / "package" / "review"
    source = root / ".apm" / "skills" / "review"
    source.mkdir(parents=True)
    (source / "SKILL.md").write_bytes(
        b"---\nname: review\ndescription: Review\n---\nPackage review.\n"
    )
    return PackageInfo(
        package=APMPackage(name="review", version="1.0.0", package_path=root),
        install_path=root,
        dependency_ref=DependencyReference.parse("../review"),
        package_type=PackageType.APM_PACKAGE,
    )


def _plan(info: PackageInfo, subset: tuple[str, ...] | None = None) -> DeployableSourcePlan:
    return DeployableSourcePlan.create(
        info,
        [KNOWN_TARGETS["copilot"]],
        skill_subset=subset,
        hooks_approved=False,
        canvas_approved=False,
        skip_bin=True,
    )


def test_planned_skill_files_maps_selected_skill_files_to_target_destination(tmp_path: Path):
    """Agents link to the deployed copy of a sibling skill (#5523)."""
    info = _package(tmp_path)
    source = info.install_path.resolve() / ".apm" / "skills" / "review"
    (source / "refs").mkdir()
    (source / "refs" / "guide.md").write_text("guide", encoding="utf-8")
    project = tmp_path / "project"
    target = KNOWN_TARGETS["copilot"]

    planned = planned_skill_files(info, target, project, _plan(info))

    destination = project / target.skills_rel_root / "review"
    assert planned == {
        source / "SKILL.md": destination / "SKILL.md",
        source / "refs" / "guide.md": destination / "refs" / "guide.md",
    }
    assert all(path.is_file() for path in planned)


def test_planned_skill_files_is_empty_for_unselected_skill_or_unknown_plan(tmp_path: Path):
    info = _package(tmp_path)
    (info.install_path / ".apm" / "skills" / "other").mkdir()
    (info.install_path / ".apm" / "skills" / "other" / "SKILL.md").write_text(
        "---\nname: other\ndescription: d\n---\n", encoding="utf-8"
    )
    target = KNOWN_TARGETS["copilot"]
    project = tmp_path / "project"

    planned = planned_skill_files(info, target, project, _plan(info, ("other",)))

    assert {path.parent.name for path in planned} == {"other"}
    assert all(path.is_file() for path in planned)
    assert planned_skill_files(info, target, project, None) == {}


def test_planned_skill_files_honours_the_effective_pairing_for_the_target(tmp_path: Path):
    """The caller's effective pairing, not the raw dependency one, narrows the plan."""
    from apm_cli.models.dependency.subsets import SkillTargetSelection, SubsetPairing

    info = _package(tmp_path)
    project = tmp_path / "project"
    pairing = SkillTargetSelection((SubsetPairing(("review",), ("claude",)),))

    plan = _plan(info)
    assert planned_skill_files(info, KNOWN_TARGETS["copilot"], project, plan, pairing) == {}
    claude = planned_skill_files(info, KNOWN_TARGETS["claude"], project, plan, pairing)
    assert claude
    assert all(path.is_file() for path in claude)


def test_planned_skill_files_unions_pairings_of_targets_sharing_a_skills_root(tmp_path: Path):
    """Deployment fills a shared root with every sharing target's skills (#5529 follow-up)."""
    from apm_cli.models.dependency.subsets import merge_edge_pairings

    info = _package(tmp_path)
    project = tmp_path / "project"
    copilot, codex = KNOWN_TARGETS["copilot"], KNOWN_TARGETS["codex"]
    assert copilot.skills_rel_root == codex.skills_rel_root
    pairing = merge_edge_pairings([(["other"], ["copilot"]), (["review"], ["codex"])])
    plan = _plan(info)

    alone = planned_skill_files(info, copilot, project, plan, pairing)
    shared = planned_skill_files(info, copilot, project, plan, pairing, [copilot, codex])

    assert alone == {}
    assert {destination.parent.name for destination in shared.values()} == {"review"}
    assert all(source.is_file() for source in shared)


def test_a_bundle_sibling_link_plans_to_the_configured_cowork_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """#6912 review (skill_preflight:153, red at 0cd6acea): the bundle route planned links
    under <root>/copilot-cowork/skills (the display placeholder) while its writer deploys to
    the configured Cowork folder; a link to a sibling bundle skill names the deployed one."""
    cowork = tmp_path / "cowork-skills"
    monkeypatch.setenv("APM_COPILOT_COWORK_SKILLS_DIR", str(cowork))
    root = tmp_path / "package" / "bundle"
    for name in ("a", "b"):
        skill = root / "skills" / name
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: {name}\n---\nSee ../b/SKILL.md\n", encoding="utf-8"
        )
    info = PackageInfo(
        package=APMPackage(name="bundle", version="1.0.0", package_path=root),
        install_path=root,
        dependency_ref=DependencyReference.parse("../bundle"),
        package_type=PackageType.SKILL_BUNDLE,
    )
    target = KNOWN_TARGETS["copilot-cowork"].for_scope(user_scope=True)
    plan = DeployableSourcePlan.create(
        info,
        [target],
        skill_subset=None,
        hooks_approved=False,
        canvas_approved=False,
        skip_bin=True,
    )

    planned = planned_skill_files(info, target, tmp_path / "home", plan)

    sibling = root.resolve() / "skills" / "b" / "SKILL.md"
    assert planned.get(sibling) == cowork / "b" / "SKILL.md", dict(planned)
    assert all(path.is_file() for path in planned)
