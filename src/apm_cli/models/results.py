"""Typed result containers for APM operations."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from apm_cli.core.target_detection import EffectiveTargetDecision


class InstallDisposition(str, Enum):
    """Canonical completion state for an install attempt."""

    SUCCESS = "success"
    PARTIAL_SUCCESS = "partial-success"
    VALIDATION_FAILED = "validation-failed"
    CANCELLED = "cancelled"
    DRY_RUN = "dry-run"
    FAILED = "failed"


@dataclass
class InstallResult:
    """Result of an APM install operation."""

    installed_count: int = 0
    prompts_integrated: int = 0
    agents_integrated: int = 0
    diagnostics: object = None  # DiagnosticCollector or None
    package_types: dict[str, str] = field(default_factory=dict)  # dep_key -> type string
    disposition: InstallDisposition = InstallDisposition.SUCCESS
    exit_code: int = 0
    committed: bool = False
    error: BaseException | None = field(default=None, repr=False)
    target_decision: EffectiveTargetDecision | None = None
    exec_allow_map: dict[str, dict[str, bool]] | None = None
    exec_allow_resolved: bool = False
    # None is unavailable graph evidence; an empty set is a resolved empty graph.
    active_package_keys: frozenset[str] | None = None
    # Dependencies whose Claude servers Claude loads from the native plugin.
    claude_native_keys: frozenset[str] = frozenset()
    # The commit gate already enforced org policy on the merged MCP set.
    mcp_policy_enforced: bool = False
    # Unedited files an APM before 0.37 rendered, adopted as committed (#4398).
    legacy_adopted: int = 0
    # --dry-run: the pipeline's plan (install/dry_run_plan.PipelinePreview).
    preview: object = None
    # post-install firing deferred to the caller (InstallRequest.post_install_after_services).
    post_install: Callable[[], object] | None = field(default=None, repr=False, compare=False)
    # A frozen install's held personal actions, run by the caller once its verdict holds.
    verdict_accepted: Callable[[], object] | None = field(default=None, repr=False, compare=False)
    # Packages a selected target receives, files changed or not (#2796, #7512).
    deploy_eligible_count: int = 0
    # Packages declaring MCP/LSP servers the services stage has not yet reported (#7559).
    service_pending_count: int = 0
    # The one line naming the rule that failed the run, when no diagnostic names it (#7570).
    refusal_reason: str | None = None


@dataclass
class PrimitiveCounts:
    """Counts of primitives in a package."""

    prompts: int = 0
    agents: int = 0
    instructions: int = 0
    skills: int = 0
    hooks: int = 0
    commands: int = 0
