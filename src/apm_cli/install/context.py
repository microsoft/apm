"""Mutable state passed between install pipeline phases.

Each phase is a function ``def run(ctx: InstallContext) -> None`` that reads
the inputs already populated by earlier phases and writes its own outputs to
the context.  Keeping shared state on a single typed object turns implicit
shared lexical scope (the legacy 1444-line ``_install_apm_dependencies``)
into explicit data flow that is easy to audit and to test phase-by-phase.

Fields are added to this dataclass incrementally as phases are extracted from
the legacy entry point.  A field belongs here if and only if it is read or
written by more than one phase.  Phase-local state should stay local.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from apm_cli.claude_plugins.admission import ClaudeNativePlugin
    from apm_cli.codex_plugins.admission import CodexNativeDeployment
    from apm_cli.core.deployment_state import CompletedReintegration
    from apm_cli.core.target_detection import EffectiveTargetDecision
    from apm_cli.deps.tiered_ref_resolver import RefFreshnessPolicy
    from apm_cli.install.helpers.ref_reuse import RefResolverCacheKey
    from apm_cli.security.executables import ExecTrustContext


@dataclass
class InstallContext:
    """State shared across install pipeline phases.

    Required-on-construction fields go above the ``field(default=...)``
    barrier; outputs accumulated by phases use ``field(default_factory=...)``.

    Fields are grouped by the phase that first populates them.  A trailing
    comment ``# <phase>`` marks the originating phase for auditability.
    """

    # ------------------------------------------------------------------
    # Required on construction (caller supplies before any phase runs)
    # ------------------------------------------------------------------
    project_root: Path
    apm_dir: Path
    # Source root for reads (``apm.yml``, ``.apm/``, local-path
    # packages).  Equal to ``project_root`` unless ``apm install --root``
    # redirects writes -- then ``source_root`` stays at ``$PWD`` while
    # ``project_root`` is the override.
    #
    # Resolved at the CLI boundary (``run_install_pipeline``).  When a
    # caller does not pass it, ``__post_init__`` defaults it to
    # ``project_root`` -- the correct value whenever ``--root`` is absent.
    # Phases always read ``ctx.source_root`` (never re-derive from
    # ``project_root``); only the ``--root`` path makes the two diverge.
    source_root: Path | None = None
    # ------------------------------------------------------------------
    apm_package: Any = None  # APMPackage
    update_refs: bool = False
    frozen: bool = False
    scope: Any = None  # InstallScope (defaults to PROJECT)
    auth_resolver: Any = None  # AuthResolver
    marketplace_provenance: dict[str, Any] | None = None
    parallel_downloads: int = 4
    logger: Any = None  # InstallLogger
    target_override: str | list[str] | None = None  # effective --target value
    target_decision: EffectiveTargetDecision | None = None
    # Provenance label for ``target_override`` when it did NOT come from the CLI.
    # None means an explicit CLI ``--target`` selector. When the value is
    # populated from the configured default (``apm config target``), this is
    # set to "apm config target" so provenance output is not misattributed.
    target_override_source: str | None = None
    # This developer's harnesses this run (install/harness_overlay.py, #5955).
    personal_targets: tuple[str, ...] = ()
    # This clone's personal files the deployment session claimed from its overlay receipt.
    personal_claimed: frozenset[str] = frozenset()
    # Personal harnesses already named as withheld on a team-read folder (once a run).
    shared_root_named: set[str] = field(default_factory=set)
    # Overlay claims of harnesses promoted to the team this run, read before promotion.
    promoted_claims: dict[str, tuple] = field(default_factory=dict)
    # Kept edits of a promoted harness -> the digest of this run's render (#6608 8eW4).
    promoted_render: dict[str, str] = field(default_factory=dict)
    # Receipt-owned personal files the developer edited: kept per file, never retired (G4).
    kept_edits: frozenset[str] = frozenset()
    # The overlay state existed (or a personal harness was selected) at the targets phase.
    overlay_state_seen: bool = False
    # route_personal_records ran: its publish retires dead owners itself.
    personal_routed: bool = False
    # Personal files this run wrote, receipted when it commits (unmanaged_files counts them).
    personal_outputs: frozenset[str] = frozenset()
    personal_source: str = ""
    personal_withheld: dict[str, frozenset[str]] = field(default_factory=dict)
    # The run's one team split and the team it inferred (install/team_split.py).
    target_split: Any = None  # TargetSplit
    inferred_team: Any = None  # InferredTeam
    # Detected personal harnesses a blocking org target rule withheld (install/overlay_policy.py).
    policy_withheld: tuple[str, ...] = ()
    allow_insecure: bool = False
    allow_insecure_hosts: tuple[str, ...] = ()
    trust_bin: bool | None = None
    trust_transitive_mcp: bool = False
    # MCP servers the command integrates after this pipeline: the commit gate
    # enforces their policy before any deploy (install/commit_gate.py).
    install_mcp: bool = True
    mcp_runtime: str | None = None
    mcp_policy_enforced: bool = False
    # --dry-run: what this pipeline could not resolve, and the merged MCP set
    # the commit gate collected (install/dry_run_plan.py renders both).
    preview_errors: list[str] = field(default_factory=list)
    preview_declaration_errors: list[str] = field(default_factory=list)
    preview_mcp_dependencies: tuple[Any, ...] | None = None
    # Recorded root servers a named install keeps as recorded (#5555).
    preview_mcp_kept_roots: frozenset[str] = frozenset()
    transaction: Any = None  # InstallTransaction
    claude_native_plugins: dict[str, ClaudeNativePlugin] = field(default_factory=dict)
    # Dependency keys routed natively this run, admitted or parked, to the
    # harnesses that load them (native_plugins.scopes.NativeRoutes, #7465).
    claude_native_keys: dict[str, frozenset[str]] = field(default_factory=dict)
    # Plugin names this run evaluated for Copilot and refused (parked or withheld).
    native_rejected_names: set[str] = field(default_factory=set)
    # Native plugins this run's targets never reach: deployed nothing, rows kept whole.
    native_carried_keys: set[str] = field(default_factory=set)
    lsp_preflight: Any = None  # LspPreflight when services integrate LSP after this pipeline
    # The caller's MCP/LSP reconciliation, run before native Claude
    # registration commits the lockfile (install/phases/services.py, #4329).
    reconcile_services: Any = None
    # apm install <pkg>: preflight, preview and the MCP stage integrate only the
    # named packages' servers (service_integration.named_install, #5555).
    named_install: bool = False
    service_failure: Exception | None = None
    # Packages that declare MCP or LSP servers for a selected target (#7559): they
    # hold the #2796 verdict until the services stage reports what it configured.
    service_candidate_keys: set[str] = field(default_factory=set)
    # Declaring packages whose servers the services stage left on a target (#7559).
    service_deploying_owners: frozenset[str] | None = None
    # A deploy journal held for the services verdict when nothing is staged (#7570).
    journal_awaits_services: Any = None
    # Personal-state actions held for that verdict when nothing is staged (#7570).
    verdict_actions: list[Any] = field(default_factory=list)
    # Packages whose admitted hook entries a selected target's merged config holds (#7570).
    hook_deploying_keys: set[str] = field(default_factory=set)

    dry_run: bool = False
    lockfile_only: bool = False
    force: bool = False
    verbose: bool = False
    refresh: bool = False
    dev: bool = False
    only_packages: list[str] | None = None
    protocol_pref: Any = None  # ProtocolPreference (NONE/SSH/HTTPS) for shorthand transport
    allow_protocol_fallback: bool | None = None  # None => read APM_ALLOW_PROTOCOL_FALLBACK env

    # ------------------------------------------------------------------
    # Resolve phase outputs
    # ------------------------------------------------------------------
    # Direct dependencies declared in apm.yml (regular + dev), NOT the
    # full transitive closure. Transitive deps are discovered later by
    # the resolver and recorded on `deps_to_install` /
    # `dependency_graph`. Treat `all_apm_deps` as "what the project
    # author wrote" -- iterate `deps_to_install` for the full set of
    # packages that will be installed.
    all_apm_deps: list[Any] = field(default_factory=list)  # resolve
    root_has_local_primitives: bool = False  # resolve
    # Skills the project ships that shadow a dependency skill (#5962); one scan per run.
    shadowing_local_skills: frozenset[str] | None = None
    deps_to_install: list[Any] = field(default_factory=list)  # resolve
    # Partial installs: declared local deps added only so the lock claims them
    # (#4198). The invocation's CLI --skill overlay never applies to them.
    implicit_local_keys: frozenset[str] = frozenset()  # resolve
    cli_skill_overlay_keys: frozenset[str] | None = None  # named packages (#5961)
    skill_selector_folders: dict[str, dict[str, str]] = field(default_factory=dict)  # #5990
    update_plan_complete_dep_keys: set[str] = field(default_factory=set)  # resolve
    # Partial installs: the selected packages' previously locked descendants
    # that the complete graph no longer needs (dropped) or reaches elsewhere
    # (rescued). See package_selection.previous_selected_subtree_keys (#3502).
    partial_dropped_dep_keys: frozenset[str] = frozenset()  # resolve
    partial_rescued_dep_keys: frozenset[str] = frozenset()  # resolve
    # Roots `apm update` migrated to a subdirectory (#5669): dropped like those.
    retired_dep_keys: frozenset[str] = frozenset()  # update
    # Rows renamed to the casing apm.yml now uses, old -> new key (#7831).
    respelled_dep_keys: dict[str, str] = field(default_factory=dict)  # resolve
    # Dropped entries kept for retry: undeleted files or their dropped ancestors.
    partial_pinned_dep_keys: frozenset[str] = frozenset()  # cleanup
    dependency_graph: Any = None  # resolve
    existing_lockfile: Any = None  # resolve
    lockfile_path: Path | None = None  # resolve
    apm_modules_dir: Path | None = None  # resolve
    downloader: Any = None  # resolve (GitHubPackageDownloader)
    ref_resolver: Any = None  # resolve (TieredRefResolver | None) -- #1369 fast-path
    ref_freshness_policy: RefFreshnessPolicy | None = None  # resolve
    callback_downloaded: dict[str, Any] = field(default_factory=dict)  # resolve
    callback_failures: set[str] = field(default_factory=set)  # resolve
    # Local paths refused for their declarer (req-mf-016 (e), #2818): they fail the install.
    refused_remote_local_keys: set[str] = field(default_factory=set)  # resolve
    # Digests of each local copy an update resolved, taken before validation
    # normalizes it: the content install would lock (#5463).
    local_copy_digests: dict[str, Any] = field(default_factory=dict)  # resolve
    transitive_failures: list[tuple[str, str]] = field(default_factory=list)  # resolve

    # ------------------------------------------------------------------
    # Targets phase outputs
    # ------------------------------------------------------------------
    targets: list[Any] = field(default_factory=list)  # targets
    created_target_roots: list[Path] = field(default_factory=list)  # targets
    integrators: dict[str, Any] = field(default_factory=dict)  # targets

    # ------------------------------------------------------------------
    # Download phase outputs
    # ------------------------------------------------------------------
    pre_download_results: dict[str, Any] = field(default_factory=dict)  # download
    pre_downloaded_keys: set[str] = field(default_factory=set)  # download
    # Packages whose cache/lock content-hash mismatch was already reported (#4351).
    cache_mismatch_reported: set[str] = field(default_factory=set)  # download

    # ------------------------------------------------------------------
    # Pre-integrate inputs (populated by caller before integrate phase)
    # ------------------------------------------------------------------
    diagnostics: Any = None  # DiagnosticCollector
    registry_config: Any = None  # RegistryConfig (proxy registry; pre-existing)
    registry_resolver: Any = None  # RegistryPackageResolver -- dedicated registry resolver
    # Per-dep git-source semver resolutions (issue #1488). Keyed by
    # dep_key (DependencyReference.get_unique_key()), populated by the
    # BFS download_callback when a git-source dep has ref_kind == "semver",
    # consumed by install/sources.py to plumb the resolution into the
    # lockfile via InstalledPackage.git_semver_resolution.
    git_semver_resolutions: dict[str, Any] = field(default_factory=dict)
    # A snapshot of every declaration of each direct dep after ``replace:``
    # source selection, keyed by unique key
    # (``policy._constraint_pinning.collect_declared_refs``). The pipeline
    # fills this before semver resolution rewrites ``dep_ref.reference`` to
    # the selected tag, so the policy gate judges the authored constraint
    # while everything else keeps the resolved ref (#3224).
    declared_direct_refs: dict[str, tuple[Any, ...]] = field(default_factory=dict)
    # Run-scoped cache of RefResolver instances keyed by (host, token-fingerprint)
    # so semver deps sharing an upstream repo reuse one ``git ls-remote`` tag
    # listing (RefResolver memoizes per instance) instead of one per dep.
    # Populated lazily in _maybe_resolve_git_semver during the resolve phase.
    ref_resolver_cache: dict[RefResolverCacheKey, Any] = field(default_factory=dict)
    managed_files: set[str] = field(default_factory=set)

    # ------------------------------------------------------------------
    # Integrate phase outputs (written by integrate, read by cleanup/lockfile/summary)
    # ------------------------------------------------------------------
    intended_dep_keys: set[str] = field(default_factory=set)
    # An empty result can also mean refusal; completeness is recorded separately.
    package_deployed_files: dict[str, list[str]] = field(default_factory=dict)
    # Local legacy plugins resolve copied and hashed this run: integrate reuses the image (#5838).
    resolved_local_plugins: dict[str, Any] = field(default_factory=dict)
    # Unchanged local plugins whose cached image proved itself this run (#5838).
    sealed_local_plugins: dict[str, Any] = field(default_factory=dict)
    # Plain local packages whose image resolve proved equal to its source this run,
    # with the image's digests: integrate keeps and records them, no recopy (#6704).
    kept_local_images: dict[str, Any] = field(default_factory=dict)
    # dep_key -> ((value, "sha256:<hex>"), ...) a replay verified against sealed bytes:
    # the lock records these instead of re-reading the deployed files (#5838).
    package_verified_hashes: dict[str, tuple[tuple[str, str], ...]] = field(default_factory=dict)
    package_completed_reintegrations: dict[str, CompletedReintegration] = field(
        default_factory=dict
    )
    # Cleanup refusals retain the original lockfile hash, not a hash of
    # user-edited bytes. Lockfile assembly consumes this after cleanup.
    package_cleanup_retained: dict[str, dict[str, str | None]] = field(default_factory=dict)
    # Receipted files and hashes standing in for a package the prior lock does not record.
    receipted_prior_deployments: dict[str, dict[str, str]] = field(default_factory=dict)
    # Managed files install kept without deployment evidence: (owner, entry) (#4360).
    kept_overwrites: list[tuple[str, str]] = field(default_factory=list)
    # Kept entries a pre-0.37 lock proves edited: "drift" or "blocked" (#4398).
    kept_overwrite_kinds: dict[str, str] = field(default_factory=dict)
    # Unedited pre-0.37 renders a frozen replay kept as committed (#4398).
    legacy_adopted: int = 0
    kept_overwrite_written: list[str] = field(default_factory=list)
    orphan_cleanup_retained: dict[str, dict[str, str | None]] = field(default_factory=dict)
    # Script folders of retired hook entries, named once #3188's sweep has run (#6260).
    kept_hook_folders: list[tuple[str, str]] = field(default_factory=list)
    # Declared members integration left on disk unwritten; cleanup retains them.
    kept_deployed_values: frozenset[str] = frozenset()
    # Loose values a parked native replacement leaves installed (#5036).
    parked_native_kept_values: frozenset[str] = frozenset()
    package_types: dict[str, str] = field(default_factory=dict)
    # dep_key -> ``skill_paths`` to record (#5990); absent or empty records none.
    package_skill_paths: dict[str, dict[str, str]] = field(default_factory=dict)
    # A package's own ``targets:`` restriction, recorded for pack (#4850).
    package_targets: dict[str, list[str]] = field(default_factory=dict)
    # Package content hashes in the stream the existing lockfile records
    # (legacy for versions 1-3, framed for 4 or a new lockfile), and the framed
    # digest of the same bytes for the one-time promotion to version 4.
    package_hashes: dict[str, str] = field(default_factory=dict)
    package_framed_hashes: dict[str, str] = field(default_factory=dict)
    # Declared-license provenance (issue #1777, U6): maps dep_key -> the SPDX
    # expression the dependency's manifest DECLARED at resolve time (apm.yml
    # ``license:`` or plugin.json ``license``). Populated next to
    # ``package_types`` at acquire sites in install/sources.py and attached to
    # the lockfile by LockfileBuilder._attach_declared_licenses. Keys absent
    # from this map mean "not declared" (NOASSERTION) -- a missing entry is
    # never backfilled with a sentinel.
    package_declared_licenses: dict[str, str] = field(default_factory=dict)
    # Verbatim licence copies carried into each materialized package (#3556),
    # dep_key -> tuple[CarriedLicense, ...]. Set from the download result when
    # the package was fetched this run, else from the lock entry; consumed by
    # content-hash exclusion and LockfileBuilder._attach_carried_licenses.
    package_carried_licenses: dict[str, tuple] = field(default_factory=dict)
    content_hash_verified_deps: set[str] = field(default_factory=set)
    callback_content_hashes: dict[str, tuple[Path, str]] = field(default_factory=dict)
    # Deps whose content hash is expected to change legitimately:
    # populated by _resolve_download_strategy in phases/integrate.py
    # (branch-ref `remote_drifted` guard and v<=0.12.2 self-heal block),
    # and by the BFS callback in phases/resolve.py (spec-drift detection
    # via detect_ref_change).  Consumed by
    # FreshDependencySource.acquire() in install/sources.py:~624 to
    # suppress the supply-chain hard-block when a fresh-download
    # content_hash legitimately differs from the lockfile-recorded
    # content_hash (drift / recovery, not a supply-chain attack).
    expected_hash_change_deps: set[str] = field(default_factory=set)
    installed_count: int = 0  # integrate
    unpinned_count: int = 0  # integrate
    installed_packages: list[Any] = field(default_factory=list)  # integrate
    total_prompts_integrated: int = 0  # integrate
    total_agents_integrated: int = 0  # integrate
    total_skills_integrated: int = 0  # integrate
    total_sub_skills_promoted: int = 0  # integrate
    total_instructions_integrated: int = 0  # integrate
    total_commands_integrated: int = 0  # integrate
    total_hooks_integrated: int = 0  # integrate
    total_links_resolved: int = 0  # integrate
    # Package root -> (instruction hint record key, this run's list or None) for
    # the install -g compile hint (lockfile -> finalize, #5838).
    root_context_lists: dict[str, tuple[str, list | None]] = field(default_factory=dict)
    direct_dep_failed: bool = False  # integrate -- set when any direct dep fails
    skill_baseline_refused: bool = False  # integrate -- preflight refused before any write
    overwrite_preflight_refused: bool = False  # commit gate -- unproven overwrite (#4381)
    blocked_executables: list[Any] = field(default_factory=list)  # integrate
    # Packages the trust question was already asked for this run (#6802).
    trust_asked: set[str] = field(default_factory=set)
    # #1873 executable-trust: the resolved trust context (built once per
    # install) and the per-dependency lockfile exec_status computed at the gate.
    exec_trust_ctx: ExecTrustContext | None = None  # lazily built in template
    # Unresolved until effective_allow_map(); a disabled gate is an explicit map.
    exec_allow_map: dict[str, dict[str, bool]] | None = None
    package_exec_status: dict[str, str] = field(default_factory=dict)  # dep_key -> exec_status
    # dep_key -> types a partially gated package deployed (#3991)
    package_exec_allowed_types: dict[str, tuple[str, ...]] = field(default_factory=dict)
    # dep_key -> exec types a deny layer refuses (not approvable), for skip wording.
    package_denied_exec_types: dict[str, frozenset[str]] = field(default_factory=dict)

    # ------------------------------------------------------------------
    # copilot_plugins (#2703)
    # ------------------------------------------------------------------
    # Native GitHub Copilot Agent Plugin registration capability, published
    # once per install so the deployment boundary and the registrar agree.
    copilot_registration: Any = None  # Optional[NativeRegistrationCapability]
    _copilot_registration_token: Any = field(default=None, repr=False, compare=False)
    codex_native_plugins: dict[str, CodexNativeDeployment] = field(default_factory=dict)

    # ------------------------------------------------------------------
    # policy_gate
    # ------------------------------------------------------------------
    policy_fetch: Any = None  # Optional[PolicyFetchResult] from discovery
    policy_enforcement_active: bool = False
    # Dependencies a blocking org policy refused by identity before any fetch.
    prefetch_policy_denials: list[Any] = field(default_factory=list)
    no_policy: bool = False  # W2-escape-hatch will wire --no-policy here
    audit_override: str | None = None  # --audit/--no-audit CLI override (off|warn|block)
    skill_subset: tuple[str, ...] | None = None  # --skill filter for SKILL_BUNDLE packages
    skill_subset_from_cli: bool = False  # True when user passed --skill (even --skill '*')
    early_lockfile: Any = None  # LockFile read before pipeline phases (avoids re-read)
    final_lockfile: Any = None  # LockFile this install wrote (pipeline, read by finalize)
    direct_mcp_deps: list[Any] | None = None  # Direct MCP deps from apm.yml for policy gate
    direct_lsp_deps: list[Any] | None = None  # Direct LSP deps from apm.yml for LSP integration

    # ------------------------------------------------------------------
    # Post-deps local content tracking (F3)
    # ------------------------------------------------------------------
    old_local_deployed: list[str] = field(default_factory=list)  # pipeline setup
    local_deployed_files: list[str] = field(default_factory=list)  # integrate (root)
    local_hooks_merged: bool = False  # integrate (root merged hook entries, #4033)
    local_files_changed: int = 0  # integrate (root .apm/ deployed files written this run)
    local_content_errors_before: int = 0  # integrate (pre-root)

    # ------------------------------------------------------------------
    # Cowork integration state
    # ------------------------------------------------------------------
    cowork_nonsupported_warned: bool = False  # integrate (once-per-run guard)
    unsupported_warned_targets: set[tuple[str, str]] = field(  # integrate (target, package)
        default_factory=set
    )

    # ------------------------------------------------------------------
    # Failed-install residue report (#3525)
    # ------------------------------------------------------------------
    install_finished: bool = False  # finalize returned a non-FAILED result

    # ------------------------------------------------------------------
    # TUI controller (PR #1116, workstream B): one Live region for the
    # whole pipeline.  Phases call ``ctx.tui.start_phase(...)`` /
    # ``ctx.tui.task_started(...)`` / ``ctx.tui.task_completed(...)``;
    # when the controller is disabled (CI, dumb terminal,
    # ``APM_PROGRESS=never``) every method is a no-op.  Pipeline owns
    # the context-manager lifecycle (``with ctx.tui:``) so individual
    # phases never need to enter / exit it.
    # ------------------------------------------------------------------
    tui: Any = None  # InstallTui

    # ------------------------------------------------------------------
    # Legacy skill paths opt-out (convergence §3)
    # ------------------------------------------------------------------
    legacy_skill_paths: bool = False  # --legacy-skill-paths flag or APM_LEGACY_SKILL_PATHS env

    def __post_init__(self) -> None:
        # ``source_root`` defaults to ``project_root`` (the correct value
        # whenever ``apm install --root`` is not used).  Only the --root
        # CLI path passes a distinct source_root; every other caller and
        # test gets source_root == project_root for free.
        if self.source_root is None:
            self.source_root = self.project_root
