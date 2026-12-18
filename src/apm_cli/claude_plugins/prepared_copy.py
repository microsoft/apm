"""Prepare locked Claude plugin copies without reconciling live native state."""

from __future__ import annotations

import hashlib
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from apm_cli.core.scope import InstallScope, get_apm_home, manifest_file
from apm_cli.core.target_detection import EffectiveTargetDecision
from apm_cli.deps.lockfile import LockFile, get_lockfile_path
from apm_cli.deps.plugin_parser import parse_plugin_manifest
from apm_cli.install.audit_patches import AuditPatchReplay
from apm_cli.install.locking import serialized_lifecycle
from apm_cli.install.patch_consent import native_patch_payload_fingerprint, require_patch_consent
from apm_cli.install.plan_admission import bin_deploy_denial
from apm_cli.integration.targets import resolve_targets
from apm_cli.models.apm_package import APMPackage, PackageInfo, PackageType
from apm_cli.models.validation import detect_package_type
from apm_cli.native_plugins.layout import (
    checked_prepared_path,
    deploy_plugin,
    prepared_generation_path,
    prepared_inventory,
    publish_prepared_payload,
)
from apm_cli.policy.outcome_routing import resolve_trust_policy
from apm_cli.policy.policy_checks import run_dependency_policy_checks
from apm_cli.security.executables import dependency_approval_key
from apm_cli.security.gate import BLOCK_POLICY, SecurityGate
from apm_cli.security.trust import Admission
from apm_cli.utils.content_hash import native_plugin_files

from .admission import (
    ClaudeNativePlugin,
    ClaudeNativePluginError,
    fingerprint_native_claude_source,
    pin_native_claude_source,
    plan_native_claude_plugin,
)

if TYPE_CHECKING:
    from apm_cli.deps.lockfile import LockedDependency
    from apm_cli.deps.patch_evidence import PreparedPatchEvidence
    from apm_cli.integration.service_sources import EffectiveServiceSource
    from apm_cli.policy.schema import ApmPolicy


@dataclass(frozen=True)
class PreparedClaudeCopy:
    """An unregistered managed copy and its independently verified evidence."""

    path: Path
    evidence: PreparedPatchEvidence
    payload_hash: str
    payload_fingerprint: str


def _plan_copy(
    dependency: LockedDependency,
    source: EffectiveServiceSource,
    policy: ApmPolicy | None,
    trust_bin: bool,
) -> tuple[ClaudeNativePlugin, str]:
    ref = dependency.to_dependency_ref()
    key = dependency.get_unique_key()
    kind = (
        PackageType(dependency.package_type)
        if dependency.package_type
        else detect_package_type(source.path)[0]
    )
    info = PackageInfo(APMPackage(key, ""), source.path, dependency_ref=ref, package_type=kind)
    payload_pin = native_patch_payload_fingerprint(source)
    plan = plan_native_claude_plugin(
        info,
        package_name=key,
        targets=resolve_targets(
            Path.home(), user_scope=True, explicit_target="claude", create_config=False
        ),
        scope=InstallScope.USER,
        skill_subset=tuple(dependency.skill_subset) or None,
        admit=lambda: Admission(True, None, "patched-native", pin=payload_pin),
        skip_bin=not trust_bin,
        policy=policy,
        bin_denied=bin_deploy_denial(info, policy),
    )
    if plan is None:
        raise ClaudeNativePluginError(f"{key}: package is ineligible for native Claude admission.")
    if plan.parked:
        raise ClaudeNativePluginError(plan.parked)
    return plan, payload_pin


def _verify_publisher_identity(upstream: Path, effective: Path) -> None:
    manifest = Path(".claude-plugin/plugin.json")
    publisher = parse_plugin_manifest(checked_prepared_path(upstream / manifest))
    patched = parse_plugin_manifest(checked_prepared_path(effective / manifest))
    if any(publisher.get(field) != patched.get(field) for field in ("name", "version")):
        raise ClaudeNativePluginError("Retained patch changes the Claude publisher identity.")


def _projected_inventory(files: list[Path]) -> dict[str, bool]:
    members = {file.as_posix(): False for file in files}
    members.update(
        (parent.as_posix(), True)
        for file in files
        for parent in file.parents
        if parent != Path(".")
    )
    return members


def _verify_copy(path: Path, prepared: PreparedClaudeCopy, expected: dict[str, bool]) -> None:
    path = checked_prepared_path(path)
    if not path.is_dir():
        raise ClaudeNativePluginError(f"Missing prepared Claude copy at {path}.")
    if (
        prepared_inventory(path) != expected
        or fingerprint_native_claude_source(path) != prepared.payload_hash
        or pin_native_claude_source(path) != prepared.payload_fingerprint
    ):
        raise ClaudeNativePluginError(f"Claude copy at {path} differs from verified evidence.")


def _prepare_or_verify(
    key: str,
    upstream: Path | None,
    *,
    publish: bool,
    prospective_lock: LockFile | None = None,
    effective_source: EffectiveServiceSource | None = None,
    trust_bin: bool,
    policy: ApmPolicy | None = None,
) -> PreparedClaudeCopy:
    root = checked_prepared_path(get_apm_home())
    modules = checked_prepared_path(root / "apm_modules")
    checked_prepared_path(manifest_file(root))
    if (prospective_lock is None) != (effective_source is None):
        raise ValueError("Prospective native evidence requires a lock and a verified image.")
    lock = prospective_lock or LockFile.read(checked_prepared_path(get_lockfile_path(root)))
    dependency = lock.dependencies.get(key) if lock is not None else None
    if dependency is None or dependency.get_unique_key() != key or dependency.patch is None:
        raise ClaudeNativePluginError(
            f"{key}: a canonical dependency and locked patch evidence are required."
        )
    if dependency.target_subset and "claude" not in dependency.target_subset:
        raise ClaudeNativePluginError(f"{key}: the dependency excludes the Claude target.")
    replay = AuditPatchReplay(root, lock, enabled=True)
    if publish:
        policy = resolve_trust_policy(root, announce=False)
    replay.enforce_policy(lambda: policy)
    ref = dependency.to_dependency_ref()
    if policy is not None and policy.enforcement == "block":
        result = run_dependency_policy_checks(
            [ref],
            lockfile=lock,
            policy=policy,
            effective_target=EffectiveTargetDecision("claude", "native plugin").canonical_targets,
            patched_dep_keys=frozenset({key}),
        )
        if not result.passed:
            raise ClaudeNativePluginError(result.failed_checks[0].message)
    source = checked_prepared_path(
        upstream if upstream is not None else ref.get_install_path(modules)
    )
    from apm_cli.install.exec_gate import ReplayExecAllowMap

    with ExitStack() as stack:
        image = (
            replay.verify_prepared_source(dependency, source, effective_source)
            if effective_source is not None
            else replay.verified_source(stack, dependency, source)
        )
        prepared_inventory(image.path)
        _verify_publisher_identity(source, image.path)
        require_patch_consent(
            image,
            source,
            ReplayExecAllowMap(root, lambda: policy).trust_context,
            approval_key=dependency_approval_key(ref),
            native=True,
        )
        plan, payload_pin = _plan_copy(dependency, image, policy, trust_bin)
        inventory = _projected_inventory(native_plugin_files(image.path))
        paths = frozenset(path for path, directory in inventory.items() if not directory)
        if SecurityGate.scan_files(image.path, policy=BLOCK_POLICY, paths=paths).should_block:
            raise ClaudeNativePluginError(f"{key}: security scan refused the retained native copy.")
        identity = hashlib.sha256(key.encode("utf-8")).hexdigest()
        digest = dependency.patch.image_hash.removeprefix("sha256:")
        destination = prepared_generation_path(
            modules, Path(".claude/native-prepared") / identity / digest / "payload"
        )
        prepared = PreparedClaudeCopy(destination, image.evidence, plan.bundle_hash, payload_pin)
        if publish and not destination.exists():
            publish_prepared_payload(
                destination,
                lambda staging: deploy_plugin(
                    staging.parent,
                    staging.name,
                    image.path,
                    plan.bundle_hash,
                    fingerprint_native_claude_source,
                    approved_pin=payload_pin,
                    pin_of=pin_native_claude_source,
                ),
                lambda staging: _verify_copy(staging, prepared, inventory),
            )
        _verify_copy(destination, prepared, inventory)
        return prepared


@serialized_lifecycle
def prepare_claude_copy(
    key: str,
    *,
    upstream: Path | None = None,
    trust_bin: bool = False,
    prospective_lock: LockFile | None = None,
    effective_source: EffectiveServiceSource | None = None,
) -> PreparedClaudeCopy:
    """Prepare or reuse a verified Claude copy in user metadata."""
    return _prepare_or_verify(
        key,
        upstream,
        publish=True,
        trust_bin=trust_bin,
        prospective_lock=prospective_lock,
        effective_source=effective_source,
    )


def verify_claude_copy(
    key: str, *, policy: ApmPolicy | None, upstream: Path | None = None, trust_bin: bool = False
) -> PreparedClaudeCopy:
    """Verify a previously prepared copy without publishing or writing native state."""
    return _prepare_or_verify(key, upstream, publish=False, trust_bin=trust_bin, policy=policy)
