"""Target profiles for multi-tool integration.

Each target tool (Copilot, Claude, Cursor, ...) describes where APM
primitives should land.  Adding a new target means adding an entry to
``KNOWN_TARGETS`` -- no new classes required.

Resolver invariant (#820): both :func:`active_targets` and
:func:`active_targets_user_scope` accept ``Union[str, List[str]]`` for
``explicit_target`` but treat the two shapes identically -- string inputs
are wrapped to a one-element list before the resolution loop.  Validity
is enforced *upstream* by
:func:`apm_cli.core.target_detection.parse_target_field`, which is the
shared gatekeeper for both ``--target`` and ``apm.yml``'s ``target:``
field.  Unknown tokens never reach these functions in normal flow; if
one does, it falls through the loop without matching any profile and
the result is an empty list (no silent ``[copilot]`` fallback).
"""

from __future__ import annotations

import posixpath
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from contextlib import AbstractContextManager

from click import ClickException

from apm_cli.adapters.client.mcp_json_values import McpJsonSpec
from apm_cli.core.remediation import AUDIT_TARGET_FLAG_DISABLED
from apm_cli.core.target_catalog import (
    GOVERNANCE_SCAN_ORDER,
    TARGET_CAPABILITIES,
    TargetCapability,
    expand_all,
    normalize_target_name,
)
from apm_cli.integration import write_seam
from apm_cli.integration.target_locators import (
    _decode_cowork_locator,
    _encode_copilot_app_locator,
    _encode_cowork_locator,
)
from apm_cli.integration.user_root_paths import (
    OPENCODE_ROOTS_EVIDENCE,
    xdg_user_root,
)
from apm_cli.integration.user_root_paths import (
    resolve_configured_root as _resolve_configured_root,
)
from apm_cli.utils.file_ops import obstructed_path_message
from apm_cli.utils.path_security import (
    PathTraversalError,
    SymlinkedDeployError,
    ensure_path_within,
    has_symlink_component,
    linked_component_rel,
)

if TYPE_CHECKING:
    from apm_cli.deps.lockfile import LockFile

RULE_FORMATS: frozenset[str] = frozenset(
    {
        "cursor_rules",
        "claude_rules",
        "windsurf_rules",
        "devin_rules",
        "kiro_steering",
        "antigravity_rules",
    }
)
"""Canonical set of format-transforming rule ``format_id``s.

Single home for "which instruction formats transform their source on
deploy".  A mapping with one of these ``format_id``s MUST set
``output_compare=True`` (enforced by :meth:`PrimitiveMapping.__post_init__`),
and :meth:`InstructionIntegrator._render_instruction` dispatches on this same
set.  Adding a new rule format means: add it here, set ``output_compare=True``
on the mapping, and add a ``_convert_to_*`` branch in ``_render_instruction``.
"""


@dataclass(frozen=True)
class UserRootVariable:
    """Environment variable that selects a harness's user-scope home directory."""

    env_var: str
    default_dir: str
    """Home-relative default root used when the variable is unset or blank."""

    tool_label: str
    evidence_url: str
    """Official documentation of the variable."""

    verbatim: bool = False
    """Use a nonblank value untrimmed, as the harness's own resolver does."""

    xdg_subdir: str = ""
    """For an XDG base variable, the root is ``<value>/<xdg_subdir>`` (``xdg_user_root``)."""

    windows_env_var: str = ""
    """Optional Windows-only environment variable (e.g. ``APPDATA``) overriding ``env_var``."""

    windows_default_dir: str = ""
    """Optional Windows home-relative default root (e.g. ``AppData/Roaming/devin``)."""


_PI_DOCS = (
    "https://github.com/earendil-works/pi/blob/faac585884ae2c013a6b1400f3e9e77f10b34bac/"
    "packages/coding-agent/docs/"
)

USER_ROOT_VARIABLES: dict[str, UserRootVariable] = {
    "claude": UserRootVariable(
        env_var="CLAUDE_CONFIG_DIR",
        default_dir=".claude",
        tool_label="Claude Code",
        evidence_url="https://code.claude.com/docs/en/env-vars",
    ),
    "hermes": UserRootVariable(
        env_var="HERMES_HOME",
        default_dir=".hermes",
        tool_label="Hermes Agent",
        evidence_url="https://hermes-agent.nousresearch.com/docs/reference/environment-variables",
    ),
    "codex": UserRootVariable(
        env_var="CODEX_HOME",
        default_dir=".codex",
        tool_label="Codex CLI",
        evidence_url="https://developers.openai.com/codex/config-advanced",
        verbatim=True,
    ),
    "pi": UserRootVariable(
        env_var="PI_CODING_AGENT_DIR",
        default_dir=".pi/agent",
        tool_label="Pi coding agent",
        evidence_url=_PI_DOCS + "configuration.md",
        verbatim=True,  # getAgentDir() does not trim (Pi 1.6.0 config.ts)
    ),
    "opencode": UserRootVariable(
        env_var="XDG_CONFIG_HOME",
        default_dir=".config/opencode",
        tool_label="OpenCode",
        evidence_url=OPENCODE_ROOTS_EVIDENCE,
        xdg_subdir="opencode",
    ),
    "devin": UserRootVariable(
        env_var="XDG_CONFIG_HOME",
        default_dir=".config/devin",
        tool_label="Devin",
        evidence_url="https://docs.devin.ai/cli/reference/configuration/config-file#file-locations",
        xdg_subdir="devin",
        windows_env_var="APPDATA",
        windows_default_dir="AppData/Roaming/devin",
    ),
    "copilot": UserRootVariable(
        env_var="COPILOT_HOME",
        default_dir=".copilot",
        tool_label="GitHub Copilot CLI",
        evidence_url=(
            "https://docs.github.com/en/copilot/reference/copilot-cli-reference/"
            "cli-config-dir-reference"
        ),
    ),
}
"""Canonical owner of harness user-root variables (``harness-user-root-resolution``).

Each value of a variable is a separate profile of the same runtime, and all
of them share one user lockfile. Read these variables only through
:func:`configured_user_root` and :func:`resolve_user_root`.
"""

USER_ROOT_ENV_VARS: dict[str, str] = {
    name: variable.env_var for name, variable in USER_ROOT_VARIABLES.items()
}
"""Targets whose user-scope root an environment variable selects, by variable name."""


def _default_user_dir(target: str) -> str:
    """Return *target*'s home-relative default user root.

    Targets without a user-root variable (OpenClaw's ``.openclaw``) use
    their profile's documented ``user_root_dir``.
    """
    variable = USER_ROOT_VARIABLES.get(target)
    if variable is not None:
        if variable.windows_default_dir and sys.platform == "win32":
            return variable.windows_default_dir
        return variable.default_dir
    root_dir = KNOWN_TARGETS[target].user_root_dir
    if root_dir is None:
        raise KeyError(f"target '{target}' has no static user root")
    return root_dir


def configured_user_root(target: str) -> Path | None:
    """Return the absolute root *target*'s user-root variable selects, or ``None``.

    An unset or blank variable, or a target without a variable, returns
    ``None`` (the harness default applies).
    ``~`` is expanded; the path is not resolved, so callers can reject a
    symlinked location before normalizing. A relative value raises
    :class:`PathTraversalError` instead of resolving against the working
    directory, for every variable.
    """
    import os

    variable = USER_ROOT_VARIABLES.get(target)
    if variable is None:
        return None
    if variable.windows_env_var and sys.platform == "win32":
        raw = os.environ.get(variable.windows_env_var, "")
        if not raw.strip():
            return None
        expanded = Path(raw.strip()).expanduser()
        if not expanded.is_absolute():
            default_win = variable.windows_default_dir or variable.default_dir
            raise PathTraversalError(
                f"{variable.windows_env_var} is set to a non-absolute path; cannot locate the "
                f"{variable.tool_label} configuration directory. {variable.windows_env_var} must "
                f"be an absolute path; set one or unset it to use ~/{default_win}."
            )
        return expanded / variable.xdg_subdir if variable.xdg_subdir else expanded
    raw = os.environ.get(variable.env_var, "")
    if not raw.strip():
        return None
    if variable.xdg_subdir:
        return xdg_user_root(raw, variable.xdg_subdir, variable.default_dir)
    expanded = Path(raw if variable.verbatim else raw.strip()).expanduser()
    if not expanded.is_absolute():
        raise PathTraversalError(
            f"{variable.env_var} is set to a non-absolute path; cannot locate the "
            f"{variable.tool_label} configuration directory. {variable.env_var} must be "
            f"an absolute path; set one or unset it to use ~/{variable.default_dir}."
        )
    return expanded


def resolve_user_root(target: str) -> Path:
    """Return *target*'s user-scope home: the configured root, else ``~/<default>``."""
    configured = configured_user_root(target)
    if configured is not None:
        return configured
    return Path.home() / _default_user_dir(target)


def user_root_is_default(target: str) -> bool:
    """Return whether *target*'s user root is physically its default location."""
    configured = configured_user_root(target)
    if configured is None:
        return True
    default = Path.home() / _default_user_dir(target)
    return configured.resolve(strict=False) == default.resolve(strict=False)


def user_root_exists(target: str) -> bool:
    """Return whether *target*'s user root is an existing directory.

    A relative value selects no root, so it detects nothing; deploying to that
    target still fails clearly through :func:`configured_user_root`.
    """
    try:
        return resolve_user_root(target).is_dir()
    except PathTraversalError:
        return False


def user_root_display(target: str) -> str:
    """Return a human-readable user root: ``~/<default>`` or the configured path."""
    configured = configured_user_root(target)
    if configured is None:
        return f"~/{_default_user_dir(target)}"
    return configured.as_posix()


def _posix_shell_host() -> bool:
    """Return whether documented macOS/Linux hook shell execution applies here."""
    import os

    return os.name != "nt"


@dataclass(frozen=True)
class UserHookHomeReference:
    """How a harness runs user-scope hook commands, and the home reference it expands.

    Set on a profile only when the harness's current official documentation
    states that its user-scope hook commands run through a POSIX shell on
    macOS and Linux. The shell then expands :attr:`reference` at invocation,
    so a user config tracked in a dotfiles repo stays valid on every machine.
    Exec-form handlers (``args``), fields the harness hands to another shell,
    single-quoted references and Windows hosts keep absolute paths.
    """

    shell_selectors: tuple[str, ...]
    """Command fields (or Claude ``shell`` values) run through a POSIX shell."""

    evidence: str
    """Official documentation URL that states the shell execution."""

    reference: str = "$HOME"
    """Home reference the harness expands; ``$HOME`` unless a native placeholder exists."""

    def for_handler(self, handler: Mapping[str, object]) -> UserHookHomeReference | None:
        """Return this capability for a shell-form handler; exec form (``args``) has no shell."""
        return None if "args" in handler else self

    def reference_for(self, selector: str, *, quote: str) -> str | None:
        """Return the home reference for one command field, or ``None`` to stay absolute."""
        if quote == "'" or selector not in self.shell_selectors:
            return None
        return self.reference if _posix_shell_host() else None

    def anchor(self, path: Path, selector: str | None, *, quote: str) -> str:
        """Return the hook command spelling of absolute *path* for one command field.

        ``selector`` is the command field, or Claude's ``shell`` value (``None``
        means the default shell form). Paths stay absolute unless the field is
        shell-executed and *path* lives under the current home directory.
        """
        reference = self.reference_for(selector or "command", quote=quote)
        if reference is None:
            return str(path)
        try:
            relative = path.relative_to(Path.home().resolve())
        except ValueError:
            # A custom root such as CLAUDE_CONFIG_DIR outside home stays absolute.
            return str(path)
        return f"{reference}/{relative.as_posix()}"


@dataclass(frozen=True)
class PrimitiveMapping:
    """Where a single primitive type is deployed in a target tool."""

    subdir: str
    """Subdirectory under the target root (e.g. ``"rules"``, ``"agents"``)."""

    extension: str
    """File extension or suffix for deployed files
    (e.g. ``".mdc"``, ``".agent.md"``)."""

    format_id: str
    """Opaque tag used by integrators to select the right
    content transformer (e.g. ``"cursor_rules"``)."""

    deploy_root: str | None = None
    """Override *root_dir* for this primitive only.

    When set, integrators use ``deploy_root`` instead of
    ``target.root_dir`` to compute the deploy directory.
    For example, Codex skills deploy to ``.agents/`` (cross-tool
    directory) rather than ``.codex/``.  Default ``None`` preserves
    existing behavior for all other targets.
    """

    output_compare: bool = False
    """Whether this primitive's deployed file is a format-transform of its
    source, so the integrator must adopt/collision-check against the
    rendered *output* rather than the source bytes.

    This is the single source of truth for the rule-dir formats
    (``cursor_rules``, ``claude_rules``, ``windsurf_rules``, ``kiro_steering``).  When ``True``:

    * The deployed file is never byte-identical to its source, so a
      source-based adopt always misses (apm#1662).  The integrator instead
      compares against the rendered output and (re)writes when stale.
    * Ownership uses the shared collision decision: a ``managed_files`` path
      is rewritten, while an unmanaged differing file is user-authored and
      is skipped unless ``--force``.
    * The deployed filename is renamed from ``<x>.instructions.md`` to
      ``<x>{extension}``.

    Adding a future format-transformed rule type requires two coordinated
    edits: set ``output_compare=True`` here (add the ``format_id`` to
    ``RULE_FORMATS``) *and* add the matching ``_convert_to_*`` branch to
    :meth:`InstructionIntegrator._render_instruction`, which dispatches on the
    ``format_id`` to perform the transform.
    """

    prompt_fields: tuple[str, ...] = ()
    """Documented prompt-bearing fields in structured native primitives."""

    def __post_init__(self) -> None:
        """Keep ``output_compare`` and :data:`RULE_FORMATS` in lockstep.

        A rule ``format_id`` that transforms its source MUST compare against
        the rendered output; otherwise the integrator would fall through to a
        verbatim copy and silently deploy untransformed content (apm#1662).
        The converse is also enforced so the canonical set stays the one home
        for "which formats transform".
        """
        is_rule = self.format_id in RULE_FORMATS
        if is_rule and not self.output_compare:
            raise ValueError(
                f"PrimitiveMapping(format_id={self.format_id!r}) is a rule "
                f"format ({sorted(RULE_FORMATS)}) and must set "
                "output_compare=True; otherwise its source is deployed "
                "untransformed."
            )
        if self.output_compare and not is_rule:
            raise ValueError(
                f"PrimitiveMapping(format_id={self.format_id!r}) sets "
                "output_compare=True but is not a known rule format "
                f"({sorted(RULE_FORMATS)}); add it to RULE_FORMATS and a "
                "_render_instruction branch, or unset output_compare."
            )


@dataclass(frozen=True)
class TargetProfile:
    """Capabilities and layout of a single target tool."""

    capability: TargetCapability
    """Command-facing metadata for this native deployment profile."""

    root_dir: str
    """Top-level directory in the workspace (e.g. ``".github"``)."""

    primitives: dict[str, PrimitiveMapping]
    """Mapping from APM primitive name -> deployment spec.

    Only primitives listed here are deployed to this target.
    """

    auto_create: bool = True
    """Create *root_dir* if it does not exist (used during fallback or
    explicit ``--target`` selection)."""

    detect_by_dir: bool = True
    """If ``True``, only deploy when *root_dir* already exists."""

    # -- user-scope metadata --------------------------------------------------

    user_supported: bool | str = False
    """Whether this target supports user-scope (``~/``) deployment.

    * ``True``  -- fully supported (all primitives work at user scope).
    * ``"partial"`` -- some primitives work, others do not.
    * ``False`` -- not supported at user scope.
    """

    user_root_dir: str | None = None
    """Override for *root_dir* at user scope.

    When ``None`` the normal *root_dir* is used at both project and user
    scope.  Set this when the tool reads from a different directory at
    user level (e.g. Copilot CLI uses ``~/.copilot/`` instead of
    ``~/.github/``).
    """

    unsupported_user_primitives: tuple[str, ...] = ()
    """Primitives that are **not** available at user scope even when the
    target itself is partially supported."""

    user_primitive_overrides: dict[str, PrimitiveMapping] | None = None
    """Primitive mapping overrides applied at user scope only.

    When set, these entries replace the corresponding entries in
    ``primitives`` after ``unsupported_user_primitives`` filtering in
    ``for_scope(user_scope=True)``.

    Use this when a primitive must be deployed to a *different* location
    or via a *different* transform at user scope than at project scope.
    """

    include_scoped_in_user_root_context: bool = False
    """Whether user-root compilation preserves ``applyTo`` instructions.

    Root-context targets normally compile only global instructions because
    their user configuration has no scoped representation.  Set this only for
    targets whose root context supports explicit file-pattern sections.
    Consumers must read this scope-resolved policy instead of branching on a
    target name.
    """

    user_root_resolver: Callable[[], Path | None] | None = None
    """Optional callable that resolves the deploy root at runtime.

    When set, ``for_scope(user_scope=True)`` calls this resolver instead of
    using a static ``user_root_dir``.  If the resolver returns ``None``
    the target is unavailable in the current environment (same semantics
    as ``user_supported=False``).

    The callable must be hashable by reference (plain function or
    staticmethod) so ``frozen=True`` is preserved.
    """

    resolved_deploy_root: Path | None = None
    """Absolute deploy root populated by ``for_scope()`` when
    ``user_root_resolver`` returns a concrete ``Path``.

    Downstream code uses ``deploy_path()`` to route filesystem I/O
    through this root instead of ``project_root / root_dir``.
    """

    scope_invariant_resolver: bool = False
    """When True, ``user_root_resolver`` runs in BOTH project and user
    scope (the resolved deploy root does not depend on install intent).

    Set this for targets whose deploy root is a user-machine resource
    that exists regardless of who triggered the install -- e.g.
    ``copilot-app`` (the GitHub Copilot desktop App's SQLite DB at
    ``~/.copilot/data.db`` is the same path whether a team-shared
    workflow comes in via project ``apm.yml`` or user-scope ``--global``).

    Contrast with cowork, where the OneDrive deploy root only makes
    sense at user scope; project-scope cowork is intentionally rejected.
    """

    user_scope: bool = field(default=False, compare=False)
    """Whether ``for_scope(user_scope=True)`` produced this profile.

    The declared install scope travels with the scoped target, so an owner
    that receives the target applies that scope's policy (#5587); it is never
    inferred from whether the deploy root is HOME. Excluded from equality.
    """

    generated_files: tuple[str, ...] = ()
    """Additional generated files associated with this target.

    These are compile-time outputs that live at the target root but are not
    deployed via primitive integrators, e.g. Copilot's root
    ``copilot-instructions.md`` file.
    """

    # -- subsystem-specific metadata (single source of truth) -----------------
    #
    # The four fields below centralize per-target knowledge that previously
    # lived in scattered module-local dicts and ``if/elif`` chains
    # (see ``bundle/lockfile_enrichment.py``, ``core/conflict_detector.py``,
    # ``commands/compile/cli.py``, ``install/services.py``).  Adding a new
    # target now requires only a single ``KNOWN_TARGETS`` entry.

    pack_prefixes: tuple[str, ...] = ()
    """Path prefixes that identify this target's deployed files when packing.

    When empty, ``bundle.lockfile_enrichment`` derives ``(f"{root_dir}/",)``
    from :attr:`root_dir`.  Override only when the target deploys to multiple
    top-level directories (e.g. Codex deploys both ``.codex/`` and
    ``.agents/``).
    """

    user_hook_home_reference: UserHookHomeReference | None = None
    """Verified shell execution that lets user-scope hook commands anchor to home.

    ``None`` keeps today's absolute user-scope hook paths. Enable only with a
    citation to the harness's current official hook documentation.
    """

    hooks_config_display: str | None = None
    """Human-readable path shown in the install log for hooks integration.

    e.g. ``".claude/settings.json"`` for Claude (hooks merge into a settings
    file rather than landing in their own subdir).  When ``None``, the
    install log falls back to the generic ``"{root}/{subdir}/"`` formula.
    """

    external_locator_encoder: Callable[[Path, Path], str] | None = None
    """Encode managed-root paths that require a native lockfile URI."""

    external_locator_decoder: Callable[[str, Path], Path] | None = None
    """Decode a native lockfile URI below the managed deployment root."""

    lockfile_uri_schemes: tuple[str, ...] = ()
    """URI prefixes governed by this target during reconciliation."""

    native_plugin_settings: str | None = None
    """Project settings file that natively activates plugins (OpenAPM 8.5.11 A1-A5)."""

    trust_hint: str | None = None
    """``[i]`` line a project install prints when the harness requires project trust."""

    mcp_json: McpJsonSpec | None = None
    """MCP config written as a JSON ``mcpServers`` file at the scope root, if any."""

    hosts_agent_plugins: bool = False
    """Whether this target natively registers Agent Plugins v1 packages (OpenAPM 8.5.7)."""

    pack_cross_map: tuple[tuple[str, str], ...] = ()
    """Pack-time ``(from, to)`` prefix equivalences for skills and agents (from ``.github/``)."""

    governance_dirs: tuple[str, ...] = ()
    """Project dirs the ``unmanaged_files`` policy scans by default."""

    @property
    def name(self) -> str:
        """Return the canonical native target name."""
        return self.capability.name

    @property
    def compile_family(self) -> str | None:
        """Return the compiler family declared by the capability catalog."""
        return self.capability.compile_family

    @property
    def requires_flag(self) -> str | None:
        """Return the experimental feature flag declared by the catalog."""
        return self.capability.experimental_flag

    @property
    def prefix(self) -> str:
        """Return the path prefix for this target (e.g. ``".github/"``).

        Used by ``validate_deploy_path`` and ``partition_managed_files``.
        """
        return f"{self.root_dir}/"

    @property
    def effective_pack_prefixes(self) -> tuple[str, ...]:
        """Return the path prefixes used by pack-time file filtering.

        Falls back to ``(self.prefix,)`` plus every primitive ``deploy_root``
        directory (e.g. ``.agents/skills/``) when :attr:`pack_prefixes` is
        empty, so most targets need not override the field explicitly (#4202).
        """
        if self.pack_prefixes:
            return self.pack_prefixes
        prefixes = [self.prefix]
        for mapping in self.primitives.values():
            if mapping.deploy_root:
                prefix = f"{mapping.deploy_root}/{mapping.subdir}/"
                if prefix not in prefixes:
                    prefixes.append(prefix)
        return tuple(prefixes)

    def supports(self, primitive: str) -> bool:
        """Return ``True`` if this target accepts *primitive*."""
        return primitive in self.primitives

    @property
    def skills_only(self) -> bool:
        """Return ``True`` when skills are the only primitive this target deploys."""
        return set(self.primitives) == {"skills"}

    @property
    def materializes_root(self) -> bool:
        """Whether install creates this root up front: only a detected root (#4132)."""
        return self.detect_by_dir and not self.skills_only

    def effective_root(self, user_scope: bool = False) -> str:
        """Return the root directory for the given scope.

        At user scope, returns *user_root_dir* when set, otherwise
        falls back to the standard *root_dir*.
        """
        if user_scope and self.user_root_dir:
            return self.user_root_dir
        return self.root_dir

    @property
    def project_scope_supported(self) -> bool:
        """False for a dynamic user-only root (Cowork): install refuses it at project scope."""
        return self.user_root_resolver is None or self.scope_invariant_resolver

    @property
    def managed_deploy_root(self) -> Path | None:
        """Return the resolved or absolute static deployment root."""
        if self.resolved_deploy_root is not None:
            return self.resolved_deploy_root
        root = Path(self.root_dir)
        return root if root.is_absolute() else None

    def supports_at_user_scope(self, primitive: str) -> bool:
        """Return ``True`` if *primitive* can be deployed at user scope."""
        if not self.user_supported:
            return False
        if primitive in self.unsupported_user_primitives:
            return False
        return primitive in self.primitives

    @property
    def skills_subdir(self) -> str:
        """Return the skills primitive's subdirectory name (e.g. ``skills``)."""
        return self.primitives["skills"].subdir

    @property
    def skills_rel_root(self) -> str:
        """Return the project-relative skills root (POSIX), e.g. ``.github/skills``.

        Single source of truth for where skills land: the skills mapping's
        ``deploy_root`` (or *root_dir*) joined with its ``subdir``.  Targets
        that name the subdir differently (``agent-data/workflows``) are
        honoured without any per-target branching.
        """
        mapping = self.primitives["skills"]
        # Canonical spelling: a root of "." (CLAUDE_CONFIG_DIR=$HOME) is "skills".
        return posixpath.normpath(f"{mapping.deploy_root or self.root_dir}/{self.skills_subdir}")

    def skills_deploy_path(self, project_root: Path) -> Path:
        """Return the actual skills root for static and resolved dynamic targets."""
        if self.resolved_deploy_root is not None:
            return self.deploy_path(project_root)
        return project_root / self.skills_rel_root

    def deploy_path(self, project_root: Path, *parts: str) -> Path:
        """Return the filesystem path for deployment.

        When ``resolved_deploy_root`` is set (dynamic-root targets like
        cowork), the path is rooted there.  Otherwise falls back to the
        standard ``project_root / root_dir`` pattern.

        Args:
            project_root: Workspace or home directory root.
            *parts: Additional path segments (e.g. ``"skills"``, ``"my-skill"``).
        """
        if self.resolved_deploy_root is not None:
            return (
                self.resolved_deploy_root.joinpath(*parts) if parts else self.resolved_deploy_root
            )
        base = project_root / self.root_dir
        return base.joinpath(*parts) if parts else base

    def encode_external_locator(self, path: Path) -> str | None:
        """Encode a managed-root path through the target adapter."""
        deploy_root = self.managed_deploy_root
        if self.external_locator_encoder is None or deploy_root is None:
            return None
        return self.external_locator_encoder(path, deploy_root)

    def decode_external_locator(self, locator: str, deploy_root: Path) -> Path | None:
        """Decode a managed native locator through the target adapter."""
        if self.external_locator_decoder is None:
            return None
        return self.external_locator_decoder(locator, deploy_root)

    def for_scope(self, user_scope: bool = False) -> TargetProfile | None:
        """Return a scope-resolved copy of this profile.

        When *user_scope* is ``False``, returns ``self`` unchanged.

        When *user_scope* is ``True``:
        - If ``user_root_resolver`` is set, calls it.  Returns ``None``
          when the resolver returns ``None`` (target unavailable).
          Otherwise returns a copy with ``resolved_deploy_root`` set and
          primitives filtered for user scope.
        - Returns ``None`` if this target does not support user scope.
        - Otherwise returns a frozen copy with ``root_dir`` set to
          ``user_root_dir`` (or left unchanged when ``user_root_dir``
          is ``None``) and ``primitives`` filtered to exclude entries
          listed in ``unsupported_user_primitives``.

        This is the **single place** where scope resolution happens.
        All downstream code reads ``target.root_dir`` directly.
        """
        if not user_scope:
            # Most targets have no project-scope resolver work to do.
            # The scope_invariant_resolver opt-in lets a target whose
            # deploy root is a user-machine resource (e.g. copilot-app's
            # ~/.copilot/data.db) populate resolved_deploy_root even when
            # the install intent is project-scope. Downstream lockfile
            # enrichment then routes via the dynamic-root URI path.
            if self.scope_invariant_resolver and self.user_root_resolver is not None:
                resolved_root = self.user_root_resolver()
                if resolved_root is None:
                    return None
                from dataclasses import replace

                return replace(self, resolved_deploy_root=resolved_root)
            return self

        from dataclasses import replace

        # --- dynamic-root resolver path (cowork) ---
        if self.user_root_resolver is not None:
            resolved_root = self.user_root_resolver()
            if resolved_root is None:
                return None
            if self.unsupported_user_primitives:
                filtered = {
                    k: v
                    for k, v in self.primitives.items()
                    if k not in self.unsupported_user_primitives
                }
            else:
                filtered = self.primitives
            if self.user_primitive_overrides:
                merged = dict(filtered)
                merged.update(self.user_primitive_overrides)
                filtered = merged
            return replace(
                self,
                primitives=filtered,
                resolved_deploy_root=resolved_root,
                user_scope=True,
            )

        if not self.user_supported:
            return None

        new_root = self.user_root_dir or self.root_dir
        generated_files = self.generated_files

        # Copilot's ``generated_files`` (``copilot-instructions.md``) is a
        # compile-time output produced by the compiler against the fixed
        # project root; it has no user-scope equivalent, so drop it here
        # rather than let it leak into user-scope lockfile/drift tracking.
        if self.name == "copilot":
            generated_files = ()

        # Claude Code (CLAUDE_CONFIG_DIR), Hermes (HERMES_HOME), Codex
        # (CODEX_HOME) and Copilot CLI (COPILOT_HOME) relocate their user
        # home; mirror that at user scope so `apm install -g` and
        # `apm compile --global` land where the tool reads.
        if self.name in USER_ROOT_VARIABLES:
            configured = configured_user_root(self.name)
            if configured is None:
                new_root = _default_user_dir(self.name)
            else:
                # ``resolve`` collapses ``..`` so traversal segments cannot
                # leak into ``root_dir`` and escape ``project_root / root_dir``.
                abs_path = _resolve_configured_root(configured)
                home = Path.home().resolve(strict=False)
                try:
                    # Keep ``root_dir`` home-relative so cleanup prefix matching holds.
                    new_root = abs_path.relative_to(home).as_posix()
                except ValueError:
                    # Fallback: when the user-root variable points outside $HOME we
                    # store an absolute path. ``pathlib.Path / <absolute>`` is
                    # ``<absolute>`` so deploy + cleanup write to the right
                    # place. The lockfile path translator treats an absolute
                    # ``root_dir`` as a dynamic root.
                    new_root = str(abs_path)

        if self.unsupported_user_primitives:
            filtered = {
                k: v
                for k, v in self.primitives.items()
                if k not in self.unsupported_user_primitives
            }
        else:
            filtered = self.primitives

        if self.user_primitive_overrides:
            merged = dict(filtered)
            merged.update(self.user_primitive_overrides)
            filtered = merged

        return replace(
            self,
            root_dir=new_root,
            primitives=filtered,
            generated_files=generated_files,
            user_scope=True,
        )


# ------------------------------------------------------------------
# Runtime -> canonical target alias map
# ------------------------------------------------------------------
#
# Several runtime identifiers used at the MCP-config layer (e.g. ``vscode``,
# ``agents``) emit configuration that lands inside the ``copilot`` target's
# tree.  The MCP gate (``mcp_integrator._gate_project_scoped_runtimes``) and
# the explicit-target resolution branch in :func:`active_targets` both need
# to map runtime -> canonical-target name in the same way.  Hold the table
# in one place to prevent the two sites drifting -- a silent drift would
# strip a runtime even when its canonical target is active (the same class
# of bug as #1335).
RUNTIME_TO_CANONICAL_TARGET: dict[str, str] = {
    runtime: capability.primitive_profile
    for capability in TARGET_CAPABILITIES.values()
    if capability.primitive_profile is not None
    for runtime in capability.runtimes
}


# ------------------------------------------------------------------
# Known targets
# ------------------------------------------------------------------

KNOWN_TARGETS: dict[str, TargetProfile] = {
    # Agent-skills: cross-client shared skills directory (.agents/skills/).
    # Skills primitive only -- no agents, hooks, or commands.
    # Not auto-detected (detect_by_dir=False) because .agents/ is shared by
    # multiple tools (Codex, etc.). Explicit --target agent-skills only.
    "agent-skills": TargetProfile(
        capability=TARGET_CAPABILITIES["agent-skills"],
        root_dir=".agents",
        primitives={
            "skills": PrimitiveMapping(
                "skills",
                "/SKILL.md",
                "skill_standard",
            ),
        },
        auto_create=True,
        detect_by_dir=False,
        user_supported=True,
        user_root_dir=".agents",
        generated_files=(),
        pack_cross_map=((".github/skills/", ".agents/skills/"),),
    ),
    # Antigravity CLI (agy) -- Google's Gemini-derived agentic CLI.
    # Workspace config lives under the cross-tool .agents/ root (the same
    # shared root used for agent skills); Antigravity has no unique
    # workspace directory of its own, so this target is EXPLICIT-ONLY --
    # never auto-detected and not part of `--target all` -- modelled on
    # the agent-skills target.
    # Rules are native markdown under .agents/rules/ with trigger/globs
    # frontmatter mapped from instruction applyTo patterns.
    # Skills use the cross-tool .agents/skills/ standard.
    # Hooks merge into a single .agents/hooks.json file in Antigravity's
    # OWN native schema (PreToolUse/PostToolUse/PreInvocation/
    # PostInvocation/Stop), NOT the Gemini settings.json hook schema.
    # MCP servers live in a dedicated .agents/mcp_config.json (written by
    # AntigravityClientAdapter), NOT settings.json.
    # Antigravity has no TOML command surface (legacy Gemini commands
    # convert to skills upstream), so there is no commands primitive.
    # User scope: skills -> ~/.gemini/config/skills/ (read by the
    # Antigravity App, CLI and IDE); MCP -> ~/.gemini/config/mcp_config.json
    # (handled by the adapter). Skills recorded under the retired
    # ~/.gemini/antigravity-cli/ root are cleaned up as stale managed files.
    # Instructions/hooks are not offered at user scope because Antigravity
    # spreads them across heterogeneous ~/.gemini/ subdirs.
    # Compile family is "agents" (emits AGENTS.md, not GEMINI.md).
    # Ref: https://antigravity.google/docs/cli-using
    # Ref: https://antigravity.google/docs/skills
    # Ref: https://antigravity.google/docs/hooks
    # Ref: https://antigravity.google/docs/mcp
    "antigravity": TargetProfile(
        capability=TARGET_CAPABILITIES["antigravity"],
        root_dir=".agents",
        primitives={
            "instructions": PrimitiveMapping(
                "rules", ".md", "antigravity_rules", output_compare=True
            ),
            "skills": PrimitiveMapping(
                "skills",
                "/SKILL.md",
                "skill_standard",
            ),
            "hooks": PrimitiveMapping("", "hooks.json", "antigravity_hooks"),
        },
        auto_create=True,
        detect_by_dir=False,
        user_supported="partial",
        user_root_dir=".gemini/config",
        unsupported_user_primitives=("instructions", "hooks"),
        hooks_config_display=".agents/hooks.json",
    ),
    # Claude Code -- the user-level config directory is whatever
    # ``CLAUDE_CONFIG_DIR`` points to (default ``~/.claude``).  The env
    # var override is honored by ``for_scope(user_scope=True)``.
    # All primitives are supported at user scope.
    # Ref: https://docs.anthropic.com/en/docs/claude-code/settings
    # Instructions deploy to <root>/rules/*.md with paths: frontmatter.
    # Ref: https://code.claude.com/docs/en/memory#organize-rules-with-claude%2Frules%2F
    "claude": TargetProfile(
        capability=TARGET_CAPABILITIES["claude"],
        root_dir=".claude",
        governance_dirs=(".claude",),
        primitives={
            "instructions": PrimitiveMapping(
                "rules",
                ".md",
                "claude_rules",
                output_compare=True,
            ),
            "agents": PrimitiveMapping("agents", ".md", "claude_agent"),
            "commands": PrimitiveMapping("commands", ".md", "claude_command"),
            "skills": PrimitiveMapping("skills", "/SKILL.md", "skill_standard"),
            "hooks": PrimitiveMapping("hooks", ".json", "claude_hooks"),
        },
        auto_create=False,
        detect_by_dir=True,
        user_supported=True,
        # Shell form runs through ``sh -c`` on macOS/Linux; exec form (``args``)
        # and ``shell: "powershell"`` do not expand ``$HOME``.
        user_hook_home_reference=UserHookHomeReference(
            shell_selectors=("command", "bash"),
            evidence="https://code.claude.com/docs/en/hooks",
        ),
        hooks_config_display=".claude/settings.json",
        native_plugin_settings=".claude/settings.json",
        pack_cross_map=(
            (".github/skills/", ".claude/skills/"),
            (".github/agents/", ".claude/agents/"),
        ),
    ),
    # Codex CLI: skills use the cross-tool .agents/ dir (agent skills standard),
    # agents are TOML under .codex/agents/, hooks merge into .codex/hooks.json.
    # Instructions are compile-only (AGENTS.md) -- not installed.  At user
    # scope the root honors CODEX_HOME (default ~/.codex) via for_scope().
    "codex": TargetProfile(
        capability=TARGET_CAPABILITIES["codex"],
        root_dir=".codex",
        primitives={
            "agents": PrimitiveMapping(
                "agents", ".toml", "codex_agent", prompt_fields=("developer_instructions",)
            ),
            "skills": PrimitiveMapping(
                "skills",
                "/SKILL.md",
                "skill_standard",
                deploy_root=".agents",
            ),
            "hooks": PrimitiveMapping("", "hooks.json", "codex_hooks"),
        },
        auto_create=False,
        detect_by_dir=True,
        user_supported="partial",
        pack_prefixes=(".codex/", ".agents/"),
        hooks_config_display=".codex/hooks.json",
        pack_cross_map=(
            (".github/skills/", ".agents/skills/"),
            (".github/agents/", ".codex/agents/"),
        ),
    ),
    # Copilot (GitHub) -- at user scope, Copilot CLI reads ~/.copilot/
    # instead of ~/.github/. Copilot CLI supports modular, path-scoped
    # instructions at user scope via ~/.copilot/instructions/**/*.instructions.md,
    # mirroring the project-scope .github/instructions/ layout.
    # Ref: https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/add-custom-instructions
    "copilot": TargetProfile(
        capability=TARGET_CAPABILITIES["copilot"],
        root_dir=".github",
        governance_dirs=(".github/agents", ".github/instructions", ".github/hooks"),
        primitives={
            "instructions": PrimitiveMapping(
                "instructions", ".instructions.md", "github_instructions"
            ),
            "prompts": PrimitiveMapping("prompts", ".prompt.md", "github_prompt"),
            "agents": PrimitiveMapping("agents", ".agent.md", "github_agent"),
            "skills": PrimitiveMapping(
                "skills",
                "/SKILL.md",
                "skill_standard",
                deploy_root=".agents",
            ),
            "hooks": PrimitiveMapping("hooks", ".json", "github_hooks"),
            "canvas": PrimitiveMapping("extensions", "", "copilot_canvas"),
        },
        auto_create=True,
        detect_by_dir=True,
        # "partial": instructions deploy modularly under
        # ~/.copilot/instructions/ (restored above), but prompts/agents/
        # skills/canvas have no documented Copilot CLI user-scope
        # surface yet, so the target is not "True" (fully) supported.
        user_supported="partial",
        user_root_dir=".copilot",
        # Copilot CLI loads ~/.copilot/hooks/*.json; ``bash`` is the Unix shell
        # command and ``command`` the cross-platform one. PowerShell expands
        # ``$HOME`` too, and an absolute POSIX path never resolves on Windows,
        # so ``powershell`` anchors on a POSIX host as well (#5904).
        # ``exec``/``args`` bypass the shell and stay absolute.
        user_hook_home_reference=UserHookHomeReference(
            shell_selectors=("command", "bash", "powershell"),
            evidence="https://docs.github.com/en/copilot/reference/hooks-reference",
        ),
        generated_files=("copilot-instructions.md",),
        native_plugin_settings=".github/copilot/settings.json",
        hosts_agent_plugins=True,
        pack_cross_map=(
            (".claude/skills/", ".github/skills/"),
            (".claude/agents/", ".github/agents/"),
        ),
    ),
    # GitHub Copilot desktop App -- experimental, user-scope only.
    # Prompts whose frontmatter carries workflow-shape keys (``interval``,
    # ``schedule_hour``, ``schedule_day``) are installed as rows in the
    # app's ``workflows`` table at ``~/.copilot/data.db``.  ``mode`` /
    # ``model`` / ``reasoning_effort`` are optional fields on a workflow
    # but do NOT mark a plain prompt as a workflow (they overload with
    # plain VSCode / Copilot slash-command prompts).  No files are
    # written under the deploy root; the synthetic root is only used so
    # the existing target machinery can address rows via the
    # ``copilot-app-db://workflows/<id>`` lockfile URI scheme.
    "copilot-app": TargetProfile(
        capability=TARGET_CAPABILITIES["copilot-app"],
        root_dir="copilot-app",  # display grouping placeholder only
        primitives={
            "prompts": PrimitiveMapping(
                "workflows",
                ".prompt.md",
                "prompt_standard",
            ),
        },
        auto_create=False,
        detect_by_dir=False,
        user_supported=True,
        user_root_resolver=lambda: _resolve_copilot_app_root(),
        scope_invariant_resolver=True,
        external_locator_encoder=lambda path, _deploy_root: _encode_copilot_app_locator(path),
        lockfile_uri_schemes=("copilot-app-db://",),
    ),
    # Microsoft 365 Copilot (Cowork) -- experimental, user-scope only.
    # Skills are deployed to <OneDrive>/Documents/Cowork/skills/.
    # The deploy root is resolved dynamically at runtime via
    # copilot_cowork_paths.resolve_copilot_cowork_skills_dir().
    # Non-skill primitives are not supported.
    "copilot-cowork": TargetProfile(
        capability=TARGET_CAPABILITIES["copilot-cowork"],
        root_dir="copilot-cowork",  # display grouping placeholder only
        primitives={
            "skills": PrimitiveMapping(
                "skills",
                "/SKILL.md",
                "skill_standard",
            ),
        },
        auto_create=False,
        detect_by_dir=False,
        user_supported=True,
        user_root_resolver=lambda: _resolve_copilot_cowork_root(),
        external_locator_encoder=lambda path, deploy_root: _encode_cowork_locator(
            path, deploy_root
        ),
        external_locator_decoder=lambda locator, deploy_root: _decode_cowork_locator(
            locator, deploy_root
        ),
        lockfile_uri_schemes=("cowork://",),
    ),
    # Cursor -- at user scope, ~/.cursor/ supports instructions, skills,
    # agents, commands, hooks, and MCP.  Rules are file-backed at user
    # scope: Cursor 2.1+ includes ~/.cursor/rules/*.mdc in context; the
    # Settings UI "User Rules" surface is separate and not managed here.
    # The same cursor_rules transform applies at both project and user scope.
    # Ref: https://cursor.com/docs/rules
    # Ref: https://cursor.com/changelog/2-1
    "cursor": TargetProfile(
        capability=TARGET_CAPABILITIES["cursor"],
        root_dir=".cursor",
        governance_dirs=(".cursor/rules",),
        primitives={
            "instructions": PrimitiveMapping(
                "rules",
                ".mdc",
                "cursor_rules",
                output_compare=True,
            ),
            "agents": PrimitiveMapping("agents", ".md", "cursor_agent"),
            # TODO(cursor-command-format): track via dedicated issue once
            # filed.  Cursor command deployment reuses the shared command
            # transformer (claude_command), which preserves only the
            # supported common frontmatter subset (description,
            # allowed-tools, model, argument-hint, input).  Switch to a
            # dedicated "cursor_command" format when the integrator
            # implements a Cursor-specific writer that preserves
            # Cursor-specific prompt metadata (author, mcp, parameters,
            # ...) verbatim.  Dropped keys are surfaced via
            # diagnostics.warn() at install time -- see
            # command_integrator.
            "commands": PrimitiveMapping("commands", ".md", "claude_command"),
            "skills": PrimitiveMapping(
                "skills",
                "/SKILL.md",
                "skill_standard",
                deploy_root=".agents",
            ),
            "hooks": PrimitiveMapping("hooks", ".json", "cursor_hooks"),
        },
        auto_create=False,
        detect_by_dir=True,
        user_supported=True,
        user_root_dir=".cursor",
        hooks_config_display=".cursor/hooks.json",
        pack_cross_map=(
            (".github/skills/", ".agents/skills/"),
            (".github/agents/", ".cursor/agents/"),
        ),
    ),
    # Devin CLI and Devin Desktop (Devin Local) -- .devin/ is the workspace
    # config directory, and ~/.config/devin/ ($XDG_CONFIG_HOME/devin) is the
    # user-scope config directory.
    # Rules are markdown files under .devin/rules/ with trigger/globs
    # frontmatter (same schema as Windsurf rules).  Global user-scope rules
    # live at ~/.devin/rules/ or ~/.config/devin/AGENTS.md, so user-scope
    # instructions are excluded here and handled via compile (AGENTS.md).
    # Custom subagents are flat markdown files under .devin/agents/<name>.md
    # (and ~/.config/devin/agents/<name>.md at user scope).
    # Skills converge onto .agents/skills/<name>/SKILL.md at project scope
    # and ~/.config/devin/skills/<name>/SKILL.md at user scope.
    # Hooks merge into .devin/config.json (project) and
    # ~/.config/devin/config.json (user) under the "hooks" key.
    # MCP config lives at .devin/mcp_config.json (project) and
    # ~/.config/devin/mcp_config.json (user) using mcpServers JSON format.
    # Ref: https://docs.devin.ai/cli/extensibility/rules
    # Ref: https://docs.devin.ai/cli/extensibility/skills/overview
    # Ref: https://docs.devin.ai/cli/extensibility/hooks/overview
    # Ref: https://docs.devin.ai/cli/extensibility/mcp/configuration
    # Ref: https://docs.devin.ai/cli/subagents
    "devin": TargetProfile(
        capability=TARGET_CAPABILITIES["devin"],
        root_dir=".devin",
        governance_dirs=(".devin",),
        primitives={
            "instructions": PrimitiveMapping(
                "rules",
                ".md",
                "devin_rules",
                output_compare=True,
            ),
            "agents": PrimitiveMapping("agents", ".md", "devin_agent"),
            "skills": PrimitiveMapping(
                "skills",
                "/SKILL.md",
                "skill_standard",
                deploy_root=".agents",
            ),
            "hooks": PrimitiveMapping("hooks", ".json", "devin_hooks"),
        },
        auto_create=False,
        detect_by_dir=True,
        user_supported="partial",
        user_root_dir=".config/devin",
        unsupported_user_primitives=("instructions",),
        user_primitive_overrides={
            "skills": PrimitiveMapping("skills", "/SKILL.md", "skill_standard"),
        },
        user_hook_home_reference=UserHookHomeReference(
            shell_selectors=("command",),
            evidence="https://docs.devin.ai/cli/extensibility/hooks/overview",
        ),
        hooks_config_display=".devin/config.json",
        pack_prefixes=(".devin/", ".agents/"),
        pack_cross_map=(
            (".github/skills/", ".agents/skills/"),
            (".github/agents/", ".devin/agents/"),
        ),
        mcp_json=McpJsonSpec(
            adapter="apm_cli.adapters.client.devin:DevinClientAdapter",
            config_file="mcp_config.json",
            label="Devin",
            evidence_url="https://docs.devin.ai/cli/extensibility/mcp/configuration",
            allowed_keys=(
                "command",
                "args",
                "env",
                "disabled",
                "disabledTools",
                "url",
                "transport",
                "headers",
                "oauthClientId",
                "oauthClientSecret",
                "oauthResource",
                "oauthScopes",
            ),
        ),
    ),
    # Gemini CLI -- ~/.gemini/ is the documented user-level config directory.
    # Instructions are compile-only (GEMINI.md) -- Gemini CLI does not read
    # per-file rules from .gemini/rules/.
    # Commands are TOML files under .gemini/commands/.
    # Hooks merge into .gemini/settings.json (same pattern as Claude Code).
    # Agents are validated Markdown files under .gemini/agents/ (local
    # subagents; the frontmatter allowlist lives in agent_integrator.py).
    # Ref: https://geminicli.com/docs/cli/gemini-md/
    # Ref: https://geminicli.com/docs/reference/configuration/
    # Ref: https://github.com/google-gemini/gemini-cli/blob/v0.70.0/docs/core/subagents.md
    "gemini": TargetProfile(
        capability=TARGET_CAPABILITIES["gemini"],
        root_dir=".gemini",
        primitives={
            "agents": PrimitiveMapping("agents", ".md", "gemini_agent"),
            "commands": PrimitiveMapping(
                "commands", ".toml", "gemini_command", prompt_fields=("prompt",)
            ),
            "skills": PrimitiveMapping(
                "skills",
                "/SKILL.md",
                "skill_standard",
                deploy_root=".agents",
            ),
            "hooks": PrimitiveMapping("hooks", ".json", "gemini_hooks"),
        },
        auto_create=False,
        detect_by_dir=True,
        user_supported=True,
        user_root_dir=".gemini",
        # Hook ``command`` is "the shell command to execute".
        user_hook_home_reference=UserHookHomeReference(
            shell_selectors=("command",),
            evidence="https://geminicli.com/docs/hooks/reference/",
        ),
        hooks_config_display=".gemini/settings.json",
    ),
    # Grok Bot -- stable, explicit-only, skills-only target for the Grok Bot
    # agent runtime.  Grok Bot reads SKILL.md directories from
    # agent-data/workflows/<skill-name>/ at project scope and
    # ~/agent-data/workflows/<skill-name>/ at user scope.  Modelled on the
    # hermes/agent-skills targets: skills primitive only, no agents, hooks,
    # or commands.  Not auto-detected (detect_by_dir=False) since
    # agent-data/ is not shared with any other target's root_dir.
    "grok-bot": TargetProfile(
        capability=TARGET_CAPABILITIES["grok-bot"],
        root_dir="agent-data",
        primitives={
            "skills": PrimitiveMapping(
                "workflows",
                "/SKILL.md",
                "skill_standard",
            ),
        },
        auto_create=True,
        detect_by_dir=False,
        user_supported=True,
        user_root_dir="agent-data",
        pack_cross_map=((".github/skills/", "agent-data/workflows/"),),
    ),
    # Grok Build -- project and user configuration live under .grok/.
    # Grok reads AGENTS.md for compiled project context and supports native
    # rules, agents, legacy command markdown, and Agent Skills.
    # Ref: https://github.com/xai-org/grok-build/tree/main/crates/codegen/xai-grok-pager/docs/user-guide
    "grok-build": TargetProfile(
        capability=TARGET_CAPABILITIES["grok-build"],
        root_dir=".grok",
        primitives={
            "instructions": PrimitiveMapping("rules", ".md", "grok_rules"),
            "agents": PrimitiveMapping("agents", ".md", "grok_agent"),
            "commands": PrimitiveMapping("commands", ".md", "claude_command"),
            "skills": PrimitiveMapping("skills", "/SKILL.md", "skill_standard"),
        },
        auto_create=False,
        detect_by_dir=True,
        user_supported=True,
        user_root_dir=".grok",
        pack_cross_map=((".github/skills/", ".grok/skills/"), (".github/agents/", ".grok/agents/")),
    ),
    # Grok Cloud -- xAI docs verify project ``./.grok/skills/`` and user
    # ``~/.grok/skills/``.  Skills are the only deployed primitive.
    "grok-cloud": TargetProfile(
        capability=TARGET_CAPABILITIES["grok-cloud"],
        root_dir=".grok",
        primitives={
            "skills": PrimitiveMapping("skills", "/SKILL.md", "skill_standard"),
        },
        auto_create=True,
        detect_by_dir=False,
        user_supported=True,
        user_root_dir=".grok",
        pack_cross_map=((".github/skills/", ".grok/skills/"),),
    ),
    # Hermes agent (Nous Research) -- stable explicit-only. Hermes natively reads
    # the agentskills.io SKILL.md format and the AGENTS.md context-file
    # standard, both already emitted by APM, so skills + instructions reuse
    # the existing skill_standard / compile_family="agents" paths.  Skills
    # land in .agents/skills/ at project scope (read by Hermes via
    # skills.external_dirs) and ~/.hermes/skills/ at user scope.  MCP servers
    # are written separately by HermesClientAdapter to ~/.hermes/config.yaml.
    # $HERMES_HOME overrides the user-scope root (handled in for_scope).
    "hermes": TargetProfile(
        capability=TARGET_CAPABILITIES["hermes"],
        root_dir=".agents",
        primitives={
            "skills": PrimitiveMapping(
                "skills",
                "/SKILL.md",
                "skill_standard",
            ),
        },
        auto_create=True,
        detect_by_dir=False,
        user_supported=True,
        user_root_dir=".hermes",
        pack_cross_map=((".github/skills/", ".agents/skills/"),),
    ),
    # Kiro IDE/CLI v3 -- spec-driven development editor.
    # Agents are Markdown files under .kiro/agents/; identity derives from
    # the relative path (no redundant 'name' frontmatter field).
    # Steering files use Kiro frontmatter under .kiro/steering/.
    # Skills use the open Agent Skills SKILL.md layout under .kiro/skills/.
    # Hooks are individual JSON files under .kiro/hooks/.
    # CLI V3 prompts are body-only .md files; the filename stem is their name.
    # MCP config lives at .kiro/settings/mcp.json and ~/.kiro/settings/mcp.json.
    # Ref: https://kiro.dev/docs/custom-agents/ (accessed 2026-08-03)
    # Ref: https://kiro.dev/docs/steering/
    # Ref: https://kiro.dev/docs/skills/
    # Ref: https://kiro.dev/docs/hooks/
    # Ref: https://kiro.dev/docs/cli/chat/manage-prompts/
    "kiro": TargetProfile(
        capability=TARGET_CAPABILITIES["kiro"],
        root_dir=".kiro",
        governance_dirs=(".kiro",),
        primitives={
            "agents": PrimitiveMapping("agents", ".md", "kiro_agent"),
            "instructions": PrimitiveMapping(
                "steering",
                ".md",
                "kiro_steering",
                output_compare=True,
            ),
            "prompts": PrimitiveMapping("prompts", ".md", "kiro_prompt"),
            "skills": PrimitiveMapping("skills", "/SKILL.md", "skill_standard"),
            "hooks": PrimitiveMapping("hooks", ".json", "kiro_hooks"),
        },
        auto_create=False,
        detect_by_dir=True,
        user_supported=True,
        user_root_dir=".kiro",
        # Kiro CLI loads ~/.kiro/hooks/; command actions "run a shell command".
        # Only command/bash sources become that action without PowerShell.
        user_hook_home_reference=UserHookHomeReference(
            shell_selectors=("command", "bash"),
            evidence="https://kiro.dev/docs/hooks/actions/",
        ),
    ),
    # OpenClaw -- experimental, skills-only target for the OpenClaw agent
    # runtime (github.com/openclaw/openclaw).  OpenClaw reads SKILL.md
    # directories from several locations; APM deploys to:
    #   project scope: <workspace>/.agents/skills/ (agentskills.io standard,
    #                  OpenClaw priority-2 load path)
    #   user scope:    ~/.openclaw/skills/ (OpenClaw managed dir, priority-4)
    # At project scope the output is identical to the agent-skills target;
    # the --global user path is the distinguishing capability.
    # Ref: https://docs.openclaw.ai/tools/skills
    "openclaw": TargetProfile(
        capability=TARGET_CAPABILITIES["openclaw"],
        root_dir=".agents",
        primitives={
            "skills": PrimitiveMapping(
                "skills",
                "/SKILL.md",
                "skill_standard",
            ),
        },
        auto_create=True,
        detect_by_dir=False,
        user_supported=True,
        user_root_dir=".openclaw",
        pack_cross_map=((".github/skills/", ".agents/skills/"),),
    ),
    # OpenCode -- at user scope, ~/.config/opencode/ holds agents and commands.
    # Skills go to the shared ~/.agents/skills at both scopes: OpenCode reads it
    # (opencode.ai/docs/skills), so a separate copy would load twice (#5831).
    # OpenCode has no hooks concept, so "hooks" is excluded.
    "opencode": TargetProfile(
        capability=TARGET_CAPABILITIES["opencode"],
        root_dir=".opencode",
        governance_dirs=(".opencode",),
        primitives={
            "agents": PrimitiveMapping("agents", ".md", "opencode_agent"),
            "commands": PrimitiveMapping("commands", ".md", "opencode_command"),
            "skills": PrimitiveMapping(
                "skills",
                "/SKILL.md",
                "skill_standard",
                deploy_root=".agents",
            ),
        },
        auto_create=False,
        detect_by_dir=True,
        user_supported="partial",
        user_root_dir=".config/opencode",
        unsupported_user_primitives=("hooks",),
        include_scoped_in_user_root_context=True,
        pack_cross_map=(
            (".github/skills/", ".agents/skills/"),
            (".github/agents/", ".opencode/agents/"),
        ),
    ),
    # Pi coding agent v1.6.0 (_PI_DOCS); its MCP env row is in mcp_env_reference.py.
    "pi": TargetProfile(
        capability=TARGET_CAPABILITIES["pi"],
        root_dir=".pi",
        governance_dirs=(".pi",),
        primitives={
            "commands": PrimitiveMapping("prompts", ".md", "claude_command"),
            "skills": PrimitiveMapping(
                "skills", "/SKILL.md", "skill_standard", deploy_root=".agents"
            ),
        },
        auto_create=False,
        detect_by_dir=True,
        user_supported=True,
        user_root_dir=".pi/agent",
        user_primitive_overrides={
            "skills": PrimitiveMapping("skills", "/SKILL.md", "skill_standard"),
        },
        pack_cross_map=((".github/skills/", ".agents/skills/"),),
        trust_hint=(
            "Pi loads .agents/skills, .pi/prompts and .pi/mcp.json only after you "
            "trust this project (pi --approve, or accept Pi's trust prompt)."
        ),
        mcp_json=McpJsonSpec(
            adapter="apm_cli.adapters.client.pi:PiClientAdapter",
            config_file="mcp.json",
            label="Pi",
            evidence_url=_PI_DOCS + "mcp.md",
            allowed_keys=("command", "args", "env", "cwd", "type", "url", "headers"),
            name_equivalent=("-", "_"),
        ),
    ),
    # Windsurf/Cascade (now Devin Desktop) -- .windsurf/ is the workspace
    # config directory.
    # Rules are markdown files with trigger/globs frontmatter under .windsurf/rules/.
    # Skills converge onto the cross-tool .agents/skills/<name>/SKILL.md path
    # (deploy_root=".agents"), matching copilot/cursor/codex/gemini/opencode;
    # Devin's own docs also use .agents/skills/.  Rules, workflows, and hooks
    # stay under .windsurf/.
    # Cascade auto-invokes skills when the description frontmatter matches the
    # task -- this is the universal invocation mechanism, so windsurf does
    # NOT expose a separate ``agents`` primitive.  Package authors who want
    # their content to deploy to windsurf must declare it under
    # ``.apm/skills/<name>/SKILL.md`` (not under ``.apm/agents/``).
    # Workflows (~= commands) are markdown files under .windsurf/workflows/.
    # No hooks: Windsurf is now Devin Local, which reads project hooks only from
    # .devin/hooks.v1.json (docs.devin.ai/cli/extensibility/hooks/overview.md); it never
    # read the .windsurf/hooks.json APM used to write, so APM writes none (#6694).
    # At user scope, ~/.codeium/windsurf/ is used.  Global rules use a single
    # file (~/.codeium/windsurf/memories/global_rules.md) with a different
    # format, so "instructions" is excluded from user scope.
    # MCP config: ~/.codeium/windsurf/mcp_config.json (mcpServers JSON format).
    # Ref: https://docs.windsurf.com/windsurf/cascade/memories
    # Ref: https://docs.windsurf.com/windsurf/cascade/mcp
    "windsurf": TargetProfile(
        capability=TARGET_CAPABILITIES["windsurf"],
        root_dir=".windsurf",
        primitives={
            "instructions": PrimitiveMapping(
                "rules",
                ".md",
                "windsurf_rules",
                output_compare=True,
            ),
            "skills": PrimitiveMapping(
                "skills",
                "/SKILL.md",
                "skill_standard",
                deploy_root=".agents",
            ),
            "commands": PrimitiveMapping("workflows", ".md", "windsurf_workflow"),
        },
        auto_create=False,
        detect_by_dir=True,
        user_supported="partial",
        user_root_dir=".codeium/windsurf",
        unsupported_user_primitives=("instructions",),
        pack_prefixes=(".windsurf/", ".agents/"),
        pack_cross_map=(
            (".github/skills/", ".agents/skills/"),
            (".github/agents/", ".windsurf/skills/"),
        ),
    ),
}


def static_target_roots() -> frozenset[str]:
    """Top-level directories profiles deploy under; runtime-resolved roots are excluded."""
    return frozenset(
        root.split("/")[0]
        for profile in KNOWN_TARGETS.values()
        if profile.user_root_resolver is None
        for root in (
            profile.root_dir,
            *(
                mapping.deploy_root
                for mapping in profile.primitives.values()
                if mapping.deploy_root
            ),
        )
    )


def agent_plugin_host_names() -> tuple[str, ...]:
    """Targets that natively host Agent Plugins v1 packages, in registry order."""
    return tuple(name for name, profile in KNOWN_TARGETS.items() if profile.hosts_agent_plugins)


def encode_external_target_locator(target: object, path: Path) -> str | None:
    """Encode an external path using profile metadata.

    Lightweight target stand-ins used by compatibility callers inherit the
    canonical profile's adapter while supplying their own managed root.
    """
    if isinstance(target, TargetProfile):
        return target.encode_external_locator(path)
    name = getattr(target, "name", None)
    profile = KNOWN_TARGETS.get(name) if isinstance(name, str) else None
    deploy_root = getattr(target, "managed_deploy_root", None)
    if (
        profile is None
        or profile.external_locator_encoder is None
        or not isinstance(deploy_root, Path)
    ):
        return None
    return profile.external_locator_encoder(path, deploy_root)


def target_lockfile_uri_schemes(target: object) -> tuple[str, ...]:
    """Return governed URI schemes from canonical target metadata."""
    if isinstance(target, TargetProfile):
        return target.lockfile_uri_schemes
    name = getattr(target, "name", None)
    profile = KNOWN_TARGETS.get(name) if isinstance(name, str) else None
    return profile.lockfile_uri_schemes if profile is not None else ()


def default_governance_dirs() -> tuple[str, ...]:
    """The default ``unmanaged_files`` directories, in :data:`GOVERNANCE_SCAN_ORDER`."""
    return tuple(d for name in GOVERNANCE_SCAN_ORDER for d in KNOWN_TARGETS[name].governance_dirs)


def target_compile_family(target: object) -> str | None:
    """Return the compile family of a concrete or lightweight profile."""
    if isinstance(target, TargetProfile):
        return target.compile_family
    name = getattr(target, "name", None)
    profile = KNOWN_TARGETS.get(name) if isinstance(name, str) else None
    return profile.compile_family if profile is not None else None


def target_supports_primitive(target: object, primitive: str) -> bool:
    """Read primitive support from a concrete or lightweight profile."""
    primitives = getattr(target, "primitives", None)
    if isinstance(primitives, dict):
        return primitive in primitives
    name = getattr(target, "name", None)
    profile = KNOWN_TARGETS.get(name) if isinstance(name, str) else None
    return bool(profile and profile.supports(primitive))


def skills_root_prefixes() -> frozenset[str]:
    """Return every static project/user skills root (``<root>/<subdir>``, POSIX).

    Derived from :data:`KNOWN_TARGETS` via :attr:`TargetProfile.skills_rel_root`
    so callers recognising "a skill directory deployed by some target" never
    hard-code the ``skills`` directory name.  Dynamic-root targets are omitted
    (they use URI locators).
    """
    roots: set[str] = set()
    for profile in KNOWN_TARGETS.values():
        if not profile.supports("skills") or profile.user_root_resolver is not None:
            continue
        roots.add(profile.skills_rel_root)
        user_profile = scoped_profile_or_none(profile, user_scope=True)
        if user_profile is not None and user_profile.supports("skills"):
            roots.add(user_profile.skills_rel_root)
    return frozenset(roots)


def target_name_for_locator(locator: str) -> str | None:
    """Resolve a native target name from a registered locator URI."""
    for profile in KNOWN_TARGETS.values():
        if any(locator.startswith(scheme) for scheme in profile.lockfile_uri_schemes):
            return profile.name
    return None


def apply_legacy_skill_paths(profiles: list[TargetProfile]) -> list[TargetProfile]:
    """Reset ``deploy_root`` on every ``skills`` primitive to ``None``.

    When ``--legacy-skill-paths`` (or ``APM_LEGACY_SKILL_PATHS=1``) is
    active, this restores pre-convergence per-client routing so skills
    land in ``.github/skills/``, ``.cursor/skills/``, etc. instead of
    the default ``.agents/skills/``.

    Returns a NEW list of (possibly replaced) profiles — the global
    ``KNOWN_TARGETS`` dict is never mutated.
    """
    from dataclasses import replace

    result: list[TargetProfile] = []
    for profile in profiles:
        skills_pm = profile.primitives.get("skills")
        if skills_pm and skills_pm.deploy_root is not None:
            new_pm = PrimitiveMapping(
                subdir=skills_pm.subdir,
                extension=skills_pm.extension,
                format_id=skills_pm.format_id,
                deploy_root=None,
            )
            new_primitives = {**profile.primitives, "skills": new_pm}
            profile = replace(profile, primitives=new_primitives)
        result.append(profile)
    return result


def should_use_legacy_skill_paths() -> bool:
    """Return ``True`` when the ``APM_LEGACY_SKILL_PATHS`` env var is set.

    Recognised truthy values: ``1``, ``true``, ``yes`` (case-insensitive).
    """
    import os

    val = os.environ.get("APM_LEGACY_SKILL_PATHS", "").strip().lower()
    return val in ("1", "true", "yes")


def _resolve_copilot_cowork_root() -> Path | None:
    """Thin wrapper around ``copilot_cowork_paths.cowork_skills_dir()`` (once per command).

    Used as the ``user_root_resolver`` callable for the cowork target.
    Exceptions propagate to the caller (``for_scope`` / install pipeline).
    """
    from apm_cli.integration.copilot_cowork_paths import cowork_skills_dir

    return cowork_skills_dir()


def _resolve_copilot_app_root() -> Path | None:
    """Thin wrapper around ``copilot_app_db.resolve_copilot_app_root()``.

    Used as the ``user_root_resolver`` callable for the ``copilot-app``
    target.  Returns ``~/.copilot/`` only when the app's SQLite DB is
    present, so the target is invisible on machines without the app
    installed.
    """
    from apm_cli.integration.copilot_app_db import resolve_copilot_app_root

    return resolve_copilot_app_root()


def _is_flag_enabled(flag_name: str, *, create_config: bool = True) -> bool:
    """Check whether an experimental flag is enabled.

    Lazy import to avoid config I/O at module load time.
    """
    from apm_cli.core.experimental import is_enabled

    return is_enabled(flag_name, create_config=create_config)


def _flag_gated(profile: TargetProfile, *, create_config: bool = True) -> bool:
    """Return ``True`` if *profile* passes its flag gate (or has none)."""
    if profile.requires_flag is None:
        return True
    return _is_flag_enabled(profile.requires_flag, create_config=create_config)


def _root_prefixes(profile: TargetProfile) -> tuple[str, ...]:
    """Return the allow-list prefixes a target's own root contributes.

    A Claude user root equal to the deploy root (``CLAUDE_CONFIG_DIR=$HOME``)
    scopes to ``.``, and its paths record without a ``./`` segment (#5096).
    The root itself would then admit every path under it, so only the
    directories its primitives deploy into are allowed; anything else stays
    refused. Other home overrides at ``$HOME`` keep their ``./`` prefix.
    """
    if profile.name != "claude" or posixpath.normpath(profile.root_dir.replace("\\", "/")) != ".":
        return (profile.prefix,)
    return tuple(
        f"{posixpath.normpath(mapping.subdir)}/"
        for mapping in profile.primitives.values()
        if mapping.deploy_root is None and posixpath.normpath(mapping.subdir or ".") != "."
    )


def get_integration_prefixes(targets=None, *, user_scope: bool = False) -> tuple:
    """Return all known target root prefixes as a tuple.

    Used by ``BaseIntegrator.validate_deploy_path`` so the allow-list
    stays in sync with registered targets.

    When *targets* is provided, prefixes are derived from those
    (already scope-resolved) profiles.  Otherwise falls back to
    ``KNOWN_TARGETS`` for backward compatibility. When *user_scope* is
    true, that fallback also includes static ``user_root_dir`` prefixes and
    the profile root an environment variable in :data:`USER_ROOT_ENV_VARS`
    currently selects, so user-scope cleanup can reach the files it deployed.

    Includes prefixes from ``deploy_root`` overrides (e.g. ``.agents/``
    for Codex skills) so cross-root paths pass security validation.
    """
    source = targets if targets is not None else KNOWN_TARGETS.values()
    prefixes: list[str] = []
    seen: set[str] = set()
    if targets is None and user_scope:
        for profile in selected_user_profiles().values():
            for prefix in _root_prefixes(profile):
                if prefix not in seen:
                    seen.add(prefix)
                    prefixes.append(prefix)
    for t in source:
        # Dynamic-root targets (cowork) use cowork:// prefix in lockfile.
        # Check the *capability* (user_root_resolver is not None) rather
        # than the *run-time state* (resolved_deploy_root is not None).
        # The static KNOWN_TARGETS registry always has resolved_deploy_root
        # = None (the resolver fires only on per-install copies created by
        # for_scope()), but cleanup code passes targets=None which falls
        # back to the static registry.  Using the capability flag ensures
        # cowork:// entries pass prefix validation during cleanup/uninstall.
        if t.user_root_resolver is not None:
            from apm_cli.integration.copilot_cowork_paths import COWORK_LOCKFILE_PREFIX

            if COWORK_LOCKFILE_PREFIX not in seen:
                seen.add(COWORK_LOCKFILE_PREFIX)
                prefixes.append(COWORK_LOCKFILE_PREFIX)
            continue
        for prefix in _root_prefixes(t):
            if prefix not in seen:
                seen.add(prefix)
                prefixes.append(prefix)
        if targets is None and user_scope and t.user_root_dir is not None:
            user_prefix = f"{t.user_root_dir}/"
            if user_prefix not in seen:
                seen.add(user_prefix)
                prefixes.append(user_prefix)
        for m in t.primitives.values():
            if m.deploy_root is not None:
                dp = f"{m.deploy_root}/"
                if dp not in seen:
                    seen.add(dp)
                    prefixes.append(dp)
    return tuple(prefixes)


def selected_user_profiles() -> dict[str, TargetProfile]:
    """Return the user-scope profile each :data:`USER_ROOT_ENV_VARS` target selects.

    Without the variable the default root (``~/.claude``, ``~/.hermes``,
    ``~/.codex``, ``~/.copilot``) is the selected profile. A target whose
    variable cannot select a root (a relative value) is omitted so other
    targets' cleanup keeps working; commands that deploy to it still fail
    clearly.
    """
    profiles: dict[str, TargetProfile] = {}
    for name in USER_ROOT_VARIABLES:
        base = KNOWN_TARGETS.get(name)
        scoped = scoped_profile_or_none(base, user_scope=True) if base is not None else None
        if scoped is not None:
            profiles[name] = scoped
    return profiles


def user_scope_link_policy(user_scope: bool) -> AbstractContextManager[None]:
    """Enter the declared scope's link policy for one command (#5578, #5587)."""
    from apm_cli.integration.user_scope_links import enter_user_scope_link_policy

    return enter_user_scope_link_policy(user_scope)


def scoped_profile_or_none(profile: TargetProfile, *, user_scope: bool) -> TargetProfile | None:
    """Return ``profile.for_scope()`` for a scan that may include inactive targets.

    A user-root variable that cannot select a root (a relative
    ``CODEX_HOME`` or ``COPILOT_HOME``) makes only that target unresolvable: scans over
    :data:`KNOWN_TARGETS` or lockfile rows skip it, so Claude-only installs,
    uninstalls and skill cleanup keep working. Paths that deploy to the target
    (``resolve_targets``, ``apm compile --global``) call ``for_scope``
    directly and still fail clearly.
    """
    try:
        return profile.for_scope(user_scope=user_scope)
    except PathTraversalError:
        if not user_scope or profile.name not in USER_ROOT_VARIABLES:
            raise
        return None


def is_other_profile_path(profile: TargetProfile, value: str) -> bool:
    """Return True when *value* was deployed to another profile of *profile*.

    Profiles of a target listed in :data:`USER_ROOT_ENV_VARS` share one user
    lockfile, so its ``deployed_files`` can list paths under the roots of
    profiles other than the selected one.  Such a path is not stale for an
    install into the selected profile.  The check is a lexical prefix match
    against the selected root; it neither resolves nor follows symlinks.
    Separators are compared in POSIX form: an absolute root keeps native
    separators (``D:\\profiles\\b``) while lockfile values use ``/``.
    A project-scope profile whose root differs from its user root (Copilot's
    ``.github``) has no other profiles.
    """
    if profile.name not in USER_ROOT_VARIABLES or "://" in value:
        return False
    static = KNOWN_TARGETS.get(profile.name)
    if (
        static is not None
        and profile.root_dir == static.root_dir
        and static.effective_root(user_scope=True) != static.root_dir
    ):
        return False
    prefixes = tuple(
        prefix.replace("\\", "/") for prefix in get_integration_prefixes(targets=[profile])
    )
    return not value.replace("\\", "/").startswith(prefixes)


def _user_root_dir_exists(profile: TargetProfile, home: Path) -> bool:
    """Return whether *profile*'s user-scope root exists, honoring its user-root variable."""
    if profile.name in USER_ROOT_VARIABLES:
        return user_root_exists(profile.name)
    return (home / profile.effective_root(user_scope=True)).is_dir()


def active_targets_user_scope(
    explicit_target: str | list[str] | None = None,
    *,
    create_config: bool = True,
) -> list:
    """Return ``TargetProfile`` instances for user-scope deployment.

    Mirrors ``active_targets()`` but operates against ``~/`` and filters
    out targets that do not support user scope.

    Resolution order:

    1. **Explicit target** (``--target``): returns the matching profile(s)
       that support user scope.  ``"all"`` returns every user-capable
       target.  Validity is enforced upstream by
       :func:`apm_cli.core.target_detection.parse_target_field`; this
       function does not silently fall back when given unknown tokens.
    2. **Directory detection**: profiles whose ``effective_root(user_scope=True)``
       directory exists under ``~/``.
    3. **Fallback**: ``[copilot]`` -- same default as project scope.
    """
    from pathlib import Path

    home = Path.home()

    # --- explicit target ---
    if explicit_target:
        # See module docstring on the parse_target_field gate-keeping contract.
        raw = [explicit_target] if isinstance(explicit_target, str) else list(explicit_target)
        profiles: list = []
        seen: set = set()
        for t in raw:
            try:
                canonical = normalize_target_name(t)
            except KeyError:
                continue
            if canonical == "all":
                all_targets = {normalize_target_name(target) for target in expand_all("install")}
                all_targets.update(
                    capability.name
                    for capability in TARGET_CAPABILITIES.values()
                    if capability.experimental_flag is not None
                )
                return [
                    p
                    for p in KNOWN_TARGETS.values()
                    if p.name in all_targets
                    and not p.capability.explicit_only
                    and p.user_supported
                    and _flag_gated(p, create_config=create_config)
                ]
            profile = KNOWN_TARGETS.get(canonical)
            if (
                profile
                and profile.user_supported
                and _flag_gated(profile, create_config=create_config)
                and profile.name not in seen
            ):
                seen.add(profile.name)
                profiles.append(profile)
        return profiles

    # --- auto-detect by directory presence at ~/ ---
    # Targets with detect_by_dir=False (cowork) are never auto-detected.
    detected = [
        p
        for p in KNOWN_TARGETS.values()
        if p.user_supported
        and p.detect_by_dir
        and _flag_gated(p, create_config=create_config)
        and _user_root_dir_exists(p, home)
    ]
    if detected:
        return detected

    # --- fallback: copilot is the universal default ---
    return [KNOWN_TARGETS["copilot"]]


def active_targets(
    project_root,
    explicit_target: str | list[str] | None = None,
    *,
    create_config: bool = True,
) -> list:
    """Return the list of ``TargetProfile`` instances that should be
    deployed into *project_root*.

    Resolution order:

    1. **Explicit target** (``--target`` flag or ``apm.yml target:``):
       returns the matching profile(s).  ``"all"`` returns every known
       target.  Validity is enforced upstream by
       :func:`apm_cli.core.target_detection.parse_target_field`; unknown
       tokens never reach here, so this branch never silently falls back
       to ``[copilot]``.
    2. **Directory detection**: profiles whose ``root_dir`` already
       exists under *project_root*.
    3. **Fallback**: when nothing is detected, returns ``[copilot]``
       so greenfield projects get a default skills root.

    Args:
        project_root: The workspace root ``Path``.
        explicit_target: Canonical target name, list of canonical names,
            or ``"all"``/``None``.  ``None`` means auto-detect.
    """
    from pathlib import Path

    root = Path(project_root)

    # --- explicit target ---
    if explicit_target:
        # See module docstring on the parse_target_field gate-keeping contract.
        raw = [explicit_target] if isinstance(explicit_target, str) else list(explicit_target)
        profiles: list = []
        seen: set = set()
        for t in raw:
            try:
                canonical = normalize_target_name(t)
            except KeyError:
                continue
            if canonical == "all":
                # Exclude explicit-only targets (agent-skills) -- they must
                # be requested individually.
                # Exclude experimental targets (copilot-cowork) -- they must
                # be opted into explicitly via `--target copilot-cowork`,
                # matching the documented contract on EXPERIMENTAL_TARGETS in
                # core/target_detection.py. Including cowork in `all` for
                # project scope hits the unconditional project-scope gate in
                # phases/targets.py and aborts the entire install (#1185 b).
                all_targets = {normalize_target_name(target) for target in expand_all("install")}
                return [p for p in KNOWN_TARGETS.values() if p.name in all_targets]
            profile = KNOWN_TARGETS.get(canonical)
            if (
                profile
                and _flag_gated(profile, create_config=create_config)
                and profile.name not in seen
            ):
                seen.add(profile.name)
                profiles.append(profile)
        return profiles

    # --- auto-detect by directory presence ---
    # Targets with detect_by_dir=False (cowork) are never auto-detected.
    detected = [
        p
        for p in KNOWN_TARGETS.values()
        if p.detect_by_dir
        and _flag_gated(p, create_config=create_config)
        and (root / p.root_dir).is_dir()
    ]
    if detected:
        return detected

    # --- fallback: copilot is the universal default ---
    return [KNOWN_TARGETS["copilot"]]


class TargetRootObstructedError(PathTraversalError):
    """A project target root exists but is not a directory APM can deploy into.

    Shares the ``PathTraversalError`` family with a symlinked target root, so
    install surfaces it verbatim instead of as a resolution failure.
    """


def _validate_project_target_root(project_root: Path, profile: TargetProfile) -> Path:
    """Return a contained project target root without following symlinks.

    Every primitive deploy directory (``<root>/<subdir>``, honouring a
    mapping's ``deploy_root``) is checked as well, so integrators never
    write through a linked subdirectory such as ``.github/prompts``.
    """
    deploy_path = profile.deploy_path(project_root)
    if profile.resolved_deploy_root is not None:
        return deploy_path
    if has_symlink_component(project_root, deploy_path):
        raise SymlinkedDeployError(
            linked_component_rel(project_root, Path(profile.root_dir)), project_root
        )
    for mapping in profile.primitives.values():
        primitive_rel = Path(mapping.deploy_root or profile.root_dir, mapping.subdir)
        try:
            linked = has_symlink_component(
                project_root, project_root / primitive_rel, raise_on_error=True
            )
        except OSError:
            # An obstructed component (for example a file in place of the
            # root) is reported by the obstructed-path diagnostics instead.
            continue
        if linked:
            raise SymlinkedDeployError(
                linked_component_rel(project_root, primitive_rel), project_root
            )
    return ensure_path_within(deploy_path, project_root)


def resolve_targets(
    project_root,
    user_scope: bool = False,
    explicit_target: str | list[str] | None = None,
    *,
    create_config: bool = True,
    validate_project_roots: bool = True,  # False: a scan reports a linked root itself
) -> list:
    """Return scope-resolved ``TargetProfile`` instances.

    This is the **single entry point** for obtaining deployment targets.
    It combines target detection (or explicit selection), scope resolution
    (``for_scope``), and primitive filtering into one call.

    Callers receive profiles where ``root_dir`` is already correct for
    the requested scope -- no ``effective_root()`` calls needed.

    Args:
        project_root: Workspace root (``Path.cwd()`` or ``Path.home()``).
        user_scope: When ``True``, resolve for user-level deployment.
        explicit_target: Canonical target name, list of canonical names,
            or ``"all"``.  ``None`` means auto-detect.
    """
    if user_scope:
        raw = active_targets_user_scope(explicit_target, create_config=create_config)
    else:
        raw = active_targets(project_root, explicit_target, create_config=create_config)

    resolved = []
    for t in raw:
        scoped = t.for_scope(user_scope=user_scope)
        if scoped is not None:
            if not user_scope and validate_project_roots:
                _validate_project_target_root(Path(project_root), scoped)
            resolved.append(scoped)
    return resolved


def materialize_project_target_profiles(
    project_root: Path,
    target_names: list[str] | tuple[str, ...],
    created: list[Path] | None = None,
) -> list[TargetProfile]:
    """Create project target roots and return their canonical profiles.

    Roots created here are appended to *created* when it is given.
    """
    profiles: list[TargetProfile] = []
    for target_name in target_names:
        profile = KNOWN_TARGETS.get(target_name)
        if profile is None:
            continue
        deploy_path = _validate_project_target_root(project_root, profile)
        if deploy_path.exists() and not deploy_path.is_dir():
            raise TargetRootObstructedError(
                obstructed_path_message(deploy_path, project_root, blocker="file")
            )
        # Roots that do not signal their target are created on first write, so an
        # install that deploys nothing leaves no empty directory behind.
        if not deploy_path.is_dir() and profile.materializes_root:
            write_seam.mkdir(deploy_path, parents=True, exist_ok=True)
            if created is not None:
                created.append(deploy_path)
        profiles.append(profile)
    return profiles


class AuditTargetDisabledError(ClickException):
    """Report an unavailable audit target as a configuration error."""

    exit_code = 3


def resolve_audit_targets(
    project_root: Path,
    *,
    user_scope: bool = False,
    lockfile: LockFile | None = None,
    include_recorded: bool = False,
    recorded_layout: bool = True,
) -> list[TargetProfile]:
    """Resolve read-only audit profiles through target and deployment owners.

    *include_recorded* adds the targets the lock recorded to a declared
    manifest target set, so a render covers targets the manifest just dropped.
    *recorded_layout* recovers the skill layout from every lock claim; a
    caller that resolves the layout per dependency passes ``False``.
    """
    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
    from apm_cli.core.scope import get_workspace_deploy_root
    from apm_cli.core.target_detection import (
        read_manifest_target,
        resolve_audit_target_decision,
    )
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path

    lock = lockfile if lockfile is not None else LockFile.read(get_lockfile_path(project_root))
    recorded = (
        DeploymentLedgerCodec.recorded_target_names(
            lock,
            scope="user" if user_scope else "project",
            supported_targets=KNOWN_TARGETS,
        )
        if lock is not None
        else ()
    )
    manifest_target = read_manifest_target(project_root)
    if include_recorded and manifest_target and recorded:
        manifest_target = sorted({*manifest_target, *recorded})
    decision = resolve_audit_target_decision(
        manifest_target=manifest_target,
        recorded_targets=recorded,
    )
    for name in decision.canonical_targets or ():
        profile = KNOWN_TARGETS.get(name)
        if (
            profile is not None
            and profile.requires_flag is not None
            and not _flag_gated(profile, create_config=False)
        ):
            flag = profile.requires_flag.replace("_", "-")
            raise AuditTargetDisabledError(
                f"Cannot audit target '{name}': experimental feature "
                f"'{flag}' is disabled. "
                f"{AUDIT_TARGET_FLAG_DISABLED.bind(flag=flag).sentence()}"
            )
    from apm_cli.integration.skill_layout import (
        recorded_deployed_paths,
        resolve_reintegration_targets,
    )

    if not recorded_layout:
        lock = None  # the caller resolves the skill layout per dependency
    return resolve_reintegration_targets(
        get_workspace_deploy_root(project_root),
        user_scope=user_scope,
        explicit_target=decision.value,
        recorded_paths=recorded_deployed_paths(lock),
        create_config=False,
    )
