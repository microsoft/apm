"""Thin rule catalog for registry/delegation architecture checks.

Composed from cohesive check modules -- owner-registry-guarded checks
(including the output guards and the scope manifest owner), the CLI startup
import budget owner, and guard-less semantic checks -- plus their shared
helper module, so no check module outgrows the module size budget.
"""

from scripts.architecture_linter.checks.contracts_mcp_removal_ownership import (
    RULES as _MCP_REMOVAL_RULES,
)
from scripts.architecture_linter.checks.registry_body_description import (
    RULES as _BODY_DESCRIPTION_RULES,
)
from scripts.architecture_linter.checks.registry_cli_startup import (
    COLLECTORS as _CLI_STARTUP_COLLECTORS,
)
from scripts.architecture_linter.checks.registry_cli_startup import RULES as _CLI_STARTUP_RULES
from scripts.architecture_linter.checks.registry_console_streams import (
    RULES as _CONSOLE_STREAM_RULES,
)
from scripts.architecture_linter.checks.registry_harness_literals import (
    RULES as _HARNESS_LITERAL_RULES,
)
from scripts.architecture_linter.checks.registry_init_discovery_profiles import (
    RULES as _INIT_DISCOVERY_PROFILE_RULES,
)
from scripts.architecture_linter.checks.registry_intentional_stdout import (
    RULES as _INTENTIONAL_STDOUT_RULES,
)
from scripts.architecture_linter.checks.registry_interactive_questions import (
    RULES as _INTERACTIVE_QUESTION_RULES,
)
from scripts.architecture_linter.checks.registry_json_error_messages import (
    RULES as _JSON_ERROR_MESSAGE_RULES,
)
from scripts.architecture_linter.checks.registry_lens_observation import (
    RULES as _LENS_OBSERVATION_RULES,
)
from scripts.architecture_linter.checks.registry_mcp_effective_registries import (
    RULES as _MCP_EFFECTIVE_REGISTRIES_RULES,
)
from scripts.architecture_linter.checks.registry_module_ownership import (
    RULES as _MODULE_OWNERSHIP_RULES,
)
from scripts.architecture_linter.checks.registry_output_guards import (
    COLLECTORS as _OUTPUT_COLLECTORS,
)
from scripts.architecture_linter.checks.registry_output_guards import RULES as _OUTPUT_RULES
from scripts.architecture_linter.checks.registry_owner_guards import (
    COLLECTORS as _OWNER_COLLECTORS,
)
from scripts.architecture_linter.checks.registry_owner_guards import RULES as _OWNER_RULES
from scripts.architecture_linter.checks.registry_personal_state import (
    RULES as _PERSONAL_STATE_RULES,
)
from scripts.architecture_linter.checks.registry_runtime_setup_runnable import (
    RULES as _RUNTIME_SETUP_RUNNABLE_RULES,
)
from scripts.architecture_linter.checks.registry_scope_manifest import (
    COLLECTORS as _SCOPE_MANIFEST_COLLECTORS,
)
from scripts.architecture_linter.checks.registry_scope_manifest import (
    RULES as _SCOPE_MANIFEST_RULES,
)
from scripts.architecture_linter.checks.registry_semantic_rules import (
    COLLECTORS as _SEMANTIC_COLLECTORS,
)
from scripts.architecture_linter.checks.registry_semantic_rules import RULES as _SEMANTIC_RULES
from scripts.architecture_linter.checks.registry_termination_request import (
    RULES as _TERMINATION_REQUEST_RULES,
)

RULES = (
    _OWNER_RULES
    + _CLI_STARTUP_RULES
    + _OUTPUT_RULES
    + _SCOPE_MANIFEST_RULES
    + _SEMANTIC_RULES
    + _MCP_REMOVAL_RULES
    + _MODULE_OWNERSHIP_RULES
    + _CONSOLE_STREAM_RULES
    + _BODY_DESCRIPTION_RULES
    + _INTERACTIVE_QUESTION_RULES
    + _INTENTIONAL_STDOUT_RULES
    + _JSON_ERROR_MESSAGE_RULES
    + _HARNESS_LITERAL_RULES
    + _LENS_OBSERVATION_RULES
    + _MCP_EFFECTIVE_REGISTRIES_RULES
    + _PERSONAL_STATE_RULES
    + _TERMINATION_REQUEST_RULES
    + _RUNTIME_SETUP_RUNNABLE_RULES
    + _INIT_DISCOVERY_PROFILE_RULES
)
COLLECTORS = (
    _OWNER_COLLECTORS
    + _CLI_STARTUP_COLLECTORS
    + _OUTPUT_COLLECTORS
    + _SCOPE_MANIFEST_COLLECTORS
    + _SEMANTIC_COLLECTORS
)

__all__ = ["COLLECTORS", "RULES"]
