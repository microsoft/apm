"""Thin rule catalog for contract/test architecture checks.

All eight rules -- five owner guards, the executable-contract-authorities
and lifecycle-partition structural rules, and the legacy-shell splice --
are declared together in :mod:`contracts_test_taxonomy` so their relative
order stays exactly as registered. The heavy structural-authority helper
trees live in sibling modules purely so no single check module outgrows the
module size budget; they own no RULES of their own.
"""

from scripts.architecture_linter.checks.contracts_ci_shard_file_lists import (
    RULES as CI_SHARD_FILE_LIST_RULES,
)
from scripts.architecture_linter.checks.contracts_ci_topology import RULES as CI_TOPOLOGY_RULES
from scripts.architecture_linter.checks.contracts_conformance_coverage import (
    RULES as CONFORMANCE_COVERAGE_RULES,
)
from scripts.architecture_linter.checks.contracts_dependency_policy import RULES as POLICY_RULES
from scripts.architecture_linter.checks.contracts_dependency_replacements import (
    RULES as REPLACEMENT_RULES,
)
from scripts.architecture_linter.checks.contracts_edit_seam_writers import (
    RULES as EDIT_SEAM_WRITER_RULES,
)
from scripts.architecture_linter.checks.contracts_governance import RULES as GOVERNANCE_RULES
from scripts.architecture_linter.checks.contracts_journal_kill_points import (
    RULES as JOURNAL_KILL_POINT_RULES,
)
from scripts.architecture_linter.checks.contracts_journey_oracle_owner import (
    RULES as JOURNEY_ORACLE_OWNER_RULES,
)
from scripts.architecture_linter.checks.contracts_kept_note import RULES as KEPT_NOTE_RULES
from scripts.architecture_linter.checks.contracts_lifecycle_script_gate import (
    RULES as LIFECYCLE_SCRIPT_GATE_RULES,
)
from scripts.architecture_linter.checks.contracts_linter_cache import RULES as LINTER_CACHE_RULES
from scripts.architecture_linter.checks.contracts_local_path_anchor import (
    RULES as LOCAL_PATH_ANCHOR_RULES,
)
from scripts.architecture_linter.checks.contracts_lock_commit_backstop import (
    RULES as LOCK_COMMIT_BACKSTOP_RULES,
)
from scripts.architecture_linter.checks.contracts_lockfile_generator import (
    RULES as LOCKFILE_GENERATOR_RULES,
)
from scripts.architecture_linter.checks.contracts_lockfile_regular_read import (
    RULES as LOCKFILE_REGULAR_READ_RULES,
)
from scripts.architecture_linter.checks.contracts_lockfile_write_authority import (
    RULES as LOCKFILE_WRITE_AUTHORITY_RULES,
)
from scripts.architecture_linter.checks.contracts_mutating_command_owner import (
    RULES as MUTATING_COMMAND_OWNER_RULES,
)
from scripts.architecture_linter.checks.contracts_recreated_root_gate import (
    RULES as RECREATED_ROOT_GATE_RULES,
)
from scripts.architecture_linter.checks.contracts_remediation_advice import (
    RULES as REMEDIATION_RULES,
)
from scripts.architecture_linter.checks.contracts_shipped_entrypoint_launch import (
    RULES as SHIPPED_ENTRYPOINT_LAUNCH_RULES,
)
from scripts.architecture_linter.checks.contracts_test_taxonomy import COLLECTORS
from scripts.architecture_linter.checks.contracts_test_taxonomy import RULES as EXISTING_RULES
from scripts.architecture_linter.checks.contracts_update_plan_ref import (
    RULES as UPDATE_PLAN_REF_RULES,
)
from scripts.architecture_linter.checks.contracts_vcs_metadata import RULES as VCS_METADATA_RULES
from scripts.architecture_linter.checks.contracts_yaml_roundtrip_bom import (
    RULES as YAML_ROUNDTRIP_BOM_RULES,
)
from scripts.architecture_linter.checks.install_approve_command import (
    RULES as APPROVE_COMMAND_RULES,
)

RULES = (
    *EXISTING_RULES,
    *POLICY_RULES,
    *GOVERNANCE_RULES,
    *REPLACEMENT_RULES,
    *LOCKFILE_GENERATOR_RULES,
    *LOCKFILE_WRITE_AUTHORITY_RULES,
    *LOCKFILE_REGULAR_READ_RULES,
    *LIFECYCLE_SCRIPT_GATE_RULES,
    *LOCAL_PATH_ANCHOR_RULES,
    *UPDATE_PLAN_REF_RULES,
    *VCS_METADATA_RULES,
    *REMEDIATION_RULES,
    *KEPT_NOTE_RULES,
    *JOURNEY_ORACLE_OWNER_RULES,
    *MUTATING_COMMAND_OWNER_RULES,
    *CONFORMANCE_COVERAGE_RULES,
    *APPROVE_COMMAND_RULES,
    *CI_TOPOLOGY_RULES,
    *LINTER_CACHE_RULES,
    *CI_SHARD_FILE_LIST_RULES,
    *LOCK_COMMIT_BACKSTOP_RULES,
    *SHIPPED_ENTRYPOINT_LAUNCH_RULES,
    *JOURNAL_KILL_POINT_RULES,
    *EDIT_SEAM_WRITER_RULES,
    *YAML_ROUNDTRIP_BOM_RULES,
    *RECREATED_ROOT_GATE_RULES,
)

__all__ = ["COLLECTORS", "RULES"]
