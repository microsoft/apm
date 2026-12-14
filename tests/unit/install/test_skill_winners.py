"""The same-name skill selector: the shallowest declaration wins; ties stay last-writer (#5832)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from apm_cli.install.skill_winners import SkillClaim, select_skill_winners

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-skill-layout")]


def _claim(key: str, depth: int, *names: str) -> SkillClaim:
    return SkillClaim(dep_key=key, depth=depth, node_id=key, names=frozenset(names))


def test_a_declared_package_wins_over_a_transitive_one_whatever_the_order() -> None:
    winners = select_skill_winners(
        [_claim("acme/extras", 2, "review"), _claim("acme/tools", 1, "review", "lint")]
    )

    assert winners.winner_of("review") == "acme/tools"
    assert winners.loses("acme/extras", "review")
    assert not winners.loses("acme/tools", "review")
    assert dict(winners.shadowed) == {"review": ("acme/extras",)}
    assert winners.winner_of("lint") is None


def test_equal_depth_claims_decide_nothing_between_them() -> None:
    """A tie at the shallowest depth is left to the documented last-installed-wins write."""
    winners = select_skill_winners(
        [_claim("acme/beta", 1, "review"), _claim("acme/alpha", 1, "review")]
    )

    assert not winners.shadowed
    assert winners.winner_of("review") is None
    assert not winners.loses("acme/alpha", "review")
    assert not winners.loses("acme/beta", "review")


def test_a_deeper_claim_loses_to_a_shallowest_tie() -> None:
    """Every deeper claim loses; the tied shallowest claims all stay free to write."""
    winners = select_skill_winners(
        [
            _claim("acme/extras", 2, "review"),
            _claim("acme/beta", 1, "review"),
            _claim("acme/alpha", 1, "review"),
        ]
    )

    assert winners.loses("acme/extras", "review")
    assert not winners.loses("acme/alpha", "review")
    assert not winners.loses("acme/beta", "review")
    assert winners.winner_of("review") is None
    assert winners.shallower_of("review") == ("acme/alpha", "acme/beta")
    assert dict(winners.shadowed) == {"review": ("acme/extras",)}


def test_an_ineligible_name_does_not_compete() -> None:
    """A shallow package whose subset leaves a name out never wins it."""
    winners = select_skill_winners(
        [_claim("acme/tools", 1, "lint"), _claim("acme/extras", 2, "review")]
    )

    assert not winners.shadowed
    assert not winners.loses("acme/extras", "review")


def test_the_decision_and_the_write_read_one_skill_source_listing(tmp_path) -> None:
    """The write reuses the listing the decision read, even if a source appears in between."""
    from types import SimpleNamespace

    from apm_cli.install.skill_winners import decided_skill_sources, effective_skill_names
    from apm_cli.models.apm_package import APMPackage, DependencyReference, PackageInfo, PackageType

    root = tmp_path / "tools"
    (root / ".apm" / "skills" / "review").mkdir(parents=True)
    (root / ".apm" / "skills" / "review" / "SKILL.md").write_text("---\nname: review\n---\n")
    (root / "apm.yml").write_text("name: tools\nversion: 1.0.0\n")
    info = PackageInfo(
        package=APMPackage.from_apm_yml(root / "apm.yml"),
        install_path=root,
        dependency_ref=DependencyReference.parse("acme/tools"),
        package_type=PackageType.APM_PACKAGE,
    )
    integrator = SimpleNamespace(skill_source_memo={})

    decided = decided_skill_sources(integrator, info)
    (root / ".apm" / "skills" / "late").mkdir()
    (root / ".apm" / "skills" / "late" / "SKILL.md").write_text("---\nname: late\n---\n")

    assert decided_skill_sources(integrator, info) is decided
    assert effective_skill_names(info, source_selection=decided) == frozenset({"review"})


def test_each_decision_lists_skill_sources_afresh(tmp_path) -> None:
    """The memo lives from one decision to its writes: the next decision re-lists.

    Install and audit replay each reset it before deciding, so a package
    re-materialized for a later decision (update, reinstall, replay after
    install) is never served an earlier listing.
    """
    from types import SimpleNamespace

    from apm_cli.install.drift_replay_support import replay_skill_winners
    from apm_cli.install.skill_winners import (
        decided_skill_sources,
        effective_skill_names,
        install_skill_winners,
    )
    from apm_cli.models.apm_package import APMPackage, DependencyReference, PackageInfo, PackageType

    root = tmp_path / "tools"
    (root / ".apm" / "skills" / "review").mkdir(parents=True)
    (root / ".apm" / "skills" / "review" / "SKILL.md").write_text("---\nname: review\n---\n")
    (root / "apm.yml").write_text("name: tools\nversion: 1.0.0\n")
    info = PackageInfo(
        package=APMPackage.from_apm_yml(root / "apm.yml"),
        install_path=root,
        dependency_ref=DependencyReference.parse("acme/tools"),
        package_type=PackageType.APM_PACKAGE,
    )
    integrator = SimpleNamespace(skill_source_memo={}, skill_winners=None)
    ctx = SimpleNamespace(
        dependency_graph=None, targets=(), integrators={"skill": integrator}, existing_lockfile=None
    )

    first = decided_skill_sources(integrator, info)
    (root / ".apm" / "skills" / "late").mkdir()
    (root / ".apm" / "skills" / "late" / "SKILL.md").write_text("---\nname: late\n---\n")
    install_skill_winners(ctx, [], {})
    after_install = decided_skill_sources(integrator, info)
    replay_skill_winners([], (), False, integrator)

    assert after_install is not first
    assert decided_skill_sources(integrator, info) is not after_install
    assert effective_skill_names(info, source_selection=after_install) == frozenset(
        {"review", "late"}
    )


@pytest.mark.parametrize(
    ("module", "materialize", "decide"),
    [
        (
            "install/phases/integrate.py",
            "prepare_integration_materialization(",
            "preflight_skill_materializations(",
        ),
        ("install/drift.py", "_materialize_install_path(", "replay_skill_winners("),
    ],
)
def test_no_package_is_materialized_after_the_skill_decision(
    module: str, materialize: str, decide: str
) -> None:
    """Between a decision and its writes nothing re-materializes a package (the memo's lifetime)."""
    from pathlib import Path

    import apm_cli

    source = (Path(apm_cli.__file__).parent / module).read_text(encoding="utf-8")
    decision = source.index(decide)
    assert materialize in source[:decision]
    assert materialize not in source[decision:]


def test_a_memoized_listing_is_rooted_where_the_integrator_listed_before(tmp_path) -> None:
    """Under a symlinked root the decision's listing equals the integrator's own (resolved) one.

    The integrator lists on ``install_path.resolve()``; the decision lists on the
    install path as materialized. Both must root every skill source at the
    resolved package root, so a memo hit deploys exactly what main deployed.
    """
    from copy import copy

    from apm_cli.install.skill_winners import decided_skill_sources
    from apm_cli.integration.skill_preflight import selected_skill_sources
    from apm_cli.models.apm_package import APMPackage, DependencyReference, PackageInfo, PackageType

    real = tmp_path / "real" / "tools"
    for name in ("review", "lint"):
        (real / ".apm" / "skills" / name).mkdir(parents=True)
        (real / ".apm" / "skills" / name / "SKILL.md").write_text(f"---\nname: {name}\n---\n")
    (real / "apm.yml").write_text("name: tools\nversion: 1.0.0\n")
    (tmp_path / "link").symlink_to(tmp_path / "real", target_is_directory=True)
    linked = tmp_path / "link" / "tools"
    info = PackageInfo(
        package=APMPackage.from_apm_yml(linked / "apm.yml"),
        install_path=linked,
        dependency_ref=DependencyReference.parse("acme/tools"),
        package_type=PackageType.APM_PACKAGE,
    )
    resolved = copy(info)
    resolved.install_path = linked.resolve()

    memoized = decided_skill_sources(SimpleNamespace(skill_source_memo={}), info)
    direct = selected_skill_sources(resolved)

    assert (memoized.route, memoized.native_root) == (direct.route, direct.native_root)
    assert memoized.children == direct.children
    assert all(path.is_relative_to(real.resolve()) for path in memoized.children.values())
