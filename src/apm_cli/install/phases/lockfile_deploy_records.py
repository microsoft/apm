"""Deploy-store staging at the lockfile phase.

The lockfile phase stages each deployed file's bytes and one
package-bound render record per verified dependency; the deploy store
commits them only once the install commits.

Exposes:

- ``stage_deployed_file()`` -- stage one deployed file's bytes and
  return its canonical digest.
- ``stage_package_records()`` -- stage the render records for the
  dependencies verified and deployed this run.
"""

from __future__ import annotations

import copy
import hashlib
from pathlib import Path
from typing import TYPE_CHECKING, Any

from apm_cli.cache.deploy_store import stage as stage_deployed_bytes
from apm_cli.utils.content_hash import canonical_digest

if TYPE_CHECKING:
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.install.context import InstallContext


def stage_deployed_file(full: Path, data: bytes) -> str:
    """Stage *data* deployed at *full* and return its canonical digest."""
    digest = canonical_digest(data)
    # Stored by the deploy store only once the install commits.
    stage_deployed_bytes(full, digest, hashlib.sha256(data).hexdigest(), data.isascii())
    return digest


def _package_bodies() -> dict:
    """Per-package output lines the integrators captured this run (lane C renderer)."""
    try:
        from apm_cli.install.diff_apply import _BODIES
    except ImportError:
        return {}
    return _BODIES


def stage_package_records(ctx: InstallContext, lockfile: LockFile) -> None:
    """Stage one package-bound render record per dependency verified and deployed this run.

    A record binds the exact bytes this run deployed to the package's
    verified content hash, so a later command can replay them without
    trusting the lockfile alone. Only a dependency whose content hash was
    verified this run, and whose every recorded file the integrators
    produced or claimed and this run hashed, gets one.
    """
    from apm_cli.cache.deploy_store import (
        package_record_key,
        plain_file_mode,
        stage_record,
        staged_file,
    )
    from apm_cli.policy.outcome_routing import effective_policy_fingerprint
    from apm_cli.version import get_version

    plain_mode = plain_file_mode()
    fetch = getattr(ctx, "policy_fetch", None)
    policy = effective_policy_fingerprint(
        fetch, disabled=fetch is None and bool(getattr(ctx, "no_policy", False))
    )
    bodies = _package_bodies()
    previous = getattr(ctx, "existing_lockfile", None)
    version = get_version()
    root = ctx.project_root
    for dep_key, dep in lockfile.dependencies.items():
        verified = ctx.package_hashes.get(dep_key)
        lock_hashes = dict(getattr(dep, "deployed_file_hashes", None) or {})
        produced = set(ctx.package_deployed_files.get(dep_key) or ())
        if not verified or dep.content_hash != verified or not lock_hashes:
            continue
        files: dict[str, list[str]] = {}
        ascii_only = True
        for rel, value in lock_hashes.items():
            staged = staged_file(root / rel) if rel in produced else None
            if staged is None or f"sha256:{staged[0]}" != value or staged[1] is None:
                break
            if _file_mode(root / rel) != plain_mode:
                # A replay writes plain files: a mode it cannot reproduce takes the full run.
                break
            files[rel] = [staged[0], staged[1]]
            ascii_only = ascii_only and staged[2]
        else:
            prior = previous.dependencies.get(dep_key) if previous is not None else None
            fresh = prior is None or not getattr(prior, "deployed_files", None)
            body = bodies.get(dep_key) if fresh else None
            key = package_record_key(
                dep.repo_url,
                dep.resolved_commit,
                dep.content_hash,
                ctx.targets,
                version,
                ctx.scope,
            )
            if body is None:
                # A converged re-run prints no render body; keep the one the
                # first render of these exact files recorded under this key.
                body = _recorded_body(dep, ctx, version, files)
            record = {"v": 1, "files": files, "ascii_only": ascii_only, "body": body}
            if policy is not None:
                # The effective policy this install gated with (#4940 drift replay binding).
                record["policy"] = policy
            stage_record(key, record)


def _file_mode(path: Path) -> int | None:
    try:
        return path.stat().st_mode & 0o7777
    except OSError:
        return None


def _recorded_body(dep: Any, ctx: Any, version: str, files: dict) -> list[str] | None:
    """The body an earlier record of this exact package, setup and files carries."""
    from apm_cli.cache.deploy_store import DeployStore

    try:
        store = DeployStore.open_default()
        record = (
            store.package_record(
                dep.repo_url,
                dep.resolved_commit,
                dep.content_hash,
                ctx.targets,
                version,
                ctx.scope,
            )
            if store is not None
            else None
        )
    except Exception:
        return None
    if not record or record.get("files") != files:
        return None
    return record.get("body")


def stage_instruction_records(ctx: InstallContext, lockfile: LockFile) -> None:
    """Record each user-scope package's instructions for the ``install -g`` hint (#5838).

    A package verified this run gets its ``[[name, is_global], ...]`` list
    from this run's discovery and a staged hint record keyed by its content
    hash; any other locked package (this lockfile's or one the previous
    lockfile retains) is looked up in the store by finalize. The
    record is advisory: it only decides whether one hint line prints.
    """
    import os

    from apm_cli.cache.deploy_store import instruction_record_key, stage_instruction_record
    from apm_cli.compilation.user_root_context import package_instruction_list
    from apm_cli.core.scope import InstallScope

    modules = ctx.apm_modules_dir
    if ctx.scope is not InstallScope.USER or modules is None:
        return
    previous = getattr(ctx, "existing_lockfile", None)
    retained = previous.dependencies.items() if previous is not None else ()
    rows = [*lockfile.dependencies.items()]
    rows += [(k, d) for k, d in retained if k not in lockfile.dependencies]
    for dep_key, dep in rows:
        if dep_key == "." or not dep.content_hash:
            continue
        try:
            root = dep.to_dependency_ref().get_install_path(modules)
        except (ValueError, OSError):
            continue  # a row without an install path: finalize walks whatever is on disk
        key = instruction_record_key(dep_key, dep.content_hash)
        entries = None
        if dep_key in getattr(ctx, "package_verified_hashes", {}):
            # A replayed package (#5838 8b) skipped discovery: finalize reads its record
            # under the hash the seal verified this run; a miss or bad record walks it.
            verified = ctx.package_hashes.get(dep_key)
            if not verified:
                continue
            key = instruction_record_key(dep_key, verified)
        elif ctx.package_hashes.get(dep_key) == dep.content_hash and root.is_dir():
            entries = package_instruction_list(root)
            stage_instruction_record(key, {"v": 1, "kind": "instructions", "instructions": entries})
        ctx.root_context_lists[os.path.normpath(str(root))] = (key, entries)


def verify_removed_patch_deployments(ctx: InstallContext, lockfile: LockFile) -> None:
    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
    from apm_cli.install.audit_patches import (
        _verify_rendered_claims,
        is_hashed_skill_container,
        verify_workflow_claims,
    )
    from apm_cli.install.patch_preparation import PatchEvidenceRefusal
    from apm_cli.policy.ci_checks import verify_deployed_file_hashes

    keys = ctx.retired_patch_keys
    ledger = DeploymentLedgerCodec.from_lockfile(lockfile)
    for key in keys:
        claims = [record for record in ledger.records.values() if record.active_owner == key]
        containers = {
            DeploymentLedgerCodec.legacy_value(record.locator)
            for record in claims
            if is_hashed_skill_container(record, claims)
        }
        row = lockfile.get_dependency(key)
        if (
            row is None
            or row.patch is not None
            or ctx.kept_overwrites
            or set(row.deployed_files) - row.deployed_file_hashes.keys() - containers
        ):
            raise PatchEvidenceRefusal(f"{key}: incomplete restored upstream deployment.")
        rendered = ctx.package_deployed_files.get(key, ())
        workflows = ctx.expected_workflow_receipts.get(key, {})
        try:
            if workflows:
                claims = verify_workflow_claims(claims, key, workflows)
                rendered = [path for path in rendered if path not in workflows]
            if rendered or claims:
                _verify_rendered_claims(
                    rendered,
                    claims,
                    key,
                    ctx.project_root,
                    tuple(ctx.targets),
                    complete=True,
                    live=True,
                )
            elif not workflows and row.deployed_files:
                raise ValueError("no restored deployment receipts")
        except (OSError, ValueError) as exc:
            raise PatchEvidenceRefusal(
                f"{key}: cannot verify restored upstream deployment: {exc}"
            ) from exc
    mismatches, unresolved = verify_deployed_file_hashes(
        ctx.project_root, lockfile, tuple(ctx.targets), owners=keys
    )
    if mismatches or unresolved:
        raise PatchEvidenceRefusal(
            "Restored upstream deployment differs from its lockfile evidence."
        )


def bind_verified_patch_deployments(ctx: InstallContext, lockfile: LockFile) -> frozenset[str]:
    from dataclasses import replace

    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
    from apm_cli.core.scope import is_user_scope
    from apm_cli.install.audit_patches import (
        _verify_rendered_claims,
        is_hashed_skill_container,
        verify_workflow_claims,
    )
    from apm_cli.install.patch_preparation import PatchEvidenceRefusal
    from apm_cli.install.service import InstallService

    sources = getattr(ctx, "effective_patch_sources", {})
    if not sources:
        return frozenset()
    pending_write = ctx.patch_pending_write
    if pending_write is None or ctx.kept_overwrites:
        raise PatchEvidenceRefusal("Retained patch deployment has incomplete ownership evidence.")
    ledger = DeploymentLedgerCodec.from_lockfile(lockfile)
    prior = ctx.existing_lockfile
    previous = DeploymentLedgerCodec.from_lockfile(prior).records if prior else {}
    frozen = InstallService.frozen_disposition(ctx).withhold_lockfile_writes
    for key, source in sources.items():
        row = lockfile.get_dependency(key)
        if row is None:
            raise PatchEvidenceRefusal(f"{key}: missing dependency row for deployed patch.")
        source.manifest(key, row)
        claims = [record for record in ledger.records.values() if record.active_owner == key]
        rendered = ctx.package_deployed_files.get(key, ())
        expected_workflows = ctx.expected_workflow_receipts.get(key, {})
        if expected_workflows:
            if frozen and any(
                previous.get(claim.locator.key) != claim
                for claim in claims
                if claim.locator.value in expected_workflows
            ):
                raise PatchEvidenceRefusal(f"{key}: frozen Copilot App workflow evidence differs.")
            claims = verify_workflow_claims(claims, key, expected_workflows)
            rendered = [path for path in rendered if path not in expected_workflows]
        for claim in claims:
            if is_hashed_skill_container(claim, claims):
                continue
            comparison = (
                replace(claim, locator=replace(claim.locator, scope="user"))
                if is_user_scope(ctx.scope)
                else claim
            )
            locator = comparison.locator.key
            prior_claim = previous.get(locator)
            if prior_claim is None and is_user_scope(ctx.scope):
                prior_claim = previous.get(claim.locator.key)
                if prior_claim is not None:
                    prior_claim = replace(prior_claim, locator=comparison.locator)
            expected = pending_write(locator) or prior_claim
            if expected != comparison or (frozen and prior_claim != comparison):
                raise PatchEvidenceRefusal(
                    f"{key}: deployed receipt differs from verified ownership at {claim.locator.value}."
                )
        try:
            if (
                claims
                or rendered
                or (
                    not expected_workflows
                    and key
                    not in (
                        ctx.retained_copilot_key,
                        ctx.retained_claude_key,
                        ctx.retained_codex_key,
                    )
                )
            ):
                _verify_rendered_claims(
                    rendered,
                    claims,
                    key,
                    ctx.project_root,
                    tuple(ctx.targets),
                    complete=True,
                    live=True,
                )
            lockfile.dependencies[key] = source.evidence.bind(row)
        except (OSError, ValueError) as exc:
            raise PatchEvidenceRefusal(f"{key}: cannot verify patched deployment: {exc}") from exc
    lockfile.sync_lockfile_version()
    return frozenset(sources)


def _preserve_existing_lsp_state(ctx: InstallContext, lockfile: LockFile) -> None:
    """Keep LSP fields until LSP integration reconciles them later in install."""
    if ctx.existing_lockfile:
        lockfile.lsp_servers = list(ctx.existing_lockfile.lsp_servers)
        lockfile.lsp_configs = copy.deepcopy(ctx.existing_lockfile.lsp_configs)
        lockfile.lsp_config_provenance = copy.deepcopy(ctx.existing_lockfile.lsp_config_provenance)
        target_servers = ctx.existing_lockfile.lsp_target_servers
        if target_servers:
            from apm_cli.core.deployment_ledger import DeploymentLedgerCodec

            DeploymentLedgerCodec.replace_lsp_target_servers(
                lockfile,
                copy.deepcopy(target_servers),
            )
        if ctx.logger:
            ctx.logger.verbose_detail(
                "LSP state unchanged -- carrying forward "
                f"{len(lockfile.lsp_servers)} server(s), "
                f"{len(lockfile.lsp_configs)} config(s)"
            )


def _refuse_patch_evidence_transition(
    prior: LockFile | None,
    candidate: LockFile,
    *,
    verified: frozenset[str] = frozenset(),
    removed: frozenset[str] = frozenset(),
) -> None:
    """Allow a new verified image while keeping the registered artifact pinned."""
    from apm_cli.install.patch_preparation import PatchActivationPending

    committed = prior.patch_evidence() if prior is not None else {}
    proposed = candidate.patch_evidence()
    invalid = (
        committed.keys() - proposed.keys() - removed
        or proposed.keys() - committed.keys() - verified
    )
    for key in committed.keys() & proposed.keys():
        before, after = committed[key], proposed[key]
        if (before.path, before.hash) != (after.path, after.hash) or (
            key not in verified
            and (
                before != after
                or prior.dependencies[key].content_hash != candidate.dependencies[key].content_hash
            )
        ):
            invalid = True
    if invalid:
        raise PatchActivationPending(
            "Cannot change retained patch evidence while retained patch deployment is unavailable."
        )


def _preserve_existing_revision_pin_tags(ctx: InstallContext, lockfile: LockFile) -> None:
    """Carry resolved_tag for unchanged SHA-pinned deps across installs."""
    existing = ctx.existing_lockfile
    if not existing:
        return
    for key, dep in lockfile.dependencies.items():
        if dep.resolved_tag:
            continue
        prev = existing.get_dependency(key)
        if prev is None or not prev.resolved_tag:
            continue
        if dep.resolved_ref == prev.resolved_ref and dep.resolved_commit == prev.resolved_commit:
            dep.resolved_tag = prev.resolved_tag


def report_carried_mcp_state(ctx, lockfile, target_servers) -> None:
    if ctx.logger:
        server_count = len(lockfile.mcp_servers)
        config_count = len(lockfile.mcp_configs)
        server_noun = "server" if server_count == 1 else "servers"
        config_noun = "config" if config_count == 1 else "configs"
        detail = (
            "MCP state unchanged -- carrying forward "
            f"{server_count} {server_noun}, "
            f"{config_count} {config_noun}"
        )
        if target_servers:
            mapping_count = len(target_servers)
            mapping_noun = "mapping" if mapping_count == 1 else "mappings"
            detail += f", {mapping_count} target {mapping_noun}"
        ctx.logger.verbose_detail(detail)
