"""Thin rule catalog for install policy-authority/declared-intent checks.

Owns no check-function bodies of its own: every ``check=`` reference below
resolves to a cohesive check-family module (plugin/approval, gitlab/bundle,
deployment/ref, skill/lock). Imported by
:mod:`scripts.architecture_linter.checks.install_deployment_analyzers`, which
appends :data:`EXTRA_RULES` to its ``RULES`` catalog; kept as its own module
purely to keep that catalog well under the module size budget.
"""

from __future__ import annotations

from scripts.architecture_linter.checks.install_policy_attribution import (
    RULE_POLICY_RULE_ORIGIN,
    RULE_POLICY_VIOLATION_ATTRIBUTION,
    check_policy_rule_origin,
    check_policy_violation_attribution,
)
from scripts.architecture_linter.checks.install_policy_deployment_and_ref import (
    RULE_DEPLOYMENT_FRAME,
    RULE_LOCAL_ANCHOR,
    RULE_MCP_REGISTRY_RESOLUTION,
    RULE_QUEUE_DEDUP,
    RULE_REF_RECHECK,
    RULE_REGISTRY_INTENT,
    check_deployment_frame_projection,
    check_local_identity_anchor,
    check_mcp_registry_resolution,
    check_ref_recheck_ownership,
    check_registry_dependency_intent,
    check_resolver_queue_dedup,
)
from scripts.architecture_linter.checks.install_policy_explicit_source import (
    RULE_EXPLICIT_POLICY_SOURCE,
    RULE_USER_POLICY_SOURCE_SCOPE,
    check_explicit_policy_source_owner,
    check_user_policy_source_scope,
)
from scripts.architecture_linter.checks.install_policy_gitlab_and_bundle import (
    RULE_GITLAB_ADAPTER,
    RULE_GITLAB_FACADE,
    RULE_LOCAL_BUNDLE_PREFLIGHT,
    RULE_REMOTE_ORIGIN_OWNER,
    RULE_REMOTE_READ_REUSE,
    RULE_REQUIRE_HASHES,
    RULE_WINNER_SELECTION,
    check_dependency_winner_selection,
    check_gitlab_facade_orchestration,
    check_gitlab_policy_adapter,
    check_local_bundle_preflight,
    check_policy_remote_origin_owner,
    check_remote_read_reuse,
    check_require_hashes_enforcement,
)
from scripts.architecture_linter.checks.install_policy_mcp_pin_roots import (
    RULE_POLICY_MCP_PIN_ROOTS,
    check_policy_mcp_pin_roots,
)
from scripts.architecture_linter.checks.install_policy_mcp_registry_evidence import (
    RULE_POLICY_MCP_REGISTRY_EVIDENCE,
    check_policy_mcp_registry_evidence,
)
from scripts.architecture_linter.checks.install_policy_mcp_transport import (
    RULE_POLICY_MCP_TRANSPORT,
    check_policy_mcp_transport_projection,
)
from scripts.architecture_linter.checks.install_policy_plugin_and_approval import (
    RULE_APPROVAL_OUTCOME,
    RULE_AUDIT_POLICY_DISCOVERY,
    RULE_INCOMPLETE_CHAIN,
    RULE_MANIFEST_INHERITANCE,
    RULE_PLUGIN_BIN,
    RULE_POLICY_DISABLE_SWITCH,
    check_approval_outcome_routing,
    check_audit_policy_discovery,
    check_incomplete_chain_routing,
    check_manifest_inheritance,
    check_plugin_bin_eligibility,
    check_policy_disable_switch_owner,
)
from scripts.architecture_linter.checks.install_policy_shared import GROUP, _semantic_rule
from scripts.architecture_linter.checks.install_policy_skill_and_lock import (
    RULE_CLAUDE_SKILL,
    RULE_GIT_OBJECT_FIELDS,
    RULE_LOCKED_SUBSET,
    RULE_MARKETPLACE_LOCK,
    RULE_SKILL_SUBSET,
    RULE_UPDATE_PLAN_REFS,
    check_cached_claude_skill_metadata,
    check_git_object_field_authority,
    check_locked_skill_subset,
    check_marketplace_mutation_lock,
    check_skill_subset_tokens,
    check_update_plan_ref_annotation,
)
from scripts.architecture_linter.checks.install_policy_violation_subjects import (
    RULE_POLICY_VIOLATION_SUBJECTS,
    check_policy_violation_subjects,
)
from scripts.architecture_linter.checks.install_pre_install_deferral import (
    RULE_PRE_INSTALL_DEFERRAL,
    check_pre_install_deferral,
)
from scripts.architecture_linter.models import Rule

EXTRA_RULES: tuple[Rule, ...] = (
    _semantic_rule(
        RULE_PLUGIN_BIN,
        "Plugin bin deployment eligibility routes through install/exec_gate.py.",
        check_plugin_bin_eligibility,
    ),
    _semantic_rule(
        RULE_APPROVAL_OUTCOME,
        "Approval fallback outcomes use policy/outcome_routing.py, not literals.",
        check_approval_outcome_routing,
    ),
    _semantic_rule(
        RULE_AUDIT_POLICY_DISCOVERY,
        "Audit policy sources use chain-aware discovery, not discover_policy().",
        check_audit_policy_discovery,
    ),
    _semantic_rule(
        RULE_MANIFEST_INHERITANCE,
        "Manifest inheritance merges require_explicit_includes.",
        check_manifest_inheritance,
    ),
    _semantic_rule(
        RULE_INCOMPLETE_CHAIN,
        "Incomplete policy chains route through fail-closed outcome handling.",
        check_incomplete_chain_routing,
    ),
    _semantic_rule(
        RULE_GITLAB_ADAPTER,
        "GitLab policy discovery routes through policy/_gitlab.py.",
        check_gitlab_policy_adapter,
    ),
    _semantic_rule(
        RULE_GITLAB_FACADE,
        "GitLab policy cache and transport remain in policy/_gitlab.py.",
        check_gitlab_facade_orchestration,
    ),
    Rule(
        id=RULE_REMOTE_ORIGIN_OWNER,
        group=GROUP,
        guard_ids=(RULE_REMOTE_ORIGIN_OWNER,),
        description=(
            "Policy discovery reads and parses the git remote through one owner (policy/_remote.py)."
        ),
        check=check_policy_remote_origin_owner,
    ),
    Rule(
        id=RULE_REMOTE_READ_REUSE,
        group=GROUP,
        guard_ids=(RULE_REMOTE_READ_REUSE,),
        description=(
            "Only the verified-state record reuses a remote read, dropped once user code ran."
        ),
        check=check_remote_read_reuse,
    ),
    Rule(
        id=RULE_POLICY_MCP_PIN_ROOTS,
        group=GROUP,
        guard_ids=(RULE_POLICY_MCP_PIN_ROOTS,),
        description=(
            "Every MCP policy entry judges pins on the roots policy/mcp_version_pinning.py"
            "::root_mcp_policy_inputs decides."
        ),
        check=check_policy_mcp_pin_roots,
    ),
    Rule(
        id=RULE_POLICY_MCP_REGISTRY_EVIDENCE,
        group=GROUP,
        guard_ids=(RULE_POLICY_MCP_REGISTRY_EVIDENCE,),
        description=(
            "Every MCP registry record, --frozen comparison and mcp.registry.allow judgement"
            " goes through policy/mcp_registry_allow.py."
        ),
        check=check_policy_mcp_registry_evidence,
    ),
    Rule(
        id=RULE_POLICY_MCP_TRANSPORT,
        group=GROUP,
        guard_ids=(RULE_POLICY_MCP_TRANSPORT,),
        description=(
            "Policy mcp.transport.allow judges canonical effective transports from the owner."
        ),
        check=check_policy_mcp_transport_projection,
    ),
    Rule(
        id=RULE_POLICY_VIOLATION_SUBJECTS,
        group=GROUP,
        guard_ids=(RULE_POLICY_VIOLATION_SUBJECTS,),
        description=(
            "Install policy violations name their subject via policy/install_preflight.py"
            "::emit_check_violations."
        ),
        check=check_policy_violation_subjects,
    ),
    Rule(
        id=RULE_PRE_INSTALL_DEFERRAL,
        group=GROUP,
        guard_ids=(RULE_PRE_INSTALL_DEFERRAL,),
        description=(
            "pre-install fires through core/lifecycle_scripts.py's deferral owner "
            "(update consent, install root checks)."
        ),
        check=check_pre_install_deferral,
    ),
    Rule(
        id=RULE_POLICY_VIOLATION_ATTRIBUTION,
        group=GROUP,
        guard_ids=(RULE_POLICY_VIOLATION_ATTRIBUTION,),
        description=("audit --ci policy_attribution rows are built only by policy/attribution.py."),
        check=check_policy_violation_attribution,
    ),
    Rule(
        id=RULE_POLICY_RULE_ORIGIN,
        group=GROUP,
        guard_ids=(RULE_POLICY_RULE_ORIGIN,),
        description=(
            "The policy layer a rule owes its action to is written and cached only by "
            "policy/attribution.py."
        ),
        check=check_policy_rule_origin,
    ),
    Rule(
        id=RULE_POLICY_DISABLE_SWITCH,
        group=GROUP,
        guard_ids=(RULE_POLICY_DISABLE_SWITCH,),
        description=(
            "APM_POLICY_DISABLE is read only by policy/discovery.py::policy_disabled_by_env."
        ),
        check=check_policy_disable_switch_owner,
    ),
    Rule(
        id=RULE_EXPLICIT_POLICY_SOURCE,
        group=GROUP,
        guard_ids=(RULE_EXPLICIT_POLICY_SOURCE,),
        description=(
            "Explicit --policy sources compose with discovery only through "
            "policy/explicit_source.py."
        ),
        check=check_explicit_policy_source_owner,
    ),
    Rule(
        id=RULE_USER_POLICY_SOURCE_SCOPE,
        group=GROUP,
        guard_ids=(RULE_USER_POLICY_SOURCE_SCOPE,),
        description=(
            "User-scope commands read the policy-source key, and discovery picks a "
            "scope's source, only through policy/selected_source.py."
        ),
        check=check_user_policy_source_scope,
    ),
    _semantic_rule(
        RULE_LOCAL_BUNDLE_PREFLIGHT,
        "Local bundle installs route policy through install_preflight.py.",
        check_local_bundle_preflight,
    ),
    _semantic_rule(
        RULE_REQUIRE_HASHES,
        "require_hashes enforcement routes through install/integrity.py.",
        check_require_hashes_enforcement,
    ),
    _semantic_rule(
        RULE_WINNER_SELECTION,
        "Dependency ref winner selection shares _select_dependency_winners.",
        check_dependency_winner_selection,
    ),
    _semantic_rule(
        RULE_SKILL_SUBSET,
        "Skill subset filter tokens come from models/dependency/subsets.py.",
        check_skill_subset_tokens,
    ),
    _semantic_rule(
        RULE_DEPLOYMENT_FRAME,
        "Dependency deployment-frame mapping belongs to UnifiedLinkResolver.",
        check_deployment_frame_projection,
    ),
    _semantic_rule(
        RULE_REF_RECHECK,
        "Existing-path ref rechecks use drift.py::should_force_ref_recheck.",
        check_ref_recheck_ownership,
    ),
    _semantic_rule(
        RULE_QUEUE_DEDUP,
        "Resolver queue dedup preserves ref constraints.",
        check_resolver_queue_dedup,
    ),
    _semantic_rule(
        RULE_LOCAL_ANCHOR,
        "Local identity uses its anchor and persists declaring-parent provenance.",
        check_local_identity_anchor,
    ),
    Rule(
        id=RULE_MCP_REGISTRY_RESOLUTION,
        group=GROUP,
        guard_ids=(RULE_MCP_REGISTRY_RESOLUTION,),
        description="MCP registry URL precedence routes through registry/client.py.",
        check=check_mcp_registry_resolution,
    ),
    _semantic_rule(
        RULE_REGISTRY_INTENT,
        "Resolved registry URLs and registry-sourced dependency intent survive.",
        check_registry_dependency_intent,
    ),
    _semantic_rule(
        RULE_CLAUDE_SKILL,
        "Cached/frozen Claude Skill lock metadata routes through validation.py.",
        check_cached_claude_skill_metadata,
    ),
    _semantic_rule(
        RULE_LOCKED_SUBSET,
        "LockedDependency.to_dependency_ref reconstructs locked skill_subset.",
        check_locked_skill_subset,
    ),
    _semantic_rule(
        RULE_UPDATE_PLAN_REFS,
        "Cached update planning resolves refs through the downloader owner.",
        check_update_plan_ref_annotation,
    ),
    _semantic_rule(
        RULE_GIT_OBJECT_FIELDS,
        "Object-form Git dependency fields come from the product parser.",
        check_git_object_field_authority,
    ),
    _semantic_rule(
        RULE_MARKETPLACE_LOCK,
        "Marketplace mutations lock the full load-modify-save transaction.",
        check_marketplace_mutation_lock,
    ),
)


__all__ = ["EXTRA_RULES"]
