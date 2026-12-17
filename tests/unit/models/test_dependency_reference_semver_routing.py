"""Semver-routing detection on ``DependencyReference``.

The ``ref_kind`` property classifies ``reference`` values so the install
pipeline can route to the git-semver resolver only when the author wrote
a semver range. Literal tags, branch names, and SHAs MUST keep their
existing literal-routing behaviour.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from apm_cli.deps.git_semver_resolver import GitSemverResolver
from apm_cli.marketplace.ref_resolver import RemoteRef
from apm_cli.models.dependency.reference import DependencyReference

pytestmark = pytest.mark.unit


@pytest.mark.req("req-rs-003", "req-rs-008")
class TestStringShorthandRouting:
    """Routing from the ``owner/repo#<ref>`` shorthand."""

    def test_string_shorthand_with_caret_range_routes_to_semver(self) -> None:
        dep = DependencyReference.parse("acme/some-skills#^1.2.0")
        assert dep.reference == "^1.2.0"
        assert dep.ref_kind == "semver"

    def test_string_shorthand_with_tilde_range_routes_to_semver(self) -> None:
        dep = DependencyReference.parse("acme/some-skills#~2.1.0")
        assert dep.ref_kind == "semver"

    def test_string_shorthand_with_wildcard_routes_to_semver(self) -> None:
        dep = DependencyReference.parse("acme/some-skills#1.2.x")
        assert dep.ref_kind == "semver"

    def test_string_shorthand_with_branch_name_does_not_route_to_semver(self) -> None:
        dep = DependencyReference.parse("acme/some-skills#main")
        assert dep.reference == "main"
        assert dep.ref_kind == "literal"

    def test_string_shorthand_with_sha_does_not_route_to_semver(self) -> None:
        dep = DependencyReference.parse("acme/some-skills#abc1234")
        assert dep.ref_kind == "literal"

    def test_no_reference_returns_none(self) -> None:
        dep = DependencyReference.parse("acme/some-skills")
        assert dep.reference is None
        assert dep.ref_kind is None


class TestObjectFormRouting:
    """Routing from the ``{git: ..., ref: ...}`` object form."""

    def test_object_form_caret_range_routes_to_semver(self) -> None:
        dep = DependencyReference.parse_from_dict(
            {
                "git": "https://github.com/acme/some-skills.git",
                "ref": "^1.2.0",
            }
        )
        assert dep.reference == "^1.2.0"
        assert dep.ref_kind == "semver"

    def test_object_form_branch_name_does_not_route_to_semver(self) -> None:
        dep = DependencyReference.parse_from_dict(
            {
                "git": "https://github.com/acme/some-skills.git",
                "ref": "main",
            }
        )
        assert dep.ref_kind == "literal"


class TestLiteralTagRegressionTrap:
    """Regression trap: literal ``v1.2.3`` tag MUST NOT route to semver.

    ``v1.2.3`` is a valid git tag literal; before #1488, authors who
    wrote ``ref: v1.2.3`` got an exact-tag clone. Routing this through
    the semver resolver would be a behaviour break.
    """

    @pytest.mark.req("req-rs-003")
    def test_literal_tag_v1_2_3_does_not_route_to_semver(self) -> None:
        dep = DependencyReference.parse("acme/some-skills#v1.2.3")
        assert dep.reference == "v1.2.3"
        # ``v1.2.3`` does NOT parse as a semver range (leading 'v' is not
        # an operator); the literal path takes it. The git-semver resolver
        # is never invoked, preserving pre-#1488 behaviour.
        assert dep.ref_kind == "literal"

    def test_bare_version_1_2_3_routes_to_semver(self) -> None:
        # The mirror case: ``1.2.3`` with no prefix parses as an exact-
        # version semver constraint, so it DOES route through the
        # resolver. The resolver's bare-version fallback pattern covers
        # the case where the remote tag is also literally ``1.2.3``.
        dep = DependencyReference.parse("acme/some-skills#1.2.3")
        assert dep.reference == "1.2.3"
        assert dep.ref_kind == "semver"

    def test_subpath_tag_with_at_v_separator_parses_as_literal_ref(self) -> None:
        dep = DependencyReference.parse("owner/repo/packages/somepackage#somepackage@v1.0.1")

        assert dep.repo_url == "owner/repo"
        assert dep.virtual_path == "packages/somepackage"
        assert dep.reference == "somepackage@v1.0.1"
        assert dep.ref_kind == "literal"

    def test_shorthand_alias_before_ref_fragment_is_still_rejected(self) -> None:
        with pytest.raises(ValueError, match="Shorthand '@alias' is not supported"):
            DependencyReference.parse("owner/repo@alias")

    def test_subpath_shorthand_alias_before_ref_fragment_is_still_rejected(self) -> None:
        with pytest.raises(ValueError, match="Shorthand '@alias' is not supported"):
            DependencyReference.parse("owner/repo/subpath@alias#main")


_RANGE_TABLE_TAGS = ["0.2.0", "0.2.7", "0.3.0", "1.4.9", "1.9.0", "2.0.0", "2.3.1", "3.0.0"]


@pytest.mark.parametrize(
    ("spec", "tag"),
    [
        pytest.param(">=1.0.0, <2.0.0", "v1.9.0", id="comma-and"),
        pytest.param("^1 || ^2", "v2.3.1", id="or-union"),
        pytest.param("~0.2", "v0.2.7", id="tilde-0_x"),
        pytest.param("1.0.0 - 1.5.0", "v1.4.9", id="hyphen"),
    ],
)
def test_a_range_table_ref_is_classified_semver_and_picks_its_tag(spec: str, tag: str) -> None:
    """#3648: ref classification routes every range-table form to the semver resolver."""
    dep = DependencyReference.parse_from_dict(
        {"git": "https://github.com/acme/repo.git", "ref": spec}
    )
    assert dep.ref_kind == "semver"
    remote = MagicMock()
    remote.list_remote_refs.return_value = [
        RemoteRef(name=f"refs/tags/v{t}", sha=str(i) * 40) for i, t in enumerate(_RANGE_TABLE_TAGS)
    ]
    result = GitSemverResolver(remote).resolve(
        owner_repo="acme/repo", package_name="repo", constraint=spec
    )
    assert result.resolved_tag == tag
