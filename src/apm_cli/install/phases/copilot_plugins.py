"""Native GitHub Copilot Agent Plugin capability phase (issue #2703).

``activate`` publishes the resolved native-registration capability so the
Agent Plugin deployment boundary can admit a verified plugin during
integration. Declaring admitted plugins to Copilot belongs to the shared
native-plugin phase (``phases/claude_plugins.py``, #3921).
"""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING

from apm_cli.copilot_plugins.capability import (
    activate_native_registration,
    reset_native_registration,
    resolve_native_registration_capability,
)

if TYPE_CHECKING:
    from apm_cli.install.context import InstallContext
    from apm_cli.models.results import InstallResult

_REGISTRATION_ATTR = "_copilot_registration_token"


def activate(ctx: InstallContext) -> None:
    """Resolve and publish the native registration capability for this install.

    The verdict is the team's: a personal target (#6608) never admits a native
    plugin, so it can neither change the verdict nor receive the plugin.
    """
    from apm_cli.install.harness_overlay import is_personal_target

    team = [t for t in getattr(ctx, "targets", None) or () if not is_personal_target(ctx, t.name)]
    capability = resolve_native_registration_capability(team)
    ctx.copilot_registration = capability
    _log_capability_decision(ctx, capability)
    setattr(ctx, _REGISTRATION_ATTR, activate_native_registration(capability))


def _log_capability_decision(ctx: InstallContext, capability) -> None:
    """Trace the native-registration verdict at verbose level.

    Admission is a pure function of the resolved target names -- it never
    probes a Copilot binary -- so the verdict is known immediately, with
    nothing deferred and no subprocess spawned.
    """
    logger = getattr(ctx, "logger", None)
    if logger is None:
        return
    if capability.supported:
        logger.verbose_detail("Copilot native registration: available (copilot targeted)")
        return
    logger.verbose_detail("Copilot native registration: unavailable (copilot target not selected)")


class ActivatePhase:
    """Adapter so the activate step gets ``_run_phase`` timing like its siblings.

    ``activate`` publishes the capability at the phase seam so it earns the
    same verbose ``Phase: ...`` timing line the registration ``run`` seam
    gets, even though resolving it is now a pure, immediate computation with
    no subprocess involved.
    """

    @staticmethod
    def run(ctx: InstallContext) -> None:
        activate(ctx)


def deactivate(ctx: InstallContext) -> None:
    """Retire the published capability at the end of the install command."""
    token = getattr(ctx, _REGISTRATION_ATTR, None)
    if token is None:
        return
    setattr(ctx, _REGISTRATION_ATTR, None)
    # A token created in another context is not ours to reset.
    with contextlib.suppress(ValueError):
        reset_native_registration(token)


def bind_retained_generation(ctx: InstallContext, lock) -> None:
    from apm_cli.agent_plugins.loader import load_agent_plugin
    from apm_cli.claude_plugins.admission import (
        ClaudeNativePlugin,
        fingerprint_native_claude_source,
    )
    from apm_cli.claude_plugins.registrar import (
        native_ownership,
        plan_native_declarations,
        scope_binding,
    )
    from apm_cli.copilot_plugins.generations import prepare_copilot_generation
    from apm_cli.core.scope import is_user_scope, manifest_root
    from apm_cli.install.patch_preparation import PatchEvidenceRefusal
    from apm_cli.install.source_helpers import retained_upstream_matches_lock
    from apm_cli.native_plugins.record import NativePluginRecord

    key = ctx.retained_copilot_key
    modules = ctx.apm_modules_dir
    row = lock.get_dependency(key) if key else None
    if row is None or modules is None:
        raise PatchEvidenceRefusal(f"{key}: missing verified Copilot dependency evidence.")
    ctx.copilot_registration.require()
    user_scope = is_user_scope(ctx.scope)
    previous = native_ownership(ctx.existing_lockfile) if ctx.existing_lockfile else None
    restoring = key in ctx.retired_patch_keys
    if restoring:
        source = row.to_dependency_ref().get_install_path(modules)
        if row.patch is not None or not retained_upstream_matches_lock(row, source, lockfile=lock):
            raise PatchEvidenceRefusal(f"{key}: restored Copilot publisher content differs.")
        approved = ctx.claude_native_plugins.get(key)
        if approved is None:
            raise PatchEvidenceRefusal(f"{key}: restored Copilot publisher was not admitted.")
        approved_pin = approved.approved_pin
    else:
        prepared = prepare_copilot_generation(
            manifest_root(ctx.project_root, user_scope=user_scope),
            modules,
            key,
            prospective_lock=lock,
            effective_source=ctx.effective_patch_sources[key],
        )
        ctx.retained_copilot_generation = prepared
        source = prepared.path
        approved_pin = prepared.payload_fingerprint
    plugin = load_agent_plugin(source)
    digest = fingerprint_native_claude_source(source, portable=not user_scope)
    marketplace, root = scope_binding(
        user_scope=user_scope, modules_dir=modules, deploy_root=ctx.project_root, previous=previous
    )
    row.native_plugin = NativePluginRecord(plugin.identity.name, digest, marketplace, root)
    admission = ClaudeNativePlugin(
        key,
        plugin.identity.name,
        source,
        digest,
        approved_pin=approved_pin,
        harnesses=frozenset({"copilot"}),
        agent_plugin=True,
    )

    ctx.claude_native_plugins[key] = admission
    decisions = plan_native_declarations(
        modules_dir=modules,
        scope=ctx.scope,
        previous=previous,
        lockfile=lock,
        prepared=ctx.claude_native_plugins,
        deploy_root=ctx.project_root,
        run_targets={"copilot"},
    )
    if decisions is None:
        raise PatchEvidenceRefusal(f"{key}: cannot verify the planned Copilot registration.")
    row.native_declared = sorted(decisions.get(plugin.identity.name, ()))


def reconcile_retained(ctx: InstallContext, result: InstallResult) -> None:
    from apm_cli.claude_plugins.registrar import (
        RetainedNativeDeployment,
        native_ownership,
        reconcile_native_plugins,
    )
    from apm_cli.copilot_plugins.registrar import (
        _verify_copilot_declaration,
        verify_registered_generation,
    )
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path
    from apm_cli.install.patch_preparation import PatchEvidenceRefusal
    from apm_cli.install.service import InstallService

    key = ctx.retained_copilot_key
    if key is None:
        return
    modules = ctx.apm_modules_dir
    lock_path = get_lockfile_path(ctx.apm_dir)
    lock = LockFile.read(lock_path)
    row = lock.get_dependency(key) if lock else None
    if modules is None or row is None:
        raise PatchEvidenceRefusal(f"{key}: missing verified Copilot dependency evidence.")
    policy = getattr(ctx.policy_fetch, "policy", None)
    if InstallService.frozen_disposition(ctx).replay:
        verify_registered_generation(
            ctx.project_root, modules, key, scope=ctx.scope, policy=policy, prospective_lock=lock
        )
        return
    previous = native_ownership(ctx.existing_lockfile) if ctx.existing_lockfile else None
    restoring = key in ctx.retired_patch_keys
    admission = ctx.claude_native_plugins.get(key)
    if admission is None or row.native_plugin is None:
        raise PatchEvidenceRefusal(f"{key}: missing staged Copilot publication evidence.")
    source = admission.source_root
    prepared = ctx.retained_copilot_generation
    generations = {key: prepared} if prepared is not None else {}

    def settle() -> None:
        _verify_copilot_declaration(ctx.project_root, modules, key, ctx.scope, source, lock)
        ctx.transaction.complete(result)

    reconcile_native_plugins(
        modules_dir=modules,
        scope=ctx.scope,
        previous=previous,
        lockfile=lock,
        prepared=ctx.claude_native_plugins,
        deploy_root=ctx.project_root,
        run_targets={"copilot"},
        logger=ctx.logger,
        retained=RetainedNativeDeployment(
            copilot_generations=generations,
            settle=settle,
            restored_keys=frozenset({key}) if restoring else frozenset(),
        ),
    )
