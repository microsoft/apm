"""Partial-version semver ranges follow the OpenAPM v0.1 Section 7.3.1 table (#6702).

One range grammar serves the git ``ref:`` path, the marketplace ``version:``
path and the registry gate: ``^2.0`` is ``>=2.0.0 <3.0.0``, ``~1.4`` is
``>=1.4.0 <1.5.0`` and ``>=1.4`` is ``>=1.4.0``. A range the grammar cannot
read is refused when the manifest is read, never resolved to "no matching tag".
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from apm_cli.deps.git_semver_resolver import GitSemverResolver
from apm_cli.deps.registry.semver import is_semver_range, pick_best
from apm_cli.marketplace.errors import NoMatchingVersionError
from apm_cli.marketplace.ref_resolver import RemoteRef
from apm_cli.marketplace.semver import parse_semver, satisfies_range
from apm_cli.marketplace.version_resolver import is_version_constraint, resolve_version_constraint
from apm_cli.models.dependency.identity import InvalidSemverRangeError
from apm_cli.models.dependency.reference import DependencyReference
from apm_cli.policy._constraint_pinning import UnboundedReason, _classify_range

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-git-semver-preflight-resolution")]

# (range, versions it admits, versions it excludes), bounds per Section 7.3.1.
SPEC_BOUNDS = [
    ("^2.0", ["2.0.0", "2.3.1", "2.99.0"], ["1.9.9", "3.0.0"]),
    ("^1", ["1.0.0", "1.9.9"], ["0.9.9", "2.0.0"]),
    ("^0.2", ["0.2.0", "0.2.9"], ["0.1.9", "0.3.0"]),
    ("^0", ["0.0.0", "0.9.9"], ["1.0.0"]),
    ("^0.0", ["0.0.0", "0.0.9"], ["0.1.0"]),
    ("~1.4", ["1.4.0", "1.4.9"], ["1.3.9", "1.5.0"]),
    ("~1", ["1.0.0", "1.9.9"], ["0.9.9", "2.0.0"]),
    ("~0.2", ["0.2.0", "0.2.7"], ["0.3.0"]),
    (">=1.4", ["1.4.0", "9.0.0"], ["1.3.9"]),
    (">1.4", ["1.5.0"], ["1.4.0", "1.4.9"]),
    ("<=1.4", ["1.0.0", "1.4.9"], ["1.5.0"]),
    ("<3", ["2.9.9"], ["3.0.0"]),
    ("=1.4", ["1.4.0", "1.4.7"], ["1.3.9", "1.5.0"]),
    (">=2.0 <3", ["2.0.0", "2.9.9"], ["1.9.9", "3.0.0"]),
    ("1.x", ["1.0.0", "1.9.9"], ["2.0.0"]),
    ("1.5.x", ["1.5.0", "1.5.9"], ["1.6.0"]),
    ("*", ["0.0.1", "7.0.0"], []),
    (">=1.0.0, <1.5.0", ["1.0.0", "1.4.9"], ["0.9.0", "1.5.0"]),
    (">=1.0,<2.0", ["1.0.0", "1.9.9"], ["2.0.0"]),
    ("^1 || ^2", ["1.5.0", "2.5.0"], ["0.9.0", "3.0.0"]),
    ("1.x || >=2.5.0 <3.0.0", ["1.9.9", "2.9.9"], ["2.4.0", "3.0.0"]),
    ("1.2.3 - 2.3.4", ["1.2.3", "2.3.4"], ["1.2.2", "2.3.5"]),
    ("1.2 - 2.3", ["1.2.0", "2.3.9"], ["1.1.9", "2.4.0"]),
]

MALFORMED = ["^", "~", ">=", "~a.b", "^1.2.3.4", "^01.2", "1.2.3 -", "^1 ||", "|| ^1", "!=1.0.0"]

REPORTER_TAGS = ["1.9.0", "2.0.0", "2.3.1", "3.0.0-rc.1"]


@pytest.mark.parametrize(("spec", "inside", "outside"), SPEC_BOUNDS)
def test_partial_range_reads_as_the_spec_table(spec, inside, outside):
    assert is_semver_range(spec)
    for version in inside:
        assert satisfies_range(parse_semver(version), spec), (spec, version)
    for version in outside:
        assert not satisfies_range(parse_semver(version), spec), (spec, version)


@pytest.mark.parametrize("spec", ["1.4", "2"])
def test_bare_partial_version_stays_a_literal_git_ref(spec):
    dep = DependencyReference.parse_from_dict(
        {"git": "https://github.com/acme/repo.git", "ref": spec}
    )
    assert dep.ref_kind == "literal"


def test_partial_ranges_keep_prerelease_exclusion():
    assert pick_best("^2.0", [*REPORTER_TAGS, "2.4.0-beta.1"]) == "2.3.1"
    assert pick_best("~1.4", ["1.4.2", "1.5.0-rc.1"]) == "1.4.2"
    assert pick_best("~1.4", ["1.5.0-rc.1"]) is None


@pytest.mark.parametrize("spec", ["~1.4", ">=2.0 <3", "^2.0", ">=1.4"])
def test_git_ref_partial_range_routes_to_semver(spec):
    dep = DependencyReference.parse_from_dict(
        {"git": "https://github.com/acme/repo.git", "ref": spec}
    )
    assert dep.ref_kind == "semver"


@pytest.mark.parametrize("spec", ["^", "~a.b"])
def test_git_ref_malformed_range_names_the_accepted_forms(spec):
    dep = DependencyReference.parse_from_dict(
        {"git": "https://github.com/acme/repo.git", "ref": spec}
    )
    with pytest.raises(InvalidSemverRangeError) as excinfo:
        dep.ref_kind  # noqa: B018
    message = str(excinfo.value)
    assert repr(spec) in message
    assert "~1.4" in message
    assert "^2.0" in message


def test_git_ref_caret_two_part_resolves_reporter_tags():
    resolver_stub = MagicMock()
    resolver_stub.list_remote_refs.return_value = [
        RemoteRef(name=f"refs/tags/v{tag}", sha=str(i) * 40) for i, tag in enumerate(REPORTER_TAGS)
    ]
    result = GitSemverResolver(resolver_stub).resolve(
        owner_repo="acme/repo", package_name="repo", constraint="^2.0"
    )
    assert result.resolved_tag == "v2.3.1"


@patch("apm_cli.marketplace.version_resolver.RefResolver")
def test_marketplace_caret_two_part_resolves_reporter_tags(mock_resolver):
    mock_resolver.return_value.list_remote_refs.return_value = [
        RemoteRef(name=f"refs/tags/secrets-vault--v{tag}", sha=str(i) * 40)
        for i, tag in enumerate(REPORTER_TAGS)
    ]
    tag, _sha = resolve_version_constraint("secrets-vault", "acme/plugins", "^2.0")
    assert tag == "secrets-vault--v2.3.1"


@patch("apm_cli.marketplace.version_resolver.RefResolver")
def test_marketplace_no_match_names_the_highest_available_version(mock_resolver):
    mock_resolver.return_value.list_remote_refs.return_value = [
        RemoteRef(name=f"refs/tags/secrets-vault--v{tag}", sha=str(i) * 40)
        for i, tag in enumerate(REPORTER_TAGS)
    ]
    with pytest.raises(NoMatchingVersionError) as excinfo:
        resolve_version_constraint("secrets-vault", "acme/plugins", "^4.0")
    assert "highest available: secrets-vault--v3.0.0-rc.1" in str(excinfo.value)


@pytest.mark.parametrize("spec", [*MALFORMED, ">=1.4 ||", "2.1.0abc"])
def test_marketplace_unreadable_range_is_refused_when_the_manifest_is_read(spec):
    with pytest.raises(ValueError, match="Invalid semver range") as excinfo:
        DependencyReference.parse_from_dict(
            {"name": "secrets-vault", "marketplace": "acme", "version": spec}
        )
    message = str(excinfo.value)
    assert repr(spec) in message
    assert "^2.0" in message


@pytest.mark.parametrize(("spec", "exact"), [("1.4", "=1.4.0"), ("0.12", "=0.12.0")])
def test_marketplace_bare_partial_version_is_refused_naming_its_ranges(spec, exact):
    with pytest.raises(ValueError, match="Invalid semver range") as excinfo:
        DependencyReference.parse_from_dict(
            {"name": "secrets-vault", "marketplace": "acme", "version": spec}
        )
    message = str(excinfo.value)
    assert repr(spec) in message
    for form in (exact, f"~{spec}", f"^{spec}"):
        assert form in message, form


@pytest.mark.parametrize("spec", ["^2.0", ">=1.4", "~2.1", "1.5.x", "*", "v2.0.0", "main"])
def test_marketplace_readable_version_is_accepted(spec):
    dep = DependencyReference.parse_from_dict(
        {"name": "secrets-vault", "marketplace": "acme", "version": spec}
    )
    assert dep.marketplace_version_spec == spec


@pytest.mark.parametrize(
    ("spec", "reason"),
    [
        ("^1 || ^2", None),
        (">=1.0,<2.0", None),
        ("1.2 - 2.3", None),
        ("^1 || >=2.0.0", UnboundedReason.OPEN_UPPER),
        (">=1.4", UnboundedReason.OPEN_UPPER),
        # Any wildcard or open alternative or conjunct unpins the whole constraint.
        ("^1 || *", UnboundedReason.WILDCARD),
        ("^*", UnboundedReason.WILDCARD),
        ("~*", UnboundedReason.WILDCARD),
        ("=*", UnboundedReason.WILDCARD),
        (">=1.0,*", UnboundedReason.WILDCARD),
        ("^1.x || >1.0.0", UnboundedReason.GREATER_THAN_ONLY),
        # Controls stay pinned.
        ("^1.2.0", None),
        (">=1.0 <2", None),
        ("1.x", None),
    ],
)
def test_pinned_constraint_judges_every_alternative(spec, reason):
    assert _classify_range(spec) is reason


@pytest.mark.parametrize("spec", ["^2.0", "~1.4", "1.5.x", "*", "^1 || ^2", "1.2 - 2.3"])
def test_marketplace_range_routes_to_tag_resolution(spec):
    assert is_version_constraint(spec)


@pytest.mark.parametrize(
    ("spec", "prerelease"),
    [
        (">1.4", "1.5.0-rc.1"),
        (">1", "2.0.0-rc.1"),
        ("1.4.x", "1.4.0-rc.1"),
        ("=1.4", "1.4.0-rc.1"),
        ("1.x", "1.0.0-rc.1"),
        ("~1.4", "1.5.0-rc.1"),
        ("^2.0", "3.0.0-rc.1"),
        ("1.2 - 2.3", "1.2.0-rc.1"),
    ],
)
def test_a_partial_bound_never_admits_a_prerelease_it_does_not_name(spec, prerelease):
    assert not satisfies_range(parse_semver(prerelease), spec)


def test_a_prerelease_the_range_names_stays_admitted():
    assert satisfies_range(parse_semver("1.5.0-rc.2"), ">=1.5.0-rc.1 <1.6")


def test_a_prerelease_opt_in_holds_only_in_the_alternative_that_names_it():
    # node-semver scopes the opt-in to the comparator set naming the tuple.
    assert pick_best("* || =1.2.3-beta.1", ["1.2.3-beta.1"]) == "1.2.3-beta.1"
    assert pick_best("* || =1.2.3-beta.1", ["1.2.3-beta.2"]) is None
    assert pick_best(">=1.2.3-beta.0 <1.3.0", ["1.2.3-beta.2"]) == "1.2.3-beta.2"


@pytest.mark.parametrize(
    ("ref", "kind"),
    [
        ("1.xml", "literal"),
        ("1.x-maintenance", "literal"),
        ("1.x", "semver"),
        ("1.2.x", "semver"),
        ("1.x.x", "semver"),
    ],
)
def test_a_wildcard_part_is_a_range_only_as_a_whole_token(ref, kind):
    dep = DependencyReference.parse_from_dict(
        {"git": "https://github.com/acme/repo.git", "ref": ref}
    )
    assert dep.ref_kind == kind


@pytest.mark.parametrize("spec", ["1" * 40, "2", "20241231"])
def test_a_bare_number_stays_a_literal_ref_on_every_path(spec):
    dep = DependencyReference.parse_from_dict(
        {"git": "https://github.com/acme/repo.git", "ref": spec}
    )
    assert dep.ref_kind == "literal"
    market = DependencyReference.parse_from_dict(
        {"name": "secrets-vault", "marketplace": "acme", "version": spec}
    )
    assert market.marketplace_version_spec == spec


@pytest.mark.parametrize("spec", ["1.x ||", "1.2 -", "1.x.3", "|| 1.x", "1.2 - 2.3 -"])
def test_a_malformed_wildcard_or_hyphen_range_is_refused_on_every_path(spec):
    with pytest.raises(ValueError, match="Invalid semver range"):
        DependencyReference.parse_from_dict(
            {"name": "secrets-vault", "marketplace": "acme", "version": spec}
        )
    dep = DependencyReference.parse_from_dict(
        {"git": "https://github.com/acme/repo.git", "ref": spec}
    )
    with pytest.raises(InvalidSemverRangeError):
        dep.ref_kind  # noqa: B018


@pytest.mark.parametrize(
    ("ref", "forms"), [("2", ("^2", "=2.0.0", "<3.0.0")), ("12", ("^12", "=12.0.0"))]
)
def test_a_bare_number_names_the_literal_and_the_range_forms(ref, forms):
    from apm_cli.marketplace.semver import literal_version_hint

    hint = literal_version_hint(ref)
    assert "read as a literal git ref" in hint
    for form in forms:
        assert form in hint


@pytest.mark.parametrize("ref", ["main", "v2", "1234567", "1" * 40, "2.0", ""])
def test_only_a_short_bare_number_gets_the_range_forms(ref):
    from apm_cli.marketplace.semver import literal_version_hint

    assert literal_version_hint(ref) == ""
