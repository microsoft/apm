"""Authorized package decisions shared by preflight and native deployment."""

from __future__ import annotations

import posixpath
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from apm_cli.core.scope import is_user_scope
from apm_cli.utils.path_security import (
    PathTraversalError,
    ensure_path_within,
    has_symlink_component,
    validate_path_segments,
)
from apm_cli.utils.paths import SpellingAliasIndex

from .exec_gate import check_executable_approval, plugin_bin_deployable, resolve_bin_skip
from .plan_admission import _is_transitive
from .target_filter import log_package_target_restriction, resolve_effective_package_targets

if TYPE_CHECKING:
    from apm_cli.claude_plugins.admission import ClaudeNativePlugin
    from apm_cli.codex_plugins.admission import CodexNativePlugin
    from apm_cli.core.command_logger import InstallLogger
    from apm_cli.core.scope import InstallScope
    from apm_cli.install.context import InstallContext
    from apm_cli.install.deployable_source_plan import DeployableSourcePlan
    from apm_cli.install.target_filter import EffectivePackageTargets
    from apm_cli.integration.targets import TargetProfile
    from apm_cli.utils.diagnostics import DiagnosticCollector


# Primitive kinds whose loose files run nothing; a parked plan may keep them.
_INERT_PRIMITIVES = ("skills", "instructions", "agents", "commands", "prompts")
# No native plugin format carries these, so a native harness keeps them loose (#7186).
_UNCARRIED_BY_PLUGINS = frozenset({"instructions"})
# Plugin binaries and their activation descriptor deploy inside a skill dir;
# they are executable members, never kept as inert files.
_EXECUTABLE_SEGMENTS = frozenset({"bin", ".claude-plugin"})


@dataclass(frozen=True)
class PackageDeploymentPlan:
    """Authorized package selection shared by batch preflight and deployment."""

    target_selection: EffectivePackageTargets
    approvals: tuple[bool, bool, bool, bool, bool] = (False, False, False, False, False)
    skip_bin: bool = False
    bin_skip_reason: str | None = None
    codex_native: CodexNativePlugin | None = None
    source_plan: DeployableSourcePlan | None = None
    claude_native: ClaudeNativePlugin | None = None
    # Re-checks hook pins against the bytes as they are when the package is written.
    hook_recheck: Callable[[DeployableSourcePlan], DeployableSourcePlan] | None = field(
        default=None, compare=False
    )
    # Personal harnesses (the developer's own, outside the team targets): a native
    # plugin is never turned on for them (overlay_notes.name_native_withheld).
    personal_harnesses: frozenset[str] = frozenset()
    # An `apm pack` bundle: its sealed instructions reach team targets only (#7186).
    packed_bundle: bool = False
    # Whether the package has instructions to land beside its native plugin: without
    # any, the native harness runs no instruction pass (the loose projection only).
    carries_instructions: bool = True

    def recheck_hook_pins(self, source: DeployableSourcePlan | None) -> DeployableSourcePlan:
        """*source* with every pinned hook file re-checked just before writing (#6802)."""
        if source is None:
            raise RuntimeError("Selected targets require an authorized source plan")
        return source if self.hook_recheck is None else self.hook_recheck(source)

    @property
    def projection_targets(self) -> list[TargetProfile]:
        """Keep native bundles out of their unauthorized loose projections."""
        if self.codex_native is not None or getattr(self.claude_native, "held", False):
            return []  # a held native plugin deploys nothing anywhere this run (#6825)
        targets = list(self.target_selection.targets)
        native_target_names = self.claude_native.harnesses if self.claude_native else set()
        return [target for target in targets if target.name not in native_target_names]

    def loose_targets(self, primitive: str) -> list[TargetProfile]:
        """The targets *primitive* deploys to loose: the loose projection, plus every
        native Claude harness for a primitive no plugin format carries (instructions:
        they land as on the loose route beside the registered plugin, #7186). A
        personal harness the plugin is withheld from gets none of them either, nor
        does any personal harness get a packed bundle's instructions."""
        projection = self.projection_targets
        if primitive not in _UNCARRIED_BY_PLUGINS:
            return projection
        withheld = self.personal_harnesses if self.packed_bundle else frozenset()
        if not self.loose_beside_native or not self.carries_instructions:
            return [t for t in projection if t.name not in withheld]
        withheld |= self.personal_harnesses & self.claude_native.harnesses
        return [t for t in self.target_selection.targets if t.name not in withheld]

    @property
    def loose_beside_native(self) -> bool:
        """Whether a registered native Claude plugin still gets loose primitives."""
        return self.claude_native is not None and not getattr(self.claude_native, "held", False)

    def kept_loose_values(
        self,
        prior_values: Iterable[str],
        *,
        user_scope: bool,
        live_targets: Mapping[str, TargetProfile] | None = None,
    ) -> tuple[str, ...]:
        """Prior loose values a parked native Claude plan keeps in place (#5036).

        The native route takes its harnesses out of the loose projection. When
        the native plugin is parked nothing replaces the loose files there, so
        they stay installed (and keep their lock claims) instead of being
        cleaned as stale. Nothing new is deployed loose for those harnesses.
        Claims are matched in the layout they were recorded in (#5092):
        ``live_targets`` names the profiles install deployed through when the
        plan was built for scratch-contained replay targets, and a harness
        whose recorded skills sit under its per-client root keeps that root.
        """
        native = self.claude_native
        if self.codex_native is not None or native is None or not native.parked:
            return ()
        from apm_cli.integration.skill_layout import resolve_skill_layout

        prior = tuple(prior_values)
        targets = [
            (live_targets or {}).get(target.name, target)
            for target in self.target_selection.targets
        ]
        kept = _inert_prefixes(
            resolve_skill_layout(
                (t for t in targets if t.name in native.harnesses), recorded_paths=prior
            )
        )
        # A root a loose target still serves (Codex shares .agents/skills with
        # Copilot) is rewritten by this install, so it is not kept as it was.
        loose = _inert_prefixes(t for t in targets if t.name not in native.harnesses)
        prefixes = tuple(
            p for p in kept if not any(p.startswith(o) or o.startswith(p) for o in loose)
        )
        return tuple(
            value
            for value in prior
            if prefixes
            and value.startswith(prefixes)
            and _EXECUTABLE_SEGMENTS.isdisjoint(value.split("/"))
            and not self._parked_hooked_skill(value, prefixes)
        )

    def _parked_hooked_skill(self, value: str, prefixes: tuple[str, ...]) -> bool:
        """Whether *value* lies in a loose skill folder whose packed source declares
        hooks: the gate parks it, so it is never kept (I4, QL 02:51). The packed bytes
        decide, never the deployed copy; the stale-file owner then retires only what
        it recorded, and keeps and names an edited file. Cost: one owner call per kept
        loose skill value, only while the native plugin is parked."""
        hooks_approved = self.approvals[0]
        source = self.source_plan.source_root if self.source_plan is not None else None
        prefix = next((p for p in prefixes if value.startswith(p)), "")
        if hooks_approved or source is None or "/skills/" not in f"/{prefix}":
            return False
        from apm_cli.security.frontmatter_hooks import hooked_skill_folder

        # Any member path below the value: the owner judges every folder above it.
        rel = f"skills/{value[len(prefix) :].strip('/')}/_"
        return hooked_skill_folder(Path(source), rel) is not None


def _inert_prefixes(targets: Iterable[TargetProfile]) -> tuple[str, ...]:
    """Root-relative directory prefixes of the inert primitives a target deploys."""
    prefixes: list[str] = []
    for target in targets:
        for kind in _INERT_PRIMITIVES:
            mapping = target.primitives.get(kind)
            if mapping is not None:
                base = (
                    f"{mapping.deploy_root.rstrip('/')}/" if mapping.deploy_root else target.prefix
                )
                # Claims are POSIX: a Windows root is spelled with "/", and a
                # root of "." (CLAUDE_CONFIG_DIR=$HOME) records "skills/...".
                prefix = f"{base}{mapping.subdir}".replace("\\", "/")
                prefixes.append(f"{posixpath.normpath(prefix)}/")
    return tuple(prefixes)


def parked_kept_values_after_writes(ctx: InstallContext) -> frozenset[str]:
    """Parked kept values no package wrote in this install (#5108).

    A path another package wrote takes that writer's claim and new hash, so
    the parked package's previous claim on it is not kept. A spelling the
    volume proves is the same entry (case or Unicode normalization, #5150)
    counts as written; a case-sensitive volume keeps both claims.
    """
    kept = getattr(ctx, "parked_native_kept_values", frozenset())
    written = {path for paths in ctx.package_deployed_files.values() for path in paths}
    remaining = kept - written
    if not remaining:
        return frozenset()
    spellings = SpellingAliasIndex(written)
    root = Path(ctx.project_root)
    return frozenset(value for value in remaining if spellings.alias(value, root) is None)


def _deployed_copy(
    ctx: Any,
    package_name: str,
    package_info: Any,
    allow_executables: Any,
    policy: Any,
    transitive: bool,
) -> Any:
    """The intact copy the previous lock deployed for *package_name*, else ``None``.

    Its deny check judges the deployed root itself (#6825 review): a hold keeps that
    copy enabled, so a deny or an org MCP policy block that only its content
    triggers (hooks or servers the new source dropped) must park it. cost: one
    whole-plugin verdict and one MCP policy scan of the deployed root, asked only
    when a changed source would otherwise be held.
    """
    from apm_cli.claude_plugins.admission import native_policy_violation
    from apm_cli.native_plugins.carry import (
        DeployedCopy,
        deployed_matches_source,
        deployed_native_fingerprint,
    )

    fingerprint = deployed_native_fingerprint(ctx, package_name)
    if fingerprint is None:
        return None
    record = ctx.existing_lockfile.dependencies[package_name].native_plugin
    root = Path(ctx.project_root).absolute() / record.root
    return DeployedCopy(
        fingerprint,
        exact=lambda: deployed_matches_source(ctx, package_name, package_info.install_path),
        denied=lambda: (
            _deployed_denied(ctx, package_name, package_info, root, allow_executables)
            or native_policy_violation(root, policy, transitive=transitive) is not None
        ),
    )


def _deployed_denied(
    ctx: Any, package_name: str, package_info: Any, root: Path, allow_executables: Any
) -> bool:
    """Whether a deny or org policy refuses the copy deployed at *root* itself."""
    import copy

    from apm_cli.security.trust import REASON_DENIED

    from .exec_gate import native_plugin_verdict

    deployed = copy.copy(package_info)
    deployed.install_path = root
    verdict = native_plugin_verdict(package_name, deployed, allow_executables, ctx=ctx)
    return verdict is not None and verdict.reason == REASON_DENIED


def keep_loose_for_parked_native(
    plan: PackageDeploymentPlan,
    ctx: InstallContext | None,
    package_name: str,
    *,
    diagnostics: DiagnosticCollector | None,
    logger: InstallLogger | None,
) -> tuple[str, ...]:
    """Keep and name a package's loose files a parked native replacement leaves usable (#5036)."""
    if plan.claude_native is None or not plan.claude_native.parked:
        return ()
    lockfile = getattr(ctx, "existing_lockfile", None)
    prior = lockfile.get_dependency(package_name) if lockfile is not None else None
    if ctx is None or prior is None:
        return ()
    user_scope = is_user_scope(getattr(ctx, "scope", None))
    kept = plan.kept_loose_values(prior.deployed_files, user_scope=user_scope)
    if not kept:
        return ()
    ctx.parked_native_kept_values = ctx.parked_native_kept_values | frozenset(kept)
    from apm_cli.core.remediation import kept_note

    roots = sorted(
        value
        for value in kept
        if not any(value.startswith(f"{other}/") for other in kept if other != value)
    )
    shown = ", ".join(
        f"{'~/' if user_scope and not Path(value).is_absolute() else ''}{value}" for value in roots
    )
    message = kept_note(
        shown,
        f"the native plugin that replaces it was parked, so the previous install of "
        f"{package_name} stays as it was and is not updated",
        "Resolve the parked plugin as its warning says; the next install then replaces it.",
    )
    if diagnostics is not None:
        diagnostics.warn(message)
    elif logger is not None:
        logger.warning(message)
    return kept


def _warn_parked_plugin(package_name, package_info, allow_executables, diagnostics, logger, ctx):
    """Name why the trust owner parked a native plugin, with the next step.

    A plugin that is merely not approved yet is reported by the registrar's
    own refusal, so only changed, denied, transitive, APM-owned-path and
    incomplete-grant parking is named here.
    """
    from .exec_gate import plugin_admission, resolve_package_key

    verdict = plugin_admission(package_name, package_info, allow_executables, ctx=ctx)
    if (
        verdict is None
        or verdict.allowed
        or (verdict.reason == "unapproved-executables" and not verdict.detail)
    ):
        return verdict
    from apm_cli.security.executables import _strip_version
    from apm_cli.security.trust import parked_plugin_message

    package = _strip_version(resolve_package_key(package_info, package_name))
    message = parked_plugin_message(
        package,
        str(verdict.reason),
        verdict.detail,
        user_scope=is_user_scope(getattr(ctx, "scope", None)),
    )
    if diagnostics is not None:
        diagnostics.warn(message)
    elif logger is not None:
        logger.warning(message)
    return verdict


def planned_local_skills(
    package_info: Any,
    project_root: Path,
    targets: Any,
    *,
    user_scope: bool,
    ctx: InstallContext | None,
) -> frozenset[str]:
    """Skill names the project's own planned deployment writes (#5962).

    Local files win on collision, so a dependency's skill of the same name is
    shadowed: never deployed, claimed or replayed for the dependency. Install
    and audit replay both reach this through ``prepare_package_deployment``.
    The names are the project's planned skill roots on the route local
    integration takes, as deployed (``promoted_skill_name``), so a local skill
    the plan refuses shadows nothing.
    Under ``-g`` a dependency keeps its claims (#3772), so nothing is shadowed.
    """
    from apm_cli.install.deployable_source_plan import DeployableSourcePlan
    from apm_cli.install.package_resolution import effective_dependency_selection
    from apm_cli.install.project_package import build_project_local_package_info
    from apm_cli.integration.skill_bundle_routes import promoted_skill_name
    from apm_cli.integration.skill_preflight import selected_skill_sources
    from apm_cli.security.executables import FIRST_PARTY_PACKAGE
    from apm_cli.utils.paths import portable_relpath

    # Audit replay writes to scratch; its frame names the live project root.
    frame = getattr(package_info, "deployment_frame", None)
    root = Path(getattr(ctx, "source_root", None) or (frame[1] if frame else project_root))
    root = root.resolve()
    if (
        user_scope
        or getattr(package_info, "root_local_project_root", None) is not None
        or Path(package_info.install_path).resolve() == root
    ):
        return frozenset()
    cached = getattr(ctx, "shadowing_local_skills", None)
    if cached is not None:
        return cached
    if not root.is_dir():
        return frozenset()
    local = build_project_local_package_info(root)
    # The project deploys to every target of the run, whatever this dependency's
    # projection: a native plugin planned first must not empty the set.
    plan = DeployableSourcePlan.create(
        local,
        list(getattr(ctx, "targets", None) or targets),
        skill_subset=effective_dependency_selection(None, ctx).skill_subset,
        hooks_approved=False,
        canvas_approved=False,
        skip_bin=True,
        # The project's own skills are first-party: never gated, so each one shadows.
        package_name=FIRST_PARTY_PACKAGE,
    )
    names = frozenset(
        promoted_skill_name(name)
        for name, source in selected_skill_sources(local).children.items()
        if portable_relpath(source, root) in plan.skill_source_roots
    )
    if ctx is not None:
        ctx.shadowing_local_skills = names
    return names


def _admitted_or_main_route(native: Any, package_info: Any) -> Any:
    """*native*, or ``None`` when the package takes 1.0.0's loose route this run.

    A package is a native Claude plugin through its sealed root ``plugin.json``
    alone only since #7186; until its plugin is admitted it installs as on 1.0.0,
    loose under the executables gate, and approving it converges it natively.
    """
    if native is None or not (native.parked or getattr(native, "held", False)):
        return native
    from apm_cli.claude_plugins.admission import materializes_manifest

    return None if materializes_manifest(Path(package_info.install_path)) else native


def _withheld_skills(package_info, native_plugin, scope, diagnostics, package_name):
    """A loose project install of a packed bundle withholds its plugin-root skills."""
    from apm_cli.core.scope import InstallScope
    from apm_cli.install.bundle_route import withheld_plugin_root_skills

    # A native plugin withholds nothing; nor does an audit replay of the loose install
    # the lock records (Regent A): it judges that deployment as it is.
    if native_plugin is not None or getattr(package_info, "replay_route_switch", False):
        return frozenset()
    return withheld_plugin_root_skills(
        package_info,
        user_scope=scope is InstallScope.USER,
        diagnostics=diagnostics,
        package_name=package_name,
    )


def prepare_package_deployment(  # noqa: PLR0913
    package_info: Any,
    project_root: Path,
    *,
    targets: Any,
    diagnostics: DiagnosticCollector | None,
    package_name: str = "",
    logger: InstallLogger | None = None,
    scope: InstallScope | None = None,
    skill_subset: tuple | None,
    skill_pairing: Any = None,
    ctx: InstallContext | None = None,
    policy: Any = None,
    is_first_party: bool = False,
    allow_executables: dict[str, dict[str, bool]] | None = None,
    dep_target_subset: list[str] | None = None,
    trust_bin: bool | None = None,
    bin_skip_reason_override: str | None = None,
    read_only: bool = False,
    native_claude_user_scope: bool = False,
) -> PackageDeploymentPlan:
    """Resolve deployment authorization without writing native target content."""
    from apm_cli.claude_plugins.admission import (
        note_marketplace_provenance,
        plan_native_claude_plugin,
    )
    from apm_cli.codex_plugins.admission import plan_native_codex_plugin
    from apm_cli.core.scope import InstallScope
    from apm_cli.install import empty_team
    from apm_cli.install.deployable_source_plan import DeployableSourcePlan
    from apm_cli.utils.env_prompt import stdout_is_interactive

    note_marketplace_provenance(
        package_info,
        getattr(ctx, "marketplace_provenance", None),
        getattr(ctx, "existing_lockfile", None),
    )
    selection = resolve_effective_package_targets(
        targets, dep_target_subset, package_info, diagnostics, package_name
    )
    log_package_target_restriction(logger, selection, package_name)
    if not selection.targets:
        return PackageDeploymentPlan(selection)
    from apm_cli.native_plugins.scopes import native_skill_selection

    native_subset = native_skill_selection(skill_subset, skill_pairing, selection.targets)
    personal = frozenset(getattr(ctx, "personal_targets", ()) or ())
    if empty_team.declared(ctx):
        native_subset = native_subset or ("*",)  # personal skills deploy loose (req-mf-030 (f))
    from apm_cli.claude_plugins.admission import native_claude_harnesses

    from .trust_question import ask_trust_before_deploying

    native_route = not is_first_party and bool(
        native_claude_harnesses(
            package_info,
            targets=list(selection.targets),
            scope=InstallScope.USER if native_claude_user_scope else scope,
            skill_subset=native_subset,
            personal=personal,
        )
    )
    from .exec_gate import bin_deploy_denial, hook_file_admission, native_plugin_verdict

    if native_route:
        from apm_cli.security.trust_fingerprint import seal_native_plugin

        # The question and the final verdict judge one snapshot (#6825 review).
        seal_native_plugin(Path(package_info.install_path))

    verdicts: list = []  # ONE whole-plugin verdict (a seal hash) per approval map

    def native_verdict(allow_executables: Any) -> Any:
        # A "yes" returns a new map: only then is the plugin judged again (#6825 review).
        if not verdicts or verdicts[0][0] is not allow_executables:
            verdict = native_plugin_verdict(package_name, package_info, allow_executables, ctx=ctx)
            verdicts[:] = [(allow_executables, verdict)]
        return verdicts[0][1]

    allow_executables = ask_trust_before_deploying(
        ctx,
        package_name,
        package_info,
        allow_executables,
        read_only=read_only,
        native=native_route,
        native_verdict=native_verdict,
    )
    approvals = check_executable_approval(package_name, package_info, allow_executables, ctx=ctx)
    hooks, bin_approved, mcp, canvas, lsp = approvals

    hook_filter = hook_file_admission(package_name, package_info, allow_executables)
    verdict = _warn_parked_plugin(
        package_name, package_info, allow_executables, diagnostics, logger, ctx
    )
    # The trust owner already named a deny, change or missing grant (#4154).
    parked_reported = bool(
        verdict is not None
        and not verdict.allowed
        and (verdict.reason != "unapproved-executables" or verdict.detail)
    )
    skip_bin, reason = resolve_bin_skip(
        bin_approved, trust_bin, non_interactive=not stdout_is_interactive()
    )
    if skip_bin and bin_skip_reason_override is not None:
        reason = bin_skip_reason_override
    # The org policy the install gate fetched; callers that pass none
    # (preflight) defer to it, as effective_allow_map does for trust.
    org_policy = (
        policy
        if policy is not None
        else getattr(getattr(ctx, "policy_fetch", None), "policy", None)
    )
    transitive = _is_transitive(package_info, ctx)
    codex_native = plan_native_codex_plugin(
        package_info,
        package_name,
        list(selection.targets),
        scope=scope,
        skill_subset=native_subset,
        approvals={
            # A native plugin loads every hook file live: per-file pins never
            # admit it; a whole-plugin pin (or a type-level grant) does.
            "hooks": hooks,
            "mcp": mcp,
            "bin": bin_approved and not skip_bin,
            "canvas": canvas,
            "lsp": lsp,
        },
        ctx=ctx,
        read_only=read_only,
        parked_reported=parked_reported,
        policy=org_policy,
        transitive=transitive,
    )
    native_skip_bin = resolve_bin_skip(
        True, trust_bin, non_interactive=not stdout_is_interactive()
    )[0]
    # The project's own content is never deployed as one of its native plugins.
    native_claude_plugin = (
        None
        if codex_native is not None or is_first_party
        else plan_native_claude_plugin(
            package_info,
            package_name=package_name,
            targets=list(selection.targets),
            scope=InstallScope.USER if native_claude_user_scope else scope,
            skill_subset=native_subset,
            admit=lambda: native_verdict(allow_executables),
            # The whole-plugin verdict approves bin/; only the run's posture applies.
            skip_bin=native_skip_bin,
            policy=org_policy,
            # Only a copy still deployed intact is kept without --trust-bin (req-sc-014).
            deployed=_deployed_copy(
                ctx, package_name, package_info, allow_executables, org_policy, transitive
            )
            if native_skip_bin
            and trust_bin is None
            and (Path(package_info.install_path) / "bin").exists()
            else None,
            bin_denied=bin_deploy_denial(package_info, org_policy),
            transitive=transitive,
            personal=personal,
        )
    )
    native_claude_plugin = _admitted_or_main_route(native_claude_plugin, package_info)
    projection_targets = PackageDeploymentPlan(
        selection, codex_native=codex_native, claude_native=native_claude_plugin
    ).projection_targets
    # A parked plugin deploys nothing natively; only its loose targets are planned.
    native_plugin = codex_native or (
        native_claude_plugin
        if native_claude_plugin is not None and not native_claude_plugin.parked
        else None
    )
    source_plan = DeployableSourcePlan.create(
        package_info,
        projection_targets,
        skill_subset=skill_subset,
        hooks_approved=hooks,
        hook_file_admitted=hook_filter,
        canvas_approved=canvas or is_first_party,
        skip_bin=skip_bin,
        diagnostics=diagnostics,
        package_name=package_name,
        shadowed_skills=frozenset()
        if is_first_party
        else planned_local_skills(
            package_info,
            project_root,
            projection_targets,
            user_scope=native_claude_user_scope or scope is InstallScope.USER,
            ctx=ctx,
        )
        | _withheld_skills(package_info, native_plugin, scope, diagnostics, package_name),
        native_plugin_root=native_plugin.source_root if native_plugin else None,
        plugin_bin_deployable=plugin_bin_deployable(
            package_info,
            projection_targets,
            project_root=project_root,
            scope=scope,
            policy=policy,
            skip_bin=skip_bin,
        ),
    )
    if hook_filter is not None and not hooks:
        # No pinned hook file was admitted, so the source plan never asks the
        # filter: name the parked files here. A deny is named by the skip line.
        hook_filter.admits_any()
    from apm_cli.claude_plugins.admission import loads_whole

    admitted = native_claude_plugin is not None and not native_claude_plugin.parked
    report = partial(
        _report_parked_hooks,
        # The one routing decision (#6825 review): a whole route keeps its native verdict.
        whole=admitted
        and loads_whole([t.name for t in selection.targets], native_claude_plugin.harnesses),
        package_info=package_info,
        package_name=package_name,
        scope=scope,
        diagnostics=diagnostics,
        logger=logger,
        ctx=ctx,
    )
    if hook_filter is not None and hook_filter.parked:
        report(hook_filter, hooks=hooks)
    if source_plan.parked_hooked_skills:
        _report_parked_skills(
            source_plan, package_name, package_info, scope, diagnostics, logger, ctx
        )
    recheck = None if hook_filter is None else partial(_recheck_hook_pins, hook_filter, report)
    claude = native_claude_plugin
    packed = bool(personal) and _is_packed_bundle(package_info)
    team = {"personal_harnesses": personal, "packed_bundle": packed}
    if claude is not None and not getattr(claude, "held", False):
        team["carries_instructions"] = _carries_instructions(package_info, selection.targets, ctx)
    return PackageDeploymentPlan(
        selection, approvals, skip_bin, reason, codex_native, source_plan, claude, recheck, **team
    )


def _carries_instructions(package_info: Any, targets: Any, ctx: Any) -> bool:
    """Whether the instruction pass has work beside a native plugin: instructions to land
    now (the integrator reads only ``.apm/instructions/``, where normalization maps a
    packed bundle's), or instruction files the package's lock row still records, which
    that pass retires when the package no longer ships them."""
    path = getattr(package_info, "install_path", None)
    if not path or (Path(path) / ".apm" / "instructions").is_dir():
        return True
    lock = getattr(ctx, "existing_lockfile", None)
    reference = getattr(package_info, "dependency_ref", None)
    if lock is None or reference is None:
        return False
    locked = lock.dependencies.get(reference.get_unique_key())
    if locked is None:
        return False
    prefixes = tuple(
        f"{mapping.deploy_root or target.root_dir}/{mapping.subdir}/"
        for target in targets or ()
        if (mapping := target.primitives.get("instructions")) is not None
    )
    return bool(prefixes) and any(claim.startswith(prefixes) for claim in locked.deployed_files)


def _is_packed_bundle(package_info: Any) -> bool:
    """Whether *package_info* is a local `apm pack` bundle."""
    from apm_cli.bundle.local_bundle import detect_local_bundle
    from apm_cli.claude_plugins.admission import is_local_source

    path = getattr(package_info, "install_path", None)
    return (
        bool(path) and is_local_source(package_info) and detect_local_bundle(Path(path)) is not None
    )


def _report_parked_hooks(
    hook_filter: Any,
    *,
    hooks: bool,
    package_info: Any,
    package_name: str,
    scope: Any,
    diagnostics: Any,
    logger: Any,
    ctx: Any = None,
    at_write: bool = False,
    whole: bool = False,
    withheld: tuple[str, ...] = (),
) -> None:
    """Name each hook file the pin admission parked (a deny is named by the skip line).

    At the write the package's lock decision is taken again by its owner on the
    sealed bytes: a fold over every type's verdict, so a deny is never downgraded
    and the allowed types are only those still allowed (#6802).
    """
    trust = getattr(ctx, "exec_trust_ctx", None)
    if at_write and trust is not None:
        from .exec_gate import current_exec_decision

        status, allowed = current_exec_decision(
            lambda: trust, package_info, package_name, whole=whole, withheld=withheld
        )
        if status is not None:
            ctx.package_exec_status[package_name] = status
        else:  # no executable left to write: the lock claims no exec status (#6825)
            ctx.package_exec_status.pop(package_name, None)
        if allowed:
            ctx.package_exec_allowed_types[package_name] = allowed
        else:
            ctx.package_exec_allowed_types.pop(package_name, None)
    from apm_cli.security.executables import _strip_version
    from apm_cli.security.trust import REASON_DENIED, parked_hook_message

    from .exec_gate import resolve_package_key

    package = _strip_version(resolve_package_key(package_info, package_name))
    for item, parked_reason in hook_filter.parked:
        if not hooks and parked_reason == REASON_DENIED:
            continue
        message = parked_hook_message(package, item, parked_reason, user_scope=is_user_scope(scope))
        if diagnostics is not None:
            diagnostics.warn(message)
        elif logger is not None:
            logger.warning(message)


def _report_parked_skills(
    source_plan: DeployableSourcePlan,
    package_name: str,
    package_info: Any,
    scope: Any,
    diagnostics: Any,
    logger: Any,
    ctx: Any,
) -> None:
    """Name each skill parked because its frontmatter declares unapproved hooks."""
    from apm_cli.security.executables import EXEC_TYPE_HOOKS, _strip_version
    from apm_cli.security.trust import REASON_DENIED, REASON_UNAPPROVED, parked_hook_message
    from apm_cli.security.trust_fingerprint import hook_item_key

    from .exec_gate import resolve_package_key

    denied = EXEC_TYPE_HOOKS in (getattr(ctx, "package_denied_exec_types", None) or {}).get(
        package_name, frozenset()
    )
    package = _strip_version(resolve_package_key(package_info, package_name))
    for relative in sorted(source_plan.parked_hooked_skills):
        item = hook_item_key(source_plan.source_root, source_plan.source_root / relative)
        message = parked_hook_message(
            package,
            item,
            REASON_DENIED if denied else REASON_UNAPPROVED,
            user_scope=is_user_scope(scope),
        )
        if diagnostics is not None:
            diagnostics.warn(message)
        elif logger is not None:
            logger.warning(message)


def _recheck_hook_pins(
    hook_filter: Any, report: Callable[..., None], source: DeployableSourcePlan
) -> DeployableSourcePlan:
    """Drop and name every planned hook item (a hook file, or a hooked skill admitted
    on its pin) whose bytes no longer match its pin (#6802).

    Plans are built before any package is written, and a later package's trust
    question holds the run open, so the earlier verdict on read bytes is not
    enough: each hook file is judged again as it is when its package is written.
    """
    selection = source.hook_source_selection
    skills = [source.source_root / relative for relative in sorted(source.pinned_hooked_skills)]
    if selection is None and not skills:
        return source
    now = hook_filter.fresh()
    planned = [
        path
        for target in (selection.descriptor_files if selection is not None else ())
        for path in selection.descriptors_for(target)
    ]
    # A hooked skill admitted on its pin is judged again too, on sealed bytes.
    if all(now(path) for path in [*planned, *skills]):
        return source
    # Rebuilt, not subtracted: a file another primitive authorizes (a skill's
    # script a hook also runs) stays planned when the hook is dropped.
    rebuilt = source.with_hook_admission(now)
    kept = rebuilt.hook_source_selection
    written = kept is not None and any(map(kept.descriptors_for, kept.descriptor_files))
    # No hook left to write: the lock never credits hooks deployed (#6825 review).
    report(now, hooks=True, at_write=True, withheld=() if written else ("hooks",))
    return rebuilt


def carry_kept_loose_into_replay(
    result: dict,
    lock_dep: Any,
    deploy_root: Path,
    scratch_root: Path,
    user_scope: bool,
    live_targets: Iterable[TargetProfile] = (),
) -> None:
    """Carry the loose files a parked native replacement keeps into a drift replay (#5036).

    Install keeps them as they were; the replay renders no loose copy for a
    natively routed harness, so their live bytes stand in for it. Their lock
    hashes still bind them through content-integrity. Claims are selected
    through the live target profiles, and a claim under an external root
    (``CLAUDE_CONFIG_DIR`` outside HOME) lands in that root's replay
    projection (#5092).
    """
    import shutil

    plan = result.get("deployment_plan")
    if not isinstance(plan, PackageDeploymentPlan):
        return
    live = {target.name: target for target in live_targets}
    hashed = getattr(lock_dep, "deployed_file_hashes", None) or {}
    kept = plan.kept_loose_values(lock_dep.deployed_files, user_scope=user_scope, live_targets=live)
    # Only the parked harnesses selected these claims, so only they frame them (#5162).
    harnesses = plan.claude_native.harnesses if plan.claude_native is not None else frozenset()
    framing = [target for name, target in live.items() if name in harnesses]
    for value in kept:
        if value not in hashed:
            continue  # only bytes the lock binds by hash stand in for the replay
        try:
            live_root, replay_root, relative = _replay_frame(
                value, framing, deploy_root, scratch_root
            )
            validate_path_segments(relative, context="kept lock claim", reject_empty=True)
            live_file = ensure_path_within(live_root / relative, live_root)
            # Contain the copy at scratch_root: a symlinked replay root never redirects it.
            replayed = ensure_path_within(replay_root / relative, scratch_root)
        except PathTraversalError:
            continue  # a claim outside its root is never carried; drift reports it
        if has_symlink_component(live_root, live_root / relative) or not live_file.is_file():
            continue
        if replayed.exists() or replayed.is_symlink():
            continue  # another package rendered this path; its copy stands (#5108)
        replayed.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(live_file, replayed)


def _replay_frame(
    value: str, live_targets: Iterable[TargetProfile], deploy_root: Path, scratch_root: Path
) -> tuple[Path, Path, str]:
    """Return ``(live root, replay root, relative path)`` for one kept lock claim."""
    from apm_cli.install.audit_target_roots import external_replay_root

    if Path(value).is_absolute():
        # Among the harnesses that selected the claim, the deepest enclosing
        # root frames it, whatever the target order.
        frames = []
        for target in live_targets:
            root = target.managed_deploy_root
            if root is None:
                continue
            try:
                relative = Path(value).relative_to(root)
            except ValueError:
                continue
            frames.append((len(root.parts), root, target, relative))
        if not frames:
            raise PathTraversalError(f"kept lock claim {value!r} is outside every target root")
        _depth, root, target, relative = max(frames, key=lambda frame: frame[0])
        return root, external_replay_root(scratch_root, target), relative.as_posix()
    return deploy_root, scratch_root, value


def finish_replayed_package(
    result: dict, lock_dep: Any, frame: tuple, config: Any, live_targets: Iterable[TargetProfile]
) -> None:
    """Carry kept loose files into the replay, then report the package's output (#5048).

    *frame* is ``(package key, deploy root, scratch root)``; ``config.on_package``
    reads each package's own output before a later package overwrites it.
    """
    dep_key, deploy_root, scratch_root = frame
    carry_kept_loose_into_replay(
        result, lock_dep, deploy_root, scratch_root, config.user_scope, live_targets
    )
    if config.on_package is not None:
        config.on_package(dep_key, list(result.get("deployed_files") or ()), scratch_root)
