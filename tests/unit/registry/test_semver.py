"""Tests for registry wrappers around the canonical APM semver matcher.

Covers the parse-time gate (``is_semver_range``) that rejects branch names and
commit SHAs when an entry routes to a registry, plus the range-matching logic
used by the resolver to pick the best published version.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from apm_cli.deps.registry.semver import (
    is_semver_range,
    match_version,
    pick_best,
)

pytestmark = pytest.mark.unit


class TestIsSemverRange:
    """``is_semver_range`` is the parse-time gate for registry-routed deps."""

    @pytest.mark.parametrize(
        "spec",
        [
            "1.0.0",
            "^1.0.0",
            "^1.2.3",
            "~1.2.3",
            ">=1.0.0",
            "<2.0.0",
            ">=1.0.0 <2.0.0",
            ">1.0.0",
            "<=2.0.0",
            "1.2.x",
            "1.2.*",
            "1.0.0-beta.1",
            "1.0.0+build.42",
            # ``=X.Y.Z`` is the npm- and cargo-style explicit-equality
            # operator. Treated as a valid (and pinned) range so that
            # ``require_pinned_constraint: true`` accepts it.
            "=1.2.3",
            "=0.0.1",
            "=1.2.3-beta.1",
        ],
    )
    def test_accepts_valid_ranges(self, spec):
        assert is_semver_range(spec)

    @pytest.mark.parametrize(
        "spec",
        [
            "main",
            "develop",
            "abc123d",
            "abc123def4567",
            "latest",
            "",
            "v1@bad",
            "not-a-version",
            "@invalid",
            "v1.0.0",
            # A bare partial version stays a literal ref (a ``1.4`` release
            # branch or tag); a range needs an operator or a wildcard.
            "1.2",
            "1",
            # pip-style ``==1.2.3`` is NOT part of the node-semver grammar
            # APM follows; rejecting it points users at the supported
            # ``=1.2.3`` / bare ``1.2.3`` forms.
            "==1.2.3",
            "=garbage",
            "^",
            "~a.b",
        ],
    )
    def test_rejects_invalid_refs(self, spec):
        assert not is_semver_range(spec)

    @pytest.mark.parametrize(
        ("spec", "lowest", "first_excluded"),
        [
            # Formerly rejected two-part forms read as OpenAPM v0.1 section 7.3.1 (#6702).
            ("^1.2", "1.2.0", "2.0.0"),
            ("~1.2", "1.2.0", "1.3.0"),
            (">=1", "1.0.0", None),
            ("<2", "0.0.0", "2.0.0"),
            (">=1,<2", "1.0.0", "2.0.0"),
            ("1.x", "1.0.0", "2.0.0"),
            ("1.*", "1.0.0", "2.0.0"),
            ("*", "0.0.0", None),
            ("=1.2", "1.2.0", "1.3.0"),
        ],
    )
    def test_partial_range_has_the_spec_bounds(self, spec, lowest, first_excluded):
        assert is_semver_range(spec)
        assert match_version(spec, lowest)
        if first_excluded is not None:
            assert not match_version(spec, first_excluded)


class TestMatchVersion:
    """Range-matching semantics."""

    @pytest.mark.parametrize(
        "spec,version",
        [
            ("^1.2.0", "1.2.0"),
            ("^1.2.0", "1.5.0"),
            ("^1.2.0", "1.99.99"),
            ("^0.2.3", "0.2.3"),
            ("^0.2.3", "0.2.99"),
            ("~1.2.3", "1.2.3"),
            ("~1.2.3", "1.2.99"),
            ("1.2.x", "1.2.0"),
            ("1.2.x", "1.2.99"),
            (">=1.0.0 <2.0.0", "1.99.0"),
            (">=1.0.0", "1.0.0"),
            ("1.0.0", "1.0.0"),
            ("1.0.0-beta.1", "1.0.0-beta.1"),
        ],
    )
    def test_match(self, spec, version):
        assert match_version(spec, version)

    @pytest.mark.parametrize(
        "spec,version",
        [
            ("^1.2.0", "2.0.0"),
            ("^1.2.0", "1.1.99"),
            ("^0.2.3", "0.3.0"),
            ("^0.2.3", "0.2.2"),
            ("~1.2.3", "1.3.0"),
            ("1.2.x", "1.3.0"),
            (">=1.0.0 <2.0.0", "2.0.0"),
            ("1.0.0", "1.0.1"),
            ("1.0.0", "0.9.99"),
        ],
    )
    def test_no_match(self, spec, version):
        assert not match_version(spec, version)

    def test_invalid_spec_does_not_match(self):
        assert not match_version("main", "1.0.0")

    def test_invalid_version_does_not_match(self):
        assert not match_version("^1.0.0", "abc")


class TestPickBest:
    """``pick_best`` returns the highest matching version, or None."""

    def test_picks_highest_in_range(self):
        versions = ["1.0.0", "1.2.0", "1.5.3", "2.0.0"]
        assert pick_best("^1.0.0", versions) == "1.5.3"

    def test_skips_outside_range(self):
        versions = ["1.0.0", "1.2.0", "2.0.0"]
        assert pick_best("~1.2.0", versions) == "1.2.0"

    def test_no_match_returns_none(self):
        assert pick_best(">=2.0.0", ["1.0.0"]) is None

    def test_invalid_spec_returns_none(self):
        assert pick_best("main", ["1.0.0"]) is None

    def test_skips_unparseable_versions(self):
        # An unparseable entry in the list is silently skipped, not raised.
        versions = ["1.0.0", "garbage", "1.5.0"]
        assert pick_best("^1.0.0", versions) == "1.5.0"

    def test_caret_zero_zero_x(self):
        """^0.0.x semantics: only the patch matches exactly."""
        assert pick_best("^0.0.3", ["0.0.3", "0.0.4"]) == "0.0.3"
        assert pick_best("^0.0.3", ["0.0.4", "0.0.5"]) is None

    def test_prerelease_sorts_before_release(self):
        versions = ["1.0.0-beta.1", "1.0.0"]
        assert pick_best(">=1.0.0-beta.1 <2.0.0", versions) == "1.0.0"


class TestPickBestPrereleaseOptIn:
    """OpenAPM v0.1 section 7.3.1 pre-release opt-in (issue #3466).

    A pre-release candidate is eligible only when the range names a
    pre-release on the same [major, minor, patch] tuple; otherwise it is
    discarded before highest-match selection.
    """

    @pytest.mark.parametrize(
        "spec,versions,expected",
        [
            ("^1.2.3", ["1.2.3", "1.3.0-beta.1"], "1.2.3"),
            (">=1.2.0 <2.0.0", ["1.9.0", "2.0.0-rc.1"], "1.9.0"),
            ("~1.2.0", ["1.2.4", "1.2.5-alpha.1"], "1.2.4"),
            ("1.2.x", ["1.2.0", "1.2.1-rc.1"], "1.2.0"),
            (">=1.0.0", ["1.0.0", "3.0.0-beta"], "1.0.0"),
        ],
    )
    def test_stable_range_discards_prereleases(self, spec, versions, expected):
        assert pick_best(spec, versions) == expected

    def test_stable_range_with_only_prereleases_matches_nothing(self):
        assert pick_best("^1.0.0", ["1.1.0-beta.1", "1.2.0-rc.1"]) is None

    def test_same_tuple_prerelease_range_selects_prerelease(self):
        versions = ["1.1.0-alpha", "1.1.0-beta"]
        assert pick_best(">=1.1.0-alpha <1.2.0", versions) == "1.1.0-beta"

    def test_same_tuple_prerelease_range_still_prefers_release(self):
        versions = ["1.0.9", "1.1.0-alpha", "1.1.0-beta", "1.1.0", "1.1.5"]
        assert pick_best(">=1.1.0-alpha <1.2.0", versions) == "1.1.5"

    def test_prerelease_range_rejects_prerelease_on_other_tuple(self):
        versions = ["1.2.0", "1.5.0-beta"]
        assert pick_best(">=1.2.0-alpha <2.0.0", versions) == "1.2.0"

    def test_prerelease_range_tuple_from_upper_bound(self):
        versions = ["1.9.0", "2.0.0-alpha.1", "2.0.0-beta.1"]
        assert pick_best(">=1.0.0 <2.0.0-beta.1", versions) == "2.0.0-alpha.1"

    def test_caret_prerelease_admits_same_tuple_only(self):
        versions = ["1.2.3-beta.2", "1.2.4-beta.1"]
        assert pick_best("^1.2.3-beta.1", versions) == "1.2.3-beta.2"

    def test_exact_prerelease_spec_selects_it(self):
        assert pick_best("1.0.0-beta.1", ["1.0.0-beta.1", "0.9.0"]) == "1.0.0-beta.1"


class TestPickBestBuildMetadataTiebreak:
    """req-rs-014: equal precedence ties break on the bytewise-highest tag."""

    @pytest.mark.parametrize(
        "versions",
        [
            ["1.2.3+alpha", "1.2.3+zeta", "1.2.3+build.42"],
            ["1.2.3+zeta", "1.2.3+build.42", "1.2.3+alpha"],
            ["1.2.3+build.42", "1.2.3+alpha", "1.2.3+zeta"],
        ],
    )
    def test_tiebreak_is_order_independent(self, versions):
        assert pick_best("^1.2.3", versions) == "1.2.3+zeta"


_SEMVER_ORACLE = (
    Path(__file__).resolve().parents[2]
    / "fixtures"
    / "spec-conformance"
    / "resolution"
    / "semver-dialect.json"
)


def _comma_and_oracle_rows() -> list:
    cases = json.loads(_SEMVER_ORACLE.read_text(encoding="utf-8"))["cases"]
    return [pytest.param(c, id=c["id"]) for c in cases if c["id"] == "comma-and"]


@pytest.mark.parametrize("case", _comma_and_oracle_rows())
def test_registry_picker_reads_a_comma_as_and(case):
    """The comma AND is an APM extension to node-semver, so no requirement is cited."""
    space_and = " ".join(case["range"].replace(",", " ").split())
    assert pick_best(case["range"], case["tags"]) == case["expected"]
    assert pick_best(space_and, case["tags"]) == case["expected"], "a comma reads as the space AND"
