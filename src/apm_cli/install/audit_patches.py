"""Retained-patch evidence checks used by locked audit replay."""

from __future__ import annotations

from collections import defaultdict
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

import yaml

from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
from apm_cli.core.deployment_state import LocatorKind
from apm_cli.deps.patch_evidence import PreparedPatchEvidence, is_sha256
from apm_cli.integration.service_sources import EffectiveServiceSource
from apm_cli.models.patch_registration import is_link_or_reparse
from apm_cli.utils.content_hash import compute_file_hash
from apm_cli.utils.path_security import ensure_path_within

from .audit_target_roots import claims_for_root, external_replay_root, replay_target
from .errors import PolicyViolationError
from .patch_image import PatchApplicationError, VerifiedPackageSource, patched_source_image
from .patch_preparation import (
    load_patch_intents,
    patch_lock_mismatches,
    patch_package_boundary,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from apm_cli.core.deployment_state import DeploymentRecord
    from apm_cli.deps.lockfile import LockedDependency, LockFile
    from apm_cli.install.cache_pin import ColdPublisherEvidence
    from apm_cli.install.drift import ReplayConfig
    from apm_cli.integration.targets import TargetProfile
    from apm_cli.policy.schema import ApmPolicy


class PatchReplayError(RuntimeError):
    """A retained patch integrity boundary could not be verified."""


def verify_audit_patch_policy(policy: ApmPolicy | None, keys: set[str]) -> None:
    if (
        keys
        and policy is not None
        and policy.enforcement == "block"
        and policy.dependencies.deny_patched
    ):
        raise PatchReplayError(
            "Policy forbids retained dependency patches for " + ", ".join(sorted(keys))
        )


class AuditPatchReplay:
    """Verify locked patch inputs and render claims through the normal replay."""

    def __init__(
        self,
        root: Path,
        lock: LockFile,
        *,
        enabled: bool,
        on_service_source: Callable[[EffectiveServiceSource], None] | None = None,
    ) -> None:
        self.on_service_source = on_service_source
        self.records = lock.patch_evidence()
        self.lock = lock
        self.intents = {}
        self.claims: dict[str, list[DeploymentRecord]] = defaultdict(list)
        if not enabled:
            if self.records:
                raise PatchReplayError("Retained patch evidence requires patch-aware audit replay.")
            return
        try:
            self.intents = load_patch_intents(root)
        except (OSError, ValueError, yaml.YAMLError) as exc:
            raise PatchReplayError(
                f"Cannot verify retained patch registrations or artifacts: {exc}"
            ) from exc
        reasons = patch_lock_mismatches(self.intents, lock, require_all=True)
        if reasons:
            raise PatchReplayError(
                "Retained patch intent differs from apm.lock.yaml. " + "; ".join(reasons)
            )
        if self.records:
            for record in DeploymentLedgerCodec.from_lockfile(lock).records.values():
                for owner in record.owners:
                    if owner in self.records:
                        self.claims[owner].append(record)

    def enforce_policy(self, provider: Callable[[], ApmPolicy | None]) -> None:
        if self.records:
            try:
                policy = provider()
            except PolicyViolationError as exc:
                raise PatchReplayError(f"Cannot verify retained patch policy: {exc}") from exc
            verify_audit_patch_policy(policy, set(self.records))
            if policy is not None and policy.enforcement == "block":
                from apm_cli.policy.matcher import check_dependency_allowed

                for key in self.records:
                    dependency = self.lock.dependencies[key]
                    allowed, reason = check_dependency_allowed(
                        dependency.to_dependency_ref(), policy.dependencies
                    )
                    if not allowed:
                        raise PatchReplayError(f"{key}: retained patch dependency denied: {reason}")

    def has_native_installation(
        self, dependency: LockedDependency, upstream: Path, modules_dir: Path
    ) -> bool:
        """Distinguish a first-time frozen install from a prior or pending binding."""
        from apm_cli.claude_plugins.registrar import claude_settings_path
        from apm_cli.codex_plugins.manifest import is_codex_compatibility_manifest
        from apm_cli.codex_plugins.registrar import owns_codex_dependency
        from apm_cli.copilot_plugins.registrar import catalog_path_for, ledger_path_for
        from apm_cli.copilot_plugins.settings import read_ledger
        from apm_cli.core.scope import InstallScope, get_deploy_root
        from apm_cli.models.validation import PackageType, detect_package_type
        from apm_cli.native_plugins.layout import plugins_root
        from apm_cli.native_plugins.settings import ENABLED_KEY, read_settings

        key = dependency.get_unique_key()
        if record := dependency.native_plugin:
            from apm_cli.native_plugins.scopes import COPILOT, settings_path

            if dependency.package_type == PackageType.AGENT_PLUGIN.value:
                project_root = modules_dir.parent
                deployed = plugins_root(project_root) / record.name
                settings = read_settings(
                    settings_path(COPILOT, user_scope=False, project_root=project_root)
                )
            else:
                deployed = plugins_root(get_deploy_root(InstallScope.USER)) / record.name
                settings = read_settings(claude_settings_path())
            enabled = settings.get(ENABLED_KEY, {})
            return (
                deployed.exists()
                or deployed.is_symlink()
                or not isinstance(enabled, dict)
                or f"{record.name}@{record.marketplace}" in enabled
            )
        if dependency.package_type == PackageType.AGENT_PLUGIN.value:
            catalog = catalog_path_for(modules_dir)
            ledger_path = ledger_path_for(modules_dir)
            ledger = read_ledger(ledger_path)
            return (
                ledger.unreadable
                or key in ledger.plugin_owners.values()
                or (catalog.exists() and not ledger_path.is_file())
            )
        if is_codex_compatibility_manifest(upstream, detect_package_type(upstream)[1]):
            return owns_codex_dependency(modules_dir, key)
        return False

    def verify_registered_native(
        self,
        dependency: LockedDependency,
        upstream: Path,
        modules_dir: Path,
        *,
        project_root: Path,
        user_scope: bool,
        policy: ApmPolicy | None,
        cold: ColdPublisherEvidence | None = None,
    ) -> bool:
        """Verify native-only lock rows without deploying or inferring loose-file claims."""
        key = dependency.get_unique_key()
        if key not in self.records:
            return False
        from apm_cli.claude_plugins.registrar import (
            ClaudeNativePluginError,
            verify_patched_claude_deployment,
        )
        from apm_cli.codex_plugins.client import CodexNativeError
        from apm_cli.codex_plugins.manifest import is_codex_compatibility_manifest
        from apm_cli.codex_plugins.registrar import verify_codex_deployment
        from apm_cli.copilot_plugins.registrar import verify_registered_generation
        from apm_cli.core.scope import InstallScope
        from apm_cli.install.cache_pin import CachePinError
        from apm_cli.models.validation import PackageType, detect_package_type
        from apm_cli.native_plugins.layout import NativeLayoutError
        from apm_cli.native_plugins.settings import NativeSettingsError

        try:
            if dependency.native_plugin is not None and user_scope:
                native = verify_patched_claude_deployment(key, policy=policy, upstream=upstream)
            elif dependency.package_type == PackageType.AGENT_PLUGIN.value:
                native = verify_registered_generation(
                    project_root,
                    modules_dir,
                    key,
                    scope=InstallScope.USER if user_scope else InstallScope.PROJECT,
                    policy=policy,
                    upstream=upstream,
                    prospective_lock=self.lock,
                )
            elif user_scope and is_codex_compatibility_manifest(
                upstream, detect_package_type(upstream)[1]
            ):
                native = verify_codex_deployment(
                    modules_dir, key, upstream, policy=policy, cold=cold
                )
            else:
                return False
        except (
            OSError,
            CodexNativeError,
            CachePinError,
            ValueError,
            ClaudeNativePluginError,
            NativeLayoutError,
            NativeSettingsError,
        ) as exc:
            raise PatchReplayError(f"{key}: native deployment verification failed: {exc}") from exc
        if (
            native.evidence.record != dependency.patch
            or native.evidence.upstream_content_hash != dependency.content_hash
        ):
            raise PatchReplayError(f"{key}: native verification used different locked evidence.")
        return True

    def has_loose_claims(self, key: str) -> bool:
        return any(
            record.locator.kind != LocatorKind.URI or _is_target_file_or_workflow(record)
            for record in self.claims.get(key, ())
        )

    def verify_live_loose_claims(
        self, key: str, deploy_root: Path, targets: tuple[TargetProfile, ...]
    ) -> None:
        """Check the active loose-file ownership independently of native readback."""
        from apm_cli.policy.ci_checks import verify_deployed_file_hashes

        claims = [
            record
            for record in self.claims.get(key, ())
            if record.active_owner == key
            and (record.locator.kind != LocatorKind.URI or _is_target_file_or_workflow(record))
        ]
        if not claims:
            return
        if any(
            not is_sha256(record.content_hash) and not is_hashed_skill_container(record, claims)
            for record in claims
        ):
            raise PatchReplayError(f"{key}: missing hashed loose deployment evidence.")
        mismatches, unresolved = verify_deployed_file_hashes(
            deploy_root, self.lock, targets, owners=frozenset({key})
        )
        if mismatches or unresolved:
            path = mismatches[0].path if mismatches else unresolved[0]
            raise PatchReplayError(
                f"{key}: loose deployment differs from locked evidence at {path}."
            )

    def apply(
        self,
        stack: ExitStack,
        dependency: LockedDependency,
        source: Path,
        *,
        trust_provider=None,
        native_verified: bool = False,
    ) -> Path:
        key = dependency.get_unique_key()
        record = self.records.get(key)
        if record is None:
            return source
        effective = self.verified_source(stack, dependency, source)
        from apm_cli.security.executables import dependency_approval_key

        from .patch_consent import is_native_patch_source, require_patch_consent

        native = dependency.native_plugin is not None or is_native_patch_source(source)
        native = native or is_native_patch_source(effective.path)

        try:
            require_patch_consent(
                effective,
                source,
                trust_provider or (lambda: None),
                approval_key=dependency_approval_key(dependency.to_dependency_ref()),
                native=native,
            )
        except ValueError as exc:
            raise PatchReplayError(str(exc)) from exc
        if native and not native_verified:
            raise PatchReplayError(f"{key}: retained patch native image verification is pending.")
        if self.on_service_source is not None:
            self.on_service_source(effective)
        return effective.path

    def verify_prepared_source(
        self, dependency: LockedDependency, upstream: Path, image: EffectiveServiceSource
    ) -> EffectiveServiceSource:
        """Bind a transaction-owned image to the same verified inputs as audit replay."""
        from apm_cli.deps.carried_license import verify_locked_package

        key = dependency.get_unique_key()
        record = self.records.get(key)
        if (
            record is None
            or record != dependency.patch
            or record != image.evidence.record
            or not dependency.content_hash_framed
            or not dependency.content_hash
            or not dependency.resolved_commit
            or dependency.resolved_commit == "cached"
        ):
            raise PatchReplayError(f"{key}: inconsistent prospective native patch evidence.")
        image.manifest(key, dependency)
        if not verify_locked_package(
            upstream, dependency.content_hash, dependency.carried_licenses, framed=True
        ):
            raise PatchReplayError(f"{key}: upstream source does not match the prospective hash.")
        return image

    def verified_source(
        self, stack: ExitStack, dependency: LockedDependency, source: Path
    ) -> EffectiveServiceSource:
        """Verify locked upstream, patch artifact, and reconstructed image without deploying."""
        key = dependency.get_unique_key()
        record = self.records.get(key)
        if record is None or record != dependency.patch:
            raise PatchReplayError(f"{key}: locked patch evidence is required.")
        if not dependency.content_hash_framed:
            raise PatchReplayError(
                f"{key}: upstream integrity requires a framed lockfile content hash."
            )
        pin = dependency.resolved_commit
        if dependency.source == "registry" or dependency.registry_prefix:
            pin = pin or dependency.version
        if not dependency.content_hash or not pin or pin == "cached":
            raise PatchReplayError(
                f"{key}: verified upstream identity and content hash are required."
            )
        evidence = VerifiedPackageSource(
            key, pin, dependency.content_hash, carried_licenses=dependency.carried_licenses
        )
        try:
            image = stack.enter_context(
                patched_source_image(
                    source,
                    evidence,
                    self.intents[key].artifact,
                    allow_unused=record.skipped and self.intents[key].allow_unused,
                    **patch_package_boundary(dependency.to_dependency_ref()),
                )
            )
        except PatchApplicationError as exc:
            raise PatchReplayError(f"Retained patch application failed for {key}: {exc}") from exc
        if image.patch_hash != record.hash:
            raise PatchReplayError(f"{key}: retained patch artifact SHA-256 mismatch.")
        if image.skipped != record.skipped or image.image_hash != record.image_hash:
            raise PatchReplayError(f"{key}: reconstructed patched-image fingerprint mismatch.")
        try:
            return EffectiveServiceSource(
                image.path, PreparedPatchEvidence(record, image.upstream.content_hash)
            )
        except ValueError as exc:
            raise PatchReplayError(str(exc)) from exc

    def verify_render(
        self,
        key: str,
        deployed: Iterable[str],
        scratch: Path,
        targets: tuple[TargetProfile, ...],
        *,
        complete: bool,
        native_verified: bool = False,
        expected_workflows: dict[str, str] | None = None,
    ) -> None:
        if key not in self.records:
            return
        try:
            claims = self.claims[key]
            if expected_workflows is not None:
                claims = verify_workflow_claims(claims, key, expected_workflows)
            if native_verified:
                claims = [
                    claim
                    for claim in claims
                    if claim.locator.kind != LocatorKind.URI or _is_target_file_or_workflow(claim)
                ]
            if claims or not expected_workflows or deployed:
                _verify_rendered_claims(deployed, claims, key, scratch, targets, complete=complete)
        except (OSError, ValueError) as exc:
            raise PatchReplayError(
                f"{key}: post-patch deployment evidence could not be verified: {exc}"
            ) from exc


def check_unlinked_replay_path(root: Path, path: Path) -> Path:
    """Reject symlink or reparse components before opening a replay input."""
    current = root
    for part in (None, *path.relative_to(root).parts):
        if part is not None:
            current /= part
        try:
            info = current.lstat()
        except FileNotFoundError:
            break
        if is_link_or_reparse(info):
            raise ValueError(f"linked or reparse path at {current}")
    return ensure_path_within(path, root)


def _is_target_file_or_workflow(record: DeploymentRecord) -> bool:
    return record.locator.target in {"copilot-app", "copilot-cowork", "cowork"}


def verify_workflow_claims(
    claims: list[DeploymentRecord], key: str, expected: dict[str, str]
) -> list[DeploymentRecord]:
    """Match readback-verified workflow output to canonical lock ownership."""
    observed = {}
    remaining = []
    for claim in claims:
        if claim.locator.kind != LocatorKind.URI or claim.locator.target != "copilot-app":
            remaining.append(claim)
            continue
        if claim.active_owner != key or claim.owners != (key,) or claim.locator.value in observed:
            raise ValueError(f"Ambiguous Copilot App workflow ownership for {key}")
        observed[claim.locator.value] = claim.content_hash
    if observed != expected:
        raise ValueError(f"Copilot App workflow receipts differ from expected output for {key}")
    return remaining


def is_hashed_skill_container(record: DeploymentRecord, claims: list[DeploymentRecord]) -> bool:
    """Recognize a directory claim backed by an owned hashed skill descriptor."""
    if record.content_hash is not None:
        return False
    locator = record.locator
    if locator.kind == LocatorKind.URI and locator.target not in {"copilot-cowork", "cowork"}:
        return False
    return any(
        other.locator == replace(locator, value=locator.value + "/SKILL.md")
        and other.active_owner == record.active_owner
        and is_sha256(other.content_hash)
        for other in claims
    )


def _cowork_claim_path(
    value: str, scratch: Path, targets: tuple[TargetProfile, ...], *, live: bool
) -> Path | None:
    from apm_cli.integration.copilot_cowork_paths import COWORK_LOCKFILE_PREFIX

    if not value.startswith(COWORK_LOCKFILE_PREFIX):
        return None
    for target in targets:
        if target.name != "copilot-cowork" or target.managed_deploy_root is None:
            continue
        root = (
            target.managed_deploy_root
            if live
            else replay_target(target).skills_deploy_path(scratch)
        )
        target.decode_external_locator(value, root)
        raw = (root / value.removeprefix(COWORK_LOCKFILE_PREFIX)).absolute()
        return check_unlinked_replay_path(Path(raw.anchor), raw)
    return None


def _claim_path(
    record: DeploymentRecord,
    scratch: Path,
    targets: tuple[TargetProfile, ...],
    *,
    live: bool = False,
) -> Path | None:
    locator = record.locator
    if locator.kind == LocatorKind.URI:
        return _cowork_claim_path(locator.value, scratch, targets, live=live)
    for target in targets:
        live = target.managed_deploy_root
        if live is None:
            continue
        external = external_replay_root(scratch, target)
        if locator.kind == LocatorKind.TARGET_RELATIVE and locator.target == target.name:
            return check_unlinked_replay_path(external, external / locator.value)
        parent_paths = claims_for_root(
            {locator.value: record.active_owner}, live, absolute_only=True, targets=(target,)
        )
        if parent_paths:
            return check_unlinked_replay_path(external, external / next(iter(parent_paths)))
    if locator.kind == LocatorKind.PROJECT_RELATIVE and not Path(locator.value).is_absolute():
        return check_unlinked_replay_path(scratch, scratch / locator.value)
    return None


def _verify_rendered_claims(
    deployed: Iterable[str],
    records: list[DeploymentRecord],
    key: str,
    scratch: Path,
    targets: tuple[TargetProfile, ...],
    *,
    complete: bool,
    live: bool = False,
) -> None:
    claims = {}
    for record in records:
        path = _claim_path(record, scratch, targets, live=live)
        if path is None:
            if complete:
                raise ValueError(f"unsupported deployment claim {record.locator.value!r}")
            continue
        if path in claims:
            raise ValueError(f"ambiguous deployment claim {record.locator.value!r}")
        claims[path] = record
    rendered = set()
    for value in deployed:
        if "://" in value:
            path = _cowork_claim_path(value, scratch, targets, live=live)
            if path is None:
                raise ValueError(f"unsupported deployment output {value!r}")
        else:
            path = check_unlinked_replay_path(scratch, scratch / value)
        rendered.add(path)
    files = {path for path in rendered if not path.is_dir()}
    if complete and not files:
        raise ValueError("no split-file deployment receipt could be verified")
    for path in sorted(files):
        _verify_rendered_file(path, claims.get(path), key, scratch)
    if complete and any(
        path not in rendered and record.active_owner == key for path, record in claims.items()
    ):
        raise ValueError("locked deployment claims were not produced by replay")


def _verify_rendered_file(
    path: Path, record: DeploymentRecord | None, key: str, scratch: Path
) -> None:
    relative = (path.relative_to(scratch) if path.is_relative_to(scratch) else path).as_posix()
    if record is None or not is_sha256(record.content_hash):
        raise ValueError(f"missing hashed deployment claim for {relative!r}")
    if is_link_or_reparse(path.lstat()) or not path.is_file():
        raise ValueError(f"unsafe rendered deployment file {relative!r}")
    if record.active_owner == key and compute_file_hash(path) != record.content_hash:
        raise ValueError(f"rendered deployed-file hash mismatch for {relative!r}")


def retained_replay_source(
    patches,
    stack,
    dependency,
    upstream,
    modules_dir,
    *,
    config,
    trust,
    cold_publishers,
    declared_transports,
    deployment_frame,
    targets,
):
    if dependency.patch is None:
        return False, upstream
    key = dependency.get_unique_key()
    native = patches.verify_registered_native(
        dependency,
        upstream,
        modules_dir,
        project_root=config.project_root,
        user_scope=config.user_scope,
        policy=trust.policy(),
        cold=(cold_publishers or {}).get(key),
    )
    if native:
        patches.verify_live_loose_claims(key, deployment_frame[1], targets)
    effective = patches.apply(
        stack, dependency, upstream, trust_provider=trust.trust_context, native_verified=native
    )
    verify_retained_services_replay(
        patches.lock, config.project_root, modules_dir, dependency, effective, trust
    )
    if declared_transports is not None:
        declared_transports.record_package(effective, dependency)
    return native, effective


def verify_retained_services_replay(lock, project_root, modules_dir, dependency, effective, trust):
    from apm_cli.deps.patch_evidence import PreparedPatchEvidence
    from apm_cli.integration.service_sources import EffectiveServiceSource, ServiceSourceError

    from .service_integration import verify_retained_package_lsp, verify_retained_package_mcp

    try:
        source = EffectiveServiceSource(
            effective, PreparedPatchEvidence(dependency.patch, dependency.content_hash)
        )
        verify_retained_package_lsp(
            lock,
            project_root,
            modules_dir,
            dependency.get_unique_key(),
            source,
            trust.for_dependency(dependency),
        )
        verify_retained_package_mcp(
            lock,
            project_root,
            modules_dir,
            dependency.get_unique_key(),
            source,
            trust.for_dependency(dependency),
        )
    except ServiceSourceError as exc:
        raise PatchReplayError(str(exc)) from exc


def replay_module_roots(
    config: ReplayConfig, scratch: Path, root: Path, *, patched: bool
) -> tuple[Path, Path]:
    from apm_cli.utils.path_security import ensure_path_within

    live = root / "apm_modules"
    modules = config.modules_root.resolve() if config.modules_root is not None else live
    if patched and (not config.cache_only or config.modules_root is not None):
        modules = ensure_path_within(config.modules_root or (scratch / "apm_modules"), scratch)
    return modules, live


def replay_workflow_receipts(
    patches, key: str, package_info, project_root: Path, config: ReplayConfig, diagnostics
) -> dict[str, str] | None:
    if key not in patches.records or not any(
        claim.locator.target == "copilot-app" for claim in patches.claims.get(key, ())
    ):
        return None
    from apm_cli.integration.copilot_app_db import CopilotAppDbError
    from apm_cli.integration.copilot_app_workflow_integrator import CopilotAppWorkflowIntegrator
    from apm_cli.integration.targets import KNOWN_TARGETS

    try:
        return (
            CopilotAppWorkflowIntegrator()
            .integrate(
                KNOWN_TARGETS["copilot-app"],
                package_info,
                project_root=project_root,
                user_scope=config.user_scope,
                force=False,
                diagnostics=diagnostics,
                verify_only=True,
                require_binding=True,
            )
            .expected_workflow_receipts
        )
    except CopilotAppDbError as exc:
        raise PatchReplayError(str(exc)) from exc


def add_locked_cowork_target(lock, targets, config):
    # Cleanup of external Cowork files still requires their local receipt.
    # Audit can reconstruct a Cowork output, but that is not deletion authority.
    if config.include_recorded_targets:
        targets = tuple(target for target in targets if target.name != "copilot-cowork")
    if not config.retained_patches:
        return targets
    if (
        any(target.name == "copilot-cowork" for target in targets)
        or (config.targets is not None and "copilot-cowork" not in config.targets)
        or not any(
            any(path.startswith("cowork://") for path in dependency.deployed_files)
            for dependency in lock.dependencies.values()
        )
    ):
        return targets
    from apm_cli.integration.targets import KNOWN_TARGETS, scoped_profile_or_none

    cowork = scoped_profile_or_none(KNOWN_TARGETS["copilot-cowork"], user_scope=True)
    if cowork is None:
        return targets
    if all(
        all(path.startswith("cowork://") for path in dep.deployed_files)
        for dep in lock.dependencies.values()
    ):
        return (cowork,)
    return (*targets, cowork)


def verify_upstream_services_replay(lock, project_root, modules_dir, trust) -> None:
    from apm_cli.integration.service_sources import ServiceSourceError, upstream_service_source
    from apm_cli.security.executables import materialize_exec_map

    from .service_integration import verify_package_service_source

    try:
        for key, dependency in lock.dependencies.items():
            source = upstream_service_source(lock, modules_dir, dependency)
            if source is not None:
                verify_package_service_source(
                    lock,
                    project_root,
                    modules_dir,
                    key,
                    source,
                    materialize_exec_map(trust.trust_context()),
                )
    except ServiceSourceError as exc:
        raise PatchReplayError(str(exc)) from exc


def verify_replay_services(
    patches, lock, project_root: Path, modules_dir, trust, *, user_scope: bool
) -> None:
    if not user_scope:
        verify_upstream_services_replay(lock, project_root, modules_dir, trust)
    if not patches.records or not lock.lsp_config_provenance or user_scope:
        return
    from .service_integration import root_lsp_readback_mismatches

    mismatches = root_lsp_readback_mismatches(lock, project_root)
    if mismatches:
        raise PatchReplayError(
            "Root LSP configuration differs from locked deployment: " + ", ".join(mismatches)
        )
