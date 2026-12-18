"""Catalog remediations printed by ``src/apm_cli/commands`` are true (#4090).

Every entry in the commands/** block of ``core/remediation.py`` names the state
it clears and renders a command line that resolves in the real Click tree.
Entries whose state an installed-CLI test can induce are executed end to end in
``tests/integration/test_remediation_advice_lifecycle.py``
(:data:`EXECUTED`); the rest are listed in :data:`COMPONENT_ONLY` with the
reason an executed proof is out of reach.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-OWN-remediation-advice"),
]

_OWNER = Path(__file__).resolve().parents[3] / "src" / "apm_cli" / "core" / "remediation.py"
_BLOCK = re.compile(
    r"# -- commands/\*\* \(W1\) -+\n(?P<body>.*?)# -- end commands/\*\* \(W1\) -+",
    re.S,
)

# Executed installed-CLI proofs: test_command_remediation_clears_the_reported_state.
EXECUTED = frozenset(
    {
        "dependencies-not-installed",
        "executables-approved",
        "executables-denied",
        "executables-unapproved",
        "hidden-characters-found",
        "hidden-characters-previewed",
        "installed-files-differ",
        "lockfile-missing-lock",
        "lockfile-unreadable",
        "orphaned-packages-prune",
        "project-manifest-bootstrap",
        "project-manifest-missing",
    }
)

_FAULT = "needs a filesystem or registration fault the hermetic world cannot induce"
_NETWORK = "runs against the network or a real installer"
_OUTSIDE = "advised by a command outside the executed command families"
_HOME_REMEDIES = (
    "executed end to end by tests/integration/test_home_manifest_discovery_lifecycle.py::"
    "test_the_printed_remedies_each_work (#5448)"
)

_PROFILE_PROOF = (
    "executed end to end by tests/lifecycle/scenarios/test_personal_profile.py::"
    "test_apply_needs_a_current_team_install_and_pinned_sources (#5757)"
)

COMPONENT_ONLY: dict[str, str] = {
    "update-json-project-required": (
        "executed as printed inside a project by tests/lifecycle/journeys J33:2 "
        "(remedy inventory); tests/unit/commands/test_update_command.py::"
        "test_a_json_update_outside_a_project_prints_its_own_selection pins its argv (#6727)"
    ),
    "bundle-hooks-unchecked": (
        "needs target resolution to fail mid-prune; tests/unit/test_prune_command.py "
        "drives that branch"
    ),
    "agent-plugin-bundle-consumer": _OUTSIDE,
    "auth-token-unexported": _NETWORK,
    "bundle-target-mismatch": _OUTSIDE,
    "claude-plugin-bundle-share": (
        "executed as printed by journey J11 step 8 (a hint on step 7's pack output) and "
        "tests/integration/test_pack_bundle_roundtrip_lifecycle.py::"
        "test_share_hint_in_a_bare_directory_leaves_an_auditable_project (#6823)"
    ),
    "claude-plugin-registration-stale": _FAULT,
    "cli-binary-outdated": _NETWORK,
    "cli-update-check-skipped": _NETWORK,
    "cli-installer-unreachable": _NETWORK,
    "compiled-outputs-orphaned": _OUTSIDE,
    "copilot-plugin-registration-stale": _FAULT,
    "dependency-unplaced": "needs a lockfile row the resolver cannot place; not reachable "
    "from a consistent install",
    "deployment-records-stale": "needs a lockfile written before canonical deployment records",
    "deps-update-deprecated": "deprecation redirect; the reported state is the command name",
    "experimental-flag-disabled": _OUTSIDE,
    "experimental-flags-unknown": _OUTSIDE,
    "home-manifest-from-its-directory-lock": _HOME_REMEDIES,
    "home-manifest-from-its-directory-lock-export": _HOME_REMEDIES,
    "home-manifest-from-its-directory-update": _HOME_REMEDIES,
    "home-manifest-new-project": _HOME_REMEDIES,
    "home-manifest-user-scope-lock": _HOME_REMEDIES,
    "home-manifest-user-scope-lock-export": _HOME_REMEDIES,
    "home-manifest-user-scope-update": _HOME_REMEDIES,
    "hook-config-stale": _FAULT,
    "init-targets-undetected": _OUTSIDE,
    "integrated-files-stale": _FAULT,
    "integrations-unsynced": _FAULT,
    "integrations-unsynced-after-fix": _FAULT,
    "legacy-bundle-format": _OUTSIDE,
    "local-dependency-unmapped": "needs a hand-edited lockfile local key",
    "local-dependency-unresolved": _FAULT,
    "lockfile-records-inconsistent": "needs duplicate or invalid lockfile rows",
    "lockfile-pin-format-upgrade": (
        "executed end to end by tests/integration/test_brownfield_lifecycle.py::"
        "test_apply_over_a_legacy_hashed_lock_names_a_remedy_that_converges and J15 step 8 (#6550)"
    ),
    "lockfile-version-upgrade-apm": _NETWORK,
    "lockfile-state-unreconciled": _FAULT,
    "marketplace-add-failed": _OUTSIDE,
    "marketplace-build-removed": _OUTSIDE,
    "marketplace-config-duplicate": _OUTSIDE,
    "marketplace-config-legacy": _OUTSIDE,
    "marketplace-config-missing": _OUTSIDE,
    "marketplace-json-missing": _OUTSIDE,
    "marketplace-ref-unresolved": _NETWORK,
    "marketplace-search-format": _OUTSIDE,
    "marketplaces-none-registered": _OUTSIDE,
    "mcp-dependency-declared": "uninstall refuses before any state changes; covered by the "
    "uninstall MCP refusal tests",
    "mcp-entry-stale": _FAULT,
    "mcp-registry-url-override": _OUTSIDE,
    "outside-constraint-release": _NETWORK,
    "project-owned-file": "editing the project source is the manual step; covered by the "
    "view --file provenance tests",
    "prune-incomplete": _FAULT,
    "prune-native-gate-unchecked": (
        "needs the native gate check to raise; tests/unit/test_prune_command.py drives that branch"
    ),
    "prune-partial": _FAULT,
    "profile-apply-again": (
        "executed end to end by tests/integration/test_profile_apply_data_safety.py::"
        "test_apply_never_writes_through_a_link_swapped_in_after_the_check (#6358)"
    ),
    "profile-reset-first": _PROFILE_PROOF,
    "profile-save-first": (
        "executed end to end by tests/lifecycle/scenarios/test_personal_profile.py::"
        "test_the_printed_remedy_for_an_unknown_profile_runs (#6666)"
    ),
    "profile-team-install": _PROFILE_PROOF,
    "prune-replaced-parent": (
        "executed outside the command families here: "
        "tests/integration/test_prune_replaced_parent_lifecycle.py follows it to a clean prune"
    ),
    "registry-canonical-unrecorded": _NETWORK,
    "runtime-missing": _NETWORK,
    "staged-bundle-drift": "executed end to end by "
    "tests/integration/test_local_bundle_compile_only_targets_lifecycle.py (RA-008)",
    "target-not-deployed": _OUTSIDE,
    "uninstall-hook-config-refused": "proved end to end by the rerun step of "
    "tests/integration/test_hook_cleanup_linked_config_lifecycle.py (#5593)",
    "uninstall-hook-entry-unproven": "proved end to end by the rerun step of "
    "tests/integration/test_uninstall_unproven_hook_refusal_lifecycle.py (R94b)",
    "prune-hook-config-refused": "the refusal before any change is proved end to end by "
    "tests/integration/test_hook_cleanup_linked_config_lifecycle.py (R171a, #5663); the rerun "
    "needs the hook config repaired first",
    "uninstall-manifest-invalid": "the refusal before any change is proved end to end by "
    "tests/integration/test_hook_cleanup_linked_config_lifecycle.py (AUD, #5604); the rerun "
    "needs apm.yml fixed first",
    "uninstall-mcp-config-refused": "proved end to end by the rerun step of "
    "tests/integration/test_user_scope_mcp_config_links_lifecycle.py (#5625)",
    "uninstall-mcp-config-unreadable": "proved end to end by the rerun step of "
    "tests/lifecycle/scenarios/test_mcp_server_table_shape.py (#5593, #5653)",
    "user-instructions-missing": _OUTSIDE,
    "user-manifest-invalid": _OUTSIDE,
    "user-manifest-missing": "installs a user-scope package; covered by the global lifecycle tests",
    "user-packages-missing": _OUTSIDE,
    "lifecycle-scripts-untrusted": _OUTSIDE,
    "list-missing-items": "advised by 'apm list', which only observes; "
    "tests/unit/lens/test_render.py asserts the printed sentence, and its 'apm install' "
    "is the executed dependencies-not-installed command",
    "dependencies-not-installed-frozen": "executed end to end under CI by J15 steps 18-19 "
    "(tests/lifecycle/journeys/test_journeys.py::test_journey[J15], #6930)",
    "frozen-update-conflict": "usage refusal; the reported state is the flag combination, "
    "not project state",
    "bundle-repack-plugin": "runs in the publisher's source project, not the consumer that "
    "reported the bundle",
    "legacy-bundle-unpack": _OUTSIDE,
    "registry-package-install": _NETWORK,
    "update-undeclared-package": "covered by the update undeclared-package refusal lifecycle test, which asserts the printed next step",
    "bundle-executables-allow": "printed by 'apm approve --pending' for a parked local bundle; full sentence asserted by test_remediation_gate9_call_sites",
    "lockfile-unmanaged-paths": "needs a lockfile that records paths APM does not manage; test_uninstall_refusal_atomicity_lifecycle reaches the refusal",
    "uninstall-new-target-undeployed": "needs a target change between install and uninstall; "
    "the T-6a history cells test_command_after_a_target_change[*-uninstall] run it (#4636)",
}


def _block_ids() -> list[str]:
    match = _BLOCK.search(_OWNER.read_text(encoding="utf-8"))
    assert match, "commands/** block markers missing from core/remediation.py"
    return re.findall(r'_entry\(\s*"([a-z0-9-]+)"', match.group("body"))


_IDS = _block_ids()


def test_every_commands_remediation_has_a_proof_level() -> None:
    ids = set(_IDS)
    assert EXECUTED.isdisjoint(COMPONENT_ONLY)
    assert ids == EXECUTED | set(COMPONENT_ONLY), (
        sorted(ids - EXECUTED - set(COMPONENT_ONLY)),
        sorted((EXECUTED | set(COMPONENT_ONLY)) - ids),
    )


def test_executed_ids_match_the_installed_cli_proofs() -> None:
    from tests.integration.test_remediation_advice_lifecycle import TEXT_PROOFS

    assert {proof.remediation_id for proof in TEXT_PROOFS} == EXECUTED
