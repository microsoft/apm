"""``--skill`` never overlays a ``skills: {exclude}`` dependency (#3203, PR #7045 review)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from apm_cli.install.package_resolution import effective_dependency_selection
from apm_cli.models.dependency.reference import DependencyReference

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I1")]


def _exclusion() -> DependencyReference:
    return DependencyReference(repo_url="acme/skills", skill_exclude=["lint"])


@pytest.mark.parametrize("names", [("lint",), ("*",), ()])
def test_the_cli_overlay_on_an_exclusion_is_refused_for_every_install_shape(names) -> None:
    ctx = SimpleNamespace(
        skill_subset=tuple(n for n in names if n != "*") or None,
        skill_subset_from_cli=True,
        only_packages=(),
    )
    with pytest.raises(ValueError, match="exclude"):
        effective_dependency_selection(_exclusion(), ctx)


def test_without_an_overlay_the_exclusion_is_untouched() -> None:
    ctx = SimpleNamespace(skill_subset=None, skill_subset_from_cli=False, only_packages=())
    assert effective_dependency_selection(_exclusion(), ctx).skill_subset is None
    assert effective_dependency_selection(_exclusion(), None).skill_subset is None
