"""Prepare Codex transport snapshots without touching native reconciliation."""

from __future__ import annotations

import hashlib
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from apm_cli.core.scope import get_apm_home, manifest_file
from apm_cli.core.target_detection import EffectiveTargetDecision
from apm_cli.deps.lockfile import LockFile, get_lockfile_path
from apm_cli.drift import LOCKED_COPY_PIN, locked_copy_proof
from apm_cli.install.audit_patches import AuditPatchReplay
from apm_cli.install.cache_pin import MARKER_FILENAME
from apm_cli.install.deployable_source_plan import DeployableSourcePlan
from apm_cli.install.locking import serialized_lifecycle
from apm_cli.install.patch_consent import native_patch_payload_fingerprint, require_patch_consent
from apm_cli.models.validation import detect_package_type
from apm_cli.native_plugins.layout import (
    checked_prepared_path,
    prepared_generation_path,
    prepared_inventory,
    publish_prepared_payload,
)
from apm_cli.policy.matcher import check_mcp_allowed
from apm_cli.policy.outcome_routing import resolve_trust_policy
from apm_cli.policy.policy_checks import run_dependency_policy_checks
from apm_cli.security.executables import dependency_approval_key
from apm_cli.security.gate import BLOCK_POLICY
from apm_cli.security.trust_fingerprint import native_plugin_fingerprint
from apm_cli.utils.content_hash import compute_native_bundle_hash

from .client import CodexNativeError
from .manifest import (
    CodexCompatibilityPlugin,
    is_codex_compatibility_manifest,
    load_codex_compatibility_manifest,
)
from .registrar import (
    is_codex_source_pin,
    ledger_path_for,
    marketplace_name,
    native_skill_paths,
    verify_codex_source_identity,
)
from .snapshot import NativeSnapshot, prepare_snapshot, verify_prepared_snapshot

if TYPE_CHECKING:
    from apm_cli.deps.lockfile import LockedDependency
    from apm_cli.deps.patch_evidence import PreparedPatchEvidence
    from apm_cli.install.cache_pin import ColdPublisherEvidence
    from apm_cli.integration.service_sources import EffectiveServiceSource
    from apm_cli.policy.schema import ApmPolicy

_TARGET = "codex"


@dataclass(frozen=True)
class PreparedCodexSnapshot:
    """Verified transport with separate upstream and patched payload evidence."""

    snapshot: NativeSnapshot
    evidence: PreparedPatchEvidence
    publisher_commit: str
    publisher_bundle_hash: str
    payload_fingerprint: str


def _manifest(root: Path) -> CodexCompatibilityPlugin:
    _, selected = detect_package_type(root)
    if not is_codex_compatibility_manifest(root, selected):
        raise CodexNativeError("The selected native manifest must be a Codex plugin.")
    return load_codex_compatibility_manifest(root)


def _check_policy(
    policy: ApmPolicy | None,
    lock: LockFile,
    dependency: LockedDependency,
    manifest: CodexCompatibilityPlugin,
) -> None:
    if policy is None or policy.enforcement != "block":
        return
    result = run_dependency_policy_checks(
        [dependency.to_dependency_ref()],
        lockfile=lock,
        policy=policy,
        effective_target=EffectiveTargetDecision(_TARGET, "native plugin").canonical_targets,
        patched_dep_keys=frozenset({dependency.get_unique_key()}),
    )
    if not result.passed:
        raise CodexNativeError(result.failed_checks[0].message)
    for name in manifest.mcp_server_names:
        allowed, reason = check_mcp_allowed(name, policy.mcp)
        if not allowed:
            raise CodexNativeError(f"Codex native MCP {name}: {reason}")
        # Codex exposes names, while native transport resolution is opaque.
        if policy.mcp.self_defined == "deny" or policy.mcp.transport.allow is not None:
            raise CodexNativeError(f"Codex native MCP {name} cannot satisfy the configured policy.")


def _publisher_hash(
    modules: Path,
    dependency: LockedDependency,
    source: Path,
    cold: ColdPublisherEvidence | None = None,
) -> str:
    commit = dependency.resolved_commit
    if not is_codex_source_pin(commit):
        raise CodexNativeError("Codex patched snapshot requires a full publisher commit.")
    if cold is None:
        checked_prepared_path(source / MARKER_FILENAME)
        if locked_copy_proof(dependency, source, require_marker=True) != LOCKED_COPY_PIN:
            raise CodexNativeError("Codex patched snapshot requires a verified publisher pin.")
    elif (
        cold.package != dependency.get_unique_key()
        or checked_prepared_path(cold.path) != source
        or cold.commit != commit
        or cold.content_hash != dependency.content_hash
    ):
        raise CodexNativeError("Cold Codex publisher evidence does not match the locked source.")
    upstream_hash = compute_native_bundle_hash(source)
    checked_prepared_path(ledger_path_for(modules))
    verify_codex_source_identity(
        modules,
        dependency_key=dependency.get_unique_key(),
        source_hash=upstream_hash,
        source_commit=commit,
        candidate=source,
    )
    return upstream_hash


def _verify_payload(
    path: Path,
    destination: Path,
    marketplace: str,
    name: str,
    plan: DeployableSourcePlan,
    image_hash: str,
    pin: str,
) -> NativeSnapshot:
    path = checked_prepared_path(path)
    if not path.is_dir():
        raise CodexNativeError(f"Missing prepared Codex snapshot at {path}.")
    if {entry.name for entry in path.iterdir()} != {".git", "plugins", ".agents"}:
        raise CodexNativeError("Unexpected files in the prepared Codex snapshot.")
    plugins = checked_prepared_path(path / "plugins")
    payload = checked_prepared_path(plugins / name)
    agents = checked_prepared_path(path / ".agents")
    if (
        {entry.name for entry in plugins.iterdir()} != {name}
        or prepared_inventory(agents) != {"plugins": True, "plugins/marketplace.json": False}
        or {member for member, directory in prepared_inventory(payload).items() if not directory}
        != plan.paths
        or compute_native_bundle_hash(payload) != image_hash
        or native_plugin_fingerprint(payload) != pin
    ):
        raise CodexNativeError("Prepared Codex payload differs from verified evidence.")
    return verify_prepared_snapshot(path, destination, marketplace, name, plan.paths)


def _snapshot(
    key: str,
    upstream: Path | None,
    *,
    publish: bool,
    prospective_lock: LockFile | None = None,
    effective_source: EffectiveServiceSource | None = None,
    policy: ApmPolicy | None = None,
    cold: ColdPublisherEvidence | None = None,
) -> PreparedCodexSnapshot:
    root = checked_prepared_path(get_apm_home())
    modules = checked_prepared_path(root / "apm_modules")
    checked_prepared_path(manifest_file(root))
    if (prospective_lock is None) != (effective_source is None):
        raise ValueError("Prospective native evidence requires a lock and a verified image.")
    lock = prospective_lock or LockFile.read(checked_prepared_path(get_lockfile_path(root)))
    dependency = lock.dependencies.get(key) if lock is not None else None
    if dependency is None or dependency.get_unique_key() != key or dependency.patch is None:
        raise CodexNativeError(
            f"{key}: canonical dependency and locked patch evidence are required."
        )
    if dependency.skill_subset or (
        dependency.target_subset and _TARGET not in dependency.target_subset
    ):
        raise CodexNativeError(
            f"{key}: Codex native preparation requires the entire bundle and the Codex target."
        )
    replay = AuditPatchReplay(root, lock, enabled=True)
    if publish:
        policy = resolve_trust_policy(root, announce=False)
    replay.enforce_policy(lambda: policy)
    ref = dependency.to_dependency_ref()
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
        publisher_hash = _publisher_hash(modules, dependency, source, cold)
        publisher, manifest = _manifest(source), _manifest(image.path)
        if (publisher.name, publisher.version) != (manifest.name, manifest.version):
            raise CodexNativeError(f"{key}: retained patch changes the Codex publisher identity.")
        _check_policy(policy, lock, dependency, manifest)
        require_patch_consent(
            image,
            source,
            ReplayExecAllowMap(root, lambda: policy).trust_context,
            approval_key=dependency_approval_key(ref),
            native=True,
        )
        payload_pin = native_patch_payload_fingerprint(image)
        files = {
            member for member, directory in prepared_inventory(image.path).items() if not directory
        }
        if not native_skill_paths(files):
            raise CodexNativeError(
                f"{key}: Codex native verification requires a native-discoverable skill."
            )
        plan = DeployableSourcePlan(image.path, frozenset(files))
        if plan.scan_security(policy=BLOCK_POLICY).should_block:
            raise CodexNativeError(f"{key}: security scan refused the retained native payload.")
        image_hash = image.evidence.record.image_hash
        identity = hashlib.sha256(f"{key}\0{image_hash}".encode()).hexdigest()
        destination = prepared_generation_path(
            root, Path(".codex-native/snapshots/prepared") / identity / "payload"
        )
        marketplace = marketplace_name(modules, key)

        def verify(path):
            return _verify_payload(
                path, destination, marketplace, manifest.name, plan, image_hash, payload_pin
            )

        if publish and not destination.exists():
            publish_prepared_payload(
                destination,
                lambda staging: prepare_snapshot(
                    plan,
                    staging,
                    marketplace,
                    manifest.name,
                    expected_hash=image_hash,
                    published_path=destination,
                ),
                verify,
            )
        return PreparedCodexSnapshot(
            verify(destination),
            image.evidence,
            dependency.resolved_commit,
            publisher_hash,
            payload_pin,
        )


@serialized_lifecycle
def prepare_codex_snapshot(
    key: str,
    *,
    upstream: Path | None = None,
    prospective_lock: LockFile | None = None,
    effective_source: EffectiveServiceSource | None = None,
) -> PreparedCodexSnapshot:
    """Prepare or reuse an unregistered snapshot under the lifecycle lock."""
    return _snapshot(
        key,
        upstream,
        publish=True,
        prospective_lock=prospective_lock,
        effective_source=effective_source,
    )


def verify_codex_snapshot(
    key: str,
    *,
    policy: ApmPolicy | None,
    upstream: Path | None = None,
    cold: ColdPublisherEvidence | None = None,
) -> PreparedCodexSnapshot:
    """Verify against an already resolved policy without writing native state."""
    return _snapshot(key, upstream, publish=False, policy=policy, cold=cold)
