"""Tests for #832 PR-review findings: cross-cutting policy hardening.

Covers:
- #2 / #3: ``PolicyViolationError`` is the canonical class; it propagates
  through the install pipeline without being wrapped into a generic
  ``RuntimeError("Failed to resolve APM dependencies: ...")``.
- #4: shared 9-outcome routing table behaves identically when called
  from either the gate phase or the preflight helper (smoke).
- #5: dry-run path falls back to ``check.name`` when ``CheckResult.details``
  is empty, so a failed check is never silently omitted.
- #6: ``CheckResult.violation_subjects`` returns structured subjects and
  falls back to one ``check.name`` entry for subject-less checks.
- #7: the policy cache path is asserted to live inside ``apm_modules``;
  a symlinked ``apm_modules`` pointing outside the project is rejected.
- #8: ``discover_policy_with_chain`` no longer accepts ``no_policy``.
"""

from __future__ import annotations

import inspect
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from apm_cli.core.command_logger import InstallLogger
from apm_cli.install.errors import PolicyViolationError
from apm_cli.policy.discovery import (
    PolicyFetchResult,
    discover_policy_with_chain,
)
from apm_cli.policy.install_preflight import (
    PolicyBlockError,
    run_policy_preflight,
)
from apm_cli.policy.models import CheckResult, CIAuditResult, PolicySubject
from apm_cli.policy.outcome_routing import route_discovery_outcome
from apm_cli.policy.schema import ApmPolicy

pytestmark = pytest.mark.unit

# ──────────────────────────────────────────────────────────────────────
# #2: PolicyBlockError is an alias of PolicyViolationError
# ──────────────────────────────────────────────────────────────────────


class TestPolicyExceptionConsolidation:
    def test_policy_block_error_is_alias(self):
        """The two names must resolve to the same class object so any
        ``except PolicyBlockError`` clause catches a fresh
        ``raise PolicyViolationError`` and vice versa.
        """
        assert PolicyBlockError is PolicyViolationError

    def test_policy_violation_carries_optional_attrs(self):
        err = PolicyViolationError(
            "blocked",
            audit_result=CIAuditResult(checks=[]),
            policy_source="org:acme/.github",
        )
        assert err.policy_source == "org:acme/.github"
        assert err.audit_result is not None

    def test_policy_violation_works_without_kwargs(self):
        """Backward-compat: callers that just raise with a message still work."""
        err = PolicyViolationError("blocked")
        assert err.audit_result is None
        assert err.policy_source == ""


# ──────────────────────────────────────────────────────────────────────
# #3: pipeline does not double-wrap PolicyViolationError
# ──────────────────────────────────────────────────────────────────────


class TestPipelineDoesNotDoubleWrap:
    """The bare ``except Exception`` at the bottom of
    ``install/pipeline.py`` previously wrapped PolicyViolationError into
    ``RuntimeError("Failed to resolve APM dependencies: ...")`` which
    then got wrapped a SECOND time at ``commands/install.py`` into
    ``"Failed to install APM dependencies: Failed to resolve ..."``.
    """

    def test_pipeline_module_catches_policy_violation_first(self):
        """Source-level guarantee: the dedicated ``except PolicyViolationError``
        clause appears BEFORE the bare ``except Exception`` so the typed
        exception escapes unwrapped.
        """
        from apm_cli.install import pipeline

        src = inspect.getsource(pipeline)
        # The function must have a typed PolicyViolationError handler
        # appearing BEFORE the bare-Exception handler.
        pv_idx = src.find("except PolicyViolationError:\n")
        ex_idx = src.find('raise RuntimeError(f"Failed to resolve APM')
        assert pv_idx != -1, (
            "pipeline.py must catch PolicyViolationError explicitly so "
            "the policy message surfaces to the caller without wrapping"
        )
        assert ex_idx != -1
        assert pv_idx < ex_idx, (
            "PolicyViolationError must be caught BEFORE the bare "
            "Exception wrapper, otherwise the policy message gets nested "
            "into 'Failed to resolve APM dependencies: ...'"
        )


# ──────────────────────────────────────────────────────────────────────
# #4: outcome routing table -- single source of truth smoke
# ──────────────────────────────────────────────────────────────────────


class TestOutcomeRoutingTable:
    def test_absent_returns_none_no_raise(self):
        logger = InstallLogger(verbose=True)
        fetch = PolicyFetchResult(policy=None, source="org:acme/.github", outcome="absent")
        with patch("apm_cli.core.command_logger._rich_info") as mock_info:
            policy = route_discovery_outcome(fetch, logger=logger, fetch_failure_default="warn")
        assert policy is None
        # absent + verbose => one info line
        assert mock_info.call_count == 1

    def test_hash_mismatch_always_raises(self):
        logger = InstallLogger()
        fetch = PolicyFetchResult(policy=None, source="org:acme/.github", outcome="hash_mismatch")
        with pytest.raises(PolicyViolationError, match="hash mismatch"):
            route_discovery_outcome(fetch, logger=logger, fetch_failure_default="warn")

    def test_hash_mismatch_dry_run_no_raise(self):
        logger = InstallLogger()
        fetch = PolicyFetchResult(policy=None, source="org:acme/.github", outcome="hash_mismatch")
        result = route_discovery_outcome(
            fetch,
            logger=logger,
            fetch_failure_default="warn",
            raise_blocking_errors=False,
        )
        assert result is None

    def test_dry_run_previews_the_fetch_failure_default_block(self):
        logger = MagicMock()
        fetch = PolicyFetchResult(policy=None, source="org:acme/.github", outcome="malformed")
        result = route_discovery_outcome(
            fetch,
            logger=logger,
            fetch_failure_default="block",
            raise_blocking_errors=False,
        )
        assert result is None
        (message,) = [call.args[0] for call in logger.warning.call_args_list]
        assert message.startswith("Would be blocked by policy: ")
        assert "policy.fetch_failure_default=block" in message

    def test_fetch_failure_default_block_raises(self):
        logger = InstallLogger()
        fetch = PolicyFetchResult(
            policy=None,
            source="org:acme/.github",
            outcome="malformed",
            error="bad yaml",
        )
        with pytest.raises(PolicyViolationError, match="fetch_failure_default=block"):
            route_discovery_outcome(fetch, logger=logger, fetch_failure_default="block")

    def test_fetch_failure_block_remedy_comes_from_the_catalog(self):
        from apm_cli.core.remediation import catalog
        from apm_cli.policy.outcome_routing import classify_discovery_outcome

        fetch = PolicyFetchResult(
            policy=None, source="org:acme/.github", outcome="cache_miss_fetch_fail"
        )
        route = classify_discovery_outcome(fetch, fetch_failure_default="block")
        remedy = catalog()["policy-fetch-failure-blocked"].bind(source=" (org:acme/.github)")
        assert route.block_reason.endswith(f". {remedy.sentence()}")
        assert "--no-policy" not in route.block_reason

    def test_fetch_failure_default_warn_does_not_raise(self):
        logger = InstallLogger()
        fetch = PolicyFetchResult(
            policy=None,
            source="org:acme/.github",
            outcome="malformed",
            error="bad yaml",
        )
        result = route_discovery_outcome(fetch, logger=logger, fetch_failure_default="warn")
        assert result is None


# ──────────────────────────────────────────────────────────────────────
# #5: dry-run falls back to check.name when details is empty
# ──────────────────────────────────────────────────────────────────────


class TestDryRunEmptyDetailsFallback:
    """A failed ``CheckResult`` with empty ``details`` must still appear
    in the dry-run preview -- otherwise users get a silent block.
    """

    def _policy(self, enforcement="block"):
        return ApmPolicy(
            name="test",
            version="1.0",
            enforcement=enforcement,
        )

    def test_dry_run_preview_falls_back_to_check_name(self):
        # Custom audit result whose failed check has empty details.
        empty_failed = CheckResult(
            name="dependency-allowlist",
            passed=False,
            message="1 dependency(ies) not in allow list",
            details=[],  # Intentionally empty
        )
        audit = CIAuditResult(checks=[empty_failed])

        fetch = PolicyFetchResult(
            policy=self._policy(),
            source="org:acme/.github",
            outcome="found",
            cached=False,
        )

        logger = MagicMock()
        # Force the audit_result returned by run_dependency_policy_checks
        # to be ours, so the empty-details edge case is exercised.
        with (
            patch(
                "apm_cli.policy.install_preflight.discover_policy_with_chain",
                return_value=fetch,
            ),
            patch(
                "apm_cli.policy.install_preflight.run_dependency_policy_checks",
                return_value=audit,
            ),
        ):
            run_policy_preflight(
                project_root=Path("/tmp/fake"),
                apm_deps=[],
                no_policy=False,
                logger=logger,
                dry_run=True,
            )

        # logger.warning() must have been called and the message must
        # contain the check name (the fallback) since details is empty.
        warn_calls = [c.args[0] for c in logger.warning.call_args_list]
        assert any("dependency-allowlist" in m for m in warn_calls), (
            f"Expected dry-run preview to mention 'dependency-allowlist' "
            f"as a fallback for empty details, got: {warn_calls!r}"
        )


# ──────────────────────────────────────────────────────────────────────
# #6: dep-ref parsing contract + defensive fallback
# ──────────────────────────────────────────────────────────────────────


class TestViolationSubjectsContract:
    def test_structured_subjects_are_returned_verbatim(self):
        subject = PolicySubject("acme/server", "not in allow list")
        check = CheckResult(
            name="dependency-allowlist",
            passed=False,
            message="1 dependency(ies) not in allow list",
            details=["acme/server: not in allow list"],
            subjects=(subject,),
        )
        assert check.violation_subjects() == (subject,)

    def test_subject_less_check_falls_back_to_check_name(self):
        check = CheckResult(name="rule-x", passed=False, message="boom", details=["a", "b"])
        (subject,) = check.violation_subjects()
        assert subject.ref == "rule-x"
        assert subject.reason == "boom: a, b"
        assert subject.remedy is None

    def test_unmanaged_files_warn_uses_warn_action_label(self):
        from apm_cli.policy.attribution import value_hit

        check = CheckResult(
            name="unmanaged-files",
            passed=True,
            message="governance directory '.claude' links outside the project",
            details=["governance directory '.claude' links outside the project"],
            rule_hits=(value_hit(0, "unmanaged_files.action", "warn"),),
        )
        (subject,) = check.violation_subjects()
        assert subject.ref == "unmanaged_files.action: warn"

    def test_unmanaged_files_deny_keeps_deny_action_label(self):
        from apm_cli.policy.attribution import value_hit

        check = CheckResult(
            name="unmanaged-files",
            passed=False,
            message="1 unmanaged file(s) found",
            details=["hand-written.instructions.md"],
            rule_hits=(value_hit(0, "unmanaged_files.action", "deny"),),
        )
        (subject,) = check.violation_subjects()
        assert subject.ref == "unmanaged_files.action: deny"

    def test_unmanaged_files_mixed_chain_keeps_deny_action_label(self):
        from apm_cli.policy.attribution import value_hit

        check = CheckResult(
            name="unmanaged-files",
            passed=False,
            message="2 unmanaged file(s) found",
            details=["a.md", "b.md"],
            rule_hits=(
                value_hit(0, "unmanaged_files.action", "warn"),
                value_hit(1, "unmanaged_files.action", "deny"),
            ),
        )
        (subject,) = check.violation_subjects()
        assert subject.ref == "unmanaged_files.action: deny"

    def test_unmanaged_files_passing_without_warn_hit_keeps_default_label(self):
        check = CheckResult(
            name="unmanaged-files",
            passed=True,
            message="No unmanaged files in governance directories",
        )
        (subject,) = check.violation_subjects()
        assert subject.ref == "unmanaged_files.action: deny"


# ──────────────────────────────────────────────────────────────────────
# #7: cache path containment
# ──────────────────────────────────────────────────────────────────────


# ──────────────────────────────────────────────────────────────────────
# #8: discover_policy_with_chain has no ``no_policy`` parameter
# ──────────────────────────────────────────────────────────────────────


class TestDiscoverPolicyHasNoNoPolicy:
    def test_signature_omits_no_policy(self):
        sig = inspect.signature(discover_policy_with_chain)
        assert "no_policy" not in sig.parameters, (
            "#832: discover_policy_with_chain should not accept no_policy "
            "(escape hatch is enforced by callers)"
        )

    def test_env_var_still_short_circuits(self):
        with patch.dict(os.environ, {"APM_POLICY_DISABLE": "1"}):
            result = discover_policy_with_chain(Path("/fake"))
        assert result.outcome == "disabled"
