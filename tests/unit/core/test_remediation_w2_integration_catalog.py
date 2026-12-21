"""Catalog remediations printed by ``src/apm_cli/integration`` are true (#4090).

Every entry in the W2 integration block of ``core/remediation.py`` names the
state it clears and renders a command line that resolves in the real Click
tree. Entries whose state an installed-CLI test can induce are executed end to
end in ``tests/integration/test_remediation_advice_lifecycle.py``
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
_BLOCK = re.compile(r"# -- W2 integration --\n(?P<body>.*?)# -- end W2 integration --", re.S)

# Executed installed-CLI proofs: test_w2_integration_remediation_clears_the_reported_state.
EXECUTED = frozenset(
    {
        "audit-target-flag-disabled",
        "hook-sidecar-unreadable",
        "skill-selection-unmatched",
    }
)

_SOURCE = "the manual step edits the published package source, which needs a new revision"
_FAULT = "needs a filesystem fault the hermetic world cannot induce"
_COWORK = "needs the copilot-cowork flag and a OneDrive path the hermetic world cannot provide"
_NETWORK = "needs an MCP registry lookup"

COMPONENT_ONLY: dict[str, str] = {
    "canvas-extensions-blocked": "needs a published Copilot canvas extension and the "
    "copilot-app flag; approval itself is covered by the executables proofs",
    "claude-user-mcp-entry-kept": "executed as printed by "
    "test_user_install_keeps_a_value_edited_after_an_earlier_install (remove the entry, "
    "rerun apm install -g)",
    "codex-agent-claude-model": _SOURCE,
    "codex-agent-field-not-string": _SOURCE,
    "codex-agent-frontmatter-invalid": _SOURCE,
    "codex-agent-frontmatter-not-mapping": _SOURCE,
    "copilot-app-workflow-unbound": "needs the Copilot App workflow store outside the project",
    "cowork-skills-dir-undetected": _COWORK,
    "hook-config-unreadable": "same dropped-target cleanup as hook-sidecar-unreadable, which "
    "is executed",
    "hook-config-not-regular": "executed as printed by "
    "test_hook_config_special_file_lifecycle (remove the FIFO or directory, rerun apm install)",
    "hook-event-malformed": "executed as printed by "
    "test_install_malformed_deployed_hook_event_lifecycle (fix the event, rerun apm install)",
    "hook-path-escapes-package": _SOURCE,
    "hook-shared-lockfile-unreadable": "full sentence asserted by "
    "test_unreadable_other_scope_lockfile_refuses_and_changes_nothing; the manual step "
    "(fix the lockfile) comes before the command",
    "hook-plugin-root-unresolved": _SOURCE,
    "hook-script-shell-expansion": _SOURCE,
    "hook-script-unverifiable": _SOURCE,
    "instruction-frontmatter-rejected": _SOURCE,
    "local-file-unmanaged": "install renders file and skill skips through the diagnostics "
    "summary; the canvas collision needs a published canvas extension",
    "mcp-admitted-denied": "needs a policy deny over an admitted MCP server",
    "mcp-admitted-unapproved": "needs a lockfile admission the manifest approvals no longer hold",
    "mcp-local-package-unresolved": "needs a lockfile local key that no longer resolves",
    "mcp-lockfile-unwritable": _FAULT,
    "mcp-package-manifest-missing": "needs an MCP-only package whose cached manifest vanished "
    "outside the cold-cache restore path",
    "mcp-registry-alternative": _NETWORK,
    "project-hook-file-unreadable": "executed as printed by "
    "test_an_unreadable_root_hook_file_falls_back_to_the_wipe_and_says_so (fix the file, "
    "rerun apm install, the project's entries are restored)",
    "skill-discovery-limit": "needs a package past the discovery limits (50,000 folders or "
    "1,000 skills); choosing the folder is the manual step",
    "skill-paths-refresh": "executed as printed by "
    "test_the_printed_recovery_repairs_a_wrong_folder_at_the_same_commit "
    "(tests/integration/test_lock_skill_paths_replay.py)",
    "skill-name-conflict": "executed as printed by "
    "test_the_hint_installs_a_copy_when_every_skill_is_in_conflict "
    "(tests/lifecycle/scenarios/test_skill_discovery_npx_layouts.py)",
    "skill-add-to-installed": "executed as printed by "
    "test_the_printed_skill_hint_adds_that_skill_and_keeps_the_others "
    "(tests/lifecycle/scenarios/test_skill_discovery_npx_layouts.py)",
    "skill-frontmatter-missing": "printed by test_no_valid_skill_fails_and_writes_nothing "
    "(tests/lifecycle/scenarios/test_skill_discovery_npx_layouts.py); fixing the SKILL.md "
    "frontmatter is the manual step",
    "apm-manifest-missing": "executed with a real folder path by "
    "test_an_apm_folder_without_a_manifest_says_so "
    "(tests/lifecycle/scenarios/test_skill_discovery_npx_layouts.py); the placeholder path is "
    "the manual step",
    "mcp-server-owner-uninstall": "executed as printed by test_bundle_server_name_conflict_lifecycle "
    "(the approved, pending and bundle owner's uninstall, then the bundle installs)",
    "skill-conflict-unmanaged": "needs an unmanaged skill that differs from the package copy; "
    "the rename is the manual step",
    "skill-selection-declared-unmatched": "needs a transitive package whose own apm.yml "
    "declares the selection; updating it needs a new revision",
    "uninstall-evidence-reinstall": "executed as printed by test_cleanup_deployment_evidence_lifecycle (full sentence asserted)",
    "uninstall-evidence-remove": "full sentence asserted by test_cleanup_deployment_evidence_lifecycle and test_remediation_gate9_call_sites",
    "uninstall-lock-unsaved": "executed as printed by test_uninstall_deletion_failure_lifecycle (the failed lockfile commit, then 'apm install' converges) and journey J32:10",
    "uninstall-lock-unsaved-global": "executed as printed by test_uninstall_deletion_failure_lifecycle (a failed 'apm uninstall -g' lock save, then 'apm install -g' converges)",
    "uninstall-reanchor-stale-copy": "full sentence asserted by the stale-copy refusal in test_uninstall_local_reanchor_parity_lifecycle (a running reinstall needs a live local source)",
    "uninstall-evidence-trust-lockfile": "offered and executed by test_uninstall_trust_lockfile_lifecycle (needs an unreachable source and no receipts)",
}


def _block_ids() -> list[str]:
    match = _BLOCK.search(_OWNER.read_text(encoding="utf-8"))
    assert match, "W2 integration block markers missing from core/remediation.py"
    return re.findall(r'_entry\(\s*"([a-z0-9-]+)"', match.group("body"))


_IDS = _block_ids()


def test_executed_ids_match_the_installed_cli_proofs() -> None:
    from tests.integration.test_remediation_advice_lifecycle import W2_INTEGRATION_PROOFS

    assert {proof.remediation_id for proof in W2_INTEGRATION_PROOFS} == EXECUTED
