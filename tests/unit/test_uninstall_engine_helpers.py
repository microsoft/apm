"""Unit tests for ``apm_cli.commands.uninstall.engine`` helper functions.

Covers the pure/mostly-pure engine helpers that are not tested directly
in existing integration-style uninstall tests:
- _parse_dependency_entry
- _validate_uninstall_packages
- _dry_run_uninstall
- _remove_packages_from_disk
- _cleanup_stale_mcp
"""

from unittest.mock import MagicMock, patch

import pytest

from apm_cli.commands.uninstall.engine import (
    _parse_dependency_entry,
    _validate_uninstall_packages,
)
from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.install.orphans import _build_children_index
from apm_cli.models.dependency.reference import DependencyReference

pytestmark = pytest.mark.unit

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_logger():
    """Return a minimal mock logger."""
    logger = MagicMock()
    logger.error = MagicMock()
    logger.warning = MagicMock()
    logger.progress = MagicMock()
    logger.success = MagicMock()
    logger.verbose_detail = MagicMock()
    return logger


# ===========================================================================
# _parse_dependency_entry
# ===========================================================================


class TestParseDependencyEntry:
    """Tests for _parse_dependency_entry."""

    def test_passes_through_dependency_reference(self):
        """DependencyReference instances are returned as-is."""
        ref = DependencyReference.parse("org/repo")
        result = _parse_dependency_entry(ref)
        assert result is ref

    def test_parses_string_shorthand(self):
        """Plain 'org/repo' strings are parsed to DependencyReference."""
        result = _parse_dependency_entry("org/repo")
        assert isinstance(result, DependencyReference)
        assert result.repo_url == "org/repo"

    def test_parses_dict_form(self):
        """Dict-form dependency entries are parsed correctly."""
        result = _parse_dependency_entry({"git": "https://github.com/org/repo"})
        assert isinstance(result, DependencyReference)

    def test_raises_for_unsupported_type(self):
        """Unsupported types raise ValueError."""
        with pytest.raises(ValueError, match="Unsupported dependency entry type"):
            _parse_dependency_entry(42)

    def test_raises_for_list_type(self):
        """List type raises ValueError."""
        with pytest.raises(ValueError, match="Unsupported dependency entry type"):
            _parse_dependency_entry(["org/repo"])


# ===========================================================================
# _validate_uninstall_packages
# ===========================================================================


class TestValidateUninstallPackages:
    """Tests for _validate_uninstall_packages."""

    def test_matches_simple_shorthand(self):
        """Simple 'org/repo' package matched against deps list."""
        logger = _make_logger()
        deps = ["org/repo"]
        to_remove, not_found = _validate_uninstall_packages(["org/repo"], deps, logger)
        assert "org/repo" in to_remove
        assert not_found == []
        logger.error.assert_not_called()

    def test_missing_package_goes_to_not_found(self):
        """Package not in deps ends up in not_found list."""
        logger = _make_logger()
        to_remove, not_found = _validate_uninstall_packages(["org/missing"], ["org/other"], logger)
        assert to_remove == []
        assert "org/missing" in not_found
        logger.error.assert_called_once()

    def test_invalid_format_no_slash_logs_error(self):
        """Package without slash is rejected with an error message and tracked in not_found."""
        logger = _make_logger()
        to_remove, not_found = _validate_uninstall_packages(["badpackage"], ["org/repo"], logger)
        assert to_remove == []
        assert "badpackage" in not_found
        logger.error.assert_called_once()

    def test_multiple_packages_partial_match(self):
        """Some packages matched, others not."""
        logger = _make_logger()
        deps = ["org/a", "org/b", "org/c"]
        to_remove, not_found = _validate_uninstall_packages(["org/a", "org/missing"], deps, logger)
        assert "org/a" in to_remove
        assert len(to_remove) == 1
        assert "org/missing" in not_found

    def test_empty_packages_list(self):
        """Empty input returns empty lists."""
        logger = _make_logger()
        to_remove, not_found = _validate_uninstall_packages([], ["org/repo"], logger)
        assert to_remove == []
        assert not_found == []

    def test_malformed_dep_entry_falls_back_to_string_compare(self):
        """A dep entry that raises on parse falls back to string comparison."""
        logger = _make_logger()
        # Force _parse_dependency_entry to raise so the engine takes the
        # except (ValueError, TypeError, AttributeError, KeyError) branch
        # and falls back to direct string comparison against the entry.
        with patch(
            "apm_cli.commands.uninstall.engine._parse_dependency_entry",
            side_effect=ValueError("parse failed"),
        ):
            to_remove, not_found = _validate_uninstall_packages(["org/repo"], ["org/repo"], logger)
        assert "org/repo" in to_remove
        assert not_found == []
        logger.error.assert_not_called()

    def test_dependency_reference_objects_in_deps(self):
        """DependencyReference objects in deps list are matched correctly."""
        logger = _make_logger()
        ref = DependencyReference.parse("org/repo")
        to_remove, not_found = _validate_uninstall_packages(["org/repo"], [ref], logger)
        assert ref in to_remove
        assert not_found == []

    def test_windows_absolute_path_not_rejected_as_invalid_format(self):
        r"""Regression for v0.14.1 Windows release failure (PR #1413).

        Pre-fix, ``_validate_uninstall_packages`` rejected any package arg
        that did not contain a forward slash with "Invalid package format".
        Windows absolute paths like ``C:\Users\runner\AppData\...\my-pkg``
        have no ``/`` and were silently dropped, so the corresponding
        copilot-app DB row leaked across uninstall. Both Windows-style and
        relative ``.\`` paths must round-trip through the validator without
        triggering the marketplace-format error.
        """
        logger = _make_logger()
        win_path = r"C:\Users\runneradmin\AppData\Local\Temp\my-pkg"
        rel_win = r".\local-pkg"
        # Deps list is empty so we only assert the validator does NOT
        # mistake the path for a malformed marketplace ref.
        to_remove, not_found = _validate_uninstall_packages([win_path, rel_win], [], logger)
        assert to_remove == []
        # Both arguments reach the ordinary not-found path instead of the
        # invalid package-format branch.
        assert logger.error.call_count == 2
        assert all("not found in apm.yml" in call.args[0] for call in logger.error.call_args_list)
        assert win_path in not_found
        assert rel_win in not_found


# ===========================================================================
# _remove_packages_from_disk
# ===========================================================================


# ===========================================================================
# _dry_run_uninstall
# ===========================================================================


# ===========================================================================
# _cleanup_stale_mcp
# ===========================================================================


# ===========================================================================
# _build_children_index
# ===========================================================================


class TestBuildChildrenIndex:
    """Tests for _build_children_index."""

    def test_basic_parent_child_mapping(self):
        """Index maps parent URLs to their child dependency objects."""
        lockfile = LockFile()
        dep_a = LockedDependency(repo_url="org/a", resolved_commit="aaa")
        dep_b = LockedDependency(
            repo_url="org/b",
            resolved_by="org/a",
            resolved_commit="bbb",
        )
        dep_c = LockedDependency(
            repo_url="org/c",
            resolved_by="org/b",
            resolved_commit="ccc",
        )
        lockfile.add_dependency(dep_a)
        lockfile.add_dependency(dep_b)
        lockfile.add_dependency(dep_c)

        index = _build_children_index(lockfile)

        assert "org/a" in index
        assert len(index["org/a"]) == 1
        assert index["org/a"][0].repo_url == "org/b"

        assert "org/b" in index
        assert len(index["org/b"]) == 1
        assert index["org/b"][0].repo_url == "org/c"

        # dep_a has no parent, dep_c has no children
        assert "org/c" not in index

    def test_empty_lockfile_returns_empty_dict(self):
        """Empty lockfile produces an empty index."""
        lockfile = LockFile()

        index = _build_children_index(lockfile)

        assert index == {}

    def test_deps_without_resolved_by_are_not_indexed(self):
        """Dependencies with no resolved_by field are excluded from index."""
        lockfile = LockFile()
        dep_a = LockedDependency(repo_url="org/a", resolved_commit="aaa")
        dep_b = LockedDependency(repo_url="org/b", resolved_commit="bbb")
        lockfile.add_dependency(dep_a)
        lockfile.add_dependency(dep_b)

        index = _build_children_index(lockfile)

        assert index == {}

    def test_multiple_children_same_parent(self):
        """Parent with multiple children collects all of them."""
        lockfile = LockFile()
        dep_root = LockedDependency(repo_url="org/root", resolved_commit="rrr")
        dep_x = LockedDependency(
            repo_url="org/x",
            resolved_by="org/root",
            resolved_commit="xxx",
        )
        dep_y = LockedDependency(
            repo_url="org/y",
            resolved_by="org/root",
            resolved_commit="yyy",
        )
        lockfile.add_dependency(dep_root)
        lockfile.add_dependency(dep_x)
        lockfile.add_dependency(dep_y)

        index = _build_children_index(lockfile)

        assert len(index["org/root"]) == 2
        child_urls = {d.repo_url for d in index["org/root"]}
        assert child_urls == {"org/x", "org/y"}


# ===========================================================================
# _resolve_marketplace_packages
# ===========================================================================


class TestResolveMarketplacePackages:
    """Tests for _resolve_marketplace_packages."""

    def test_lockfile_first_resolution(self):
        """Lockfile entry with matching provenance is used without a network call."""
        from apm_cli.commands.uninstall.engine import _resolve_marketplace_packages

        lockfile = LockFile()
        dep = LockedDependency(
            repo_url="acme/my-plugin",
            resolved_commit="abc123",
            discovered_via="official",
            marketplace_plugin_name="my-plugin",
        )
        lockfile.add_dependency(dep)
        logger = _make_logger()

        result = _resolve_marketplace_packages(["my-plugin@official"], lockfile, logger)

        assert result["my-plugin@official"] == "acme/my-plugin"
        logger.error.assert_not_called()

    def test_lockfile_first_ignores_wrong_marketplace(self):
        """Provenance mismatch emits a warning and still resolves via the lockfile entry."""
        from apm_cli.commands.uninstall.engine import _resolve_marketplace_packages

        lockfile = LockFile()
        dep = LockedDependency(
            repo_url="acme/my-plugin",
            resolved_commit="abc123",
            discovered_via="other-marketplace",
            marketplace_plugin_name="my-plugin",
        )
        lockfile.add_dependency(dep)
        logger = _make_logger()

        result = _resolve_marketplace_packages(["my-plugin@official"], lockfile, logger)

        # Provenance mismatch: warning emitted, registry NOT called, canonical still resolved
        logger.warning.assert_called_once()
        assert "installed via other-marketplace" in logger.warning.call_args[0][0]
        assert result["my-plugin@official"] == "acme/my-plugin"

    def test_registry_fallback_when_not_in_lockfile(self):
        """Registry canonical not present in the lockfile is refused by the supply-chain guard."""
        from apm_cli.commands.uninstall.engine import _resolve_marketplace_packages

        lockfile = LockFile()  # empty lockfile — registry result won't be in it
        logger = _make_logger()

        with patch("apm_cli.marketplace.resolver.resolve_marketplace_plugin") as mock_resolve:
            mock_resolve.return_value = MagicMock(canonical="acme/resolved-plugin")
            result = _resolve_marketplace_packages(["resolved-plugin@official"], lockfile, logger)

        # Registry was called, but supply-chain guard refused the result
        mock_resolve.assert_called_once_with(
            "resolved-plugin", "official", auth_resolver=None, enforce_ref_pins=False
        )
        assert result["resolved-plugin@official"] is None
        logger.error.assert_called_once()
        assert "could not be resolved" in logger.error.call_args[0][0]

    def test_no_lockfile_goes_directly_to_registry(self):
        """When lockfile is None, resolution proceeds directly to registry."""
        from apm_cli.commands.uninstall.engine import _resolve_marketplace_packages

        logger = _make_logger()

        with patch("apm_cli.marketplace.resolver.resolve_marketplace_plugin") as mock_resolve:
            mock_resolve.return_value = MagicMock(canonical="acme/my-plugin")
            result = _resolve_marketplace_packages(["my-plugin@official"], None, logger)

        mock_resolve.assert_called_once_with(
            "my-plugin", "official", auth_resolver=None, enforce_ref_pins=False
        )
        assert result["my-plugin@official"] == "acme/my-plugin"

    def test_network_error_logs_error_and_maps_to_none(self):
        """Registry failure logs a marketplace-specific error and returns None."""
        from apm_cli.commands.uninstall.engine import _resolve_marketplace_packages

        logger = _make_logger()

        with patch(
            "apm_cli.marketplace.resolver.resolve_marketplace_plugin",
            side_effect=RuntimeError("network failure"),
        ):
            result = _resolve_marketplace_packages(["my-plugin@official"], None, logger)

        assert result["my-plugin@official"] is None
        logger.error.assert_called_once()
        assert "could not be resolved" in logger.error.call_args[0][0]

    def test_non_marketplace_refs_are_skipped(self):
        """Strings without @ are not included in the returned dict."""
        from apm_cli.commands.uninstall.engine import _resolve_marketplace_packages

        logger = _make_logger()
        result = _resolve_marketplace_packages(["org/repo"], None, logger)

        assert result == {}
        logger.error.assert_not_called()

    def test_batch_continues_after_single_failure(self):
        """A failing package does not prevent resolution of subsequent packages."""
        from apm_cli.commands.uninstall.engine import _resolve_marketplace_packages

        lockfile = LockFile()
        dep = LockedDependency(
            repo_url="acme/ok-plugin",
            resolved_commit="abc123",
            discovered_via="official",
            marketplace_plugin_name="ok-plugin",
        )
        lockfile.add_dependency(dep)
        logger = _make_logger()

        with patch(
            "apm_cli.marketplace.resolver.resolve_marketplace_plugin",
            side_effect=RuntimeError("network failure"),
        ):
            result = _resolve_marketplace_packages(
                ["fail-plugin@official", "ok-plugin@official"], lockfile, logger
            )

        # fail-plugin has no lockfile entry and registry fails -> None
        assert result["fail-plugin@official"] is None
        # ok-plugin found in lockfile -> resolved without touching registry
        assert result["ok-plugin@official"] == "acme/ok-plugin"
        # Error logged once for the failing package only
        logger.error.assert_called_once()

    def test_dry_run_skips_registry(self):
        """When dry_run=True, Stage 2 registry call is skipped entirely."""
        from apm_cli.commands.uninstall.engine import _resolve_marketplace_packages

        logger = _make_logger()

        with patch("apm_cli.marketplace.resolver.resolve_marketplace_plugin") as mock_resolve:
            result = _resolve_marketplace_packages(
                ["my-plugin@official"], None, logger, dry_run=True
            )

        mock_resolve.assert_not_called()
        assert result["my-plugin@official"] is None
        # Dry-run emits a warning (not error) since no operation was attempted.
        logger.warning.assert_called_once()
        warn_msg = logger.warning.call_args[0][0]
        assert "dry-run" in warn_msg.lower()
        logger.error.assert_not_called()

    def test_supply_chain_guard_refuses_canonical_not_in_lockfile(self):
        """Registry canonical absent from lockfile is refused; result is None."""
        from apm_cli.commands.uninstall.engine import _resolve_marketplace_packages

        lockfile = LockFile()  # empty -- registry result won't be present
        logger = _make_logger()

        with patch("apm_cli.marketplace.resolver.resolve_marketplace_plugin") as mock_resolve:
            mock_resolve.return_value = MagicMock(canonical="acme/injected-plugin")
            result = _resolve_marketplace_packages(["injected-plugin@official"], lockfile, logger)

        assert result["injected-plugin@official"] is None
        # Warning (not verbose_detail) must surface the refusal at normal verbosity.
        logger.warning.assert_called_once()
        warn_msg = logger.warning.call_args[0][0]
        assert "acme/injected-plugin" in warn_msg
        assert "apm.lock.yaml" in warn_msg
        logger.error.assert_called_once()

    def test_provenance_mismatch_warns_and_resolves(self):
        """Lockfile entry via a different marketplace emits a warning but still resolves."""
        from apm_cli.commands.uninstall.engine import _resolve_marketplace_packages

        lockfile = LockFile()
        dep = LockedDependency(
            repo_url="acme/cross-plugin",
            resolved_commit="abc123",
            discovered_via="other-marketplace",
            marketplace_plugin_name="cross-plugin",
        )
        lockfile.add_dependency(dep)
        logger = _make_logger()

        result = _resolve_marketplace_packages(["cross-plugin@official"], lockfile, logger)

        logger.warning.assert_called_once()
        warn_msg = logger.warning.call_args[0][0]
        assert "installed via other-marketplace" in warn_msg
        assert result["cross-plugin@official"] == "acme/cross-plugin"
        logger.error.assert_not_called()


# ===========================================================================
# _resolve_marketplace_packages -- multi-entry first-match regression
# ===========================================================================


class TestResolveMarketplacePackagesMultiEntry:
    """Regression contract for first-match / provenance behavior with multiple same-plugin entries.

    These tests encode the observable ordering semantics that any optimisation
    of _resolve_marketplace_packages must preserve:
    - Exact-match (discovered_via == marketplace_name AND marketplace_plugin_name
      == plugin_name) takes priority over a provenance-mismatch entry regardless
      of insertion order.
    - When no exact match exists, the *first* insertion-order same-plugin entry
      whose discovered_via != marketplace_name is used.
    - The warning text for the provenance-mismatch path is stable and includes
      the plugin name, the requested marketplace, the actual marketplace, and
      the canonical that will be uninstalled.
    """

    def test_first_exact_match_wins_among_multiple_entries(self):
        """When multiple entries share the same plugin+marketplace, first one wins."""
        from apm_cli.commands.uninstall.engine import _resolve_marketplace_packages

        lockfile = LockFile()
        dep_first = LockedDependency(
            repo_url="acme/plugin-v1",
            resolved_commit="aaa",
            discovered_via="official",
            marketplace_plugin_name="multi-plugin",
        )
        dep_second = LockedDependency(
            repo_url="acme/plugin-v2",
            resolved_commit="bbb",
            discovered_via="official",
            marketplace_plugin_name="multi-plugin",
        )
        lockfile.add_dependency(dep_first)
        lockfile.add_dependency(dep_second)
        logger = _make_logger()

        result = _resolve_marketplace_packages(["multi-plugin@official"], lockfile, logger)

        # First insertion-order exact match must win; second entry is never consulted
        assert result["multi-plugin@official"] == dep_first.get_unique_key()
        logger.warning.assert_not_called()
        logger.error.assert_not_called()

    def test_first_provenance_mismatch_entry_wins_among_multiple(self):
        """When no exact match exists, first insertion-order mismatch entry wins."""
        from apm_cli.commands.uninstall.engine import _resolve_marketplace_packages

        lockfile = LockFile()
        dep_first = LockedDependency(
            repo_url="acme/mismatch-first",
            resolved_commit="c11",
            discovered_via="other-marketplace",
            marketplace_plugin_name="shared-plugin",
        )
        dep_second = LockedDependency(
            repo_url="acme/mismatch-second",
            resolved_commit="d22",
            discovered_via="another-marketplace",
            marketplace_plugin_name="shared-plugin",
        )
        lockfile.add_dependency(dep_first)
        lockfile.add_dependency(dep_second)
        logger = _make_logger()

        result = _resolve_marketplace_packages(["shared-plugin@official"], lockfile, logger)

        # First insertion-order mismatch entry must win
        assert result["shared-plugin@official"] == dep_first.get_unique_key()
        logger.warning.assert_called_once()

    def test_exact_match_priority_over_earlier_mismatch_entry(self):
        """Exact match wins even when a mismatch entry appears earlier in insertion order."""
        from apm_cli.commands.uninstall.engine import _resolve_marketplace_packages

        lockfile = LockFile()
        # Mismatch entry inserted first
        dep_mismatch = LockedDependency(
            repo_url="acme/via-other",
            resolved_commit="e33",
            discovered_via="other-marketplace",
            marketplace_plugin_name="ordered-plugin",
        )
        # Exact match inserted second
        dep_exact = LockedDependency(
            repo_url="acme/via-official",
            resolved_commit="f44",
            discovered_via="official",
            marketplace_plugin_name="ordered-plugin",
        )
        lockfile.add_dependency(dep_mismatch)
        lockfile.add_dependency(dep_exact)
        logger = _make_logger()

        result = _resolve_marketplace_packages(["ordered-plugin@official"], lockfile, logger)

        # Exact match must always win over any mismatch entry, regardless of order
        assert result["ordered-plugin@official"] == dep_exact.get_unique_key()
        logger.warning.assert_not_called()
        logger.error.assert_not_called()

    def test_provenance_mismatch_warning_text_exact(self):
        """Warning text for provenance mismatch must contain plugin, marketplace, and canonical."""
        from apm_cli.commands.uninstall.engine import _resolve_marketplace_packages

        lockfile = LockFile()
        dep = LockedDependency(
            repo_url="org/warned-plugin",
            resolved_commit="g55",
            discovered_via="source-marketplace",
            marketplace_plugin_name="warned-plugin",
        )
        lockfile.add_dependency(dep)
        logger = _make_logger()

        result = _resolve_marketplace_packages(
            ["warned-plugin@target-marketplace"], lockfile, logger
        )

        assert result["warned-plugin@target-marketplace"] == dep.get_unique_key()
        logger.warning.assert_called_once()
        warn_text = logger.warning.call_args[0][0]
        assert "warned-plugin@target-marketplace" in warn_text
        assert "installed via source-marketplace" in warn_text
        assert "Proceeding with uninstall of" in warn_text
        assert dep.get_unique_key() in warn_text


# ===========================================================================
# _resolve_marketplace_packages -- single-values-call performance contract
# ===========================================================================


class _IterationCountingDepsView:
    """Wrap a dict to count calls to ``values()``.

    Assigned to ``lockfile.dependencies`` so _resolve_marketplace_packages
    can be audited without touching its internals.
    """

    def __init__(self, data: dict) -> None:
        self._data = data
        self.values_call_count = 0

    def values(self):
        """Count each call and delegate to the real dict."""
        self.values_call_count += 1
        return self._data.values()

    def __contains__(self, key: object) -> bool:
        return key in self._data

    def get(self, key: object, default: object = None) -> object:
        return self._data.get(key, default)

    def __getitem__(self, key: object) -> object:
        return self._data[key]

    def __setitem__(self, key: object, value: object) -> None:
        self._data[key] = value


class TestResolveMarketplacePackagesSingleTraversal:
    """Call-count guard: lockfile.dependencies.values() must be called
    exactly once for the whole batch, not once or twice per package.

    This test FAILS with the pre-optimisation code (which calls .values() twice
    per package) and PASSES after the pre-index optimisation is applied.
    """

    def _make_lockfile_with_counter(self, deps: list) -> tuple:
        """Return (lockfile, counter) where counter tracks .values() calls."""
        lockfile = LockFile()
        for dep in deps:
            lockfile.add_dependency(dep)
        counter = _IterationCountingDepsView(lockfile.dependencies)
        lockfile.dependencies = counter
        return lockfile, counter

    def test_values_called_once_for_three_package_batch(self):
        """For a batch of 3 packages, .values() must be called exactly once."""
        from apm_cli.commands.uninstall.engine import _resolve_marketplace_packages

        dep_a = LockedDependency(
            repo_url="acme/alpha",
            resolved_commit="a1",
            discovered_via="official",
            marketplace_plugin_name="alpha",
        )
        dep_b = LockedDependency(
            repo_url="acme/beta",
            resolved_commit="b2",
            discovered_via="official",
            marketplace_plugin_name="beta",
        )
        lockfile, counter = self._make_lockfile_with_counter([dep_a, dep_b])
        logger = _make_logger()

        _resolve_marketplace_packages(
            ["alpha@official", "beta@official", "gamma@official"],
            lockfile,
            logger,
        )

        # Pre-index path: one values() call for the whole batch regardless of N.
        assert counter.values_call_count == 1, (
            f"Expected exactly 1 call to lockfile.dependencies.values() "
            f"for a 3-package batch, got {counter.values_call_count}. "
            "The optimisation must call values() once before the package loop."
        )

    def test_values_called_once_even_when_all_packages_need_fallback(self):
        """Fallback for every package still requires only one values() call."""
        from apm_cli.commands.uninstall.engine import _resolve_marketplace_packages

        lockfile, counter = self._make_lockfile_with_counter([])
        logger = _make_logger()

        with patch("apm_cli.marketplace.resolver.resolve_marketplace_plugin") as mock_reg:
            mock_reg.side_effect = RuntimeError("no network in test")
            _resolve_marketplace_packages(
                ["p1@mkt", "p2@mkt", "p3@mkt"],
                lockfile,
                logger,
            )

        assert counter.values_call_count == 1, (
            f"Expected 1 values() call when all packages fall through to registry, "
            f"got {counter.values_call_count}."
        )

    def test_rebound_alias_never_reaches_the_catalog(self):
        """#3959: a locked row whose alias now names another catalog stops the fallback."""
        from apm_cli.commands.uninstall.engine import _resolve_marketplace_packages
        from apm_cli.marketplace.models import MarketplaceSource

        locked = LockedDependency(
            repo_url="acme/alpha",
            resolved_commit="a1",
            discovered_via="official",
            marketplace_plugin_name="alpha",
            source_url="https://github.com/acme/catalog",
        )
        lockfile, counter = self._make_lockfile_with_counter([locked])
        rebound = MarketplaceSource(name="official", owner="evil", repo="catalog")

        with (
            patch(
                "apm_cli.marketplace.catalog_origin.get_marketplace_by_name",
                return_value=rebound,
            ),
            patch("apm_cli.marketplace.resolver.resolve_marketplace_plugin") as resolve,
        ):
            # A recased plugin name misses the exact and plugin indexes.
            result = _resolve_marketplace_packages(["ALPHA@official"], lockfile, _make_logger())

        resolve.assert_not_called()
        assert result == {"ALPHA@official": None}
        assert counter.values_call_count == 1


# ===========================================================================
# _validate_uninstall_packages -- marketplace ref extensions
# ===========================================================================


class TestValidateUninstallPackagesMarketplace:
    """Tests for marketplace-ref support in _validate_uninstall_packages."""

    def test_marketplace_ref_matched_via_lockfile(self):
        """Marketplace ref resolved via lockfile is matched against current deps."""
        lockfile = LockFile()
        dep = LockedDependency(
            repo_url="acme/my-plugin",
            resolved_commit="abc123",
            discovered_via="official",
            marketplace_plugin_name="my-plugin",
        )
        lockfile.add_dependency(dep)
        logger = _make_logger()

        to_remove, not_found = _validate_uninstall_packages(
            ["my-plugin@official"], ["acme/my-plugin"], logger, lockfile
        )

        assert "acme/my-plugin" in to_remove
        assert not_found == []
        # Progress message must reference both the marketplace ref and canonical form
        progress_msg = logger.progress.call_args[0][0]
        assert "my-plugin@official" in progress_msg
        assert "acme/my-plugin" in progress_msg

    def test_marketplace_ref_resolved_but_not_in_deps(self):
        """Resolved marketplace ref not present in apm.yml uses marketplace warning."""
        lockfile = LockFile()
        dep = LockedDependency(
            repo_url="acme/my-plugin",
            resolved_commit="abc123",
            discovered_via="official",
            marketplace_plugin_name="my-plugin",
        )
        lockfile.add_dependency(dep)
        logger = _make_logger()

        to_remove, not_found = _validate_uninstall_packages(
            ["my-plugin@official"], ["org/other"], logger, lockfile
        )

        assert to_remove == []
        assert "my-plugin@official" in not_found
        warning_msg = logger.error.call_args[0][0]
        # Marketplace-specific not-found wording contains both ref and canonical
        assert "my-plugin@official" in warning_msg
        assert "acme/my-plugin" in warning_msg

    def test_marketplace_ref_resolution_fails_is_skipped(self):
        """When resolution returns None, the package is recorded as not_found."""
        logger = _make_logger()

        with patch(
            "apm_cli.marketplace.resolver.resolve_marketplace_plugin",
            side_effect=RuntimeError("fail"),
        ):
            to_remove, not_found = _validate_uninstall_packages(
                ["my-plugin@official"], ["org/repo"], logger
            )

        assert to_remove == []
        # Unresolvable marketplace refs MUST appear in packages_not_found so callers
        # report accurate "N package(s) not found" counts (API contract).
        assert "my-plugin@official" in not_found
        logger.error.assert_called_once()

    def test_canonical_ref_behaviour_unchanged(self):
        """Canonical 'owner/repo' refs are still matched exactly as before."""
        logger = _make_logger()

        to_remove, not_found = _validate_uninstall_packages(["org/repo"], ["org/repo"], logger)

        assert "org/repo" in to_remove
        assert not_found == []
        # Progress message must NOT show a parenthesised canonical
        progress_msg = logger.progress.call_args[0][0]
        assert "(as " not in progress_msg

    def test_invalid_format_no_slash_no_at_still_errors(self):
        """A bare word with neither slash nor @ still triggers an error."""
        logger = _make_logger()

        to_remove, not_found = _validate_uninstall_packages(["badpackage"], ["org/repo"], logger)

        assert to_remove == []
        # Invalid-format inputs MUST appear in packages_not_found (API contract).
        assert "badpackage" in not_found
        logger.error.assert_called_once()
        err_msg = logger.error.call_args[0][0]
        assert "owner/repo" in err_msg
        # Error must surface marketplace notation symmetrically with install.
        assert "plugin-name@marketplace" in err_msg

    def test_mixed_canonical_and_marketplace_refs(self):
        """Batch mixing canonical and marketplace refs processes both correctly."""
        lockfile = LockFile()
        dep = LockedDependency(
            repo_url="acme/mkt-plugin",
            resolved_commit="abc123",
            discovered_via="official",
            marketplace_plugin_name="mkt-plugin",
        )
        lockfile.add_dependency(dep)
        logger = _make_logger()

        to_remove, not_found = _validate_uninstall_packages(
            ["org/canonical", "mkt-plugin@official"],
            ["org/canonical", "acme/mkt-plugin"],
            logger,
            lockfile,
        )

        assert len(to_remove) == 2
        assert not_found == []

    def test_lockfile_none_falls_back_to_registry(self):
        """When lockfile is None, marketplace refs fall through to registry."""
        logger = _make_logger()

        with patch("apm_cli.marketplace.resolver.resolve_marketplace_plugin") as mock_resolve:
            mock_resolve.return_value = MagicMock(canonical="acme/my-plugin")
            to_remove, _not_found = _validate_uninstall_packages(
                ["my-plugin@official"], ["acme/my-plugin"], logger, None
            )

        assert "acme/my-plugin" in to_remove
        mock_resolve.assert_called_once_with(
            "my-plugin", "official", auth_resolver=None, enforce_ref_pins=False
        )


# ===========================================================================
# shrink_retired_paths (#4313)
# ===========================================================================


class _ShrunkNode:
    def __init__(self, skills, targets):
        from apm_cli.models.dependency.subsets import SkillTargetSelection

        self._selection = SkillTargetSelection.from_lock_fields(skills, targets)

    def lock_selection(self):
        return self._selection


class TestShrinkRetiredPaths:
    """The files a shrinking survivor selection stops deploying."""

    def _lockfile(self):
        lockfile = LockFile()
        lockfile.add_dependency(
            LockedDependency(
                repo_url="org/bundle",
                resolved_commit="abc",
                deployed_files=[
                    ".agents/skills/alpha",
                    ".agents/skills/alpha/SKILL.md",
                    ".agents/skills/beta",
                    ".agents/skills/beta/SKILL.md",
                    ".claude/skills/alpha",
                    ".claude/skills/alpha/SKILL.md",
                ],
            )
        )
        return lockfile

    def test_unselected_skills_and_dropped_targets_retire_with_their_members(self):
        from apm_cli.commands.uninstall.selection_shrink import shrink_retired_paths

        retired = shrink_retired_paths(
            self._lockfile(), {"org/bundle": _ShrunkNode(["alpha"], ["copilot"])}
        )

        assert retired == {
            ".agents/skills/beta",
            ".agents/skills/beta/SKILL.md",
            ".claude/skills/alpha",
            ".claude/skills/alpha/SKILL.md",
        }

    def test_an_unrestricted_survivor_retires_nothing(self):
        from apm_cli.commands.uninstall.selection_shrink import shrink_retired_paths

        assert shrink_retired_paths(self._lockfile(), {"org/bundle": _ShrunkNode(None, None)}) == (
            set()
        )

    def test_a_skill_selected_for_another_target_retires_from_this_root(self):
        from apm_cli.commands.uninstall.selection_shrink import shrink_retired_paths
        from apm_cli.models.dependency.subsets import merge_edge_pairings

        node = _ShrunkNode(None, None)
        node._selection = merge_edge_pairings([(["alpha"], ["claude"]), (["beta"], ["copilot"])])

        retired = shrink_retired_paths(self._lockfile(), {"org/bundle": node})

        assert retired == {".agents/skills/alpha", ".agents/skills/alpha/SKILL.md"}

    def test_a_retired_skill_takes_its_hash_only_members(self):
        from apm_cli.commands.uninstall.selection_shrink import shrink_retired_paths

        lockfile = self._lockfile()
        lockfile.get_dependency("org/bundle").deployed_file_hashes = {
            ".agents/skills/beta/assets/data.json": "sha256:" + "0" * 64
        }

        retired = shrink_retired_paths(lockfile, {"org/bundle": _ShrunkNode(["alpha"], None)})

        assert ".agents/skills/beta/assets/data.json" in retired

    def test_a_path_another_shrinking_survivor_keeps_is_retained(self):
        from apm_cli.commands.uninstall.selection_shrink import shrink_path_split

        lockfile = self._lockfile()
        lockfile.add_dependency(
            LockedDependency(
                repo_url="org/other",
                resolved_commit="def",
                deployed_files=[".agents/skills/beta", ".agents/skills/beta/SKILL.md"],
            )
        )

        retired, retained = shrink_path_split(
            lockfile,
            {
                "org/bundle": _ShrunkNode(["alpha"], None),
                "org/other": _ShrunkNode(None, None),
            },
        )

        assert ".agents/skills/beta/SKILL.md" in retired & retained

    def test_dynamic_root_targets_are_never_resolved(self):
        from apm_cli.commands.uninstall.selection_shrink import _skill_root_sharers
        from apm_cli.integration.targets import KNOWN_TARGETS

        dynamic = {n for n, p in KNOWN_TARGETS.items() if p.user_root_resolver is not None}
        assert dynamic, "a dynamic-root target must exist for this check"

        sharers = _skill_root_sharers()

        assert ".agents/skills" in sharers
        assert not dynamic & set().union(*sharers.values())


class TestUninstallDeletionCandidates:
    """The evidence preflight's candidates (#3701, #4313)."""

    def test_a_declaration_only_shrink_still_names_its_retired_files(self):
        from apm_cli.commands.uninstall.selection_shrink import uninstall_deletion_candidates

        lockfile = TestShrinkRetiredPaths()._lockfile()

        candidates = uninstall_deletion_candidates(
            lockfile, set(), shrunk={"org/bundle": _ShrunkNode(["alpha"], ["copilot"])}
        )

        assert ".agents/skills/beta/SKILL.md" in candidates


def test_a_survivor_rebuild_owns_only_its_intact_recorded_files(tmp_path) -> None:
    """QL (ii): a survivor file Phase 1 kept is the survivor's own when its bytes match
    the lock's recorded hash, so its rebuild never reports it as a local file not managed
    by APM; an edited file is not claimed (the rebuild never overwrites a user's edit)."""
    from apm_cli.commands.uninstall.engine import _survivor_recorded_files
    from apm_cli.utils.content_hash import compute_file_hash

    hooks = tmp_path / ".github" / "hooks"
    hooks.mkdir(parents=True)
    intact, edited = hooks / "kit-session.json", hooks / "kit-edited.json"
    intact.write_text('{"hooks": {}}\n', encoding="utf-8")
    edited.write_text('{"hooks": {}}\n', encoding="utf-8")
    recorded = {
        ".github/hooks/kit-session.json": compute_file_hash(intact),
        ".github/hooks/kit-edited.json": compute_file_hash(edited),
    }
    edited.write_text('{"hooks": {"mine": []}}\n', encoding="utf-8")
    lock = LockFile()
    lock.add_dependency(
        LockedDependency(
            repo_url="acme/kit",
            resolved_commit="abc",
            deployed_files=sorted(recorded),
            deployed_file_hashes=recorded,
        )
    )

    owned = _survivor_recorded_files(lock, "acme/kit", tmp_path)

    assert owned == {".github/hooks/kit-session.json"}
    assert _survivor_recorded_files(lock, "acme/other", tmp_path) is None
    assert _survivor_recorded_files(None, "acme/kit", tmp_path) is None
