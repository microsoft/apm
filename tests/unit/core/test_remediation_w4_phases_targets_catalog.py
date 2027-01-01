"""Catalog remediations printed by install phases and target helpers are true (#4090).

Every entry in the W4 phases-targets block of ``core/remediation.py`` names the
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

# The W4 blocks live in the owner's catalog part, imported by core/remediation.py.
_OWNER = (
    Path(__file__).resolve().parents[3]
    / "src"
    / "apm_cli"
    / "core"
    / "remediation_install_policy.py"
)
_BLOCK = re.compile(
    r"# -- W4 phases-targets --\n(?P<body>.*?)# -- end W4 phases-targets --",
    re.S,
)

# Executed installed-CLI proofs: test_w4_phases_targets_remediation_clears_the_reported_state.
EXECUTED = frozenset(
    {
        "agent-source-asset-skipped",
        "canvas-skipped-unapproved",
        "cowork-skills-dir-required",
        "local-package-content-invalid",
        "local-package-path-missing",
        "replacement-rules-partial-install",
    }
)

_FAULT = "needs a filesystem fault or race the hermetic world cannot induce"
_ROOT = "needs an unreadable file; the hermetic tests may run as root, which reads it anyway"
_CODEX = "needs a real Codex native plugin registration"
_HINT = "advisory hint printed after every qualifying install; compile does not suppress it"
_HASH = "needs a user-scope lockfile changed under a locked commit, restored from a backup"
_RESTORE = (
    "executed end to end against a same-commit hash mismatch by "
    "tests/integration/test_locked_source_cache_parity_lifecycle.py (RA-004)"
)
_LEGACY_SKILLS = "needs legacy per-client skill deployments recorded by an older APM"

COMPONENT_ONLY: dict[str, str] = {
    "package-file-not-regular": "executed as printed by "
    "test_install_package_copy_special_file_lifecycle (remove the FIFO or socket, rerun "
    "apm install)",
    "native-plugin-update-held": "needs a native plugin whose locked version changed while "
    "--target excludes its harness; covered by test_native_project_scope",
    "repository-not-found": "needs a direct dependency whose host answers repository-not-found; "
    "covered by the install not-found lifecycle tests",
    "security-findings-review": "needs the external-scanners flag and a block audit mode; covered "
    "by the install audit policy floor tests",
    "codex-admission-stale": _CODEX,
    "codex-native-loose-files": _CODEX,
    "root-context-compile": _HINT,
    "user-root-context-compile": _HINT,
    "user-root-context-declare": "executed as printed by journey J10 step 7 (#6572): add the "
    "target to targets:, then apm compile -g writes ~/.codex/AGENTS.md",
    "executables-parked": "printed only by the interactive executables approval prompt",
    "local-package-unreadable": _ROOT,
    "cowork-personal-package": "executed as printed by journey J10 step 19 (#6912): a local "
    "skill package the user manifest does not hold deploys to the Cowork folder",
    "cowork-personal-user-scope": "executed as printed by journey J10 step 18 (#6912): the "
    "--local refusal's user-scope install of APM packages deploys the skill to Cowork",
    "cowork-target-user-scope": "a user-scope Cowork skill deployment to a configured "
    "directory is refused by the containment check in the hermetic home",
    "agent-source-unreadable": _ROOT,
    "agent-source-not-utf8": "executed by tests/lifecycle/scenarios/test_uncarried_agent_read.py::"
    "test_a_non_utf8_agent_file_is_named_once_and_its_printed_remedy_deploys_it",
    "casing-migration-source-missing": _FAULT,
    "claude-native-switch-loose-hooks": "needs a real Claude native plugin switch over "
    "deployed loose hooks",
    "claude-native-switch-loose-hooks-project": "needs a real Claude native plugin switch over "
    "deployed loose hooks",
    "skill-path-migration-conflict": _LEGACY_SKILLS,
    "skill-path-migration-legacy": _LEGACY_SKILLS,
    "content-hash-cache-clean": _RESTORE,
    "content-hash-lock-restore": _RESTORE,
    "content-hash-lock-restore-global": _HASH,
    "content-hash-nested-copy": "executed as printed by test_nested_subfolder_package_hash_"
    "lifecycle::test_a_changed_copy_of_a_package_holding_a_nested_one_recovers_as_printed",
    "materialized-manifest-invalid": "needs an acquired package whose apm.yml turns invalid "
    "after resolution",
    "hook-reconcile-incomplete": _FAULT,
    "sealed-image-changed": "needs a sealed image member swapped between its verification "
    "and its copy in one install (fault-injected in test_local_plugin_repass_cost.py)",
    "hooks-skipped-unapproved": "install reports skipped hooks through exec_gate.log_hooks_skip; "
    "target_warnings.log_hooks_skip has no install caller",
    "local-bundle-update": "full sentence, both scopes, asserted by test_remediation_gate9_call_sites (#4318)",
    "local-bundle-uninstall-apart": "printed command run by the bundle-only uninstall in "
    "tests/integration/test_local_bundle_hooks_lifecycle.py (#3700)",
    "local-bundle-uninstall-by-name": "printed command run by the alias uninstall in "
    "tests/integration/test_local_bundle_hooks_lifecycle.py (#3700)",
    "personal-kept-replace": "executed as printed by tests/lifecycle/scenarios/"
    "test_personal_kept_file_remedy.py::test_a_kept_personal_file_names_a_way_out_for_that_"
    "target_that_runs_as_printed (#7712): move the kept file aside, then the printed install "
    "replaces it for that harness only",
    "local-bundle-without-flags": "executed as printed by journey J11 step 31 and "
    "tests/integration/test_local_bundle_flag_refusal_lifecycle.py (#7538)",
    "local-bundle-uninstall-slot": "printed command run as printed by "
    "tests/lifecycle/scenarios/test_uninstall_replaced_local_bundle.py and journey J11:19 "
    "(#7261)",
    "local-bundle-uninstall-slot-from": "printed command run as printed by "
    "tests/lifecycle/scenarios/test_uninstall_replaced_local_bundle.py (#7261)",
    "local-bundle-uninstall-slot-move": "printed steps followed as printed by "
    "tests/lifecycle/scenarios/test_uninstall_replaced_local_bundle.py (#7277)",
    "packed-bundle-plugin-root-mcp": "printed steps executed at both scopes for a folder "
    "and an archive by tests/integration/test_packed_bundle_plugin_root_mcp_lifecycle.py "
    "(#6823)",
}


def _block_ids() -> list[str]:
    match = _BLOCK.search(_OWNER.read_text(encoding="utf-8"))
    assert match, "W4 phases-targets block markers missing from core/remediation_install_policy.py"
    return re.findall(r'_entry\(\s*"([a-z0-9-]+)"', match.group("body"))


_IDS = _block_ids()


def test_executed_ids_match_the_installed_cli_proofs() -> None:
    from tests.integration.test_remediation_advice_lifecycle import W4_PHASES_TARGETS_PROOFS

    assert {proof.remediation_id for proof in W4_PHASES_TARGETS_PROOFS} == EXECUTED
