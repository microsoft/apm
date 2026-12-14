"""The same-name skill selector: the shallowest declaration wins; ties stay last-writer (#5832)."""

from __future__ import annotations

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
