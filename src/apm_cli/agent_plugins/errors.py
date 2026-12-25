"""Typed failures raised by the Agent Plugins contract loader."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from apm_cli.core.remediation import AGENT_PLUGIN_BUNDLE_ROUTE, AGENT_PLUGIN_LEGACY_REPACK

if TYPE_CHECKING:
    from apm_cli.models.apm_package import DependencyReference, PackageInfo

AGENT_PLUGIN_RECOVERY = (
    f"{AGENT_PLUGIN_LEGACY_REPACK.sentence()} Otherwise, ask the publisher for one."
)
AGENT_PLUGIN_DEPLOYMENT_BLOCKED = (
    "Agent Plugins v1.0.0 deployment is blocked because this install's "
    "effective target selection does not include 'copilot'. "
    "Re-run with --target copilot. " + AGENT_PLUGIN_RECOVERY
)
AGENT_PLUGIN_BUNDLE_ROUTE_BLOCKED = (
    "Agent Plugins v1.0.0 packages cannot be installed through the imperative "
    "local-bundle route, which deploys loose primitives and owns no lockfile "
    "row. " + AGENT_PLUGIN_BUNDLE_ROUTE.sentence()
)
AGENT_PLUGIN_IR_MISSING = (
    "Native Agent Plugin canonical IR is missing, so deployment was blocked. "
    + AGENT_PLUGIN_RECOVERY
)


class AgentPluginError(ValueError):
    """Base class for fail-closed Agent Plugin contract failures."""


class NotAgentPluginError(AgentPluginError):
    """Raised when a directory does not declare an Agent Plugins schema."""


class AgentPluginManifestError(AgentPluginError):
    """Raised when root plugin.json violates the selected contract."""


class UnsupportedAgentPluginVersionError(AgentPluginManifestError):
    """Raised when plugin.json selects an unsupported Agent Plugins version."""


class AgentPluginManifestAuthorityError(AgentPluginManifestError):
    """Raised when apm.yml attempts to override portable plugin identity."""


class AgentPluginLegacyBoundaryError(AgentPluginError):
    """Raised when native Agent Plugin input reaches Claude normalization."""


class AgentPluginDeploymentBoundaryError(AgentPluginError):
    """Raised when native Agent Plugin content reaches a deployment boundary."""


class AgentPluginTargetExcludedError(AgentPluginDeploymentBoundaryError):
    """Raised when this install simply does not target the ``copilot`` target.

    The effective target set (project-level or per-dependency) never selected
    ``copilot``, so native registration is not applicable. This is NON-fatal --
    the package is skipped with one warning and the rest of the batch installs
    -- whereas missing canonical IR or the imperative bundle route stays fatal.
    Admission never depends on whether a Copilot binary exists or which
    version it reports, so this is the ONLY way native registration is
    unsupported for a canonical Agent Plugin.
    """


def enforce_agent_plugin_deployment_boundary(
    package_info: Any | None = None,
    *,
    bundle_info: Any | None = None,
    admission: bool = True,
) -> None:
    """Block native Agent Plugin deployment unless the target admits it.

    With *admission* off only the canonical IR is required: reading what a
    plugin contains (``apm audit --ci``, #7511) never depends on its targets.

    A native Agent Plugin is admitted only when the canonical capability owner
    (:mod:`apm_cli.copilot_plugins.capability`) reports that the effective
    targets include ``copilot`` -- never based on whether a Copilot binary
    exists or which version it reports. Everything else -- a non-Copilot
    target, a legacy bundle route, or missing canonical IR -- stays fail-closed
    with a precise reason.
    """
    from apm_cli.bundle.formats import BundleFormat
    from apm_cli.copilot_plugins.capability import current_native_registration
    from apm_cli.models.validation import PackageType

    if (
        bundle_info is not None
        and getattr(bundle_info, "format", None) == BundleFormat.AGENT_PLUGIN.value
    ):
        raise AgentPluginDeploymentBoundaryError(AGENT_PLUGIN_BUNDLE_ROUTE_BLOCKED)
    if package_info is None:
        return
    if package_info.package_type is not PackageType.AGENT_PLUGIN:
        return
    package = getattr(package_info, "package", None)
    if package is None or getattr(package, "agent_plugin", None) is None:
        raise AgentPluginDeploymentBoundaryError(AGENT_PLUGIN_IR_MISSING)
    if not admission:
        return
    capability = current_native_registration()
    if capability is not None and capability.supported:
        return
    # Not supported: the only reason admission is unsupported is that the
    # effective target set never selected ``copilot`` -- admission never
    # depends on whether a Copilot binary exists or which version it
    # reports, so there is nothing else to distinguish here. This is
    # skippable and non-fatal for the batch.
    raise AgentPluginTargetExcludedError(
        capability.reason if capability is not None else AGENT_PLUGIN_DEPLOYMENT_BLOCKED
    )


def preflight_reintegration_survivors(
    dependencies: Iterable[DependencyReference],
    modules_dir: Path,
    *,
    require_valid_installed: bool = False,
    hook_sources: Iterable[str] = (),
) -> list[tuple[DependencyReference, PackageInfo]]:
    """Validate installed survivors before clear-then-rebuild integration.

    A survivor is a package NOT being acted on. If such a package is a native
    Agent Plugin whose effective targets simply do not select ``copilot``, it
    is dropped from the rebuild plan -- its existing registration bytes (if
    any) are left untouched -- rather than aborting every unrelated
    ``apm install`` / ``update`` / ``uninstall``. This is routine and silent:
    admission never depends on whether a Copilot binary exists, so there is no
    "cannot be refreshed right now" state to warn about. Structural
    corruption (missing IR, wrong route) is still fatal.
    """
    from apm_cli.core.remediation import scoped_command
    from apm_cli.integration.hook_ownership import dependency_hook_source_marker
    from apm_cli.models.apm_package import build_installed_package_info
    from apm_cli.utils.diagnostics import printable_ascii_text

    owners: set[str] | None = None
    plan = []
    seen: set[str] = set()
    for dependency in dependencies:
        dep_key = dependency.get_unique_key()
        if dep_key in seen:
            continue
        seen.add(dep_key)
        try:
            install_path = dependency.get_install_path(modules_dir)
        except ValueError:
            if require_valid_installed:
                raise
            continue
        package_info = build_installed_package_info(dependency, modules_dir)
        if package_info is None:
            if not install_path.exists():
                if owners is None:
                    owners = set(hook_sources)
                if owners and owners.intersection(
                    (dep_key, dependency_hook_source_marker(dependency), install_path.name)
                ):
                    remedy = scoped_command("apm install")
                    raise ValueError(
                        f"Cannot rebuild hooks for {printable_ascii_text(dependency.get_identity())}: "
                        "its copy in apm_modules/ is missing. Nothing was changed. "
                        f"Run '{remedy}' and try again."
                    )
            elif require_valid_installed:
                raise ValueError(
                    "Cannot validate surviving package before integration rebuild: "
                    f"{dependency.get_identity()}"
                )
            continue
        try:
            enforce_agent_plugin_deployment_boundary(package_info)
        except AgentPluginTargetExcludedError:
            continue
        plan.append((dependency, package_info))
    return plan
