"""Target detection for auto-selecting compilation and integration targets.

This module implements the auto-detection pattern for determining which agent
targets (Copilot, Claude, Cursor, OpenCode, Codex, Gemini, Antigravity, Kiro) should be used
based on existing project structure and configuration.

Detection priority (highest to lowest):
1. Explicit --target flag (always wins)
2. apm.yml target setting (top-level field)
3. Auto-detect from existing folders:
   - .github/ only -> copilot (internal: "vscode")
   - .claude/ only -> claude
   - .cursor/ only -> cursor
   - .opencode/ only -> opencode
   - .codex/ only -> codex
   - .gemini/ only -> gemini
   - Multiple target folders -> all
   - None exist -> minimal (AGENTS.md only, no folder integration)

"copilot" is the user-facing target name. The "agents" alias was removed from
the CLI in v1.0.0 (#6296); a manifest's singular ``target:`` still admits it.
"vscode" is a deprecated alias of "copilot" (#3866); the internal compile
family for Copilot is still spelled "vscode".
"""

from collections.abc import Callable, Iterable, Iterator, Mapping
from functools import cached_property
from pathlib import Path
from typing import Literal, Union

import click

from apm_cli.core.target_catalog import (
    AUTO_DETECT_ORDER,
    SIGNAL_SCAN_ORDER,
    TARGET_CAPABILITIES,
    TARGET_DISPLAY_ORDER,
    TargetCapability,
    accepted_target_values,
    canonical_target_token,
    deprecated_target_alias_message,
    dir_matches_detection,
    expand_all,
    first_deprecated_target_alias,
    get_target_capability,
    is_vendor_target_id,
    normalize_target_name,
    removed_flag_target_alias,
    removed_flag_target_alias_message,
    target_error_values,
)

# Target values (internal canonical form). The catalog validates them at its
# boundary (``parse_target_field`` / ``TargetParamType``); this alias is advisory.
TargetType = str

# Compiler families used inside a multi-target frozenset. Narrower than
# TargetType because the families are produced by _resolve_compile_target()
# (in the compile CLI) from CLI-validated target names.
#
# Family semantics:
#   "agents"  -> AGENTS.md is generated (any of copilot/vscode/agents/cursor/
#                opencode/codex was requested)
#   "vscode"  -> .github/copilot-instructions.md is generated (only when
#                copilot/vscode/agents was specifically requested -- NOT for
#                cursor/opencode/codex which use their own native config files)
#   "claude"  -> CLAUDE.md is generated
#   "gemini"  -> GEMINI.md is generated
CompileFamily = Literal["agents", "vscode", "claude", "gemini"]

# Compile target: either a single TargetType string or a frozenset of compiler
# families ({"agents", "claude", "gemini"}) for multi-target lists.
CompileTargetType = Union[TargetType, frozenset[CompileFamily]]  # noqa: UP007

# Detection reason returned by detect_target() when no integration folder is
# present. Exported as a constant so consumers can compare with equality
# instead of substring matching.
REASON_NO_TARGET_FOLDER = "no target folder found"

# User-facing target values (includes aliases accepted by CLI).
UserTargetType = str


def _declared_target(value: str | None) -> TargetType | None:
    """Resolve an explicit or configured target through the target catalog.

    Copilot spellings and MCP-only targets route to the internal ``vscode``
    value; every other catalog target keeps its canonical name, so targets
    without root-context output (skills-only and experimental targets) are
    honored instead of falling back to auto-detection (#3842).
    """
    if not value:
        return None
    if value == "all":
        return "all"
    try:
        capability = get_target_capability(value)
    except KeyError:
        return None
    if capability.compile_family == "vscode" or capability.mcp_only:
        return "vscode"
    return capability.name  # type: ignore[return-value]


def detect_target(
    project_root: Path,
    explicit_target: str | None = None,
    config_target: str | None = None,
) -> tuple[TargetType, str]:
    """Detect the appropriate target for compilation and integration.

    Args:
        project_root: Root directory of the project
        explicit_target: Explicitly provided --target flag value
        config_target: Target from apm.yml top-level 'target' field

    Returns:
        Tuple of (target, reason) where:
        - target: The detected target type
        - reason: Human-readable explanation for the choice
    """
    # Priority 1: Explicit --target flag
    declared = _declared_target(explicit_target)
    if declared is not None:
        return declared, "explicit --target flag"

    # Priority 2: apm.yml target setting
    declared = _declared_target(config_target)
    if declared is not None:
        return declared, "apm.yml target"

    # Priority 3: Auto-detect from existing folders
    detected = [
        (capability, f"{path}/")
        for capability, (check, path) in _auto_detect_roots()
        if (project_root / path).exists()
        and (check == "exists" or dir_matches_detection(project_root / path, capability.detection))
    ]
    if len(detected) >= 2:
        return "all", f"detected {' and '.join(folder for _, folder in detected)} folders"
    if detected:
        capability, folder = detected[0]
        return _compile_value(capability), f"detected {folder} folder"
    return "minimal", REASON_NO_TARGET_FOLDER


def _compile_value(capability: TargetCapability) -> str:
    """Internal target value of *capability*: Copilot's compile family is ``vscode``."""
    return "vscode" if capability.compile_family == "vscode" else capability.name


def _auto_detect_roots() -> list[tuple[TargetCapability, tuple[str, str]]]:
    """Detection roots in their user-visible order (catalog data)."""
    capabilities = (TARGET_CAPABILITIES[name] for name in AUTO_DETECT_ORDER)
    return [(cap, cap.detection.detect_root) for cap in capabilities if cap.detection.detect_root]


# Every target with root-context output reads AGENTS.md (GEMINI.md and
# CLAUDE.md import it), plus the "all" and "minimal" pseudo-targets.
_AGENTS_MD_TARGETS = frozenset(
    {
        _compile_value(capability)
        for capability in TARGET_CAPABILITIES.values()
        if capability.compile_family is not None and not capability.mcp_only
    }
    | {"all", "minimal"}
)


def should_compile_agents_md(target: CompileTargetType) -> bool:
    """Check if AGENTS.md should be compiled.

    AGENTS.md is generated for vscode, cursor, opencode, codex, gemini,
    claude, windsurf, kiro, antigravity, grok-build, hermes, all, and minimal
    targets. Gemini and Claude need it because GEMINI.md and CLAUDE.md import
    AGENTS.md.

    Args:
        target: The detected or configured target. May be a string or a
            frozenset of compiler families for multi-target lists.

    Returns:
        bool: True if AGENTS.md should be generated
    """
    if isinstance(target, frozenset):
        return bool(target & {"agents", "gemini", "claude"})
    return target in _AGENTS_MD_TARGETS


def target_without_compile_output(target: CompileTargetType | None) -> TargetCapability | None:
    """Return the catalog capability when *target* has no root-context output.

    Derived from ``TargetCapability.compile_family``: targets without a compile
    family (skills-only and experimental targets) make ``apm compile`` a
    successful no-op, so new catalog targets inherit the behavior.
    """
    if not isinstance(target, str):
        return None
    try:
        capability = get_target_capability(target)
    except KeyError:
        return None
    return capability if capability.compile_family is None else None


def should_compile_claude_md(target: CompileTargetType) -> bool:
    """Check if CLAUDE.md should be compiled.

    Args:
        target: The detected or configured target. May be a string or a
            frozenset of compiler families for multi-target lists.

    Returns:
        bool: True if CLAUDE.md should be generated
    """
    if isinstance(target, frozenset):
        return "claude" in target
    return target in ("claude", "all")


def should_compile_gemini_md(target: CompileTargetType) -> bool:
    """Check if GEMINI.md should be compiled.

    Args:
        target: The detected or configured target. May be a string or a
            frozenset of compiler families for multi-target lists.

    Returns:
        bool: True if GEMINI.md should be generated
    """
    if isinstance(target, frozenset):
        return "gemini" in target
    return target in ("gemini", "all")


def should_compile_copilot_instructions_md(target: CompileTargetType) -> bool:
    """Check if .github/copilot-instructions.md should be compiled.

    Only the Copilot-native targets (copilot/vscode/agents alias) and "all"
    trigger generation.  cursor, opencode, and codex use their own native
    configuration files and must NOT receive copilot-instructions.md, even
    when combined in a multi-target list.

    Args:
        target: The detected or configured target. May be a string or a
            frozenset of compiler families for multi-target lists.

    Returns:
        bool: True if Copilot root instructions should be generated
    """
    if isinstance(target, frozenset):
        # "vscode" family is added to the frozenset by _resolve_compile_target()
        # ONLY when copilot/vscode/agents was in the original list. Checking
        # "agents" would over-fire because cursor/opencode/codex also map to
        # the "agents" family for AGENTS.md generation.
        return "vscode" in target
    return target in ("vscode", "all")


def get_dedup_rules_dir(target: CompileTargetType) -> tuple[str, str] | None:
    """Get the deployed-instruction directory and target key for dedup.

    Args:
        target: The detected or configured target. May be a string or a
            frozenset of compiler families for multi-target lists.

    Returns:
        tuple[str, str] | None: Relative path (e.g., '.agents/rules' or
        '.github/instructions') and canonical target key for expected filename
        mapping, or None when the target does not support instruction
        deduplication.
    """
    if isinstance(target, frozenset):
        # Conservative policy: only dedup when the target set is exactly
        # {"vscode"} (Copilot alone). Any additional family -- including
        # "agents" -- means at least one consumer that does not read
        # .github/instructions/ may be present, so we keep instructions
        # in AGENTS.md to be safe.
        if target == frozenset({"vscode"}):
            return ".github/instructions", "copilot"
        return None
    if isinstance(target, str):
        target = TARGET_ALIASES.get(target, target)
    if target in ("vscode", "copilot", "agents"):
        # "vscode" is the internal Copilot compile family.
        return ".github/instructions", "copilot"
    if target == "antigravity":
        return ".agents/rules", "antigravity"
    return None


def can_dedup_agents_md_instructions(target: CompileTargetType) -> bool:
    """Check if instruction dedup is safe for AGENTS.md.

    Returns True only when the target that reads AGENTS.md also reads its
    respective deployed rules directory (``.github/instructions/`` for Copilot
    or ``.agents/rules/`` for Antigravity) -- meaning instructions can safely
    be omitted from AGENTS.md without losing context for any consumer.

    Today Copilot (vscode) and Antigravity support this native rules reading.
    Codex, OpenCode, Windsurf, Gemini, and Kiro rely on AGENTS.md as
    their sole instruction source and must always receive instruction content
    (issue #1678).

    Args:
        target: The detected or configured target.  May be a string or a
            frozenset of compiler families for multi-target lists.

    Returns:
        bool: True if instructions can be omitted from AGENTS.md.
    """
    return get_dedup_rules_dir(target) is not None


def get_target_description(target: UserTargetType) -> str:
    """Get a human-readable description of what will be generated for a target.

    Accepts both internal target types and user-facing aliases.

    Args:
        target: The target type (internal or user-facing alias)

    Returns:
        str: Description of output files
    """
    if target == "all":
        roots = " + ".join(f"{path}/" for _, (_, path) in _auto_detect_roots())
        return (
            "AGENTS.md + CLAUDE.md + GEMINI.md + .github/copilot-instructions.md + "
            f"{roots} + .agents/"
        )
    if target == "minimal":
        return "AGENTS.md only (create .github/, .claude/, or .gemini/ for full integration)"
    name = "copilot" if target == "vscode" else target
    try:
        detection = get_target_capability(name).detection
    except KeyError:
        detection = None
    return detection.outputs_summary if detection is not None else "unknown target"


# ---------------------------------------------------------------------------
# Multi-target helpers (used by active_targets() in the integration layer)
# ---------------------------------------------------------------------------

#: The complete set of real (non-pseudo) canonical targets.
#: "minimal" is intentionally excluded -- it is a fallback pseudo-target.
ALL_CANONICAL_TARGETS = frozenset(expand_all("install"))

#: Targets that the parser must accept but that are gated at runtime by
#: ``is_enabled()`` in ``core/experimental.py`` and ``_flag_gated()`` in
#: ``integration/targets.py``.  They are NOT included in the
#: ``parse_target_arg("all")`` expansion -- explicit opt-in only.
EXPERIMENTAL_TARGETS: frozenset[str] = frozenset(
    capability.name
    for capability in TARGET_CAPABILITIES.values()
    if capability.experimental_flag is not None
)

#: Stable targets excluded from "all" expansion (cross-client deploy
#: locations). Unlike EXPERIMENTAL_TARGETS, these are GA -- they just do
#: not represent a single client tool.  Antigravity is explicit-only
#: because its workspace config lives under the SHARED ``.agents/`` root,
#: so there is no Antigravity-unique signal to auto-detect on.
EXPLICIT_ONLY_TARGETS: frozenset[str] = frozenset(
    capability.name for capability in TARGET_CAPABILITIES.values() if capability.explicit_only
)

#: MCP-only pseudo-targets that have a client adapter but no
#: ``KNOWN_TARGETS`` entry (they map to a canonical target for primitive
#: deployment via ``RUNTIME_TO_CANONICAL_TARGET``).  They must be accepted
#: by ``--target`` so the CLI validates them, but they are excluded from
#: ``"all"`` expansion and do not participate in target-profile machinery.
MCP_ONLY_TARGETS: frozenset[str] = frozenset(
    capability.name for capability in TARGET_CAPABILITIES.values() if capability.mcp_only
)

#: Alias mapping: user-facing name -> canonical internal name.
TARGET_ALIASES: dict[str, str] = {
    value: (
        capability.compile_family
        if capability.compile_family in capability.aliases
        else capability.name
    )
    for capability in TARGET_CAPABILITIES.values()
    for value in (capability.name, *capability.aliases)
    if capability.aliases
    and (value != capability.name or capability.compile_family in capability.aliases)
}


def normalize_target_list(
    value: str | list[str] | None,
) -> list[str] | None:
    """Normalize a user-provided target value to a list of canonical names.

    Handles:
    - ``None`` -> ``None`` (auto-detect)
    - ``"claude"`` -> ``["claude"]``
    - ``"agents"`` -> ``["copilot"]``  (alias resolution)
    - ``"all"`` -> every stable target in ``expand_all("install")``
    - ``["claude", "copilot"]`` -> ``["claude", "copilot"]``
    - Deduplicates while preserving first-seen order.

    Args:
        value: A single target string, a list of target strings, or ``None``.

    Returns:
        A deduplicated list of canonical target names, or ``None`` if the
        input was ``None`` (meaning "auto-detect").
    """
    if value is None:
        return None

    raw: list[str] = [value] if isinstance(value, str) else list(value)

    # "all" anywhere in the input means "every target" -- expand to the
    # full sorted list of canonical targets.
    if "all" in raw:
        return list(expand_all("install"))

    seen: set[str] = set()
    result: list[str] = []
    for item in raw:
        capability = get_target_capability(item)
        canonical = (
            capability.compile_family
            if capability.compile_family in capability.aliases
            else normalize_target_name(item)
        )
        if canonical not in seen:
            seen.add(canonical)
            result.append(canonical)
    return result


# ---------------------------------------------------------------------------
# Click parameter type for --target (comma-separated multi-target support)
# ---------------------------------------------------------------------------

#: All values accepted by the ``--target`` CLI option.
#: Derived from canonical targets, alias keys, and the ``"all"`` keyword.
VALID_TARGET_VALUES: frozenset[str] = accepted_target_values()

#: Stable user-facing projection of every value accepted by ``--target``.
TARGET_VALUES_HELP = ", ".join(sorted(accepted_target_values()))


class UnknownTargetValueError(ValueError):
    """A target value holds a token outside the accepted vocabulary.

    ``token`` is that one token, so a multi-target error names it rather
    than the whole list (RA-040).
    """

    def __init__(self, token: str, message: str) -> None:
        super().__init__(message)
        self.token = token


def parse_target_field(
    value: str | list[str] | None,
    *,
    source_path: Path | None = None,
) -> str | list[str] | None:
    """Parse, validate, and normalize a target value from any entry point.

    Single source of truth for the ``target`` field, shared by the
    ``--target`` CLI flag (via :class:`TargetParamType`) and ``apm.yml``'s
    top-level ``target:`` (via :func:`APMPackage.from_apm_yml`).  The
    output may differ from the input in case (lowercased), order
    (preserved but deduplicated), and shape (single-element multi-token
    inputs collapse to ``str``).  Aliases are resolved for multi-token
    input only; see the *Returns* section below for the exact rules.

    Accepted input shapes:

    * ``None`` -> ``None`` (auto-detect at consumption time -- this is the
      "field absent" path; an apm.yml without ``target:`` lands here).
    * Single token (``"claude"``) -> the same lowercased token as ``str``.
      Aliases are NOT resolved for solo input -- ``"agents"`` (still admitted
      under a manifest's ``target:``; refused on the CLI) returns ``"agents"``; downstream
      consumers handle the alias set explicitly. The deprecated ``vscode``
      alias is the exception: it always resolves to ``copilot``.
    * CSV string (``"claude,copilot"``) -> deduplicated ``List[str]`` with
      aliases resolved to canonical names. Collapses to a bare ``str`` if
      after dedup only one canonical token remains.
    * List input (``["claude", "copilot"]``) goes through the same path as
      the CSV form -- single-element lists collapse to ``str``.
    * Literal ``"all"`` -> ``"all"`` (exclusive; cannot be combined).

    Args:
        value: The raw value -- ``str``, ``List[str]``, or ``None``.
        source_path: Optional path to the apm.yml that produced ``value``.
            When supplied, ValueError messages name the file so users can
            jump to it directly.

    Returns:
        ``None`` for unset, a ``str`` for a single token (or ``"all"``),
        or a deduplicated ``List[str]`` for multi-target input.

    Raises:
        ValueError: When the value is an empty / whitespace-only / commas-only
            string, an empty list, a non-string non-list type, contains a
            token that is not in :data:`VALID_TARGET_VALUES`, or mixes
            ``"all"`` with other targets.  An empty *string* is treated as
            user error (the "field absent" path is ``None``, supplied by
            the YAML loader for a missing key).
    """
    if value is None:
        return None

    # ---- collect raw tokens ----
    if isinstance(value, str):
        # Empty / whitespace-only / comma-only strings are user error -- a
        # missing field comes through as ``None`` from the YAML loader, so
        # an empty *string* means the user typed something invalid.
        raw_parts = [v.strip().lower() for v in value.split(",") if v.strip()]
    elif isinstance(value, list):
        raw_parts = []
        for item in value:
            if not isinstance(item, str):
                raise ValueError(
                    _target_error(
                        f"each entry must be a string, got {type(item).__name__}",
                        source_path,
                    )
                )
            if item.strip():
                raw_parts.append(item.strip().lower())
    else:
        raise ValueError(
            _target_error(
                f"expected string or list of strings, got {type(value).__name__}",
                source_path,
            )
        )

    if not raw_parts:
        raise ValueError(_target_error("target value must not be empty", source_path))

    # Deprecated aliases (``vscode``) select their replacement exactly.
    raw_parts = [canonical_target_token(p) for p in raw_parts]

    # ---- validate every token ----
    for p in raw_parts:
        if p not in accepted_target_values() and not is_vendor_target_id(p):
            raise UnknownTargetValueError(
                p,
                _target_error(
                    f"'{p}' is not a valid target. "
                    f"Choose from: {', '.join(sorted(accepted_target_values()))}",
                    source_path,
                ),
            )

    # ---- "all" handling ----
    if "all" in raw_parts:
        non_all_tokens = {t for t in raw_parts if t != "all"}
        if non_all_tokens - EXPLICIT_ONLY_TARGETS - MCP_ONLY_TARGETS:
            raise ValueError(
                _target_error(
                    "'all' cannot be combined with other targets",
                    source_path,
                )
            )
        if not non_all_tokens:
            return "all"
        # "all" + explicit-only tokens (e.g. "all,agent-skills"):
        # expand "all" to canonical targets and append the explicit-only ones.
        expanded = sorted(ALL_CANONICAL_TARGETS) + sorted(non_all_tokens)
        return expanded

    # Single-token input is returned as-is (no alias resolution).  This
    # preserves the long-standing contract where a manifest ``target: agents``
    # yields ``"agents"`` rather than ``"copilot"``; every
    # downstream consumer (active_targets, agents_compiler,
    # _CROSS_TARGET_MAPS, _get_target_prefixes) already accepts both alias
    # spellings, so resolving here would be a visible behaviour change
    # with zero functional benefit and would break the CLI test suite
    # (~10 ``test_single_*`` cases).  This is the one asymmetry #820's
    # "shared normalization" intentionally leaves in place; collapsing it
    # is an independent decision tracked separately from this fix.
    if len(raw_parts) == 1:
        return raw_parts[0]

    # Multi-token: resolve every alias to its canonical profile.
    seen: set[str] = set()
    result: list[str] = []
    for p in raw_parts:
        canonical = normalize_target_name(p)
        if canonical not in seen:
            seen.add(canonical)
            result.append(canonical)

    if len(result) == 1:
        return result[0]
    return result


def _target_error(message: str, source_path: Path | None) -> str:
    """Format a target validation error, naming the source file when known."""
    if source_path is not None:
        return f"Invalid 'target' in {source_path}: {message}"
    return f"Invalid target: {message}"


_deprecated_flag_aliases_warned: set[str] = set()


def warn_deprecated_target_alias_flag(
    value: str | list[str] | None, *, flag: str = "--target"
) -> None:
    """Warn once per process when a CLI target flag uses a deprecated alias."""
    tokens = value.split(",") if isinstance(value, str) else list(value or ())
    alias = first_deprecated_target_alias(tokens)
    if alias is None or alias in _deprecated_flag_aliases_warned:
        return
    _deprecated_flag_aliases_warned.add(alias)
    from apm_cli.utils.console import _rich_warning

    _rich_warning(deprecated_target_alias_message(alias, where=flag), symbol="warning", err=True)


def refuse_removed_flag_target_alias(value: object, *, flag: str = "--target") -> None:
    """Refuse a target alias removed from the CLI (#6296) like an unknown target."""
    if removed_flag_target_alias(value) is None:
        return
    from apm_cli.core.errors import UnknownTargetError

    raise UnknownTargetError(removed_flag_target_alias_message(flag))


def canonical_runtime_option(
    ctx: click.Context | None, param: click.Parameter | None, value: str | None
) -> str | None:
    """Click callback: read a deprecated alias passed as ``--runtime`` as its target, and
    refuse an unknown name exactly as ``--target`` does (exit 2, #6608 C3i S4)."""
    if value is None:
        return value
    refuse_removed_flag_target_alias(value, flag="--runtime")
    warn_deprecated_target_alias_flag(value, flag="--runtime")
    token = canonical_target_token(value.strip().lower())
    TargetParamType().convert(token, param, ctx)
    return token


def install_runtime_option(func):
    """``apm install --runtime``: the legacy single-value spelling of ``--target``."""
    from apm_cli.core.target_catalog import target_help_fragment

    return click.option(
        "--runtime",
        callback=canonical_runtime_option,
        help=(
            "Target a specific runtime only. Legacy alias for --target (single value only; "
            f"prefer --target). {target_help_fragment('install')}"
        ),
    )(func)


class TargetParamType(click.ParamType):
    """Click parameter type accepting comma-separated target values.

    Delegates to :func:`parse_target_field`, which is the shared validator
    used by ``apm.yml``'s ``target:`` field as well -- so ``--target X`` and
    ``target: X`` always resolve identically and reject the same inputs.

    Examples::

        -t claude             -> "claude"
        -t claude,copilot     -> ["claude", "copilot"]
        -t all                -> "all"
        -t copilot,agents     -> error  (alias removed in v1.0.0)
        -t vscode             -> "copilot"  (deprecated alias; warns once)
    """

    name = "target"

    def __init__(self, *, preserve_tokens: bool = False) -> None:
        # Repeated-flag options merge occurrences in a callback, so each
        # occurrence must keep its original tokens: expanding ``all``
        # here would lose the information combined validation needs.
        self.preserve_tokens = preserve_tokens

    def convert(
        self,
        value: str | list[str] | None,
        param: click.Parameter | None,
        ctx: click.Context | None,
    ) -> str | list[str] | None:
        refuse_removed_flag_target_alias(value)
        try:
            parsed = parse_target_field(value)
            warn_deprecated_target_alias_flag(value)
        except ValueError as e:
            # Use the v2 three-section error renderer for unknown targets
            # so that CLI, apm.yml, and auto-detect all share the same
            # error format (#1154).
            from apm_cli.core.errors import UnknownTargetError, render_unknown_target_error

            err_msg = str(e)
            if isinstance(e, UnknownTargetValueError):
                command = ctx.command.name if ctx is not None and ctx.command.name else "install"
                rendered = render_unknown_target_error(
                    e.token,
                    list(target_error_values(command)),
                    command=command,
                )
                raise UnknownTargetError(rendered) from None
            # Click idiom: route validation errors through self.fail so the
            # user sees a clean "Invalid value for '--target': ..." message
            # rather than a Python traceback.
            self.fail(err_msg, param, ctx)
        tokens = parsed if isinstance(parsed, list) else [parsed] if parsed else []
        vendor = [token for token in tokens if is_vendor_target_id(token)]
        if vendor:
            # A vendor target parses, but no vendor handler is registered (#4251).
            self.fail(
                f"vendor target '{vendor[0]}' has no registered handler in this APM version",
                param,
                ctx,
            )
        if self.preserve_tokens:
            if isinstance(value, str):
                return [v.strip().lower() for v in value.split(",") if v.strip()]
            if isinstance(value, list):
                return list(value)
        return parsed


def merge_repeated_target_option(
    ctx: click.Context | None,
    param: click.Parameter | None,
    value: tuple[str | list[str], ...],
) -> str | list[str] | None:
    """Click callback merging repeated ``--target`` flags (#7405).

    Each occurrence is converted by :class:`TargetParamType` with
    ``preserve_tokens=True``, so ``all`` is not expanded early; flatten
    the original tokens in order and parse once, so dedupe,
    single-token collapse, and the ``all``-mixing refusal match the
    comma form exactly. No flag stays ``None``.
    """
    if not value:
        return None
    tokens: list[str] = []
    for item in value:
        tokens.extend(item if isinstance(item, list) else [item])
    try:
        return parse_target_field(tokens)
    except ValueError as e:
        raise click.BadParameter(str(e), ctx=ctx, param=param) from None


# ---------------------------------------------------------------------------
# v2 Resolution algorithm (#1154)
# ---------------------------------------------------------------------------

from dataclasses import dataclass  # noqa: E402


@dataclass(frozen=True)
class Signal:
    """A filesystem marker that indicates a harness is present."""

    target: str  # canonical target name: 'claude', 'copilot', etc.
    source: str  # human-readable: 'CLAUDE.md', '.github/copilot-instructions.md'


@dataclass(frozen=True)
class ResolvedTargets:
    """Result of target resolution -- the single source of truth."""

    targets: list[str]  # sorted canonical target names
    source: str  # '--target flag' | 'apm.yml' | 'auto-detect from <evidence>'
    auto_create: bool  # always True after resolution (three-guard collapse)


def _target_capabilities(
    value: str | list[str] | None,
) -> Iterator[tuple[str, TargetCapability]]:
    """Yield expanded target spellings with their catalog capabilities."""
    raw_targets = [value] if isinstance(value, str) else list(value or [])
    for raw_target in raw_targets:
        expanded = expand_all("install") if raw_target == "all" else (raw_target,)
        for target in expanded:
            yield target, get_target_capability(target)


def _canonical_profile(target: str, capability: TargetCapability) -> str:
    """Return the native profile a target spelling selects.

    Aliases resolve to their capability name and MCP-only targets map to the
    primitive profile they configure; an MCP-only target without one fails
    closed instead of escaping policy under its own name.
    """
    if not capability.mcp_only:
        return normalize_target_name(target)
    if capability.primitive_profile is None:
        raise RuntimeError(f"MCP-only target '{target}' has no canonical policy mapping")
    return capability.primitive_profile


def canonical_policy_target_names(
    values: str | Iterable[str] | None,
) -> tuple[str, ...] | None:
    """Canonicalize a policy target list so it compares against decisions.

    ``all`` means unrestricted and yields ``None``. Known spellings resolve
    through the same profile mapping as
    :attr:`EffectiveTargetDecision.canonical_targets`; unknown spellings are kept
    verbatim so they can never match a real target.
    """
    if values is None:
        return None
    spellings = [values] if isinstance(values, str) else list(values)
    names: list[str] = []
    for raw in spellings:
        spelling = str(raw).strip().lower()
        if not spelling:
            continue
        if spelling == "all":
            return None
        try:
            name = _canonical_profile(spelling, get_target_capability(spelling))
        except KeyError:
            name = spelling
        if name not in names:
            names.append(name)
    return tuple(names)


def canonical_policy_target_name(value: str | None) -> str | None:
    """Canonicalize one policy target (``enforce``); ``all`` stays ``all``."""
    if value is None:
        return None
    spelling = str(value).strip().lower()
    if spelling == "all":
        return spelling
    names = canonical_policy_target_names(spelling)
    return names[0] if names else None


# Provenance label of a decision taken from the manifest's ``targets:``.
MANIFEST_TARGET_SOURCE = "apm.yml"
# Provenance label of a decision the user passed on the command line.
FLAG_TARGET_SOURCE = "--target flag"
# Provenance label of a decision taken from the saved ``apm config target``.
CONFIG_TARGET_SOURCE = "apm config target"


@dataclass(frozen=True)
class EffectiveTargetDecision:
    """One install-time target decision shared by package, MCP, and LSP phases."""

    value: str | list[str] | None
    source: str

    @property
    def from_manifest(self) -> bool:
        """True when the manifest's own ``targets:`` made this decision."""
        return self.source == MANIFEST_TARGET_SOURCE

    @property
    def from_flag(self) -> bool:
        """True when ``--target`` narrowed this run, whatever the manifest selects."""
        return self.source == FLAG_TARGET_SOURCE

    @cached_property
    def canonical_targets(self) -> tuple[str, ...] | None:
        """Return the selected native target profiles, or None when unrestricted."""
        if self.value is None:
            return None

        canonical: list[str] = []
        seen: set[str] = set()
        for target, capability in _target_capabilities(self.value):
            name = _canonical_profile(target, capability)
            if name not in seen:
                seen.add(name)
                canonical.append(name)
        return tuple(canonical)

    @cached_property
    def runtime_targets(self) -> tuple[str, ...] | None:
        """Return MCP runtime identifiers represented by this target decision."""
        if self.value is None:
            return None

        runtimes: list[str] = []
        seen: set[str] = set()
        for _target, capability in _target_capabilities(self.value):
            runtime = (
                capability.name
                if capability.name in capability.runtimes
                else capability.compile_family
                if capability.compile_family in capability.runtimes
                else capability.runtimes[0]
                if capability.runtimes
                else capability.name
            )
            if runtime not in seen:
                seen.add(runtime)
                runtimes.append(runtime)
        return tuple(runtimes)

    def runtime_targets_for_scope(self, *, user_scope: bool) -> tuple[str, ...] | None:
        """Return MCP runtime identifiers adjusted for project or user scope."""
        targets = self.runtime_targets
        if not user_scope or targets is None:
            return targets

        from apm_cli.core.experimental import is_enabled

        eligible: list[str] = []
        for runtime in targets:
            capability = get_target_capability(runtime)
            if capability.experimental_flag and not is_enabled(capability.experimental_flag):
                continue
            eligible.append(runtime)
        return tuple(eligible)

    @cached_property
    def runtime_equivalents(self) -> tuple[str, ...] | None:
        """Return canonical and adapter runtime spellings for exclusions."""
        if self.value is None:
            return None
        equivalents: set[str] = set()
        for _target, capability in _target_capabilities(self.value):
            equivalents.add(capability.name)
            equivalents.update(capability.runtimes)
        return tuple(sorted(equivalents))

    @cached_property
    def lsp_targets(self) -> tuple[str, ...] | None:
        """Return native target profiles eligible for LSP configuration."""
        if self.value is None:
            return None

        targets: list[str] = []
        seen: set[str] = set()
        for target, capability in _target_capabilities(self.value):
            if capability.mcp_only:
                continue
            canonical = normalize_target_name(target)
            if canonical not in seen:
                seen.add(canonical)
                targets.append(canonical)
        return tuple(targets)


@dataclass(frozen=True)
class TargetSplit:
    """A run's target request split against the team set (#5955, team model v2).

    ``mode`` is ``declared`` (apm.yml ``targets:``), ``inferred`` (no ``targets:``;
    the team set inferred from the committed lock and tracked markers) or
    ``legacy`` (neither: today's selection, kept as-is). ``declared`` is the
    apm.yml set (``None`` unless declared); ``team`` is what the run deploys for
    the team and the lockfile records; ``outside`` is what ``--target`` asked
    for beyond the team set.
    """

    declared: tuple[str, ...] | None
    team: tuple[str, ...]
    outside: tuple[str, ...]
    source: str
    mode: Literal["declared", "inferred", "legacy"] = "legacy"


def audited_team_decision(project_root, manifest) -> EffectiveTargetDecision:
    """The target decision ``apm audit --ci`` judges against compilation-target policy:
    the team selection ``apm install`` judges (#6655, ``overlay_policy.team_selection``).
    apm.yml ``targets:`` when declared (``[]`` included, #6968); without them, a
    non-empty team inferred from git (the committed lock and tracked markers, through
    the install team owner ``manifest_split``), so the rule that refuses that team at
    install fails the CI audit too. Otherwise (legacy, or an empty inferred team):
    the manifest selection, as before."""
    from apm_cli.install.team_split import manifest_split
    from apm_cli.models.apm_package import package_target_selection

    split = manifest_split(project_root, manifest)
    if split.mode == "inferred" and split.declared:
        return EffectiveTargetDecision(list(split.declared), "the team inferred from git")
    return EffectiveTargetDecision(package_target_selection(manifest), "apm.yml")


def _target_tokens(value: str | Iterable[str] | None) -> tuple[str, ...]:
    if value is None:
        return ()
    parts = value.split(",") if isinstance(value, str) else [str(part) for part in value]
    return tuple(
        dict.fromkeys(canonical_target_token(part.strip()) for part in parts if part.strip())
    )


def _deployed_profiles(value: str | Iterable[str] | None) -> tuple[str, ...]:
    """The harness profiles *value* deploys: aliases resolved, ``all`` expanded.

    The split compares what the run deploys, so ``agents`` is copilot and
    ``all`` is every harness it installs. An unknown token is kept as written
    (its own validation reports it).
    """
    tokens = _target_tokens(value)
    if not tokens:
        return tokens
    try:
        profiles = EffectiveTargetDecision(list(tokens), FLAG_TARGET_SOURCE).canonical_targets
    except (KeyError, ValueError):
        return tokens
    return tuple(profiles) if profiles else tokens


def _split_against(team_set: tuple[str, ...], requested: tuple[str, ...]):
    """``(team, outside)`` of *requested* against *team_set*."""
    if not requested or "all" in requested:
        return team_set, ()
    if "all" in team_set:
        return requested, ()
    inside = tuple(name for name in requested if name in team_set)
    return inside, tuple(name for name in requested if name not in team_set)


def split_declared_targets(
    manifest_target: str | list[str] | None,
    explicit_target: str | list[str] | None,
    inferred: object | None = None,
    *,
    user_scope: bool = False,
) -> TargetSplit:
    """Split *explicit_target* against the team set; pure, no filesystem.

    *inferred* is ``core.team_inference``'s ``InferredTeam`` (``team``, ``source``)
    when apm.yml declares no ``targets:``; without it the run is legacy and the
    request is kept as-is. A team set is a project-manifest concept: at user
    scope (``-g``) the run is always legacy, whatever ``~/.apm/apm.yml`` declares.
    """
    requested = _deployed_profiles(explicit_target)
    flag_source = FLAG_TARGET_SOURCE if requested else None
    if user_scope:
        return TargetSplit(None, requested, (), flag_source or "auto-detect", "legacy")
    if manifest_target is not None:
        # ``all`` expands to the harnesses it deploys: personal comparisons and
        # team-root lookups need names, never the sentinel (#6608 C3d).
        declared = _deployed_profiles(manifest_target)
        team, outside = _split_against(declared, requested)
        return TargetSplit(
            declared, team, outside, flag_source or MANIFEST_TARGET_SOURCE, "declared"
        )
    if inferred is not None:
        inferred_team = tuple(sorted(inferred.team))
        team, outside = _split_against(inferred_team, requested)
        # --target narrows this run; ownership stays with the whole inferred team (#6616).
        return TargetSplit(inferred_team, team, outside, flag_source or inferred.source, "inferred")
    return TargetSplit(None, requested, (), flag_source or "auto-detect", "legacy")


def lock_records_for(split: TargetSplit, records: dict, prior: Iterable = ()) -> dict:
    """The deployment records the team lockfile keeps, called once at the lockfile seam.

    Declared mode drops a record this run made for a harness outside the team set
    (S4 routes those to personal receipts). A record the prior lockfile already
    held stays: dropping it silently would orphan its files, so an existing lock's
    per-developer records wait for the explicit migration. Records of non-harness
    owners (MCP, LSP, legacy) always stay. An empty team set (``targets: []``,
    amendment 0.1.89 req-mf-030 (c)) keeps every record the prior lockfile holds,
    taken from *prior* when it maps keys to records, even one this run did not
    make (its harness is now the developer's own), and adds none. The prior
    harness record wins over one this run made for the same key (a source update):
    clause (c) keeps it unchanged until the migration.
    """
    if split.mode != "declared" or "all" in split.declared:
        return dict(records)
    team = set(split.declared)
    held = set(prior)
    kept = {
        key: record
        for key, record in records.items()
        if key in held
        or record.locator.target in _NON_HARNESS_LEDGER_TARGETS
        or canonical_target_token(record.locator.target) in team
    }
    if not team and isinstance(prior, Mapping):
        for key, record in prior.items():
            if record.locator.target in _NON_HARNESS_LEDGER_TARGETS:
                kept.setdefault(key, record)  # MCP/LSP state stays this run's
            else:
                kept[key] = record
    return kept


def resolve_effective_target_decision(
    project_root: Path,
    *,
    explicit_target: str | list[str] | None,
    manifest_target: str | list[str] | None,
    user_scope: bool = False,
    auto_detect: bool = True,
    create_config: bool = True,
) -> EffectiveTargetDecision:
    """Choose the effective install target once using the public precedence.

    Explicit CLI selection wins, followed by a validated manifest selection,
    then the saved ``apm config target`` default. Project auto-detection runs
    only when none of those restrictions exists. User-scope runtime discovery
    remains unrestricted in that final case because it probes user-capable
    runtimes rather than project harness markers.
    """
    if user_scope:
        reject_user_scope_empty_team(manifest_target)
    if explicit_target is not None:
        return EffectiveTargetDecision(explicit_target, FLAG_TARGET_SOURCE)

    if manifest_target is not None:
        return EffectiveTargetDecision(manifest_target, MANIFEST_TARGET_SOURCE)

    from apm_cli.config import get_install_target

    configured_target = get_install_target(create_config=create_config)
    if configured_target is not None:
        return EffectiveTargetDecision(configured_target, CONFIG_TARGET_SOURCE)

    if user_scope or not auto_detect:
        return EffectiveTargetDecision(None, "auto-detect")

    from apm_cli.core.errors import NoHarnessError

    try:
        resolved = resolve_targets(project_root)
    except NoHarnessError:
        # A project whose team is inferred needs no marker in the checkout (#6616):
        # the targets phase deploys that team and this developer's harnesses.
        from apm_cli.install.team_split import defers_markerless

        if not defers_markerless(project_root):
            raise
        return EffectiveTargetDecision(None, "auto-detect")
    return EffectiveTargetDecision(list(resolved.targets), resolved.source)


def reject_user_scope_empty_team(manifest_target: str | list[str] | None) -> None:
    """Reject ``targets: []`` read from the user manifest (req-mf-030 (g)), before any write.

    The one check for every user-scope reader: ``apm install -g`` and ``apm compile -g``.
    """
    if manifest_target != []:
        return
    from apm_cli.core.errors import TargetResolutionError

    raise TargetResolutionError(
        "'targets: []' in the user manifest (~/.apm/apm.yml) declares no harness, "
        "which has no meaning at user scope.\n"
        "Name the harnesses to install into, or remove 'targets:' to detect them."
    )


def declares_empty_team(decision: EffectiveTargetDecision) -> bool:
    """Whether *decision* is apm.yml ``targets: []``: the team commits no harness files."""
    return decision.value == [] and decision.source == MANIFEST_TARGET_SOURCE


def resolve_package_target_decision(
    project_root: Path,
    *,
    package: object | None,
    explicit_target: str | list[str] | None,
    user_scope: bool = False,
    auto_detect: bool = True,
    create_config: bool = True,
) -> EffectiveTargetDecision:
    """Resolve one effective target decision from a parsed package manifest."""
    from apm_cli.models.apm_package import package_target_selection

    return resolve_effective_target_decision(
        project_root,
        explicit_target=explicit_target,
        manifest_target=package_target_selection(package) if package is not None else None,
        user_scope=user_scope,
        auto_detect=auto_detect,
        create_config=create_config,
    )


def resolve_deployment_target_decision(
    *,
    manifest_target: str | list[str] | None,
    recorded_targets: tuple[str, ...],
    fallback: Callable[[], EffectiveTargetDecision] | None = None,
) -> EffectiveTargetDecision:
    """Reconcile current manifest intent with an existing deployment's recorded targets.

    Shared by commands that act on what APM already deployed (``apm audit``,
    uninstall-time LSP reconciliation): the manifest's ``targets:`` wins, as
    it does for install, then the targets the lockfile records. A saved
    install default and harness autodetection never retarget an existing
    deployment; *fallback* (default: unrestricted ``auto-detect``) runs only
    when nothing is declared or recorded.
    """
    if manifest_target is not None:
        return EffectiveTargetDecision(manifest_target, MANIFEST_TARGET_SOURCE)
    if recorded_targets:
        return EffectiveTargetDecision(list(recorded_targets), "deployment ledger")
    if fallback is not None:
        return fallback()
    return EffectiveTargetDecision(None, "auto-detect")


def resolve_audit_target_decision(
    *,
    manifest_target: str | list[str] | None,
    recorded_targets: tuple[str, ...],
) -> EffectiveTargetDecision:
    """Reconcile current manifest intent with the recorded installation.

    A saved install default is not a request to retarget an existing deployment.
    Without declared or recorded intent, preserve audit's discovery fallback.
    """
    return resolve_deployment_target_decision(
        manifest_target=manifest_target, recorded_targets=recorded_targets
    )


def read_manifest_target(project_root: Path) -> list[str] | None:
    """Read audit's manifest target hint; manifest checks own parse failures."""
    from apm_cli.core.scope import manifest_file
    from apm_cli.models.manifest_targets import read_manifest_target_declaration

    declaration = read_manifest_target_declaration(manifest_file(project_root), lenient=True)
    if declaration is None:
        return None
    try:
        return declaration.restriction()
    except (ValueError, TypeError, click.UsageError):
        return None


def resolve_manifest_target_decision(
    project_root: Path,
    *,
    manifest_path: Path,
    explicit_target: str | list[str] | None,
    user_scope: bool = False,
    auto_detect: bool = True,
    create_config: bool = True,
) -> EffectiveTargetDecision:
    """Resolve one effective target decision from an optional manifest path."""
    package = None
    if manifest_path.is_file():
        from apm_cli.models.apm_package import APMPackage

        package = APMPackage.from_apm_yml(manifest_path)
    return resolve_package_target_decision(
        project_root,
        package=package,
        explicit_target=explicit_target,
        user_scope=user_scope,
        auto_detect=auto_detect,
        create_config=create_config,
    )


# Detection signal whitelist, derived from the catalog.
# (target, check_type, path)
# check_type: 'dir' = is_dir(), 'file' = is_file()
SIGNAL_WHITELIST: list[tuple[str, str, str]] = [
    (name, kind, path)
    for name in SIGNAL_SCAN_ORDER
    for kind, path in TARGET_CAPABILITIES[name].detection.detection_signals
]

# Ordered list of targets for display (excludes agent-skills meta-target).
CANONICAL_TARGETS_ORDERED: list[str] = list(TARGET_DISPLAY_ORDER)

# Canonical deploy directories for each target.
CANONICAL_DEPLOY_DIRS: dict[str, str] = {
    name: f"{TARGET_CAPABILITIES[name].detection.detect_root[1]}/" for name in TARGET_DISPLAY_ORDER
}

# The primary (lowest-friction) signal for each target, used in
# "needs <path>" display for inactive targets.
CANONICAL_SIGNAL: dict[str, str] = {
    name: TARGET_CAPABILITIES[name].detection.display_signal for name in TARGET_DISPLAY_ORDER
}


def detect_signals(project_root: Path) -> list[Signal]:
    """Scan project_root for harness markers per SIGNAL_WHITELIST."""
    found: list[Signal] = []
    for target, check_type, rel_path in SIGNAL_WHITELIST:
        full = project_root / rel_path
        if check_type == "dir" and dir_matches_detection(
            full, TARGET_CAPABILITIES[target].detection
        ):
            found.append(Signal(target=target, source=rel_path + "/"))
        elif check_type == "file" and full.is_file():
            found.append(Signal(target=target, source=rel_path))
    return found


def _validate_canonical_v2(tokens: list[str]) -> None:
    """Validate every token is a known canonical target."""
    from apm_cli.core.apm_yml import CANONICAL_TARGETS
    from apm_cli.core.errors import UnknownTargetError, render_unknown_target_error

    for token in tokens:
        if token not in CANONICAL_TARGETS:
            from apm_cli.core.target_catalog import advertised_manifest_target_names

            raise UnknownTargetError(
                render_unknown_target_error(token, sorted(advertised_manifest_target_names()))
            )


def validate_manifest_targets(tokens: list[str]) -> None:
    """Refuse each token apm.yml could not declare now (#6607): the stable targets pass, an
    experimental one only while its flag is on (apm_yml.is_manifest_target, as --target and
    the team editor gate it); any other name keeps the unknown-target refusal."""
    from apm_cli.core.apm_yml import is_manifest_target

    _validate_canonical_v2([token for token in tokens if not is_manifest_target(token)])


def personal_target_problem(token: str) -> str | None:
    """Why *token* cannot be a clone's personal harness, or None (#6912 review): a
    user-scope-only harness (Cowork) cannot deploy into the project, and one that deploys
    through an external locator (copilot-app's database rows) writes outputs the personal
    overlay cannot record or remove. The profile decides; there is no name list."""
    from apm_cli.integration.targets import KNOWN_TARGETS

    profile = KNOWN_TARGETS.get(token)
    if profile is None:
        return None
    if not profile.project_scope_supported:
        return "user-scope only"
    if profile.external_locator_encoder is not None:
        return "deployed outside the project tree"
    return None


def validate_personal_targets(tokens: list[str]) -> None:
    """:func:`validate_manifest_targets`, then refuse each :func:`personal_target_problem`."""
    validate_manifest_targets(tokens)
    refuse_personal_problems(tokens)


def refuse_personal_problems(tokens: Iterable[str]) -> None:
    """Refuse each enabled token :func:`personal_target_problem` names (a disabled
    experimental one is left to install's flag gate, which skips it with the hint)."""
    from apm_cli.core.apm_yml import is_manifest_target
    from apm_cli.core.errors import TargetResolutionError
    from apm_cli.core.remediation import COWORK_PERSONAL_PACKAGE, COWORK_PERSONAL_USER_SCOPE

    for token in (t for t in tokens if is_manifest_target(t)):
        problem = personal_target_problem(token)
        if problem == "user-scope only":
            raise TargetResolutionError(
                f"The '{token}' target requires --global (user scope); a --local harness "
                "deploys into this project. A --global install deploys your user manifest's "
                "packages: "
                + COWORK_PERSONAL_USER_SCOPE.sentence()
                + " "
                + COWORK_PERSONAL_PACKAGE.sentence()
            )
        if problem:
            raise TargetResolutionError(
                f"The '{token}' target is {problem}, which a --local harness cannot record "
                "or remove; declare it in apm.yml targets: as a team harness instead."
            )


def excluded_personal_defaults(
    names: Iterable[str], *, flag_gate: bool = False
) -> list[tuple[str, str]]:
    """(name, reason) for each inherited name (an `apm config` target default) that a clone
    may not save as its own: the same checks as an added name (#6912 review). With
    *flag_gate* a disabled one is left out: install's flag gate names it with its hint."""
    from apm_cli.core.apm_yml import is_manifest_target

    out = []
    for name in names:
        if flag_gate and not is_manifest_target(name):
            continue
        reason = None if is_manifest_target(name) else "not an enabled target"
        reason = reason or personal_target_problem(name)
        if reason:
            out.append((name, reason))
    return out


def eligible_personal_targets(names: Iterable[str]) -> list[str]:
    """*names* without the :func:`excluded_personal_defaults` ones."""
    names = list(names)
    excluded = {name for name, _ in excluded_personal_defaults(names)}
    return [name for name in names if name not in excluded]


#: Provenance label when install falls back to the lockfile's recorded targets.
RECORDED_TARGETS_SOURCE = "apm.lock.yaml recorded targets"

# Service and unattributed ledger rows are not harness targets.
_NON_HARNESS_LEDGER_TARGETS = frozenset({"mcp", "lsp", "legacy"})

# Projects whose recorded-target fallback was already announced in this process.
_recorded_fallback_announced: set[str] = set()

# (lockfile path, mtime_ns, size) -> recorded harness targets, one parse per state.
_recorded_targets_cache: dict[tuple[str, int, int], tuple[str, ...]] = {}


def _recorded_lockfile_targets(project_root: Path) -> tuple[str, ...]:
    """Return the harness targets the project lockfile recorded, or ``()``.

    Used only when no harness is detected and apm.yml declares no targets.
    Names are validated like ``--target``: a name this APM does not accept
    (for example one a newer APM added) raises ``UnknownTargetError``.
    A lockfile this APM must refuse (unsupported format, unknown ``kind`` or
    enum value, duplicated format key, unreadable YAML) raises the same exit-1
    refusal as the command gate. An absent lockfile yields ``()`` so the
    caller keeps today's ``NoHarnessError``. One parse per lockfile state.
    """
    from apm_cli.deps.lockfile import get_lockfile_path

    path = get_lockfile_path(project_root)
    try:
        stat = path.stat()
    except OSError:
        return ()
    key = (str(path.absolute()), stat.st_mtime_ns, stat.st_size)
    if key not in _recorded_targets_cache:
        _recorded_targets_cache[key] = _read_recorded_targets(path)
    return _recorded_targets_cache[key]


def _read_recorded_targets(path: Path) -> tuple[str, ...]:
    """Parse *path* once and project its recorded harness targets."""
    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
    from apm_cli.deps.lockfile import LockFile, LockfileFormatError, LockfileRefusal
    from apm_cli.deps.lockfile_generator import (
        _require_parseable,
        assert_writable,
        refusal_exit,
    )

    action = "read recorded targets from"
    try:
        # The parser accepts a duplicated format key; the gate does not.
        assert_writable(path, action=action)
        lock = LockFile.read(path)
    except LockfileRefusal as exc:
        raise refusal_exit(exc) from exc
    except LockfileFormatError as exc:
        try:
            _require_parseable(path, action=action)  # renders the gate's refusal
        except LockfileRefusal as refusal:
            raise refusal_exit(refusal) from exc
        raise
    except OSError:
        return ()
    if lock is None:
        return ()
    # Keep every recorded name, not only the ones this APM knows, so a target
    # a newer APM added is refused below instead of being silently skipped.
    names = {record.locator.target for record in lock.deployment_ledger.records.values()}
    recorded = DeploymentLedgerCodec.recorded_target_names(
        lock, scope="project", supported_targets=names - _NON_HARNESS_LEDGER_TARGETS
    )
    # Validated like --target: a recorded alias such as "vscode" selects "copilot".
    recorded = tuple(sorted(dict.fromkeys(canonical_target_token(t) for t in recorded)))
    from apm_cli.utils.diagnostics import printable_ascii_text

    # The lockfile is untrusted: an unknown name is echoed in the error, so a
    # newline or control byte must not reach the terminal or a CI log.
    _validate_canonical_v2([printable_ascii_text(target) for target in recorded])
    return recorded


def _announce_recorded_fallback(project_root: Path, targets: Iterable[str]) -> None:
    """Say once per process and project that install uses the recorded targets."""
    key = str(project_root.absolute())
    if key in _recorded_fallback_announced:
        return
    _recorded_fallback_announced.add(key)
    from apm_cli.utils.console import _rich_echo

    # stderr keeps machine-readable stdout (for example ``--json``) intact.
    _rich_echo(
        "No harness detected; using targets recorded in apm.lock.yaml: "
        f"{', '.join(sorted(targets))}.",
        color="blue",
        symbol="info",
        err=True,
    )


def resolve_targets(
    project_root: Path,
    *,
    flag: str | list[str] | None = None,
    yaml_targets: list[str] | None = None,
    flag_source: str = "--target flag",
) -> ResolvedTargets:
    """Resolve effective targets. Raises on error.

    Priority: flag > yaml_targets > auto-detect signals > targets recorded
    in apm.lock.yaml (only when no harness signal is detected).

    ``flag_source`` labels the provenance reported when ``flag`` wins. It
    defaults to ``"--target flag"`` (an explicit CLI selector) but callers
    pass a different label -- e.g. ``"apm config target"`` -- when the flag
    value originated from a configured default rather than the CLI, so the
    provenance line does not misattribute a config default to ``--target``.
    """
    from apm_cli.core.errors import NoHarnessError, render_no_harness_error

    # Priority 1: --target flag
    if flag is not None:
        tokens = [flag] if isinstance(flag, str) else list(flag)
        tokens = list(dict.fromkeys(canonical_target_token(token) for token in tokens))
        _validate_canonical_v2(tokens)
        return ResolvedTargets(
            targets=sorted(tokens),
            source=flag_source,
            auto_create=True,
        )

    # Priority 2: apm.yml targets (already validated by parse_targets_field)
    if yaml_targets is not None and len(yaml_targets) > 0:
        return ResolvedTargets(
            targets=sorted(yaml_targets),
            source="apm.yml",
            auto_create=True,
        )

    # Priority 3: auto-detect from signals
    signals = detect_signals(project_root)

    # Dedupe by target (e.g. .claude/ + CLAUDE.md both -> 'claude')
    target_set = sorted({s.target for s in signals})
    signal_sources = sorted({s.source for s in signals})

    if len(target_set) == 0:
        recorded = _recorded_lockfile_targets(project_root)
        if not recorded:
            raise NoHarnessError(render_no_harness_error(project_root))
        _announce_recorded_fallback(project_root, recorded)
        return ResolvedTargets(
            targets=list(recorded),
            source=RECORDED_TARGETS_SOURCE,
            auto_create=True,
        )

    if len(target_set) == 1:
        return ResolvedTargets(
            targets=target_set,
            source=f"auto-detect from {', '.join(signal_sources)}",
            auto_create=True,
        )

    # Several root harnesses: deploy to each and name its evidence, never stop
    # on ambiguity (#5955 T3). Only root markers count (SIGNAL_WHITELIST).
    evidence = {
        target: ", ".join(sorted(s.source for s in signals if s.target == target))
        for target in target_set
    }
    return ResolvedTargets(
        targets=target_set,
        source="auto-detect from " + ", ".join(f"{t} ({evidence[t]})" for t in target_set),
        auto_create=True,
    )


def expand_all_targets(
    project_root: Path,
    *,
    yaml_targets: list[str] | None = None,
) -> list[str]:
    """Expand 'all' to (signals union yaml_targets). Raises NoHarnessError if empty."""
    from apm_cli.core.errors import NoHarnessError, render_no_harness_error

    signals = detect_signals(project_root)
    signal_set = {s.target for s in signals}

    yaml_set = set(yaml_targets) if yaml_targets else set()

    combined = sorted(signal_set | yaml_set)

    if not combined:
        raise NoHarnessError(render_no_harness_error(project_root))

    return combined


def format_provenance(resolved: ResolvedTargets) -> str:
    """Format provenance line for CLI output.

    Returns the message portion (without the [i] prefix, since
    _rich_info adds it).

    # Double-space between target list and metadata is intentional and
    # canonical. Test assertions match this exact spacing. Do not collapse.
    """
    return provenance_line(resolved.targets, resolved.source)


def provenance_line(targets: Iterable[str], source: str) -> str:
    """Render the canonical ``Targets: X  (source: Y)`` line for any caller."""
    return f"Targets: {', '.join(targets)}  (source: {source})"
