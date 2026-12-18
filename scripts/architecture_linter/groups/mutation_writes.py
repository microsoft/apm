"""Thin rule catalog for mutation/write architecture checks.

Composed from three cohesive check-family modules -- neutral hook contract,
MCP target/scope/launcher, and hook membership/cleanup -- plus their shared
helper module, so no single check module outgrows the module size budget.
"""

from scripts.architecture_linter.checks.audit_discovery import RULES as _AUDIT_RULES
from scripts.architecture_linter.checks.mutation_hook_contract import (
    COLLECTORS as _HOOK_CONTRACT_COLLECTORS,
)
from scripts.architecture_linter.checks.mutation_hook_contract import RULES as _HOOK_CONTRACT_RULES
from scripts.architecture_linter.checks.mutation_hook_membership import (
    COLLECTORS as _HOOK_MEMBERSHIP_COLLECTORS,
)
from scripts.architecture_linter.checks.mutation_hook_membership import (
    RULES as _HOOK_MEMBERSHIP_RULES,
)
from scripts.architecture_linter.checks.mutation_hook_root_rule import (
    COLLECTORS as _HOOK_ROOT_COLLECTORS,
)
from scripts.architecture_linter.checks.mutation_hook_root_rule import RULES as _HOOK_ROOT_RULES
from scripts.architecture_linter.checks.mutation_hook_sidecar_rebuild import (
    COLLECTORS as _SIDECAR_COLLECTORS,
)
from scripts.architecture_linter.checks.mutation_hook_sidecar_rebuild import (
    RULES as _SIDECAR_RULES,
)
from scripts.architecture_linter.checks.mutation_mcp_config_link_policy import (
    COLLECTORS as _MCP_LINK_COLLECTORS,
)
from scripts.architecture_linter.checks.mutation_mcp_config_link_policy import (
    RULES as _MCP_LINK_RULES,
)
from scripts.architecture_linter.checks.mutation_mcp_env_prompt import (
    COLLECTORS as _MCP_ENV_PROMPT_COLLECTORS,
)
from scripts.architecture_linter.checks.mutation_mcp_env_prompt import (
    RULES as _MCP_ENV_PROMPT_RULES,
)
from scripts.architecture_linter.checks.mutation_mcp_json_config_writer import (
    COLLECTORS as _MCP_JSON_COLLECTORS,
)
from scripts.architecture_linter.checks.mutation_mcp_json_config_writer import (
    RULES as _MCP_JSON_RULES,
)
from scripts.architecture_linter.checks.mutation_mcp_remote_transport import (
    COLLECTORS as _MCP_REMOTE_COLLECTORS,
)
from scripts.architecture_linter.checks.mutation_mcp_remote_transport import (
    RULES as _MCP_REMOTE_RULES,
)
from scripts.architecture_linter.checks.mutation_mcp_required_marker import (
    RULES as _MCP_REQUIRED_MARKER_RULES,
)
from scripts.architecture_linter.checks.mutation_mcp_server_table_shape import (
    COLLECTORS as _MCP_TABLE_COLLECTORS,
)
from scripts.architecture_linter.checks.mutation_mcp_server_table_shape import (
    RULES as _MCP_TABLE_RULES,
)
from scripts.architecture_linter.checks.mutation_mcp_target_and_scope import (
    COLLECTORS as _MCP_SCOPE_COLLECTORS,
)
from scripts.architecture_linter.checks.mutation_mcp_target_and_scope import (
    RULES as _MCP_SCOPE_RULES,
)
from scripts.architecture_linter.checks.onboarding import RULES as _ONBOARDING_RULES

RULES = (
    _HOOK_CONTRACT_RULES
    + _MCP_SCOPE_RULES
    + _MCP_REMOTE_RULES
    + _MCP_ENV_PROMPT_RULES
    + _MCP_REQUIRED_MARKER_RULES
    + _MCP_JSON_RULES
    + _MCP_TABLE_RULES
    + _MCP_LINK_RULES
    + _HOOK_MEMBERSHIP_RULES
    + _SIDECAR_RULES
    + _HOOK_ROOT_RULES
    + _ONBOARDING_RULES
    + _AUDIT_RULES
)
COLLECTORS = (
    _HOOK_CONTRACT_COLLECTORS
    + _MCP_SCOPE_COLLECTORS
    + _MCP_REMOTE_COLLECTORS
    + _MCP_ENV_PROMPT_COLLECTORS
    + _MCP_JSON_COLLECTORS
    + _MCP_TABLE_COLLECTORS
    + _MCP_LINK_COLLECTORS
    + _HOOK_MEMBERSHIP_COLLECTORS
    + _SIDECAR_COLLECTORS
    + _HOOK_ROOT_COLLECTORS
)

__all__ = ["COLLECTORS", "RULES"]
