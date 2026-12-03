"""APM package integration utilities.

Public names resolve lazily (PEP 562) so that importing one submodule, for
example ``apm_cli.integration.targets``, does not load every integrator.
Read-only commands such as ``apm list`` depend on that import diet.
To export a new name, add one ``name: submodule`` row to ``_LAZY_EXPORTS``.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

_LAZY_EXPORTS: dict[str, str] = {
    "AgentIntegrator": "agent_integrator",
    "BaseIntegrator": "base_integrator",
    "IntegrationResult": "base_integrator",
    "check_primitive_coverage": "coverage",
    "PrimitiveDispatch": "dispatch",
    "get_dispatch_table": "dispatch",
    "HookIntegrator": "hook_integrator",
    "InstructionIntegrator": "instruction_integrator",
    "LSPIntegrator": "lsp_integrator",
    "CurrentMcpConfigView": "mcp_config_view",
    "McpConfigDiff": "mcp_config_view",
    "McpSourceProblem": "mcp_config_view",
    "MCPIntegrator": "mcp_integrator",
    "PromptIntegrator": "prompt_integrator",
    "SkillIntegrator": "skill_integrator",
    "copy_skill_to_target": "skill_integrator",
    "get_effective_type": "skill_integrator",
    "normalize_skill_name": "skill_integrator",
    "should_compile_instructions": "skill_integrator",
    "should_install_skill": "skill_integrator",
    "to_hyphen_case": "skill_integrator",
    "validate_skill_name": "skill_integrator",
    "SkillTransformer": "skill_transformer",
    "KNOWN_TARGETS": "targets",
    "PrimitiveMapping": "targets",
    "TargetProfile": "targets",
    "active_targets": "targets",
    "get_integration_prefixes": "targets",
}

__all__ = [
    "KNOWN_TARGETS",
    "AgentIntegrator",
    "BaseIntegrator",
    "CurrentMcpConfigView",
    "HookIntegrator",
    "InstructionIntegrator",
    "IntegrationResult",
    "LSPIntegrator",
    "MCPIntegrator",
    "McpConfigDiff",
    "McpSourceProblem",
    "PrimitiveDispatch",
    "PrimitiveMapping",
    "PromptIntegrator",
    "SkillIntegrator",
    "SkillTransformer",
    "TargetProfile",
    "active_targets",
    "check_primitive_coverage",
    "copy_skill_to_target",
    "get_dispatch_table",
    "get_effective_type",
    "get_integration_prefixes",
    "normalize_skill_name",
    "should_compile_instructions",
    "should_install_skill",
    "to_hyphen_case",
    "validate_skill_name",
]


def __getattr__(name: str) -> Any:
    module_name = _LAZY_EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(importlib.import_module(f"{__name__}.{module_name}"), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_EXPORTS))


if TYPE_CHECKING:
    from .agent_integrator import AgentIntegrator
    from .base_integrator import BaseIntegrator, IntegrationResult
    from .coverage import check_primitive_coverage
    from .dispatch import PrimitiveDispatch, get_dispatch_table
    from .hook_integrator import HookIntegrator
    from .instruction_integrator import InstructionIntegrator
    from .lsp_integrator import LSPIntegrator
    from .mcp_config_view import CurrentMcpConfigView, McpConfigDiff, McpSourceProblem
    from .mcp_integrator import MCPIntegrator
    from .prompt_integrator import PromptIntegrator
    from .skill_integrator import (
        SkillIntegrator,
        copy_skill_to_target,
        get_effective_type,
        normalize_skill_name,
        should_compile_instructions,
        should_install_skill,
        to_hyphen_case,
        validate_skill_name,
    )
    from .skill_transformer import SkillTransformer
    from .targets import (
        KNOWN_TARGETS,
        PrimitiveMapping,
        TargetProfile,
        active_targets,
        get_integration_prefixes,
    )
