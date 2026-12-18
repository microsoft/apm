"""Prepare verified Copilot sources without changing native registrations."""

from __future__ import annotations

import hashlib
import shutil
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from apm_cli.agent_plugins.loader import load_agent_plugin
from apm_cli.core.scope import manifest_file
from apm_cli.core.target_detection import EffectiveTargetDecision
from apm_cli.deps.lockfile import LockFile, get_lockfile_path
from apm_cli.install.audit_patches import (
    AuditPatchReplay,
    PatchReplayError,
)
from apm_cli.install.locking import serialized_lifecycle
from apm_cli.install.patch_consent import native_patch_payload_fingerprint, require_patch_consent
from apm_cli.native_plugins.layout import (
    checked_prepared_path,
    prepared_generation_path,
    prepared_inventory,
    publish_prepared_payload,
)
from apm_cli.native_plugins.scopes import COPILOT
from apm_cli.policy.matcher import check_mcp_allowed
from apm_cli.policy.outcome_routing import resolve_trust_policy
from apm_cli.policy.policy_checks import run_dependency_policy_checks
from apm_cli.security.executables import dependency_approval_key
from apm_cli.security.gate import BLOCK_POLICY, SecurityGate
from apm_cli.security.trust_fingerprint import native_plugin_fingerprint
from apm_cli.utils.content_hash import compute_native_bundle_hash

from .constants import REGISTRATION_LEDGER_RELATIVE

if TYPE_CHECKING:
    from apm_cli.agent_plugins.ir import AgentPlugin
    from apm_cli.deps.lockfile import LockedDependency
    from apm_cli.deps.patch_evidence import PreparedPatchEvidence
    from apm_cli.integration.service_sources import EffectiveServiceSource
    from apm_cli.policy.schema import ApmPolicy

_GENERATIONS = Path(REGISTRATION_LEDGER_RELATIVE).parent / "apm-generations"


@dataclass(frozen=True)
class PreparedCopilotGeneration:
    """A verified persistent source, with no claim about native registration."""

    path: Path
    evidence: PreparedPatchEvidence
    payload_fingerprint: str


def _verify_generation(generation: PreparedCopilotGeneration, expected: dict[str, bool]) -> None:
    path = checked_prepared_path(generation.path)
    if not path.is_dir():
        raise PatchReplayError(f"Missing prepared Copilot generation at {path}.")
    if (
        prepared_inventory(path) != expected
        or compute_native_bundle_hash(path) != generation.evidence.record.image_hash
        or native_plugin_fingerprint(path) != generation.payload_fingerprint
    ):
        raise PatchReplayError(f"Copilot generation at {path} differs from verified evidence.")


def _check_policy(
    policy: ApmPolicy | None, lock: LockFile, dependency: LockedDependency, plugin: AgentPlugin
) -> None:
    if policy is None or policy.enforcement != "block":
        return
    ref = dependency.to_dependency_ref()
    result = run_dependency_policy_checks(
        [ref],
        lockfile=lock,
        policy=policy,
        effective_target=EffectiveTargetDecision(COPILOT, "native plugin").canonical_targets,
        patched_dep_keys=frozenset({dependency.get_unique_key()}),
    )
    if not result.passed:
        raise PatchReplayError(result.failed_checks[0].message)
    for server in plugin.components.mcp_servers:
        allowed, reason = check_mcp_allowed(server.name, policy.mcp)
        transports = policy.mcp.transport.allow
        if not allowed:
            raise PatchReplayError(f"Copilot native MCP {server.name}: {reason}")
        if policy.mcp.self_defined == "deny" or (
            transports is not None and server.server_type.value not in transports
        ):
            raise PatchReplayError(f"Policy denies Copilot native MCP {server.name}.")


def generation_path(modules_dir: Path, key: str, image_hash: str) -> Path:
    identity = hashlib.sha256(key.encode("utf-8")).hexdigest()
    image = image_hash.removeprefix("sha256:")
    return prepared_generation_path(modules_dir, _GENERATIONS / identity / image / "payload")


def _copilot_generation(
    root: Path,
    modules_dir: Path,
    key: str,
    upstream: Path | None,
    *,
    publish: bool,
    prospective_lock: LockFile | None = None,
    effective_source: EffectiveServiceSource | None = None,
    policy: ApmPolicy | None = None,
) -> PreparedCopilotGeneration:
    root, modules_dir = checked_prepared_path(root), checked_prepared_path(modules_dir)
    checked_prepared_path(manifest_file(root))
    if (publish or effective_source is not None) and (prospective_lock is None) != (
        effective_source is None
    ):
        raise ValueError("Prospective native evidence requires a lock and a verified image.")
    lock = prospective_lock or LockFile.read(
        checked_prepared_path(get_lockfile_path(modules_dir.parent))
    )
    dependency = lock.dependencies.get(key) if lock is not None else None
    if dependency is None or dependency.get_unique_key() != key or dependency.patch is None:
        raise PatchReplayError(
            f"{key}: a canonical dependency and locked patch evidence are required."
        )
    if dependency.target_subset and COPILOT not in dependency.target_subset:
        raise PatchReplayError(f"{key}: the dependency excludes the Copilot target.")
    replay = AuditPatchReplay(root, lock, enabled=True)
    if publish:
        policy = resolve_trust_policy(root, announce=False)
    replay.enforce_policy(lambda: policy)
    ref = dependency.to_dependency_ref()
    source = checked_prepared_path(
        upstream if upstream is not None else ref.get_install_path(modules_dir)
    )
    from apm_cli.install.exec_gate import ReplayExecAllowMap

    with ExitStack() as stack:
        effective = (
            replay.verify_prepared_source(dependency, source, effective_source)
            if effective_source is not None
            else replay.verified_source(stack, dependency, source)
        )
        publisher = load_agent_plugin(source)
        plugin = load_agent_plugin(effective.path)
        if publisher.identity != plugin.identity:
            raise PatchReplayError(f"{key}: retained patch changes the native publisher identity.")
        _check_policy(policy, lock, dependency, plugin)
        require_patch_consent(
            effective,
            source,
            ReplayExecAllowMap(root, lambda: policy).trust_context,
            approval_key=dependency_approval_key(ref),
            native=True,
        )
        inventory = prepared_inventory(effective.path)
        paths = frozenset(path for path, directory in inventory.items() if not directory)
        if SecurityGate.scan_files(effective.path, policy=BLOCK_POLICY, paths=paths).should_block:
            raise PatchReplayError(f"{key}: security scan refused the retained native image.")
        path = generation_path(modules_dir, key, dependency.patch.image_hash)
        generation = PreparedCopilotGeneration(
            path, effective.evidence, native_patch_payload_fingerprint(effective)
        )
        if publish and not path.exists():
            publish_prepared_payload(
                path,
                lambda staging: shutil.copytree(effective.path, staging, symlinks=True),
                lambda staging: _verify_generation(
                    PreparedCopilotGeneration(
                        staging, generation.evidence, generation.payload_fingerprint
                    ),
                    inventory,
                ),
            )
        _verify_generation(generation, inventory)
        return generation


@serialized_lifecycle
def prepare_copilot_generation(
    root: Path,
    modules_dir: Path,
    key: str,
    *,
    upstream: Path | None = None,
    prospective_lock: LockFile | None = None,
    effective_source: EffectiveServiceSource | None = None,
) -> PreparedCopilotGeneration:
    """Prepare or reuse a verified generation under the existing lifecycle lock."""
    return _copilot_generation(
        root,
        modules_dir,
        key,
        upstream,
        publish=True,
        prospective_lock=prospective_lock,
        effective_source=effective_source,
    )


def verify_copilot_generation(
    root: Path,
    modules_dir: Path,
    key: str,
    *,
    policy: ApmPolicy | None,
    upstream: Path | None = None,
    prospective_lock: LockFile | None = None,
) -> PreparedCopilotGeneration:
    """Verify against the caller's resolved audit policy without policy-cache writes."""
    return _copilot_generation(
        root,
        modules_dir,
        key,
        upstream,
        publish=False,
        policy=policy,
        prospective_lock=prospective_lock,
    )
