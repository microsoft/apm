"""Unit tests for the ``apm outdated`` command (pure logic cases)."""

import pytest

from apm_cli.deps.lockfile import LockedDependency

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-read-only-lockfile-path")]

# ---------------------------------------------------------------------------
# Patch targets -- imports are lazy (inside function body), so we patch
# at the source module level.
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Test class
# ---------------------------------------------------------------------------


class TestPackageBasename:
    """Direct unit tests for _package_basename edge cases."""

    @pytest.mark.parametrize(
        "virtual_path,expected",
        [
            ("packages/agent-dev-workflow", "agent-dev-workflow"),
            ("packages/agent-dev-workflow/", "agent-dev-workflow"),
            ("packages/deep/nested/pkg", "pkg"),
            ("pkg", "pkg"),
        ],
    )
    def test_virtual_subdir_basename_variants(self, virtual_path, expected):
        """Trailing slashes, deep nesting, and simple names all resolve correctly."""
        dep = LockedDependency(
            repo_url="org/monorepo",
            resolved_ref="v1.0.0",
            is_virtual=True,
            virtual_path=virtual_path,
        )
        from apm_cli.commands.outdated import _package_basename

        assert _package_basename(dep) == expected


class TestTagPinComparison:
    """Tag pins compare against remote tags with SemVer precedence, offline."""

    @staticmethod
    def _check(current_ref, tag_names):
        from unittest.mock import MagicMock

        from apm_cli.commands.outdated import _check_selected_dep
        from apm_cli.models.dependency.types import GitReferenceType, RemoteRef

        dep = LockedDependency(
            repo_url="acme/agent-pack", resolved_ref=current_ref, resolved_commit="a" * 40
        )
        downloader = MagicMock()
        downloader.list_remote_refs.return_value = [
            RemoteRef(name=name, ref_type=GitReferenceType.TAG, commit_sha="b" * 40)
            for name in tag_names
        ]
        return _check_selected_dep(dep, downloader, verbose=False)

    def test_stable_pin_skips_prerelease_and_reports_newer_stable(self):
        row = self._check("v1.0.0", ["v1.0.0", "v1.5.0", "v2.0.0-beta.1"])

        assert (row.status, row.latest) == ("outdated", "v1.5.0")

    def test_stable_pin_is_up_to_date_when_only_a_prerelease_is_newer(self):
        row = self._check("v1.5.0", ["v1.0.0", "v1.5.0", "v2.0.0-beta.1"])

        assert (row.status, row.latest) == ("up-to-date", "v1.5.0")

    def test_prerelease_pin_is_outdated_by_a_later_prerelease(self):
        row = self._check("v1.0.0-rc.1", ["v1.0.0-rc.1", "v1.0.0-rc.2"])

        assert (row.status, row.latest) == ("outdated", "v1.0.0-rc.2")

    def test_prerelease_pin_is_outdated_by_a_prerelease_of_a_later_version(self):
        row = self._check("v1.0.0-rc.1", ["v1.0.0-rc.1", "v1.1.0-rc.1"])

        assert (row.status, row.latest) == ("outdated", "v1.1.0-rc.1")

    def test_prerelease_pin_is_outdated_once_its_release_exists(self):
        row = self._check("v1.0.0-rc.1", ["v1.0.0-rc.1", "v1.0.0"])

        assert (row.status, row.latest) == ("outdated", "v1.0.0")

    @pytest.mark.parametrize(
        ("current_ref", "expected"),
        [("v1.0.0", ("outdated", "v1.2.0")), ("v1.2.0", ("up-to-date", "v1.2.0"))],
    )
    def test_stable_only_tag_sets_keep_their_result(self, current_ref, expected):
        row = self._check(current_ref, ["v1.0.0", "v1.1.0", "v1.2.0"])

        assert (row.status, row.latest) == expected
