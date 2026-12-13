"""The same-name skill selector picks the resolver's shallowest declaration (#5832)."""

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


def test_equal_depth_resolves_by_node_id() -> None:
    winners = select_skill_winners(
        [_claim("acme/beta", 1, "review"), _claim("acme/alpha", 1, "review")]
    )

    assert winners.winner_of("review") == "acme/alpha"
    assert winners.loses("acme/beta", "review")


def test_an_ineligible_name_does_not_compete() -> None:
    """A shallow package whose subset leaves a name out never wins it."""
    winners = select_skill_winners(
        [_claim("acme/tools", 1, "lint"), _claim("acme/extras", 2, "review")]
    )

    assert not winners.shadowed
    assert not winners.loses("acme/extras", "review")
