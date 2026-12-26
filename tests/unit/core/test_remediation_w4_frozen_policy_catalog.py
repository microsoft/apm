"""Catalog remediations printed by policy/ and the frozen-install, integrity,
local-edit and content-hash modules under install/ are true (#4090).

Every entry in the W4 frozen-policy block of ``core/remediation.py`` names the
state it clears and renders a command line that resolves in the real Click
tree. Entries whose state an installed-CLI test can induce cheaply are executed
end to end in ``tests/integration/test_remediation_advice_lifecycle.py``
(:data:`EXECUTED`); the rest are listed in :data:`COMPONENT_ONLY` with the
reason an executed proof is out of reach.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-OWN-remediation-advice", "P-COMPAT-frozen-tips-name-no-frozen"),
]

# The W4 blocks live in the owner's catalog part, imported by core/remediation.py.
_OWNER = (
    Path(__file__).resolve().parents[3]
    / "src"
    / "apm_cli"
    / "core"
    / "remediation_install_policy.py"
)
_BLOCK = re.compile(
    r"# -- W4 frozen-policy --\n(?P<body>.*?)# -- end W4 frozen-policy --",
    re.S,
)

# Executed installed-CLI proofs: test_w4_frozen_policy_remediation_clears_the_reported_state.
EXECUTED = frozenset(
    {
        "dependency-selection-changed",
        "frozen-lock-state-drift",
        "frozen-selections-changed",
    }
)

_FAULT = "needs a lockfile or filesystem fault the hermetic world cannot induce cheaply"
_POLICY = "needs an org policy; the hermetic world installs with --no-policy"
_BUNDLE = "needs a local bundle with hooks and an executables trust change"

COMPONENT_ONLY: dict[str, str] = {
    "frozen-exec-decisions-stale": "covered by test_frozen_stale_decision_advice and the "
    "frozen stale exec-status lifecycle test asserting the printed next step",
    "frozen-kept-adopted": "covered by test_frozen_withdrawal asserting the full kept-file "
    "next step",
    "frozen-kept-edited": "covered by test_frozen_withdrawal asserting the full kept-file "
    "next step",
    "frozen-kept-unremovable": "covered by test_frozen_withdrawal asserting the full "
    "kept-file next step",
    "bundle-hooks-approved": _BUNDLE,
    "bundle-hooks-unadmitted": _BUNDLE,
    "compile-dependency-denied": "covered by test_compile_dependency_policy_lifecycle, "
    "which asserts the refusal names the denied package and apm.yml",
    "content-hash-unverified": "needs a legacy (version 1-3) lockfile whose carried bytes "
    "cannot be verified",
    "content-hashes-missing": _POLICY,
    "deployment-ownership-missing": _FAULT,
    "dependency-not-allowed": "executed by journey cell J|E01|4|O8 "
    "(tests/lifecycle/journeys/enterprise/E01-org-policy-rollout.yaml step 4, #4570)",
    "drift-cache-unpopulated": "audit replay re-fetches a missing remote package; only a "
    "missing local source misses, and install cannot restore that",
    "frozen-vcs-metadata-deployed": "executed with CI set, plain, --global and --root by "
    "test_local_copy_vcs_metadata::test_the_printed_frozen_remedy_runs_under_ci (#6016)",
    "frozen-target-dropped": "executed by test_frozen_dropped_target_lifecycle::"
    "test_frozen_refuses_a_dropped_target_with_zero_writes_and_its_remedy_runs (#4519)",
    "frozen-local-content-changed": "needs a frozen local-path dependency; covered by the "
    "frozen local content unit tests",
    "frozen-local-special-file": "executed with CI set, --frozen and -g by "
    "test_special_file_kind_lifecycle::test_a_special_file_refused_by_a_frozen_install_"
    "says_to_restore_the_locked_content, and by journey J42 step 8 (#7554)",
    "frozen-hook-pins-stale": "covered by the hook approval pin parity lifecycle test, "
    "which retires the stale hook with a plain install",
    "frozen-rendering-changed": "executed by test_copilot_flat_hook_lifecycle::"
    "test_frozen_install_names_no_frozen_for_a_nested_file_an_earlier_apm_wrote",
    "frozen-lockfile-withheld": "covered by the frozen deployed-hash lifecycle test, which "
    "re-renders a locked file with an older APM rendering",
    "frozen-operation-rejected": "usage refusal; the reported state is the flag combination, "
    "not project state",
    "local-dependency-graph-corrupt": "needs a hand-edited lockfile resolved_by chain",
    "local-edits-export": "preserves local edits as patches; it does not clear the edit, "
    "the following install does",
    "managed-paths-unresolved": _FAULT,
    "native-mcp-ownership-unrecorded": "covered by the audit --ci native-mcp-ownership "
    "check tests in tests/unit/policy/test_ci_checks.py",
    "native-mcp-entry-edited": "executed by test_ownership_siblings::"
    "test_audit_reports_a_hand_edited_recorded_mcp_entry",
    "shared-mcp-entry-missing": "executed by test_shared_user_mcp_audit_lifecycle::"
    "test_a_project_audit_warns_on_its_written_entry_removed_from_the_shared_config "
    "(runs the remedy)",
    "shared-mcp-config-unusable": "the reported state is a malformed user-wide MCP config; "
    "test_shared_user_mcp_audit_lifecycle::test_a_project_audit_reports_an_unusable_shared_config "
    "pins the unusable row",
    "kept-mcp-claim-stale": "executed by test_native_mcp_collision_lifecycle::"
    "test_a_stale_kept_claim_is_config_consistency_and_install_converges",
    "mcp-registry-unrecorded": "executed by test_mcp_registry_allow_policy_lifecycle::"
    "test_audit_fails_a_server_whose_registry_the_lock_does_not_record (runs the remedy) "
    "and journey J06 step 7",
    "mcp-row-unclaimed": "executed by test_native_mcp_collision_lifecycle::"
    "test_audit_fails_an_mcp_row_no_claim_or_pending_retirement_covers",
    "mcp-user-scope-install": "executed as printed by test_mcp_registry_argument_reference_"
    "lifecycle::test_the_printed_user_scope_remedy_installs_the_skipped_server and "
    "test_mcp_ci_env_fallback_lifecycle::test_the_printed_user_scope_remedy_installs_the_"
    "skipped_server (#6673)",
    "mcp-user-scope-declared": "executed as printed by test_mcp_registry_argument_reference_"
    "lifecycle::test_the_printed_user_scope_remedy_keeps_the_declared_package and "
    "test_mcp_project_env_reference::test_the_printed_user_scope_hint_installs_the_server (#6673)",
    "kept-mcp-entry-unproven": "executed by test_native_mcp_collision_lifecycle::"
    "test_the_kept_entry_remedy_converges_with_the_receipt_untouched",
    "kept-mcp-entries": "needs a deleted lockfile and an edited MCP entry; covered by "
    "tests/lifecycle/scenarios/test_mcp_write_receipts.py and the audit --ci kept-mcp-entries "
    "check test in tests/unit/install/test_mcp_write_receipts.py",
    "withheld-hook-entry-unrecorded": "the reported state is a merged hook config entry; "
    "tests/unit/install/test_withheld_merged_hooks.py pins the rows and their removal",
    "withheld-hook-paths-unchecked": "the reported state is an unreadable or misplaced hook "
    "directory; tests/unit/install/test_withheld_hooks.py pins the unchecked rows",
    "withheld-hook-file-unrecorded": "executed by test_ownership_siblings::"
    "test_a_withheld_hook_a_checkout_brings_back_is_kept_announced_and_detected",
    "policy-fetch-failure-blocked": "executed by test_remediation_advice_lifecycle::"
    "test_policy_fetch_failure_remediation_clears_the_block",
    "rendering-changed": "needs a locked file rendered by an older APM version",
    "run-dependency-denied": "covered by tests/unit/test_script_runner_dependency_policy.py, "
    "which asserts the refusal names the denied package",
    "required-package-unlocked": "executed end to end by "
    "tests/integration/test_policy_refusal_stderr_lifecycle.py (RA-015)",
    "unmanaged-file-track": _POLICY,
    "user-policy-source-unset": "proved end to end by "
    "tests/lifecycle/security/test_user_scope_policy_source.py, which sets the key and "
    "asserts -g enforces it",
}


def _block_ids() -> list[str]:
    match = _BLOCK.search(_OWNER.read_text(encoding="utf-8"))
    assert match, "W4 frozen-policy block markers missing from core/remediation_install_policy.py"
    return re.findall(r'_entry\(\s*"([a-z0-9-]+)"', match.group("body"))


_IDS = _block_ids()


def test_executed_ids_match_the_installed_cli_proofs() -> None:
    from tests.integration.test_remediation_advice_lifecycle import W4_FROZEN_POLICY_PROOFS

    assert {proof.remediation_id for proof in W4_FROZEN_POLICY_PROOFS} == EXECUTED


def test_every_frozen_remedy_names_no_frozen() -> None:
    """With CI set plain `apm install` is frozen again, so a frozen remedy never loops (#5549)."""
    from apm_cli.core.remediation import catalog

    frozen = {key: entry for key, entry in catalog().items() if key.startswith("frozen-")}
    # These replay a frozen install on purpose.
    replays = {"frozen-kept-adopted", "frozen-kept-edited", "frozen-kept-unremovable"}
    # This restores the locked content first, so the same frozen install passes: --no-frozen
    # stops on the special file too (#7554).
    restores = {"frozen-local-special-file"}
    for key, entry in frozen.items():
        if key in restores:
            assert entry.command == "apm install", key
            assert (entry.before or "").startswith("restore the locked"), key
            continue
        assert entry.command != "apm install", key
        if key in replays:
            assert entry.command == "apm install --frozen", key
        assert "without --frozen" not in entry.fixes_promise, key
    assert len(frozen) > len(replays)
