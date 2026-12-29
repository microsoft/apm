"""Canonical install outcome classification."""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from pathlib import PurePath
from typing import TYPE_CHECKING, Any, NoReturn

from apm_cli.models.results import InstallDisposition, InstallResult

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable

    from apm_cli.install.context import InstallContext


@dataclass(frozen=True)
class InstallCommandOutcome:
    """Adapter-facing command outcome derived from ``InstallResult.disposition``."""

    exit_code: int
    success_summary_allowed: bool


# Characters a POSIX shell takes literally mid-word; '#' starts a comment
# only at the start of a word, so ``owner/repo#v1`` needs no quoting.
_UNQUOTED_ARG = re.compile(r"[\w@%+=:,./#^~-]+")
_SUCCESS_SUMMARY_DISPOSITIONS = frozenset(
    {
        InstallDisposition.SUCCESS,
        InstallDisposition.PARTIAL_SUCCESS,
        InstallDisposition.DRY_RUN,
    }
)


_CHANGED_COUNTER_KEYS = (
    "prompts",
    "agents",
    "skills",
    "sub_skills",
    "instructions",
    "commands",
    "hooks",
    "canvases",
)


def integration_changed_files(result: dict) -> int:
    """Return how many deployed files one package's integration changed (#4184).

    ``integrate_package_primitives`` is the single owner of this count: it
    records ``files_changed`` once every primitive kind ran. Early-exit results
    (no targets, refused packages) fall back to the per-kind counters, which
    count only fresh writes, never adopted or unchanged files.
    """
    changed = result.get("files_changed")
    if isinstance(changed, int):
        return changed
    return sum(int(result.get(key, 0) or 0) for key in _CHANGED_COUNTER_KEYS)


def package_install_count(result: dict | None, *, fetched: bool) -> int:
    """Return 1 when one package counts as installed this run, else 0 (#4184).

    A package counts when its bytes were freshly fetched, when integration
    changed any deployed file, or when it was natively registered (an Agent
    Plugin deploys no primitives by design). A converged package counts zero.
    """
    if fetched:
        return 1
    if not result:
        return 0
    return int(integration_changed_files(result) > 0 or bool(result.get("native_plugin")))


def diagnostic_error_count(diagnostics: object | None) -> int:
    """Return a defensive integer error count."""
    if diagnostics is None:
        return 0
    try:
        return int(getattr(diagnostics, "error_count", 0))
    except (TypeError, ValueError):
        return 0


def agent_plugin_target_excluded_count(diagnostics: object | None) -> int:
    """Return the number of target-excluded Agent Plugin packages."""
    if diagnostics is None:
        return 0
    value = getattr(diagnostics, "agent_plugin_target_excluded_count", 0)
    if isinstance(value, int):
        return value
    if not isinstance(value, str):
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def install_command_outcome(result: InstallResult) -> InstallCommandOutcome:
    """Return the command outcome owned by ``InstallResult.disposition``."""
    if result.disposition in _SUCCESS_SUMMARY_DISPOSITIONS:
        return InstallCommandOutcome(exit_code=0, success_summary_allowed=True)
    if result.disposition is InstallDisposition.CANCELLED:
        return InstallCommandOutcome(exit_code=0, success_summary_allowed=False)
    return InstallCommandOutcome(exit_code=1, success_summary_allowed=False)


def apply_install_command_outcome(result: InstallResult) -> InstallCommandOutcome:
    """Synchronize ``result.exit_code`` with the canonical disposition outcome."""
    outcome = install_command_outcome(result)
    result.exit_code = outcome.exit_code
    return outcome


def _component_value(value: str) -> str:
    """Return the normalized selectable component path."""
    return PurePath(value.replace("\\", "/")).as_posix()


def missing_requested_components(
    *,
    requested: Iterable[str],
    available: Collection[str],
) -> tuple[str, ...]:
    """Return requested component paths absent from the available path set."""
    available_values = frozenset(_component_value(str(value)) for value in available)
    return tuple(
        requested_value
        for requested_value in (_component_value(str(value)) for value in requested)
        if requested_value not in available_values
    )


def require_requested_components(
    diagnostics: object,
    *,
    option: str,
    component: str,
    requested: Iterable[str],
    available: Collection[str],
    package: str,
    install_spec: str | None = None,
    retry_args: tuple[str, ...] = (),
    aliases: Collection[str] = (),
) -> bool:
    """Record one canonical failure when requested components are unavailable.

    *aliases* also satisfy a request but are never listed as available.

    *install_spec* is the ``apm install`` argument that reinstalls *package*;
    when given, the failure ends with one runnable ``apm install`` command
    that selects available components instead of free-text advice.
    """
    requested_values = tuple(str(value) for value in requested)
    available_names = frozenset(_component_value(str(value)) for value in available)
    missing = missing_requested_components(
        requested=requested_values,
        available=available_names | frozenset(_component_value(str(alias)) for alias in aliases),
    )
    if not missing:
        return True

    available_display = ", ".join(sorted(available_names)) or "(none)"
    qualifier = "matched no declared" if len(missing) == len(requested_values) else "did not match"
    message = (
        f"{option} {qualifier} {component}s in '{package}'. "
        f"Requested: {', '.join(missing)}. Available: {available_display}. "
    )
    if install_spec:
        message += _available_components_next_step(
            option=option,
            component=component,
            install_spec=install_spec,
            requested=requested_values,
            available=available_names,
            retry_args=retry_args,
        )
    else:
        message += (
            f"Choose an available {component} or update the package manifest, then reinstall."
        )
    diagnostics.error(message, package=package)
    return False


def _available_components_next_step(
    *,
    option: str,
    component: str,
    install_spec: str,
    requested: tuple[str, ...],
    available: frozenset[str],
    retry_args: tuple[str, ...] = (),
) -> str:
    """Return the one runnable install command that selects available components."""
    kept = [
        value
        for value in dict.fromkeys(_component_value(value) for value in requested)
        if value in available
    ]
    selection = kept or sorted(available)[:1]
    argv = ["apm", "install", install_spec]
    for value in selection:
        argv.extend((option, value))
    argv.extend(retry_args)
    command = " ".join(
        arg if _UNQUOTED_ARG.fullmatch(arg) and not arg.startswith("#") else shlex.quote(arg)
        for arg in argv
    )
    if not selection:
        return f"Run '{command}' to install the package without {option}."
    noun = component if len(selection) == 1 else f"{component}s"
    return f"Run '{command}' to install the available {noun}."


def result_from_install_context(ctx: InstallContext) -> InstallResult:
    """Build and classify the canonical result carried by an install context."""
    from apm_cli.native_plugins.scopes import native_routes

    complete_dep_keys = getattr(ctx, "update_plan_complete_dep_keys", None)
    return finalize_install_result(
        InstallResult(
            ctx.installed_count,
            ctx.total_prompts_integrated,
            ctx.total_agents_integrated,
            ctx.diagnostics,
            package_types=dict(ctx.package_types),
            target_decision=getattr(ctx, "target_decision", None),
            exec_allow_map=getattr(ctx, "exec_allow_map", None),
            exec_allow_resolved=getattr(ctx, "exec_trust_ctx", None) is not None,
            active_package_keys=(
                frozenset(complete_dep_keys) if complete_dep_keys is not None else None
            ),
            claude_native_keys=native_routes(getattr(ctx, "claude_native_keys", None)),
            mcp_policy_enforced=bool(getattr(ctx, "mcp_policy_enforced", False)),
            legacy_adopted=int(getattr(ctx, "legacy_adopted", 0)),
            deploy_eligible_count=deploying_package_count(ctx),
            require_deployment=_requires_deployment(ctx),
            service_pending_count=service_pending_count(ctx),
            disposition=(
                InstallDisposition.FAILED
                if remote_local_path_refused(ctx)
                else InstallDisposition.SUCCESS
            ),
        ),
        force=bool(getattr(ctx, "force", False)),
    )


def remote_local_path_refused(ctx: InstallContext) -> bool:
    """Whether resolution refused a local path for its declarer (req-mf-016 (e), #2818).

    The refusal was already reported; it fails the install before the lockfile is
    written, so a refused entry never leaves a run that exits 0.
    """
    refused = getattr(ctx, "refused_remote_local_keys", None)
    if refused is None:
        return False
    if isinstance(refused, (set, frozenset)):
        return bool(refused)
    # Any other value is an unexpected record of refusals: fail closed.
    return True


def deploying_package_count(ctx: Any) -> int:
    """Packages this run leaves deployed to a selected target (#2796, #7512).

    A package counts when it owns a deployed file, written now or already current
    (a frozen install, a replay), when its native deployment was admitted, when its
    admitted hook entries are merged into a selected target's config, or when the
    services stage reports it left an MCP or LSP server entry on a selected target. A
    target-excluded or parked plugin, a package its own ``targets:`` skips and a
    package with no deployable content own none, so they do not count.
    """
    files = getattr(ctx, "package_deployed_files", None) or {}
    owning = {key for key, paths in files.items() if paths}
    native = len(getattr(ctx, "claude_native_plugins", None) or {})
    native += len(getattr(ctx, "codex_native_plugins", None) or {})
    native += len(getattr(ctx, "service_deploying_owners", None) or ())
    # Merged hook entries, written now or already current, own no file (#7570).
    native += len(set(getattr(ctx, "hook_deploying_keys", None) or ()) - owning)
    return len(owning) + native


def service_pending_count(ctx: Any) -> int:
    """Packages declaring servers whose services-stage report is still to come (#7559).

    Only a caller that hands the pipeline its reconciler settles the verdict after its
    services stage, so only it defers: ``apm install``, whose stage runs it in the
    pipeline, or after it under ``--frozen``. ``apm update``, ``deps update``, ``lock``
    and a frozen ``InstallService.run`` with no reconciler judge as before (#7570).
    """
    candidates = getattr(ctx, "service_candidate_keys", None) or ()
    if not candidates or getattr(ctx, "service_deploying_owners", None) is not None:
        return 0
    return len(candidates) if getattr(ctx, "reconcile_services", None) is not None else 0


def pipeline_reconciler(ctx: Any) -> Any:
    """The services reconciler the pipeline's own stage runs; ``None`` when there is
    none or the command runs it once the pipeline returns (``--frozen``, #7570)."""
    reconcile = getattr(ctx, "reconcile_services", None)
    return None if getattr(reconcile, "after_pipeline", False) is True else reconcile


def service_verdict_pending(result: InstallResult | None) -> bool:
    """Whether the #2796 verdict waits on what the services stage configured (#7559).

    Only a run that skipped a target-excluded plugin and holds a server declaration
    does; any other run never reads the staged lockfile for it.
    """
    return bool(
        result is not None
        and result.service_pending_count
        and agent_plugin_target_excluded_count(result.diagnostics)
    )


def verdict_awaits_services(ctx: Any) -> bool:
    """Whether only this install's services stage can still settle its #2796 verdict (#7559).

    The run skipped a target-excluded plugin, deploys no other package and holds a
    server declaration: a refusal then rolls the whole install back, so its deploy
    journal stays open until the verdict holds. Any other run never waits (#7570).
    """
    if ctx.lockfile_only or pipeline_reconciler(ctx) is None:
        return False
    result = result_from_install_context(ctx)
    # A package a selected target receives settles it; a merely installed one does not.
    return service_verdict_pending(result) and not result.deploy_eligible_count


def settle_service_deployments(result: InstallResult, owners: frozenset[str]) -> None:
    """Replace the pending server declarations with what the services stage configured.

    A ``--frozen`` install reconciles services after the pipeline returned, so the
    command classifies its result again once this settles (#7559).
    """
    if result.service_pending_count:
        result.service_pending_count = 0
        result.deploy_eligible_count += len(owners)


def _requires_deployment(ctx: InstallContext) -> bool:
    """Lock-only runs intentionally deploy nothing. Updates settle services outside
    the pipeline, so preserve their acquisition verdict until that stage (#7677).
    An install with --update still supplies its own reconciler.
    """
    if getattr(ctx, "lockfile_only", False):
        return False
    updating = (
        getattr(ctx, "update_refs", False) and getattr(ctx, "reconcile_services", None) is None
    )
    return not (updating and ctx.installed_count)


def _only_target_excluded_plugins(result: InstallResult) -> bool:
    """Whether target exclusion left no package a selected target receives (#2796, #7512).

    A package whose files are already current (a replay, a frozen install) installs
    none yet a selected target receives it, so it counts: ``install --frozen`` then
    agrees with the install that skipped the plugin. A package its own ``targets:``
    skips does not count. A package declaring servers holds the verdict until the
    services stage reports whether it configured one (#7559).
    """
    if not result.require_deployment or not agent_plugin_target_excluded_count(result.diagnostics):
        return False
    pending = result.service_pending_count
    return not (result.deploy_eligible_count or pending)


TARGET_EXCLUDED_REFUSAL = (
    "No selected target received a package: an Agent Plugin was skipped for the "
    "selected targets and no other dependency deployed to them; run the step printed "
    "for it above."
)


def report_refusal_reason(logger: Any, result: InstallResult) -> None:
    """Name, once, the rule that failed the run (#2796, #7570); silent on success."""
    reason = getattr(result, "refusal_reason", None)
    if reason and result.disposition is InstallDisposition.FAILED and logger is not None:
        logger.error(reason)


def finalize_install_result(
    result: InstallResult,
    *,
    force: bool,
) -> InstallResult:
    """Classify diagnostics before hooks, transaction completion, or return."""
    if result.disposition in {
        InstallDisposition.CANCELLED,
        InstallDisposition.DRY_RUN,
        InstallDisposition.VALIDATION_FAILED,
    }:
        apply_install_command_outcome(result)
        return result
    diagnostics = result.diagnostics
    has_critical = bool(
        diagnostics is not None and getattr(diagnostics, "has_critical_security", False)
    )
    if _only_target_excluded_plugins(result):
        result.refusal_reason = TARGET_EXCLUDED_REFUSAL
        result.disposition = InstallDisposition.FAILED
    if (
        result.disposition is InstallDisposition.FAILED
        or diagnostic_error_count(diagnostics) > 0
        or (has_critical and not force)
    ):
        result.disposition = InstallDisposition.FAILED
    apply_install_command_outcome(result)
    return result


def direct_dependency_failed(ctx: InstallContext) -> bool:
    """Whether a direct dependency failed to resolve or download (#3874)."""
    direct_keys = {dep.get_unique_key() for dep in ctx.all_apm_deps}
    return bool(set(ctx.callback_failures) & direct_keys)


def selected_dependency_failed(ctx: InstallContext) -> bool:
    """Whether a direct dependency, or one the selected graph reaches, failed (#5463).

    A refused remote-declared path counts too (#2818 G5): it is no node of the
    graph, so an unchanged update would otherwise report it as current.
    """
    selected = {dep.get_unique_key() for dep in ctx.deps_to_install}
    return (
        direct_dependency_failed(ctx)
        or bool(set(ctx.callback_failures) & selected)
        or remote_local_path_refused(ctx)
    )


def _direct_virtual_subdirectory_failed(ctx: InstallContext) -> bool:
    failed = set(ctx.callback_failures)
    return any(
        dep.get_unique_key() in failed and dep.is_virtual_subdirectory() for dep in ctx.all_apm_deps
    )


def raise_selected_dependency_failure(ctx: InstallContext) -> NoReturn:
    """Fail before the update plan with each stored resolution diagnostic (#5463).

    Drains transitive failures into the run's diagnostics as install does,
    then renders them through install's barrier; each names its own fix. A
    failed direct virtual-subdirectory package keeps install's direct-failure
    message: #5895 moved its fetch from install's barrier into resolution.
    """
    ctx.diagnostics = ctx.diagnostics or getattr(ctx.logger, "diagnostics", None)
    if ctx.diagnostics is not None:
        for dep_display, fail_msg in ctx.transitive_failures:
            ctx.diagnostics.error(fail_msg, package=dep_display)
    if _direct_virtual_subdirectory_failed(ctx):
        raise_direct_dependency_failure(ctx)
    raise_direct_dependency_failure(
        ctx, "One or more dependencies failed to resolve; nothing was changed."
    )


def stop_before_integration(ctx: InstallContext, diagnostics: object) -> InstallResult:
    """End an install whose direct dependency failed, before anything integrates.

    The apply barrier (#3874): a failure with error diagnostics returns the
    failed result; one reported only to the console (a local path that is not
    a package) raises, as a failure found during integration would.
    """
    ctx.diagnostics = diagnostics
    result = result_from_install_context(ctx)
    if result.disposition is InstallDisposition.FAILED:
        return result
    raise_direct_dependency_failure(ctx)


def raise_direct_dependency_failure(
    ctx: InstallContext,
    message: str = (
        "One or more direct dependencies failed validation. Run with --verbose for details."
    ),
) -> NoReturn:
    """Render the diagnostic summary and fail the install on a direct dependency."""
    from .errors import DirectDependencyError

    if ctx.diagnostics and ctx.diagnostics.has_diagnostics:
        ctx.diagnostics.render_summary()
    raise DirectDependencyError(message)


def local_bundle_update_next_step(names, file_count: int, scope) -> str:
    """Explain why 'apm update' leaves local bundles untouched and how to update one (#4318)."""
    from apm_cli.core.scope import is_user_scope

    if names:
        noun = "Local bundle" if len(names) == 1 else "Local bundles"
        subject = f"{noun} {', '.join(names)}"
    else:
        subject = f"Local bundle content ({file_count} file(s))"
    from apm_cli.core.remediation import LOCAL_BUNDLE_UPDATE

    step = LOCAL_BUNDLE_UPDATE
    if is_user_scope(scope):
        step = step.with_command("apm install -g <newer-bundle-file>")
    return f"{subject} not updated: 'apm update' refreshes apm.yml dependencies only. {step.sentence()}"


def local_bundle_parked_next_step(slug: str, exec_types, scope) -> str:
    """Name a local bundle whose executables stay parked and how to approve them (#4441).

    Same remedy as ``apm approve --pending``: approve the exact key under
    ``executables.allow``, then reinstall the bundle.
    """
    from apm_cli.core.remediation import LOCAL_BUNDLE_EXECUTABLES_PARKED
    from apm_cli.core.scope import is_user_scope
    from apm_cli.security.trust import approve_command

    pending = approve_command("--pending", user_scope=is_user_scope(scope))
    remedy = LOCAL_BUNDLE_EXECUTABLES_PARKED.with_command(pending)
    return (
        f"Local bundle '{slug}': {', '.join(exec_types)} parked, awaiting approval. "
        f"{remedy.sentence()}"
    )


def frozen_verified_line(result) -> str:
    """The closing line of a successful --frozen replay."""
    adopted = int(getattr(result, "legacy_adopted", 0) or 0)
    if not adopted:
        return "Deployed files verified against apm.lock.yaml."
    from apm_cli.core.remediation import LEGACY_RENDER_MIGRATE

    return (
        f"Adopted {adopted} file(s) deployed by APM before 0.37, unchanged as committed. "
        f"{LEGACY_RENDER_MIGRATE.sentence()}"
    )
