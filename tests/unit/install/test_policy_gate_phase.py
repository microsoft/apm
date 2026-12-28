"""Unit tests for the policy_gate install pipeline phase.

Covers all 9 discovery outcomes end-to-end, enforcement modes
(block / warn / off), escape hatches (--no-policy, APM_POLICY_DISABLE=1),
and chain_refs threading to the cache writer.

Tests use synthetic InstallContext objects and patch discovery + policy
checks to isolate the phase logic.
"""

from __future__ import annotations

import os  # noqa: F401
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple  # noqa: F401, UP035
from unittest.mock import MagicMock, call, patch  # noqa: F401

import pytest

from apm_cli.install.phases.policy_gate import PolicyViolationError, run
from apm_cli.policy.discovery import PolicyFetchResult
from apm_cli.policy.models import CheckResult, CIAuditResult
from apm_cli.policy.schema import ApmPolicy, DependencyPolicy

pytestmark = pytest.mark.unit

# Patch targets:
# _discover_with_chain is a module-level function in policy_gate
_PATCH_DISCOVER = "apm_cli.install.phases.policy_gate._discover_with_chain"
# run_dependency_policy_checks is imported inside run() from policy_checks
_PATCH_CHECKS = "apm_cli.policy.policy_checks.run_dependency_policy_checks"


# -- Minimal synthetic InstallContext ---------------------------------


@dataclass
class _FakeContext:
    """Minimal stand-in for InstallContext with only the fields policy_gate reads."""

    project_root: Path = field(default_factory=lambda: Path("/tmp/fake-project"))
    apm_dir: Path = field(default_factory=lambda: Path("/tmp/fake-project/.apm"))
    verbose: bool = False
    logger: Any = None
    deps_to_install: list[Any] = field(default_factory=list)
    existing_lockfile: Any = None
    # the resolved graph whose depth the gate judges (#4826)
    dependency_graph: Any = None
    dry_run: bool = False
    package_hashes: dict[str, str] = field(default_factory=dict)
    package_types: dict[str, Any] = field(default_factory=dict)
    update_plan_complete_dep_keys: set[str] = field(default_factory=set)

    # policy_gate fields
    policy_fetch: Any = None
    policy_enforcement_active: bool = False
    no_policy: bool = False
    apm_package: Any = None


def _make_ctx(*, logger=None, no_policy=False, deps=None, apm_package=None):
    """Build a _FakeContext with defaults."""
    return _FakeContext(
        logger=logger or MagicMock(),
        no_policy=no_policy,
        deps_to_install=deps or [],
        apm_package=apm_package,
    )


def _make_fetch_result(
    outcome,
    *,
    enforcement="warn",
    policy=None,
    source="org:contoso/.github",
    cached=False,
    cache_age_seconds=None,
    fetch_error=None,
    error=None,
):
    """Build a PolicyFetchResult for the given outcome."""
    if policy is None and outcome in ("found", "cached_stale", "empty"):
        policy = ApmPolicy(enforcement=enforcement)
    return PolicyFetchResult(
        policy=policy,
        source=source,
        cached=cached,
        error=error,
        cache_age_seconds=cache_age_seconds,
        cache_stale=outcome == "cached_stale",
        fetch_error=fetch_error,
        outcome=outcome,
    )


def _passing_audit():
    """CIAuditResult with all checks passed."""
    return CIAuditResult(
        checks=[
            CheckResult(name="dependency-allowlist", passed=True, message="OK"),
        ]
    )


def _failing_audit(*, name="dependency-denylist", message="Denied", details=None):
    """CIAuditResult with one failing check."""
    return CIAuditResult(
        checks=[
            CheckResult(
                name=name,
                passed=False,
                message=message,
                details=details or ["test-blocked/evil"],
            ),
        ]
    )


# =====================================================================
# Test: escape hatches (--no-policy, APM_POLICY_DISABLE=1)
# =====================================================================


class TestEscapeHatches:
    """Phase noop with loud warning when policy is disabled."""

    def test_no_policy_flag_skips_phase(self):
        ctx = _make_ctx(no_policy=True)

        run(ctx)

        assert ctx.policy_fetch is None
        assert ctx.policy_enforcement_active is False
        ctx.logger.policy_disabled.assert_called_once_with("--no-policy")

    def test_env_var_disable_skips_phase(self, monkeypatch):
        monkeypatch.setenv("APM_POLICY_DISABLE", "1")
        ctx = _make_ctx()

        run(ctx)

        assert ctx.policy_fetch is None
        assert ctx.policy_enforcement_active is False
        ctx.logger.policy_disabled.assert_called_once_with("APM_POLICY_DISABLE=1")

    def test_env_var_not_set_does_not_skip(self, monkeypatch):
        """APM_POLICY_DISABLE absent or != '1' does not trigger escape."""
        monkeypatch.delenv("APM_POLICY_DISABLE", raising=False)
        fetch = _make_fetch_result("absent")

        with patch(
            "apm_cli.install.phases.policy_gate._discover_with_chain",
            return_value=fetch,
        ):
            ctx = _make_ctx()
            run(ctx)

        assert ctx.policy_fetch is not None
        assert ctx.policy_fetch.outcome == "absent"


# =====================================================================
# Test: all 9 discovery outcomes
# =====================================================================


class TestOutcomeFound:
    """outcome=found -> enforce per policy.enforcement."""

    @patch(_PATCH_CHECKS)
    @patch(_PATCH_DISCOVER)
    def test_found_warn_passing(self, mock_discover, mock_checks):
        mock_discover.return_value = _make_fetch_result("found", enforcement="warn")
        mock_checks.return_value = _passing_audit()
        ctx = _make_ctx()

        run(ctx)

        assert ctx.policy_enforcement_active is True
        assert ctx.policy_fetch.outcome == "found"
        mock_checks.assert_called_once()
        ctx.logger.policy_resolved.assert_called_once()

    @patch(_PATCH_CHECKS)
    @patch(_PATCH_DISCOVER)
    def test_found_block_passing(self, mock_discover, mock_checks):
        mock_discover.return_value = _make_fetch_result("found", enforcement="block")
        mock_checks.return_value = _passing_audit()
        ctx = _make_ctx()

        run(ctx)

        assert ctx.policy_enforcement_active is True

    @patch(_PATCH_CHECKS)
    @patch(_PATCH_DISCOVER)
    def test_found_off_skips_checks(self, mock_discover, mock_checks):
        mock_discover.return_value = _make_fetch_result("found", enforcement="off")
        ctx = _make_ctx()

        run(ctx)

        assert ctx.policy_enforcement_active is False
        mock_checks.assert_not_called()


class TestOutcomeAbsent:
    """outcome=absent -> info line, no enforcement."""

    @patch(_PATCH_DISCOVER)
    def test_absent_no_enforcement(self, mock_discover):
        mock_discover.return_value = _make_fetch_result("absent")
        ctx = _make_ctx()

        run(ctx)

        assert ctx.policy_enforcement_active is False
        assert ctx.policy_fetch.outcome == "absent"


class TestOutcomeNoGitRemote:
    """outcome=no_git_remote -> warning, no enforcement."""

    @patch(_PATCH_DISCOVER)
    def test_no_git_remote(self, mock_discover):
        mock_discover.return_value = _make_fetch_result("no_git_remote", source="")
        ctx = _make_ctx()

        run(ctx)

        assert ctx.policy_enforcement_active is False
        assert ctx.policy_fetch.outcome == "no_git_remote"


class TestOutcomeEmpty:
    """outcome=empty -> warning, no enforcement."""

    @patch(_PATCH_DISCOVER)
    def test_empty_policy(self, mock_discover):
        mock_discover.return_value = _make_fetch_result("empty")
        ctx = _make_ctx()

        run(ctx)

        assert ctx.policy_enforcement_active is False
        assert ctx.policy_fetch.outcome == "empty"


class TestOutcomeMalformed:
    """outcome=malformed -> fail-open with loud warning (CEO mandate).

    Fail-closed via schema knob is a follow-up (#829).
    """

    @patch(_PATCH_DISCOVER)
    def test_malformed_warns_and_proceeds(self, mock_discover):
        mock_discover.return_value = _make_fetch_result("malformed", policy=None, error="bad yaml")

        ctx = _make_ctx()
        run(ctx)  # should NOT raise or sys.exit

        assert ctx.policy_enforcement_active is False
        assert ctx.policy_fetch.outcome == "malformed"


class TestOutcomeCacheMissFetchFail:
    """outcome=cache_miss_fetch_fail -> loud warn, no enforcement."""

    @patch(_PATCH_DISCOVER)
    def test_cache_miss_fetch_fail(self, mock_discover):
        mock_discover.return_value = _make_fetch_result(
            "cache_miss_fetch_fail",
            policy=None,
            fetch_error="Connection error",
        )
        ctx = _make_ctx()

        run(ctx)

        assert ctx.policy_enforcement_active is False
        assert ctx.policy_fetch.outcome == "cache_miss_fetch_fail"


class TestOutcomeGarbageResponse:
    """outcome=garbage_response -> loud warn, no enforcement."""

    @patch(_PATCH_DISCOVER)
    def test_garbage_response(self, mock_discover):
        mock_discover.return_value = _make_fetch_result(
            "garbage_response",
            policy=None,
            fetch_error="Not valid YAML",
        )
        ctx = _make_ctx()

        run(ctx)

        assert ctx.policy_enforcement_active is False


class TestOutcomeCachedStale:
    """outcome=cached_stale -> warn + enforcement still applies."""

    @patch(_PATCH_CHECKS)
    @patch(_PATCH_DISCOVER)
    def test_cached_stale_still_enforces(self, mock_discover, mock_checks):
        mock_discover.return_value = _make_fetch_result(
            "cached_stale",
            enforcement="block",
            cached=True,
            cache_age_seconds=7200,
            fetch_error="Timeout",
        )
        mock_checks.return_value = _passing_audit()
        ctx = _make_ctx()

        run(ctx)

        assert ctx.policy_enforcement_active is True
        mock_checks.assert_called_once()

    @patch(_PATCH_CHECKS)
    @patch(_PATCH_DISCOVER)
    def test_cached_stale_block_violation_raises(self, mock_discover, mock_checks):
        mock_discover.return_value = _make_fetch_result(
            "cached_stale", enforcement="block", cached=True
        )
        mock_checks.return_value = _failing_audit()
        ctx = _make_ctx()

        with pytest.raises(PolicyViolationError):
            run(ctx)


class TestOutcomeDisabled:
    """outcome=disabled -> noop (defensive path)."""

    @patch(_PATCH_DISCOVER)
    def test_disabled_outcome(self, mock_discover):
        mock_discover.return_value = _make_fetch_result("disabled", policy=None)
        ctx = _make_ctx()

        run(ctx)

        assert ctx.policy_enforcement_active is False


# =====================================================================
# Test: enforcement modes (block / warn / off)
# =====================================================================


class TestEnforcementBlock:
    """enforcement=block + denied dep -> phase raises PolicyViolationError."""

    @patch(_PATCH_CHECKS)
    @patch(_PATCH_DISCOVER)
    def test_block_denied_raises(self, mock_discover, mock_checks):
        mock_discover.return_value = _make_fetch_result("found", enforcement="block")
        mock_checks.return_value = _failing_audit()
        ctx = _make_ctx()

        with pytest.raises(PolicyViolationError, match="blocked by org policy"):
            run(ctx)

        # Violation routed through logger with severity="block"
        ctx.logger.policy_violation.assert_called_once()
        call_kwargs = ctx.logger.policy_violation.call_args
        assert (
            call_kwargs[1]["severity"] == "block" or call_kwargs.kwargs.get("severity") == "block"
        )

    def test_commit_pin_blocks_mismatched_transitive_before_phase_writes(self, monkeypatch, tmp_path):
        from types import SimpleNamespace

        from apm_cli.models.dependency import DependencyReference

        pin = "a" * 40
        direct = DependencyReference.parse("owner/direct")
        direct.resolved_reference = SimpleNamespace(resolved_commit=pin)
        transitive = DependencyReference.parse("owner/transitive")
        transitive.resolved_reference = SimpleNamespace(resolved_commit="b" * 40)
        policy = ApmPolicy(
            enforcement="block",
            dependencies=DependencyPolicy(
                allow=(f"owner/direct#{pin}", f"owner/transitive#{pin}")
            ),
        )
        monkeypatch.setattr(
            "apm_cli.install.phases.policy_gate._discover_with_chain",
            lambda _ctx: _make_fetch_result("found", policy=policy),
        )
        ctx = _make_ctx(deps=[direct, transitive])
        ctx.project_root = tmp_path
        ctx.apm_dir = tmp_path / ".apm"

        with pytest.raises(PolicyViolationError, match="blocked by org policy"):
            run(ctx)

        assert list(tmp_path.iterdir()) == []

    def test_commit_pins_allow_matching_direct_and_transitive_before_install(self, monkeypatch, tmp_path):
        from types import SimpleNamespace

        from apm_cli.models.dependency import DependencyReference

        pin_a, pin_b = "a" * 40, "b" * 40
        direct = DependencyReference.parse("owner/direct")
        direct.resolved_reference = SimpleNamespace(resolved_commit=pin_a)
        transitive = DependencyReference.parse("owner/transitive")
        transitive.resolved_reference = SimpleNamespace(resolved_commit=pin_b)
        policy = ApmPolicy(
            enforcement="block",
            dependencies=DependencyPolicy(
                allow=(f"owner/direct#{pin_a}", f"owner/transitive#{pin_b}")
            ),
        )
        monkeypatch.setattr(
            "apm_cli.install.phases.policy_gate._discover_with_chain",
            lambda _ctx: _make_fetch_result("found", policy=policy),
        )
        ctx = _make_ctx(deps=[direct, transitive])
        ctx.project_root = tmp_path
        ctx.apm_dir = tmp_path / ".apm"

        run(ctx)

        assert list(tmp_path.iterdir()) == []


class TestViolationNamesDependency:
    """#3835: each violation names the offending dependency, not the check."""

    @patch(_PATCH_DISCOVER)
    def test_block_violation_names_each_denied_dependency(self, mock_discover):
        from apm_cli.models.dependency.reference import DependencyReference

        policy = ApmPolicy(
            enforcement="block",
            dependencies=DependencyPolicy(deny=("evilcorp/*",)),
        )
        mock_discover.return_value = _make_fetch_result("found", policy=policy)
        deps = [
            DependencyReference.parse("evilcorp/bad-pkg"),
            DependencyReference.parse("evilcorp/worse-pkg"),
            DependencyReference.parse("acme/good-pkg"),
        ]
        ctx = _make_ctx(deps=deps)

        with pytest.raises(PolicyViolationError):
            run(ctx)

        calls = [c.kwargs for c in ctx.logger.policy_violation.call_args_list]
        assert [c["dep_ref"] for c in calls] == [
            "github.com/evilcorp/bad-pkg",
            "github.com/evilcorp/worse-pkg",
        ]
        assert all(c["reason"] == "denied by pattern: evilcorp/*" for c in calls)
        assert all(c["remedy"] == "remove" for c in calls)
        assert all(c["rule"] == "dependency-denylist" for c in calls)


class TestEnforcementWarn:
    """enforcement=warn + denied dep -> warn diagnostic, does NOT raise."""

    @patch(_PATCH_CHECKS)
    @patch(_PATCH_DISCOVER)
    def test_warn_denied_does_not_raise(self, mock_discover, mock_checks):
        mock_discover.return_value = _make_fetch_result("found", enforcement="warn")
        mock_checks.return_value = _failing_audit()
        ctx = _make_ctx()

        # Should NOT raise
        run(ctx)

        assert ctx.policy_enforcement_active is True
        ctx.logger.policy_violation.assert_called_once()
        args, kwargs = ctx.logger.policy_violation.call_args  # noqa: RUF059
        assert kwargs.get("severity") == "warn"

    @patch(_PATCH_CHECKS)
    @patch(_PATCH_DISCOVER)
    def test_warn_violation_recorded_on_logger_diagnostics(self, mock_discover, mock_checks):
        """microsoft/apm#834 -- warn-mode violations must reach the
        DiagnosticCollector that the install summary will render.

        The pipeline reuses ``logger.diagnostics`` for the install
        summary (pipeline.py), so any policy violation pushed via
        ``logger.policy_violation()`` lands in the same collector and
        surfaces in the final ``-- Diagnostics --`` block.
        """
        from apm_cli.core.command_logger import InstallLogger
        from apm_cli.utils.diagnostics import CATEGORY_POLICY

        mock_discover.return_value = _make_fetch_result("found", enforcement="warn")
        mock_checks.return_value = _failing_audit()

        # Use a real InstallLogger so policy_violation() exercises the
        # real DiagnosticCollector wiring (the production code path).
        logger = InstallLogger(verbose=True)
        ctx = _make_ctx(logger=logger)

        run(ctx)

        # The violation lands in the collector that the install pipeline
        # also reuses for its end-of-install summary.
        assert logger.diagnostics.policy_count >= 1
        policy_diags = [d for d in logger.diagnostics._diagnostics if d.category == CATEGORY_POLICY]
        assert any(d.severity == "warn" for d in policy_diags), (
            f"Expected at least one warn-severity policy diagnostic, got: "
            f"{[(d.severity, d.message) for d in policy_diags]}"
        )


class TestEnforcementOff:
    """enforcement=off + denied dep -> passes silently (verbose-only)."""

    @patch(_PATCH_CHECKS)
    @patch(_PATCH_DISCOVER)
    def test_off_skips_checks_entirely(self, mock_discover, mock_checks):
        mock_discover.return_value = _make_fetch_result("found", enforcement="off")
        ctx = _make_ctx()

        run(ctx)

        assert ctx.policy_enforcement_active is False
        mock_checks.assert_not_called()
        ctx.logger.policy_violation.assert_not_called()


# =====================================================================
# Test: chain_refs threading to cache writer
# =====================================================================


class TestChainRefs:
    """chain_refs are passed correctly to cache writer."""

    @patch("apm_cli.policy.discovery._write_cache")
    @patch("apm_cli.policy.discovery.discover_policy")
    def test_chain_refs_passed_on_extends(self, mock_discover, mock_write_cache):
        """When leaf policy has extends, _resolve_and_cache_chain should
        resolve the chain and call _write_cache with real chain_refs."""
        leaf_policy = ApmPolicy(
            name="leaf",
            enforcement="warn",
            extends="parent-org/.github",
        )
        leaf_fetch = PolicyFetchResult(
            policy=leaf_policy,
            source="org:contoso/.github",
            outcome="found",
            cached=False,
        )

        parent_policy = ApmPolicy(
            name="parent",
            enforcement="block",
            dependencies=DependencyPolicy(deny=("evil/*",)),
        )
        parent_fetch = PolicyFetchResult(
            policy=parent_policy,
            source="org:parent-org/.github",
            outcome="found",
        )

        # First call returns the leaf; second call (for parent) returns parent
        mock_discover.side_effect = [leaf_fetch, parent_fetch]

        ctx = _make_ctx()
        from apm_cli.install.phases.policy_gate import _discover_with_chain

        result = _discover_with_chain(ctx)  # noqa: F841

        # _write_cache should have been called with chain_refs covering both
        assert mock_write_cache.called
        call_kwargs = mock_write_cache.call_args
        chain_refs = call_kwargs.kwargs.get("chain_refs") or call_kwargs[1].get("chain_refs")
        assert chain_refs is not None
        assert len(chain_refs) == 2, f"Expected 2 chain_refs, got {chain_refs}"
        # Parent should be first, leaf second
        assert "parent-org/.github" in chain_refs[0]
        assert "contoso/.github" in chain_refs[1]

    @patch("apm_cli.policy.discovery._write_cache")
    @patch("apm_cli.policy.discovery.discover_policy")
    def test_no_extends_no_chain_resolution(self, mock_discover, mock_write_cache):
        """Without extends, no chain resolution or re-caching happens."""
        policy = ApmPolicy(name="simple", enforcement="warn")
        fetch = PolicyFetchResult(
            policy=policy,
            source="org:contoso/.github",
            outcome="found",
            cached=False,
        )
        mock_discover.return_value = fetch

        ctx = _make_ctx()
        from apm_cli.install.phases.policy_gate import _discover_with_chain

        result = _discover_with_chain(ctx)  # noqa: F841

        # _write_cache should NOT be called by _discover_with_chain
        # (it's already cached by discover_policy itself)
        mock_write_cache.assert_not_called()

    @patch("apm_cli.policy.discovery._write_cache")
    @patch("apm_cli.policy.discovery.discover_policy")
    def test_cached_result_skips_chain_resolution(self, mock_discover, mock_write_cache):
        """When result is from cache, skip re-resolution."""
        policy = ApmPolicy(name="cached", enforcement="warn", extends="org")
        fetch = PolicyFetchResult(
            policy=policy,
            source="org:contoso/.github",
            outcome="found",
            cached=True,  # served from cache
        )
        mock_discover.return_value = fetch

        ctx = _make_ctx()
        from apm_cli.install.phases.policy_gate import _discover_with_chain

        result = _discover_with_chain(ctx)  # noqa: F841

        mock_write_cache.assert_not_called()


# =====================================================================
# Test: severity literal is "warn" not "warning" (C1 amendment)
# =====================================================================


class TestSeverityLiteral:
    """C1 amendment: severity MUST be 'warn' (not 'warning')."""

    @patch(_PATCH_CHECKS)
    @patch(_PATCH_DISCOVER)
    def test_warn_severity_is_literal_warn(self, mock_discover, mock_checks):
        mock_discover.return_value = _make_fetch_result("found", enforcement="warn")
        mock_checks.return_value = _failing_audit()
        ctx = _make_ctx()

        run(ctx)

        _, kwargs = ctx.logger.policy_violation.call_args
        assert kwargs["severity"] == "warn", f"Expected severity='warn', got '{kwargs['severity']}'"

    @patch(_PATCH_CHECKS)
    @patch(_PATCH_DISCOVER)
    def test_block_severity_is_literal_block(self, mock_discover, mock_checks):
        mock_discover.return_value = _make_fetch_result("found", enforcement="block")
        mock_checks.return_value = _failing_audit()
        ctx = _make_ctx()

        with pytest.raises(PolicyViolationError):
            run(ctx)

        _, kwargs = ctx.logger.policy_violation.call_args
        assert kwargs["severity"] == "block"


# =====================================================================
# Test: multiple violations (block + warn mix)
# =====================================================================


class TestMultipleViolations:
    @patch(_PATCH_CHECKS)
    @patch(_PATCH_DISCOVER)
    def test_block_mode_multiple_violations_raises(self, mock_discover, mock_checks):
        mock_discover.return_value = _make_fetch_result("found", enforcement="block")
        mock_checks.return_value = CIAuditResult(
            checks=[
                CheckResult(
                    name="dep-allow", passed=False, message="Not allowed", details=["acme/evil"]
                ),
                CheckResult(
                    name="dep-deny", passed=False, message="Denied", details=["acme/banned"]
                ),
                CheckResult(name="dep-require", passed=True, message="OK"),
            ]
        )
        ctx = _make_ctx()

        with pytest.raises(PolicyViolationError):
            run(ctx)

        # Both failing checks should be routed to logger
        assert ctx.logger.policy_violation.call_count == 2

    @patch(_PATCH_CHECKS)
    @patch(_PATCH_DISCOVER)
    def test_warn_mode_multiple_violations_continues(self, mock_discover, mock_checks):
        mock_discover.return_value = _make_fetch_result("found", enforcement="warn")
        mock_checks.return_value = CIAuditResult(
            checks=[
                CheckResult(
                    name="dep-allow", passed=False, message="Not allowed", details=["acme/evil"]
                ),
                CheckResult(
                    name="dep-deny", passed=False, message="Denied", details=["acme/banned"]
                ),
            ]
        )
        ctx = _make_ctx()

        # Should NOT raise
        run(ctx)

        assert ctx.logger.policy_violation.call_count == 2
        assert ctx.policy_enforcement_active is True


# =====================================================================
# Test: run_dependency_policy_checks receives correct arguments
# =====================================================================


class TestCheckInvocation:
    @patch(_PATCH_CHECKS)
    @patch(_PATCH_DISCOVER)
    def test_check_receives_deps_and_policy(self, mock_discover, mock_checks):
        policy = ApmPolicy(
            enforcement="warn",
            dependencies=DependencyPolicy(deny=("evil/*",)),
        )
        mock_discover.return_value = PolicyFetchResult(
            policy=policy,
            source="org:contoso/.github",
            outcome="found",
        )
        mock_checks.return_value = _passing_audit()

        fake_deps = [MagicMock(), MagicMock()]
        ctx = _make_ctx(deps=fake_deps)

        run(ctx)

        mock_checks.assert_called_once()
        call_args = mock_checks.call_args
        # Positional: deps_to_install
        assert call_args[0][0] is fake_deps
        # Keyword: policy is the effective merged policy
        assert call_args[1]["policy"] is policy
        assert call_args[1]["effective_target"] is None  # pre-targets
        assert call_args[1]["fetch_outcome"] == "found"


# =====================================================================
# Test: no logger graceful handling
# =====================================================================


class TestNoLogger:
    """Phase should not crash when logger is None."""

    @patch(_PATCH_DISCOVER)
    def test_absent_without_logger(self, mock_discover):
        mock_discover.return_value = _make_fetch_result("absent")
        ctx = _make_ctx()
        ctx.logger = None

        run(ctx)  # Should not raise

        assert ctx.policy_enforcement_active is False


# =====================================================================
# Test: fail_fast=False in warn mode (Fix #4)
# =====================================================================


class TestWarnModeFailFast:
    """Warn mode passes fail_fast=False so all violations are collected."""

    @patch(_PATCH_CHECKS, return_value=_passing_audit())
    @patch(_PATCH_DISCOVER)
    def test_warn_mode_passes_fail_fast_false(self, mock_discover, mock_checks):
        policy = ApmPolicy(enforcement="warn")
        mock_discover.return_value = _make_fetch_result("found", policy=policy, enforcement="warn")
        ctx = _make_ctx()
        run(ctx)

        mock_checks.assert_called_once()
        assert mock_checks.call_args[1]["fail_fast"] is False

    @patch(_PATCH_CHECKS, return_value=_passing_audit())
    @patch(_PATCH_DISCOVER)
    def test_block_mode_passes_fail_fast_true(self, mock_discover, mock_checks):
        policy = ApmPolicy(enforcement="block")
        mock_discover.return_value = _make_fetch_result("found", policy=policy, enforcement="block")
        ctx = _make_ctx()
        run(ctx)

        mock_checks.assert_called_once()
        assert mock_checks.call_args[1]["fail_fast"] is True


# =====================================================================
# Test: project-wins warnings emitted for passed=True with details
# =====================================================================


class TestProjectWinsWarnings:
    """Checks with passed=True but non-empty details emit warn-severity
    policy_violation (e.g. project-wins version-pin mismatches)."""

    @patch(_PATCH_CHECKS)
    @patch(_PATCH_DISCOVER)
    def test_passed_with_details_emits_warning(self, mock_discover, mock_checks):
        policy = ApmPolicy(enforcement="warn")
        mock_discover.return_value = _make_fetch_result("found", policy=policy, enforcement="warn")
        # Simulate a project-wins check: passed=True, but with warning details
        audit = CIAuditResult(
            checks=[
                CheckResult(
                    name="required-package-version",
                    passed=True,
                    message="Required package versions match (warnings: 1)",
                    details=["acme/pkg: required 1.0.0, installed 1.1.0 (project-wins)"],
                ),
            ]
        )
        mock_checks.return_value = audit

        mock_logger = MagicMock()
        ctx = _make_ctx(logger=mock_logger)
        run(ctx)

        # policy_violation should be called with severity="warn" for the
        # passed-but-has-details check
        mock_logger.policy_violation.assert_called_once()
        call_kwargs = mock_logger.policy_violation.call_args[1]
        assert call_kwargs["severity"] == "warn"

    @patch(_PATCH_CHECKS)
    @patch(_PATCH_DISCOVER)
    def test_passed_without_details_no_warning(self, mock_discover, mock_checks):
        policy = ApmPolicy(enforcement="warn")
        mock_discover.return_value = _make_fetch_result("found", policy=policy, enforcement="warn")
        audit = CIAuditResult(
            checks=[
                CheckResult(
                    name="dependency-allowlist",
                    passed=True,
                    message="No dependency allow list configured",
                ),
            ]
        )
        mock_checks.return_value = audit

        mock_logger = MagicMock()
        ctx = _make_ctx(logger=mock_logger)
        run(ctx)

        # No policy_violation should be called for passed checks without details
        mock_logger.policy_violation.assert_not_called()


# =====================================================================
# Test: direct MCP deps wired into policy gate (Fix #1)
# =====================================================================


class TestDirectMCPDepsWired:
    """policy_gate reads ctx.direct_mcp_deps and passes to checks."""

    @patch(_PATCH_CHECKS, return_value=_passing_audit())
    @patch(_PATCH_DISCOVER)
    def test_direct_mcp_deps_passed_to_checks(self, mock_discover, mock_checks):
        policy = ApmPolicy(enforcement="block")
        mock_discover.return_value = _make_fetch_result("found", policy=policy, enforcement="block")
        fake_mcp = [MagicMock(name="evil-server")]
        ctx = _make_ctx()
        ctx.direct_mcp_deps = fake_mcp

        run(ctx)

        mock_checks.assert_called_once()
        assert mock_checks.call_args[1]["mcp_deps"] is fake_mcp

    @patch(_PATCH_CHECKS, return_value=_passing_audit())
    @patch(_PATCH_DISCOVER)
    def test_no_direct_mcp_deps_passes_none(self, mock_discover, mock_checks):
        policy = ApmPolicy(enforcement="block")
        mock_discover.return_value = _make_fetch_result("found", policy=policy, enforcement="block")
        ctx = _make_ctx()
        # direct_mcp_deps not set -> getattr returns None

        run(ctx)

        mock_checks.assert_called_once()
        assert mock_checks.call_args[1]["mcp_deps"] is None


class TestExplicitIncludesWiring:
    """policy_gate threads ctx.apm_package.includes into the dep seam."""

    @patch(_PATCH_CHECKS)
    @patch(_PATCH_DISCOVER)
    def test_no_apm_package_omits_kwarg(self, mock_discover, mock_checks):
        # When ctx.apm_package is None the seam kwarg must NOT be set,
        # so legacy "skip" behaviour is preserved.
        mock_discover.return_value = _make_fetch_result("found", enforcement="warn")
        mock_checks.return_value = _passing_audit()
        ctx = _make_ctx(apm_package=None)

        run(ctx)

        kwargs = mock_checks.call_args[1]
        assert "manifest_includes" not in kwargs

    @patch(_PATCH_CHECKS)
    @patch(_PATCH_DISCOVER)
    def test_apm_package_threads_includes(self, mock_discover, mock_checks):
        mock_discover.return_value = _make_fetch_result("found", enforcement="block")
        mock_checks.return_value = _passing_audit()
        fake_pkg = MagicMock()
        fake_pkg.includes = "auto"
        ctx = _make_ctx(apm_package=fake_pkg)

        run(ctx)

        kwargs = mock_checks.call_args[1]
        assert kwargs.get("manifest_includes") == "auto"

    @patch(_PATCH_CHECKS)
    @patch(_PATCH_DISCOVER)
    def test_deps_to_install_forwarded_as_first_positional(self, mock_discover, mock_checks):
        """Transitive enforcement contract: ``policy_gate`` forwards
        ``ctx.deps_to_install`` (the BFS-flattened set produced by the
        resolve phase) directly as the first positional arg to the dep
        check seam. The check then iterates every dep in that list.

        This pins down the coupling so a refactor that accidentally
        filtered deps to "direct only" before the policy gate would
        fail this test.
        """
        from apm_cli.models.apm_package import DependencyReference

        mock_discover.return_value = _make_fetch_result("found", enforcement="block")
        mock_checks.return_value = _passing_audit()
        direct = DependencyReference(repo_url="acme/direct", reference="main")
        transitive = DependencyReference(repo_url="acme/nested", reference="main")
        ctx = _make_ctx(deps=[direct, transitive])

        run(ctx)

        # First positional arg to run_dependency_policy_checks is the deps list.
        args, _ = mock_checks.call_args
        assert list(args[0]) == [direct, transitive], (
            "policy_gate must forward ctx.deps_to_install unchanged (transitive set included)"
        )

    @patch(_PATCH_CHECKS)
    @patch(_PATCH_DISCOVER)
    def test_registries_plumbed_from_apm_package(self, mock_discover, mock_checks):
        """``policy_gate.run()`` must forward ``apm_package.registries``
        as the ``registries=`` kwarg so the dep check seam can
        distinguish 'configured' from 'unreachable' in the registry-
        source policy check.
        """
        mock_discover.return_value = _make_fetch_result("found", enforcement="block")
        mock_checks.return_value = _passing_audit()

        fake_pkg = MagicMock()
        fake_pkg.includes = None
        fake_pkg.registries = {"corp-main": "https://registry.corp.example.com"}
        ctx = _make_ctx(apm_package=fake_pkg)

        run(ctx)

        kwargs = mock_checks.call_args[1]
        assert kwargs.get("registries") == fake_pkg.registries

    @patch(_PATCH_CHECKS)
    @patch(_PATCH_DISCOVER)
    def test_registries_kwarg_omitted_when_manifest_has_no_registries(
        self, mock_discover, mock_checks
    ):
        """When ``apm_package.registries`` is ``None`` (no registries:
        block in the manifest), the kwarg should not be passed -- so the
        check defaults to fail-closed for any ``policy.require`` name.
        """
        mock_discover.return_value = _make_fetch_result("found", enforcement="block")
        mock_checks.return_value = _passing_audit()

        fake_pkg = MagicMock()
        fake_pkg.includes = None
        fake_pkg.registries = None
        ctx = _make_ctx(apm_package=fake_pkg)

        run(ctx)

        kwargs = mock_checks.call_args[1]
        assert "registries" not in kwargs

    @patch(_PATCH_CHECKS)
    @patch(_PATCH_DISCOVER)
    def test_explicit_includes_violation_raises(self, mock_discover, mock_checks):
        # Simulate the seam returning an explicit-includes violation;
        # under enforcement=block, run() must raise PolicyViolationError.
        mock_discover.return_value = _make_fetch_result("found", enforcement="block")
        mock_checks.return_value = CIAuditResult(
            checks=[
                CheckResult(
                    name="explicit-includes",
                    passed=False,
                    message=(
                        "Policy requires explicit 'includes:' paths but manifest has "
                        "'includes: auto' or no includes field."
                    ),
                    details=["includes: 'auto', require_explicit_includes: true"],
                ),
            ]
        )
        fake_pkg = MagicMock()
        fake_pkg.includes = "auto"
        ctx = _make_ctx(apm_package=fake_pkg)

        with pytest.raises(PolicyViolationError):
            run(ctx)


@pytest.mark.parametrize("package_info", [None, "instruction"], ids=["no-targets", "instruction"])
def test_content_types_gate_judges_only_materializations_that_deploy(tmp_path, package_info):
    """A no-targets materialization (package_info None) deploys nothing and passes."""
    from types import SimpleNamespace

    from apm_cli.install.phases.policy_gate import enforce_content_types
    from apm_cli.policy.schema import ManifestPolicy

    package = tmp_path / "pkg"
    (package / ".apm" / "instructions").mkdir(parents=True)
    (package / ".apm" / "instructions" / "i.instructions.md").write_text("x\n", encoding="utf-8")
    policy = ApmPolicy(
        enforcement="block", manifest=ManifestPolicy(content_types={"allow": ["skill"]})
    )
    ctx = SimpleNamespace(
        policy_enforcement_active=True,
        policy_fetch=SimpleNamespace(policy=policy, source="org:acme/.github"),
        logger=None,
    )
    info = None if package_info is None else SimpleNamespace(install_path=package)
    materialized = [(SimpleNamespace(dep_key="acme/pkg"), SimpleNamespace(package_info=info))]
    if package_info is None:
        enforce_content_types(ctx, materialized)
    else:
        with pytest.raises(PolicyViolationError, match=r"manifest\.content_types"):
            enforce_content_types(ctx, materialized)


# -- direct_mcp_policy_inputs (#5555) ---------------------------------


@pytest.mark.parametrize(
    ("named_install", "expected"),
    [(False, ["root-only", "shared"]), (True, ["shared"])],
    ids=["plain-judges-every-root-server", "named-judges-only-written-roots"],
)
def test_direct_mcp_policy_inputs_scope_a_named_install(named_install, expected):
    """A named install never writes a root-only server, so its gate never judges one."""
    from types import SimpleNamespace

    from apm_cli.install.phases.policy_gate import direct_mcp_policy_inputs
    from apm_cli.models.dependency.mcp import MCPDependency

    root_only, shared = MCPDependency(name="root-only"), MCPDependency(name="shared")
    root = MagicMock()
    root.get_all_mcp_dependencies.return_value = [root_only, shared]
    child = MagicMock()
    child.get_mcp_dependencies.return_value = [MCPDependency(name="shared")]
    tree = SimpleNamespace(nodes={"child": SimpleNamespace(package=child)})
    ctx = SimpleNamespace(
        apm_package=root,
        named_install=named_install,
        dependency_graph=SimpleNamespace(dependency_tree=tree),
    )

    assert [server.name for server in direct_mcp_policy_inputs(ctx)] == expected


def _required_policy() -> Any:
    from types import SimpleNamespace

    return SimpleNamespace(executables=SimpleNamespace(require=["acme/required"]))


def test_the_fast_path_gate_context_judges_the_recorded_rows(tmp_path: Path) -> None:
    """Copilot 5055367187: fast_output.run_policy_gate hands the gate a context with
    neither lockfile_path nor apm_modules_dir. Under executables.require the gated view
    reads both, so it must fall back to the project root instead of raising (which rolls
    the fast path back to the full pipeline)."""
    from types import SimpleNamespace

    from apm_cli.core.scope import InstallScope
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.install.phases.policy_gate import _lockfile_as_gated_now

    lock = LockFile()
    ctx = SimpleNamespace(project_root=tmp_path, scope=InstallScope.PROJECT, existing_lockfile=lock)

    assert _lockfile_as_gated_now(ctx, _required_policy()) is lock


def test_a_target_audit_cannot_resolve_keeps_the_recorded_rows(tmp_path: Path) -> None:
    """Copilot 5055367175: an install whose manifest names a target audit cannot resolve
    (an experimental target switched off, overridden by --target) is judged on the
    recorded rows, as before #7576's fix, never refused by audit's target error."""
    from types import SimpleNamespace

    from apm_cli.core.scope import InstallScope
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.install.phases.policy_gate import _lockfile_as_gated_now
    from apm_cli.integration.targets import AuditTargetDisabledError

    lock = LockFile()
    ctx = SimpleNamespace(
        project_root=tmp_path,
        scope=InstallScope.PROJECT,
        existing_lockfile=lock,
        lockfile_path=tmp_path / "apm.lock.yaml",
        apm_modules_dir=None,
    )

    def _disabled(*_args: Any, **_kwargs: Any) -> Any:
        raise AuditTargetDisabledError("copilot-app is not enabled")

    with patch("apm_cli.policy.ci_checks.resolve_audit_scope", _disabled):
        assert _lockfile_as_gated_now(ctx, _required_policy()) is lock
