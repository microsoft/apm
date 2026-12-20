"""Thin rule catalog for install/deployment architecture checks.

Owns no check-function bodies of its own: every ``check=`` reference below
resolves to a cohesive check-family module (request/source, frozen/audit,
base-integrator/contraction, uninstall/resolution, package-target-
authorization) or to :mod:`scripts.architecture_linter.checks.install_policy_intent`'s
``EXTRA_RULES`` splice (AC3 policy authorities, AC4 declared intent, AC7
mutation locking). Kept as its own module -- rather than folded into any one
check-family file -- purely so this rule catalog's own historical, non-
physical ordering (a rule's registration position here does not follow its
check function's definition order) stays visible and auditable in one place.
"""

from __future__ import annotations

from scripts.architecture_linter.checks.install_agent_render_adopt import (
    GUARD_AGENT_RENDER_ADOPT,
    GUARD_COMMAND_RENDER_ADOPT,
    check_agent_render_then_adopt,
    check_command_render_then_adopt,
)
from scripts.architecture_linter.checks.install_approved_bytes import (
    GUARD_APPROVED_BYTES,
    check_approved_bytes,
)
from scripts.architecture_linter.checks.install_base_integrator_and_contraction import (
    _GUARD_BASE_INTEGRATOR,
    _GUARD_CLEANUP_RELEASE,
    _GUARD_PROVENANCE,
    _GUARD_TARGET_CONTRACTION,
    check_base_integrator,
    check_cleanup_ownership_release,
    check_provenance_state,
    check_target_file_contraction,
)
from scripts.architecture_linter.checks.install_bundle_compile_staging import (
    GUARD as _GUARD_BUNDLE_STAGING,
)
from scripts.architecture_linter.checks.install_bundle_compile_staging import (
    check_bundle_compile_staging,
)
from scripts.architecture_linter.checks.install_bundle_server_name_owner import (
    GUARD as _GUARD_BUNDLE_SERVER_NAME,
)
from scripts.architecture_linter.checks.install_bundle_server_name_owner import (
    check_bundle_server_name_owner,
)
from scripts.architecture_linter.checks.install_carry_equivalence import (
    GUARD_CARRY_EQUIVALENCE,
    check_carry_equivalence,
)
from scripts.architecture_linter.checks.install_checkout_skill_trust import (
    GUARD_KEPT_MEMBERS,
    GUARD_TRUSTED_RECEIPT,
    check_cleanup_retains_kept_members,
    check_skill_adoption_trusted_receipt,
)
from scripts.architecture_linter.checks.install_claude_agents_md_routing import (
    GUARD_CLAUDE_AGENTS_MD_ROUTING,
    check_claude_agents_md_routing,
)
from scripts.architecture_linter.checks.install_cleanup_spelling_aliases import (
    GUARD_CLEANUP_SPELLING_ALIASES,
    check_cleanup_spelling_aliases,
)
from scripts.architecture_linter.checks.install_cleanup_target_roots import (
    GUARD_CLEANUP_TARGET_ROOTS,
    check_cleanup_target_roots,
)
from scripts.architecture_linter.checks.install_codex_agent_links import (
    GUARD_CODEX_AGENT_LINKS,
    check_codex_agent_link_resolution,
)
from scripts.architecture_linter.checks.install_deploy_write_seam import (
    GUARD_DEPLOY_WRITE_SEAM,
    check_deploy_write_seam,
)
from scripts.architecture_linter.checks.install_deployment_shared import _rule
from scripts.architecture_linter.checks.install_diff_apply_personal import (
    GUARD_DIFF_APPLY_PERSONAL,
    check_diff_apply_personal,
)
from scripts.architecture_linter.checks.install_dry_run_plan import (
    _GUARD_DRY_RUN_PLAN,
    check_prospective_dry_run_plan,
)
from scripts.architecture_linter.checks.install_effective_selection import (
    GUARD_EFFECTIVE_SELECTION,
    check_effective_selection,
)
from scripts.architecture_linter.checks.install_entry_and_commit import (
    GUARD_COMMIT_ORDER,
    GUARD_ENTRY_ROUTING,
    GUARD_TRANSACTIONAL_PIPELINE,
    check_install_commit_order,
    check_install_entry_routing,
    check_install_transactional_pipeline,
)
from scripts.architecture_linter.checks.install_frontmatter_hooks import (
    GUARD_FRONTMATTER_HOOKS,
    check_frontmatter_hooks_owner,
)
from scripts.architecture_linter.checks.install_frozen_and_audit import (
    _GUARD_AUDIT_REPLAY,
    _GUARD_FROZEN,
    _GUARD_FROZEN_FLAG_READER,
    _GUARD_LIFECYCLE_SERIALIZATION,
    _GUARD_MCP_OWNERSHIP,
    _GUARD_UNINSTALL_REACHABILITY,
    GUARD_LIFECYCLE_LOCK_HOLDER_MARKER,
    check_audit_replay,
    check_frozen,
    check_frozen_flag_reader,
    check_lifecycle_lock_holder_marker,
    check_lifecycle_serialization,
    check_mcp_ownership_migration,
    check_uninstall_reachability,
)
from scripts.architecture_linter.checks.install_gate_retirement import (
    GUARD_GATE_RETIREMENT,
    check_gate_retirement,
)
from scripts.architecture_linter.checks.install_harness_overlay import (
    GUARD_HARNESS_OVERLAY,
    check_harness_overlay_owner,
)
from scripts.architecture_linter.checks.install_journal_fs_safety import (
    GUARD_JOURNAL_FS_SAFETY,
    check_journal_fs_safety,
)
from scripts.architecture_linter.checks.install_lifecycle_serialization import (
    GUARD_LIFECYCLE_SERIALIZATION_CLOSED,
    check_lifecycle_serialization_closed_world,
)
from scripts.architecture_linter.checks.install_link_creation_sites import (
    GUARD_LINK_CREATION_SITES,
    check_link_creation_sites,
)
from scripts.architecture_linter.checks.install_local_reparent_rule import (
    GUARD_LOCAL_REPARENT_RULE,
    check_local_reparent_rule,
)
from scripts.architecture_linter.checks.install_lock_parent_placement import (
    GUARD_LOCK_PARENT_PLACEMENT,
    check_lock_parent_placement,
)
from scripts.architecture_linter.checks.install_locked_content_verdict import (
    GUARD as _GUARD_LOCKED_CONTENT_VERDICT,
)
from scripts.architecture_linter.checks.install_locked_content_verdict import (
    check_locked_content_verdict,
)
from scripts.architecture_linter.checks.install_locked_copy_validity import (
    GUARD as _GUARD_LOCKED_COPY_VALIDITY,
)
from scripts.architecture_linter.checks.install_locked_copy_validity import (
    check_locked_copy_validity,
)
from scripts.architecture_linter.checks.install_locked_source_cache import (
    GUARD as _GUARD_LOCKED_SOURCE_CACHE,
)
from scripts.architecture_linter.checks.install_locked_source_cache import (
    check_locked_source_cache,
)
from scripts.architecture_linter.checks.install_lockfile_preflight import (
    GUARD_INSTALL_LOCKFILE_PREFLIGHT,
    check_install_lockfile_preflight,
)
from scripts.architecture_linter.checks.install_lockfile_required import (
    GUARD_LOCKFILE_REQUIRED,
    check_lockfile_required,
)
from scripts.architecture_linter.checks.install_lsp_capability_gate import (
    GUARD_LSP_CAPABILITY_GATE,
    check_lsp_capability_gate,
)
from scripts.architecture_linter.checks.install_lsp_plugin import (
    GUARD_CONSUMER_MANIFEST_REWRITE,
    GUARD_EXECUTABLE_TRUST,
    GUARD_LSP_LIFECYCLE,
    GUARD_LSP_TARGET_CONTRACT,
    check_consumer_manifest_rewrite,
    check_executable_trust_context,
    check_lsp_lifecycle,
    check_lsp_target_contract,
)
from scripts.architecture_linter.checks.install_manifest_snapshot import (
    GUARD_MANIFEST_SNAPSHOT,
    check_manifest_snapshot,
)
from scripts.architecture_linter.checks.install_manifest_text_read import (
    GUARD_MANIFEST_TEXT_READ,
    check_manifest_text_read,
)
from scripts.architecture_linter.checks.install_native_bundle_admission import (
    GUARD_NATIVE_BUNDLE_ADMISSION,
    check_native_bundle_admission,
)
from scripts.architecture_linter.checks.install_native_harness_home import (
    GUARD_NATIVE_HARNESS_HOME,
    check_native_harness_home,
)
from scripts.architecture_linter.checks.install_orphan_removal import (
    GUARD_ORPHAN_SELECTION,
    check_orphan_selection,
)
from scripts.architecture_linter.checks.install_overlay_cross_read import (
    GUARD_OVERLAY_CROSS_READ,
    check_overlay_cross_read_judge,
)
from scripts.architecture_linter.checks.install_overwrite_evidence import (
    GUARD_OVERWRITE_EVIDENCE,
    check_overwrite_evidence,
)
from scripts.architecture_linter.checks.install_package_content_hash import (
    GUARD as _GUARD_PACKAGE_CONTENT_HASH,
)
from scripts.architecture_linter.checks.install_package_content_hash import (
    check_package_content_hash,
)
from scripts.architecture_linter.checks.install_package_hash_writer import (
    GUARD_PACKAGE_HASH_WRITER,
    check_package_hash_writer,
)
from scripts.architecture_linter.checks.install_package_target_authorization import (
    _GUARD_PACKAGE_TARGET,
    check_package_target_authorization,
)
from scripts.architecture_linter.checks.install_personal_instruction_writer import (
    GUARD_PERSONAL_INSTRUCTIONS,
    check_personal_instruction_writer,
)
from scripts.architecture_linter.checks.install_policy_cache_pin import (
    GUARD_POLICY_CACHE_PIN,
    check_policy_cache_pin,
)
from scripts.architecture_linter.checks.install_policy_intent import EXTRA_RULES
from scripts.architecture_linter.checks.install_policy_opened_files import (
    GUARD_POLICY_OPENED_FILES,
    check_policy_opened_files,
)
from scripts.architecture_linter.checks.install_policy_outcome_routing import (
    GUARD_POLICY_FIELD_TYPES,
    GUARD_POLICY_OUTCOME_ROUTING,
    check_policy_field_types,
    check_policy_outcome_routing,
)
from scripts.architecture_linter.checks.install_portable_trust import (
    RULES as PORTABLE_TRUST_RULES,
)
from scripts.architecture_linter.checks.install_project_manifest_discovery import (
    GUARD_PROJECT_MANIFEST_DISCOVERY,
    check_project_manifest_discovery,
)
from scripts.architecture_linter.checks.install_reanchor_receipts import (
    GUARD_REANCHOR_RECEIPT_HISTORY,
    check_reanchor_receipt_history,
)
from scripts.architecture_linter.checks.install_reanchor_writers import (
    GUARD_REANCHOR_WRITER_PREDICTION,
    check_reanchor_writer_prediction,
)
from scripts.architecture_linter.checks.install_receipt_collection import (
    GUARD_RECEIPT_COLLECTION,
    check_receipt_collection,
)
from scripts.architecture_linter.checks.install_registry_url_scheme import (
    GUARD_REGISTRY_URL_SCHEME,
    check_registry_url_scheme,
)
from scripts.architecture_linter.checks.install_replay_allowlists import (
    GUARD_REPLAY_ALLOWLISTS,
    check_replay_allowlists,
)
from scripts.architecture_linter.checks.install_request_and_source import (
    _GUARD_INSTALL_SCOPE,
    _GUARD_OUTCOME,
    _GUARD_PRIMITIVE_CLASSIFICATION,
    _GUARD_REQUEST_DEFAULTS,
    _GUARD_SOURCE_PLAN,
    check_install_scope_selection,
    check_outcome,
    check_primitive_classification,
    check_request_defaults,
    check_source_plan,
)
from scripts.architecture_linter.checks.install_same_name_precedence import (
    GUARD_SAME_NAME_CLAIM_SEED,
    GUARD_SAME_NAME_PRECEDENCE,
    check_same_name_claim_seed,
    check_same_name_precedence,
)
from scripts.architecture_linter.checks.install_sealed_registry_probe import (
    GUARD_SEALED_REGISTRY_PROBE,
    check_sealed_registry_probe,
)
from scripts.architecture_linter.checks.install_sealed_source_reader import (
    GUARD_SEALED_SOURCE_READER,
    check_sealed_source_reader,
)
from scripts.architecture_linter.checks.install_selection_merge import (
    GUARD_SELECTION_MERGE,
    check_selection_merge,
)
from scripts.architecture_linter.checks.install_server_name_rule import (
    GUARD_SERVER_NAME_RULE,
    check_server_name_rule,
)
from scripts.architecture_linter.checks.install_shell_bookkeeping_env import (
    GUARD_SHELL_BOOKKEEPING_ENV,
    check_shell_bookkeeping_env,
)
from scripts.architecture_linter.checks.install_single_file import (
    GUARD as _GUARD_SINGLE_FILE,
)
from scripts.architecture_linter.checks.install_single_file import (
    check_single_file_materialization,
)
from scripts.architecture_linter.checks.install_skill_adoption_baseline import (
    GUARD_SKILL_ADOPTION_BASELINE,
    check_skill_adoption_baseline,
)
from scripts.architecture_linter.checks.install_skill_bytecode_cache import (
    GUARD_SKILL_BYTECODE_CACHE,
    check_skill_bytecode_cache,
)
from scripts.architecture_linter.checks.install_skill_discovery import (
    GUARD_SKILL_DISCOVERY,
    check_skill_discovery,
)
from scripts.architecture_linter.checks.install_skill_layout import (
    GUARD_SKILL_LAYOUT,
    check_skill_layout,
)
from scripts.architecture_linter.checks.install_skill_preflight import (
    GUARD_SKILL_PREFLIGHT,
    check_skill_preflight,
)
from scripts.architecture_linter.checks.install_skills_root_derivation import (
    _GUARD_SKILLS_ROOT,
    check_skills_root_derivation,
)
from scripts.architecture_linter.checks.install_stat_token_racy import (
    GUARD_LOCAL_FS,
    GUARD_RACY_STAMP,
    check_filesystem_locality,
    check_stat_token_racy,
)
from scripts.architecture_linter.checks.install_team_inference import (
    GUARD_TEAM_INFERENCE,
    check_team_inference,
)
from scripts.architecture_linter.checks.install_trust_integrity import (
    GUARD_BUNDLE_ADMISSION,
    GUARD_BUNDLE_MARKDOWN_RECHECK_ONCE,
    GUARD_BUNDLE_USER_SCOPE_ROOT,
    GUARD_LOCAL_BUNDLE_HOOK_RETIREMENT,
    GUARD_LOCAL_BUNDLE_HOOK_TRUST,
    GUARD_TRUST_POLICY_OUTCOME,
    GUARD_TRUST_POLICY_SKIP,
    GUARD_TRUST_POLICY_SKIP_WRAPPERS,
    GUARD_UNPACK_EXECUTABLES,
    GUARD_UPDATE_CONTENT_INTEGRITY,
    GUARD_UPDATE_MARKETPLACE_PROVENANCE,
    GUARD_UPDATE_REGISTRY_INTEGRITY,
    check_bundle_admission_owner,
    check_bundle_markdown_recheck_once,
    check_bundle_user_scope_root,
    check_local_bundle_hook_retirement,
    check_local_bundle_hook_trust,
    check_trust_policy_outcome,
    check_trust_policy_skip,
    check_trust_policy_skip_wrappers,
    check_unpack_executable_refusal,
    check_update_content_integrity,
    check_update_marketplace_provenance,
    check_update_registry_integrity,
)
from scripts.architecture_linter.checks.install_unfinished_gate_liveness import (
    GUARD_UNFINISHED_GATE_LIVENESS,
    check_unfinished_gate_liveness,
)
from scripts.architecture_linter.checks.install_uninstall_absence_proof import (
    GUARD_UNINSTALL_ABSENCE_PROOF,
    check_uninstall_absence_proof,
)
from scripts.architecture_linter.checks.install_uninstall_and_resolution import (
    _GUARD_IMMUTABLE_REQUIREMENTS,
    _GUARD_RESOLUTION_REPLACEMENT,
    _GUARD_UNINSTALL_SELECTION,
    check_immutable_requirements,
    check_resolution_replacement,
    check_uninstall_selection,
)
from scripts.architecture_linter.checks.install_uninstall_preflight import (
    GUARD_UNINSTALL_PREFLIGHT,
    check_uninstall_preflight,
)
from scripts.architecture_linter.checks.install_user_link_roots import (
    GUARD_USER_LINK_ROOTS,
    check_user_link_roots,
)
from scripts.architecture_linter.checks.install_user_scope_source_root import (
    GUARD_USER_SCOPE_SOURCE_ROOT,
    check_user_scope_source_root,
)
from scripts.architecture_linter.checks.install_verdict_core_owner import (
    GUARD_VERDICT_CORE_OWNER,
    check_verdict_core_owner,
)
from scripts.architecture_linter.checks.install_verdict_output_judge import (
    GUARD_VERDICT_OUTPUT_JUDGE,
    check_verdict_output_judge,
)
from scripts.architecture_linter.models import Rule

RULES: tuple[Rule, ...] = (
    Rule(
        id=GUARD_UNINSTALL_PREFLIGHT,
        group="install_deployment",
        guard_ids=(
            GUARD_UNINSTALL_PREFLIGHT,
            f"{GUARD_UNINSTALL_PREFLIGHT}-consent-kept-link-route",
            f"{GUARD_UNINSTALL_PREFLIGHT}-hook-sync-consent-route",
            f"{GUARD_UNINSTALL_PREFLIGHT}-hook-sync-route",
        ),
        description="Uninstall validates recorded paths and survivor trust before its first write.",
        check=check_uninstall_preflight,
    ),
    _rule(
        GUARD_REPLAY_ALLOWLISTS,
        "A replayed no-op repeats only closed-list static notices and opens only the probe socket.",
        check_replay_allowlists,
    ),
    _rule(
        GUARD_SHELL_BOOKKEEPING_ENV,
        "One owner lists the shell bookkeeping variables a replay ignores; the re-pass record "
        "derives from it.",
        check_shell_bookkeeping_env,
    ),
    Rule(
        id=GUARD_VERDICT_CORE_OWNER,
        group="install_deployment",
        guard_ids=(
            GUARD_VERDICT_CORE_OWNER,
            f"{GUARD_VERDICT_CORE_OWNER}-annotated-rebinding",
            f"{GUARD_VERDICT_CORE_OWNER}-module-control-flow",
            f"{GUARD_VERDICT_CORE_OWNER}-module-match",
            f"{GUARD_VERDICT_CORE_OWNER}-module-walrus",
        ),
        description="The verified-state record primitives have one owner, one alias shim and "
        "closed importers.",
        check=check_verdict_core_owner,
    ),
    Rule(
        id=GUARD_VERDICT_OUTPUT_JUDGE,
        group="install_deployment",
        guard_ids=(
            GUARD_VERDICT_OUTPUT_JUDGE,
            f"{GUARD_VERDICT_OUTPUT_JUDGE}-definer-only-defines",
            f"{GUARD_VERDICT_OUTPUT_JUDGE}-reaching-strip",
        ),
        description="One owner judges a recorded run's output lines, on styling-stripped text.",
        check=check_verdict_output_judge,
    ),
    _rule(
        GUARD_USER_SCOPE_SOURCE_ROOT,
        "Content scanners exclude HOME's top level only for the user scope, via one owner predicate.",
        check_user_scope_source_root,
    ),
    _rule(
        GUARD_USER_LINK_ROOTS,
        "The user-link roots, and so path_security's named probes, are the catalog's roots.",
        check_user_link_roots,
    ),
    _rule(
        GUARD_LINK_CREATION_SITES,
        "Only a closed list of modules creates links; each releases held proofs and probes first.",
        check_link_creation_sites,
    ),
    _rule(
        GUARD_INSTALL_LOCKFILE_PREFLIGHT,
        "Every mutating install refuses an unwritable lockfile before it deploys.",
        check_install_lockfile_preflight,
    ),
    _rule(
        GUARD_UNFINISHED_GATE_LIVENESS,
        "A reader gate on a crash record asks record_owner_alive whether its own install still runs.",
        check_unfinished_gate_liveness,
    ),
    _rule(
        GUARD_LOCKFILE_REQUIRED,
        "Frozen install and audit share one answer to whether a lockfile is required.",
        check_lockfile_required,
    ),
    _rule(
        GUARD_CLEANUP_SPELLING_ALIASES,
        "Cleanup reads claim spellings naming one file only through SpellingAliasIndex.aliases.",
        check_cleanup_spelling_aliases,
    ),
    _rule(
        GUARD_CLEANUP_TARGET_ROOTS,
        "Deploy cleanup prunes empty parents only through its owner, which keeps target roots.",
        check_cleanup_target_roots,
    ),
    _rule(
        GUARD_SKILL_BYTECODE_CACHE,
        "Python bytecode caches leave skill folders only through skill_bytecode.py.",
        check_skill_bytecode_cache,
    ),
    Rule(
        id=GUARD_UNINSTALL_ABSENCE_PROOF,
        group="install_deployment",
        guard_ids=(
            GUARD_UNINSTALL_ABSENCE_PROOF,
            f"{GUARD_UNINSTALL_ABSENCE_PROOF}-access",
            f"{GUARD_UNINSTALL_ABSENCE_PROOF}-binding",
            f"{GUARD_UNINSTALL_ABSENCE_PROOF}-child-no-follow",
            f"{GUARD_UNINSTALL_ABSENCE_PROOF}-helper",
            f"{GUARD_UNINSTALL_ABSENCE_PROOF}-moved-pin",
        ),
        description="An aborted uninstall sync proves a removed file absent only through its owner.",
        check=check_uninstall_absence_proof,
    ),
    _rule(
        GUARD_RECEIPT_COLLECTION,
        "Orphaned deployment receipts are collected only by the receipt owner.",
        check_receipt_collection,
    ),
    _rule(
        GUARD_REANCHOR_RECEIPT_HISTORY,
        "A re-anchored local owner's receipts keep their hash history.",
        check_reanchor_receipt_history,
    ),
    _rule(
        GUARD_TEAM_INFERENCE,
        "The inferred team harness set has one pure owner, core/team_inference.py.",
        check_team_inference,
    ),
    _rule(
        GUARD_RACY_STAMP,
        "The stat-token racy rule has one owner, utils/stat_token.py (#6608).",
        check_stat_token_racy,
    ),
    _rule(
        GUARD_LOCAL_FS,
        "Filesystem locality has one owner, utils/stat_token.py (#7223).",
        check_filesystem_locality,
    ),
    _rule(
        GUARD_PERSONAL_INSTRUCTIONS,
        "A personal harness's local instruction file has one writer (#6672).",
        check_personal_instruction_writer,
    ),
    _rule(
        GUARD_CARRY_EQUIVALENCE,
        "The unsupported-primitive warning reads carry-equivalence from its one owner.",
        check_carry_equivalence,
    ),
    _rule(
        GUARD_PROJECT_MANIFEST_DISCOVERY,
        "Project-root discovery has one owner that never adopts $HOME from below it.",
        check_project_manifest_discovery,
    ),
    _rule(
        GUARD_REANCHOR_WRITER_PREDICTION,
        "A re-anchor predicts a shared path's writer only through install's owners.",
        check_reanchor_writer_prediction,
    ),
    _rule(
        GUARD_LOCAL_REPARENT_RULE,
        "Uninstall and prune rank a re-parented local row's parent through reparent_rows.",
        check_local_reparent_rule,
    ),
    _rule(
        _GUARD_BUNDLE_STAGING,
        "Local bundle compile staging is lockfile-proven input, never a deployment claim.",
        check_bundle_compile_staging,
    ),
    _rule(
        _GUARD_BUNDLE_SERVER_NAME,
        "A bundle's MCP or LSP server name owned by another dependency is refused by one "
        "owner, before the local bundle install writes anything.",
        check_bundle_server_name_owner,
    ),
    _rule(
        _GUARD_LOCKED_CONTENT_VERDICT,
        "Install and audit --ci replay share one locked content-hash verdict.",
        check_locked_content_verdict,
    ),
    _rule(
        _GUARD_LOCKED_COPY_VALIDITY,
        "apm_modules copy validity against the lock is owned by drift.locked_copy_proof.",
        check_locked_copy_validity,
    ),
    _rule(
        _GUARD_LOCKED_SOURCE_CACHE,
        "Install, update and audit --ci replay read locked git sources through one cache.",
        check_locked_source_cache,
    ),
    _rule(
        _GUARD_PACKAGE_CONTENT_HASH,
        "Package content hashing, its lockfile stream and promotion stay owned by utils/content_hash.py.",
        check_package_content_hash,
    ),
    _rule(
        GUARD_POLICY_OUTCOME_ROUTING,
        "Every policy-discovery outcome routes through one closed-world owner.",
        check_policy_outcome_routing,
    ),
    _rule(
        GUARD_SERVER_NAME_RULE,
        "MCP and LSP server names are validated by models/dependency/server_names.py.",
        check_server_name_rule,
    ),
    _rule(
        GUARD_NATIVE_BUNDLE_ADMISSION,
        "apm install <bundle> refuses what claude_plugins/admission.py parks, before any write.",
        check_native_bundle_admission,
    ),
    _rule(
        GUARD_NATIVE_HARNESS_HOME,
        "A native harness home a variable relocated is resolved and contained by one owner, "
        "the bundle route's hook_containment_root, before any preview or write.",
        check_native_harness_home,
    ),
    _rule(
        GUARD_POLICY_FIELD_TYPES,
        "A wrongly typed policy field is a malformed policy, never a parser crash.",
        check_policy_field_types,
    ),
    _rule(
        GUARD_REGISTRY_URL_SCHEME,
        "Registry URL scheme acceptance stays owned by deps/registry/url_scheme.py.",
        check_registry_url_scheme,
    ),
    _rule(
        GUARD_POLICY_CACHE_PIN,
        "A cached org policy is verified against its record before use, in one reader.",
        check_policy_cache_pin,
    ),
    _rule(
        GUARD_POLICY_OPENED_FILES,
        "Only policy/opened_files.py records the policy files the loader opened (#6475).",
        check_policy_opened_files,
    ),
    _rule(
        GUARD_TRUST_POLICY_OUTCOME,
        "Executables-trust readers route policy outcomes through resolve_trust_policy.",
        check_trust_policy_outcome,
    ),
    _rule(
        GUARD_TRUST_POLICY_SKIP,
        "Only entry readers that refused --no-policy may skip resolve_trust_policy.",
        check_trust_policy_skip,
    ),
    _rule(
        GUARD_TRUST_POLICY_SKIP_WRAPPERS,
        "Trust-reader wrappers get only refused-at-entry flags or allowlisted literals.",
        check_trust_policy_skip_wrappers,
    ),
    _rule(
        GUARD_UPDATE_CONTENT_INTEGRITY,
        "apm update keeps the content-hash check for an unchanged commit.",
        check_update_content_integrity,
    ),
    _rule(
        GUARD_UPDATE_REGISTRY_INTEGRITY,
        "apm update verifies an unchanged registry version against its locked hash.",
        check_update_registry_integrity,
    ),
    _rule(
        GUARD_UPDATE_MARKETPLACE_PROVENANCE,
        "apm update re-verifies locked marketplace provenance against its catalog.",
        check_update_marketplace_provenance,
    ),
    _rule(
        GUARD_BUNDLE_USER_SCOPE_ROOT,
        "apm install -g <bundle> keeps its lock and grants under APM_HOME.",
        check_bundle_user_scope_root,
    ),
    _rule(
        GUARD_LOCAL_BUNDLE_HOOK_TRUST,
        "Local-bundle hooks are re-checked against their recorded approval on every command.",
        check_local_bundle_hook_trust,
    ),
    _rule(
        GUARD_FRONTMATTER_HOOKS,
        "One owner decides whether frontmatter declares hooks; the deploy plan, "
        "the executables inventory and the trust owner route through it.",
        check_frontmatter_hooks_owner,
    ),
    _rule(
        GUARD_BUNDLE_MARKDOWN_RECHECK_ONCE,
        "Only the scope re-check runs the bundle Markdown hook preflight and retirement.",
        check_bundle_markdown_recheck_once,
    ),
    _rule(
        GUARD_LOCAL_BUNDLE_HOOK_RETIREMENT,
        "A bundle reinstall retires earlier hooks through the local-bundle hook trust owner.",
        check_local_bundle_hook_retirement,
    ),
    _rule(
        GUARD_UNPACK_EXECUTABLES,
        "apm unpack refuses executable content before any write.",
        check_unpack_executable_refusal,
    ),
    _rule(
        GUARD_BUNDLE_ADMISSION,
        "Every bundle deploy entry point admits and records through the shared bundle owners.",
        check_bundle_admission_owner,
    ),
    _rule(
        _GUARD_SINGLE_FILE,
        "Local and remote single-file dependencies share package materialization and admission.",
        check_single_file_materialization,
    ),
    _rule(
        GUARD_ORPHAN_SELECTION,
        "Every command's orphan removal decision routes through install/orphans.py.",
        check_orphan_selection,
    ),
    _rule(
        _GUARD_IMMUTABLE_REQUIREMENTS,
        "Immutable dependency compatibility is checked by one owner before hoisting.",
        check_immutable_requirements,
    ),
    _rule(
        _GUARD_PACKAGE_TARGET,
        "Restriction-only package target authorization has one owner (install/target_filter.py).",
        check_package_target_authorization,
    ),
    _rule(
        _GUARD_MCP_OWNERSHIP,
        "Native MCP baselines, safe removal and legacy migration share install/mcp/ownership.py.",
        check_mcp_ownership_migration,
    ),
    _rule(
        _GUARD_PROVENANCE,
        "Deployment provenance/state mutates only through DeploymentLedgerCodec owners.",
        check_provenance_state,
    ),
    _rule(
        _GUARD_TARGET_CONTRACTION,
        "Target-scoped deployed-file contraction stays owned by install/manifest_reconcile.py.",
        check_target_file_contraction,
    ),
    _rule(
        _GUARD_OUTCOME,
        "Install success/failure outcome routes through install/outcome.py, not adapters.",
        check_outcome,
    ),
    _rule(
        _GUARD_RESOLUTION_REPLACEMENT,
        "Resolution replacement activation stays owned by install/resolution_staging.py.",
        check_resolution_replacement,
    ),
    _rule(
        _GUARD_FROZEN,
        "Frozen install mutation eligibility routes through InstallService before mutation.",
        check_frozen,
    ),
    Rule(
        id=_GUARD_FROZEN_FLAG_READER,
        group="install_deployment",
        guard_ids=(
            _GUARD_FROZEN_FLAG_READER,
            # req-lk-018: both lockfile writers delegate the CI freeze (#6658 review).
            f"{_GUARD_FROZEN_FLAG_READER}-ci-freeze-init-pin",
            f"{_GUARD_FROZEN_FLAG_READER}-ci-freeze-install",
        ),
        description="Only InstallService reads the install frozen flag; phases consume its "
        "disposition; both lockfile writers ask ci_frozen whether CI freezes the lockfile.",
        check=check_frozen_flag_reader,
    ),
    _rule(
        GUARD_MANIFEST_SNAPSHOT,
        "Acquired-manifest metadata and version authority route through their snapshot owners.",
        check_manifest_snapshot,
    ),
    _rule(
        GUARD_MANIFEST_TEXT_READ,
        "Package manifests are read only through the sealed manifest readers.",
        check_manifest_text_read,
    ),
    _rule(
        GUARD_JOURNAL_FS_SAFETY,
        "The unfinished-install journal, marker and store touch disk only through path_security.",
        check_journal_fs_safety,
    ),
    _rule(
        GUARD_PACKAGE_HASH_WRITER,
        "Only source_helpers.record_package_digests writes ctx.package_hashes.",
        check_package_hash_writer,
    ),
    _rule(
        GUARD_SEALED_REGISTRY_PROBE,
        "Only utils/sealed_probe.py looks the seal registry up in sys.modules.",
        check_sealed_registry_probe,
    ),
    _rule(
        GUARD_SEALED_SOURCE_READER,
        "Deploy-path readers read sealed members through utils/sealed_probe.py.",
        check_sealed_source_reader,
    ),
    _rule(
        GUARD_APPROVED_BYTES,
        "Approval-pinned bytes are judged and written from one seal (utils/sealed_files).",
        check_approved_bytes,
    ),
    _rule(
        _GUARD_DRY_RUN_PLAN,
        "Prospective dry-run state and selection stay owned by ProspectiveInstallPlan.",
        check_prospective_dry_run_plan,
    ),
    _rule(
        GUARD_ENTRY_ROUTING,
        "Every package install and its dry-run preview enter one install pipeline.",
        check_install_entry_routing,
    ),
    _rule(
        GUARD_COMMIT_ORDER,
        "Every install check completes before the lockfile and deployed files commit.",
        check_install_commit_order,
    ),
    _rule(
        GUARD_TRANSACTIONAL_PIPELINE,
        "Every install, update and lock runs inside the transaction's rollback wrapper.",
        check_install_transactional_pipeline,
    ),
    _rule(
        GUARD_DEPLOY_WRITE_SEAM,
        "Every integrator file write goes through the seam the install transaction journals.",
        check_deploy_write_seam,
    ),
    _rule(
        GUARD_HARNESS_OVERLAY,
        "One owner keeps personal harness files out of git and holds their receipts.",
        check_harness_overlay_owner,
    ),
    _rule(
        GUARD_DIFF_APPLY_PERSONAL,
        "Only diff_apply reaches the personal-overlay replay proof, which keeps the lock's "
        "one matcher and the receipt's one reader.",
        check_diff_apply_personal,
    ),
    _rule(
        GUARD_OVERLAY_CROSS_READ,
        "One judge decides whether a personal skill a team harness also reads is shared.",
        check_overlay_cross_read_judge,
    ),
    _rule(
        _GUARD_SOURCE_PLAN,
        "Authorized deployable source paths come from install/deployable_source_plan.py.",
        check_source_plan,
    ),
    _rule(
        GUARD_SKILL_DISCOVERY,
        "Where a package's skills are found comes from integration/skill_discovery.py.",
        check_skill_discovery,
    ),
    _rule(
        GUARD_EFFECTIVE_SELECTION,
        "Every package deployment takes its skill and target selection from one owner.",
        check_effective_selection,
    ),
    _rule(
        GUARD_SKILL_PREFLIGHT,
        "The complete selected skill plan is checked before native deployment.",
        check_skill_preflight,
    ),
    _rule(
        GUARD_SKILL_ADOPTION_BASELINE,
        "Receipt-less skill adoption compares with the locked render when the commit changes.",
        check_skill_adoption_baseline,
    ),
    _rule(
        GUARD_TRUSTED_RECEIPT,
        "Skill adoption bails only when every file still holds its receipted bytes.",
        check_skill_adoption_trusted_receipt,
    ),
    _rule(
        GUARD_KEPT_MEMBERS,
        "Cleanup retains every member the install declared but left unwritten.",
        check_cleanup_retains_kept_members,
    ),
    _rule(
        GUARD_SELECTION_MERGE,
        "Every resolver edge reaches the single dependency selection-merge owner.",
        check_selection_merge,
    ),
    _rule(
        _GUARD_PRIMITIVE_CLASSIFICATION,
        "Primitive kind classification is declaration-first and has one owner.",
        check_primitive_classification,
    ),
    _rule(
        _GUARD_REQUEST_DEFAULTS,
        "Install invocation option defaults stay owned by install/request.py.",
        check_request_defaults,
    ),
    _rule(
        _GUARD_INSTALL_SCOPE,
        "Direct MCP installs consume the install command's single scope decision.",
        check_install_scope_selection,
    ),
    _rule(
        _GUARD_BASE_INTEGRATOR,
        "File-level deploy/sync/cleanup stays owned by BaseIntegrator.",
        check_base_integrator,
    ),
    _rule(
        _GUARD_CLEANUP_RELEASE,
        "Stale cleanup releases skill directories that hold only user content.",
        check_cleanup_ownership_release,
    ),
    _rule(
        GUARD_GATE_RETIREMENT,
        "Update and uninstall retire what the gates no longer allow through gate_retirements.",
        check_gate_retirement,
    ),
    _rule(
        GUARD_CODEX_AGENT_LINKS,
        "Codex agent bodies are rewritten by BaseIntegrator.resolve_links before serialization.",
        check_codex_agent_link_resolution,
    ),
    _rule(
        GUARD_CLAUDE_AGENTS_MD_ROUTING,
        "Claude AGENTS.md instruction routing is decided once and consumed by install and compile.",
        check_claude_agents_md_routing,
    ),
    _rule(
        GUARD_AGENT_RENDER_ADOPT,
        "Agent writers render first and adopt only via _check_adopt_or_skip on that text.",
        check_agent_render_then_adopt,
    ),
    _rule(
        GUARD_COMMAND_RENDER_ADOPT,
        "Command adoption compares the rendered command via _check_adopt_or_skip.",
        check_command_render_then_adopt,
    ),
    _rule(
        GUARD_OVERWRITE_EVIDENCE,
        "Managed files are replaced only with a deployment receipt or locked-render evidence.",
        check_overwrite_evidence,
    ),
    _rule(
        GUARD_CONSUMER_MANIFEST_REWRITE,
        "Consumer apm.yml rewrites route through the round-trip YAML pair.",
        check_consumer_manifest_rewrite,
    ),
    _rule(
        GUARD_EXECUTABLE_TRUST,
        "Install and update consume one effective executable-trust owner.",
        check_executable_trust_context,
    ),
    _rule(
        GUARD_LSP_TARGET_CONTRACT,
        "LSP target shape and deployment paths route through LSPIntegrator.",
        check_lsp_target_contract,
    ),
    _rule(
        GUARD_LSP_LIFECYCLE,
        "LSP collection and reconciliation route through install/lsp/integration.py.",
        check_lsp_lifecycle,
    ),
    _rule(
        GUARD_LSP_CAPABILITY_GATE,
        "Declared LSP without a capable target fails before any target write.",
        check_lsp_capability_gate,
    ),
    _rule(
        _GUARD_UNINSTALL_REACHABILITY,
        "Post-uninstall dependency reachability routes through deps/reachability.py.",
        check_uninstall_reachability,
    ),
    _rule(
        GUARD_LOCK_PARENT_PLACEMENT,
        "Legacy lockfile parent placement routes through deps/lock_parent_placement.py.",
        check_lock_parent_placement,
    ),
    _rule(
        _GUARD_AUDIT_REPLAY,
        "CI audit scratch materialization routes through install/audit_replay.py.",
        check_audit_replay,
    ),
    _rule(
        _GUARD_LIFECYCLE_SERIALIZATION,
        "Lifecycle mutators route through install/locking.py.",
        check_lifecycle_serialization,
    ),
    _rule(
        GUARD_LIFECYCLE_LOCK_HOLDER_MARKER,
        "A lifecycle script's environment marks the lock-holding APM command.",
        check_lifecycle_lock_holder_marker,
    ),
    _rule(
        GUARD_LIFECYCLE_SERIALIZATION_CLOSED,
        "Every CLI command is classified once: serialized, delegated, exempt, or pending.",
        check_lifecycle_serialization_closed_world,
    ),
    _rule(
        _GUARD_UNINSTALL_SELECTION,
        "Dependency CLI parsing + uninstall selection route through dependency/selection.py.",
        check_uninstall_selection,
    ),
    _rule(
        _GUARD_SKILLS_ROOT,
        "Skills roots come from TargetProfile.skills_rel_root, not open-coded <root>/skills.",
        check_skills_root_derivation,
    ),
    _rule(
        GUARD_SKILL_LAYOUT,
        "Skill layout routes through resolve_skill_layout; rebuilds recover the recorded layout.",
        check_skill_layout,
    ),
    _rule(
        GUARD_SAME_NAME_PRECEDENCE,
        "Same-name precedence has one authority, install/skill_winners.py PrecedenceIndex.rank.",
        check_same_name_precedence,
    ),
    _rule(
        GUARD_SAME_NAME_CLAIM_SEED,
        "The same-name claims map has one writer that seeds it first-reporter-wins.",
        check_same_name_claim_seed,
    ),
    *EXTRA_RULES,
    *PORTABLE_TRUST_RULES,
)


COLLECTORS: tuple[object, ...] = ()


__all__ = ["COLLECTORS", "RULES"]
