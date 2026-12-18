"""Prepare retained patches for admission without publishing a deployment."""

from __future__ import annotations

import hashlib
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from apm_cli.core.scope import manifest_file
from apm_cli.deps.lockfile import records_framed_content_hashes
from apm_cli.deps.patch_evidence import LockedPatchEvidence, PreparedPatchEvidence
from apm_cli.deps.virtual_file import virtual_file_subdirectory
from apm_cli.integration.service_sources import EffectiveServiceSource
from apm_cli.models.manifest_io import read_manifest_text
from apm_cli.models.patch_registration import snapshot_root_patch_artifacts
from apm_cli.models.validation import PackageType
from apm_cli.utils.yaml_io import load_yaml_str

from .errors import DirectDependencyError
from .patch_image import VerifiedPackageSource, patched_source_image
from .sources import FreshDependencySource

if TYPE_CHECKING:
    from collections.abc import Iterator

    from apm_cli.deps.lockfile import LockFile
    from apm_cli.models.dependency import DependencyReference

    from .context import InstallContext
    from .sources import DependencySource, Materialization


class PatchEvidenceRefusal(DirectDependencyError):
    """Refuse a patch attempt without committing staged lockfile changes."""

    refuses_commit = True


class PatchActivationPending(PatchEvidenceRefusal):
    """Installation cannot commit retained patch state in this phase."""


@dataclass(frozen=True)
class PatchIntent:
    path: str
    artifact: bytes
    digest: str
    allow_unused: bool = False


def load_patch_intents(source_root: Path) -> dict[str, PatchIntent]:
    """Read only the consumer manifest. Ordinary manifests use the normal loader."""
    manifest = manifest_file(source_root)
    if not manifest.is_file():
        return {}
    text = read_manifest_text(manifest)
    data = load_yaml_str(text)
    if not isinstance(data, dict) or "patches" not in data:
        return {}
    registrations, artifacts = snapshot_root_patch_artifacts(source_root, manifest_text=text)
    return {
        entry.package: PatchIntent(
            entry.path,
            artifacts[entry.path],
            f"sha256:{hashlib.sha256(artifacts[entry.path]).hexdigest()}",
            entry.allow_unused,
        )
        for entry in registrations
    }


def patch_lock_mismatches(
    intents: dict[str, PatchIntent],
    lockfile: LockFile | None,
    *,
    require_all: bool,
    removing: frozenset[str] = frozenset(),
) -> list[str]:
    """Verify committed registrations, including exact bytes and missing entries."""
    records = lockfile.patch_evidence() if lockfile is not None else {}
    reasons = []
    for key, record in sorted(records.items()):
        intent = intents.get(key)
        if intent is None and key in removing:
            continue
        if intent is None:
            reasons.append(f"{key}: retained patch registration is missing")
        elif record.skipped and not intent.allow_unused:
            reasons.append(f"{key}: skipped retained patch requires allow_unused")
        elif intent.path != record.path:
            reasons.append(f"{key}: retained patch path differs from apm.lock.yaml")
        elif intent.digest != record.hash:
            reasons.append(f"{key}: retained patch bytes differ from apm.lock.yaml")
    if require_all:
        reasons.extend(
            f"{key}: retained patch evidence is missing from apm.lock.yaml"
            for key in sorted(intents.keys() - records.keys())
        )
    return reasons


def verify_patch_removal(ctx: InstallContext, materialized) -> None:
    """Permit clean project deployments to return to their upstream bytes."""
    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
    from apm_cli.core.experimental import is_enabled
    from apm_cli.core.scope import InstallScope
    from apm_cli.install.service_integration import root_lsp_readback_mismatches
    from apm_cli.install.template import effective_allow_map
    from apm_cli.integration.copilot_app_db import COPILOT_APP_LOCKFILE_PREFIX
    from apm_cli.integration.copilot_cowork_paths import COWORK_LOCKFILE_PREFIX
    from apm_cli.policy.ci_checks import verify_deployed_file_hashes
    from apm_cli.security.executables import package_type_approved

    keys = ctx.retired_patch_keys
    lock = ctx.existing_lockfile
    primitive_dirs = tuple(
        PurePosixPath(mapping.deploy_root or target.root_dir, mapping.subdir)
        for target in ctx.targets or ()
        for name in ("agents", "commands", "instructions", "prompts", "skills")
        if (mapping := target.primitives.get(name)) is not None
    )
    target_names = {target.name for target in ctx.targets or ()}
    cowork = target_names == {"copilot-cowork"} and ctx.scope is InstallScope.USER
    user_skills = (
        ctx.scope is InstallScope.USER
        and bool(ctx.targets)
        and all(target.primitives.keys() == {"skills"} for target in ctx.targets)
    )
    claude_native = target_names == {"claude"} and ctx.scope is InstallScope.USER
    codex_native = target_names == {"codex"} and ctx.scope is InstallScope.USER
    app = target_names == {"copilot-app"}
    external_prefix = (
        COPILOT_APP_LOCKFILE_PREFIX if app else COWORK_LOCKFILE_PREFIX if cowork else None
    )
    if (
        ctx.source_root != ctx.project_root
        or (
            not (user_skills or claude_native or codex_native)
            and ctx.scope is not InstallScope.PROJECT
        )
        or not ctx.targets
        or not primitive_dirs
        or lock is None
        or any(lock.mcp_config_provenance.get(name) not in keys for name in lock.mcp_servers)
        or any(
            lock.lsp_config_provenance.get(name)
            not in {"project:.", *(f"package:{key}" for key in keys)}
            for name in lock.lsp_servers
        )
        or not keys <= ctx.update_plan_complete_dep_keys
    ):
        refuse_patch_activation(keys)
    if lock.lsp_servers and root_lsp_readback_mismatches(lock, ctx.project_root):
        raise PatchEvidenceRefusal("Retained patch removal requires clean root LSP configuration.")
    package_service_keys = keys & (
        {owner for owner in lock.mcp_config_provenance.values() if isinstance(owner, str)}
        | {
            owner.removeprefix("package:")
            for owner in lock.lsp_config_provenance.values()
            if isinstance(owner, str) and owner.startswith("package:")
        }
    )
    owners = DeploymentLedgerCodec.active_file_owners(lock)
    copilot_only = target_names == {"copilot"}
    allow_map = effective_allow_map(ctx) if copilot_only or package_service_keys else None
    present = set()
    for source, item in materialized:
        key = source.dep_key
        if key not in keys:
            continue
        prior = lock.dependencies[key]
        if (
            item.package_info is not None
            and _admits_copilot_patch(ctx, key, item.package_info)
            and ctx.update_plan_complete_dep_keys == {key}
            and set(lock.dependencies) == {key}
            and not prior.deployed_files
        ):
            from apm_cli.copilot_plugins.registrar import verify_retired_generation
            from apm_cli.security.trust import admit_native_plugin

            verified = _upstream_evidence(source, item)
            if (
                verified.content_hash != prior.content_hash
                or not admit_native_plugin(allow_map, (key,), item.install_path).allowed
            ):
                raise PatchEvidenceRefusal(f"{key}: verified upstream Copilot consent is required.")
            verify_retired_generation(
                ctx.project_root, ctx.apm_modules_dir, key, ctx.scope, prior.patch.image_hash
            )
            ctx.retained_copilot_key = key
            present.add(key)
            continue
        if (
            claude_native
            and prior.native_plugin is not None
            and item.package_info is not None
            and _admits_claude_patch(ctx, key, item.package_info)
            and set(lock.dependencies) == {key}
            and not prior.deployed_files
        ):
            from apm_cli.claude_plugins.registrar import (
                fingerprint_native_claude_source,
                verify_claude_registration,
            )

            verified = _upstream_evidence(source, item)
            deployed = verify_claude_registration(key, prior.native_plugin)
            if (
                verified.content_hash != prior.content_hash
                or fingerprint_native_claude_source(deployed) != prior.native_plugin.fingerprint
            ):
                raise PatchEvidenceRefusal(f"{key}: prior Claude deployment or publisher differs.")
            ctx.retained_claude_key = key
            present.add(key)
            continue
        if (
            codex_native
            and item.package_info is not None
            and _admits_codex_patch(ctx, key, item.package_info)
            and set(lock.dependencies) == {key}
            and not prior.deployed_files
        ):
            if _upstream_evidence(source, item).content_hash != prior.content_hash:
                raise PatchEvidenceRefusal(f"{key}: upstream Codex publisher differs.")
            ctx.retained_codex_key = key
            present.add(key)
            continue
        allowed_dirs = list(primitive_dirs)
        if copilot_only:
            if package_type_approved(allow_map, (key,), "hooks"):
                allowed_dirs.append(PurePosixPath(".github/hooks"))
            if is_enabled("canvas", create_config=False) and package_type_approved(
                allow_map, (key,), "canvas"
            ):
                allowed_dirs.append(PurePosixPath(".github/extensions"))
        if (
            prior.native_plugin
            or item.package_info is None
            or item.package_info.package_type
            not in {PackageType.APM_PACKAGE, PackageType.SKILL_BUNDLE}
            or not prior.deployed_files
            or any(
                not (
                    path.startswith(external_prefix)
                    if external_prefix
                    else any(PurePosixPath(path).is_relative_to(root) for root in allowed_dirs)
                )
                or owners.get(path) != key
                or (
                    path not in prior.deployed_file_hashes
                    and (
                        f"{path}/SKILL.md" not in prior.deployed_file_hashes
                        or owners.get(f"{path}/SKILL.md") != key
                    )
                )
                for path in prior.deployed_files
            )
        ):
            refuse_patch_activation(keys)
        verified = _upstream_evidence(source, item)
        package = item.package_info.package
        if (
            verified.content_hash != prior.content_hash
            or package is None
            or (
                key not in package_service_keys
                and (package.get_all_mcp_dependencies() or package.get_lsp_dependencies())
            )
        ):
            refuse_patch_activation(keys)
        if key in package_service_keys:
            from apm_cli.install.service_integration import verify_package_service_source
            from apm_cli.integration.service_sources import locked_persistent_service_source

            verify_package_service_source(
                lock,
                ctx.project_root,
                ctx.apm_modules_dir,
                key,
                locked_persistent_service_source(ctx.apm_modules_dir, prior),
                allow_map,
            )
        present.add(key)
    if present != keys:
        refuse_patch_activation(keys)
    mismatches, unresolved = verify_deployed_file_hashes(
        ctx.project_root, lock, tuple(ctx.targets), owners=keys
    )
    if mismatches or unresolved:
        raise PatchEvidenceRefusal(
            "Retained patch removal requires clean managed deployment files."
        )


def selected_patch_keys(ctx: InstallContext) -> frozenset[str]:
    intents = getattr(ctx, "patch_intents", {})
    if not intents:
        return frozenset()
    return frozenset(
        dep.get_unique_key() for dep in ctx.deps_to_install if dep.get_unique_key() in intents
    )


def refuse_patch_activation(keys: frozenset[str]) -> None:
    if keys:
        names = ", ".join(sorted(keys))
        raise PatchActivationPending(
            f"Retained patch installation is unavailable for {names}. "
            "Lockfile evidence, audit replay, and native source verification are pending."
        )


def _unchanged_instruction_peers(ctx: InstallContext, materialized, affected) -> frozenset[str]:
    """Allow a retained deployment alongside a locked, unchanged Copilot instruction package."""
    if ctx.existing_lockfile is None:
        return frozenset()
    peers = set()
    for source, item in materialized:
        key = source.dep_key
        if key in affected or source.dep_ref.is_local or source.dep_ref.replacement is not None:
            continue
        row = ctx.existing_lockfile.get_dependency(key)
        info = item.package_info
        package = info.package if info is not None else None
        primitives = item.install_path / ".apm"
        if (
            row is not None
            and row.patch is None
            and not row.native_plugin
            and row.content_hash
            and row.content_hash == ctx.package_hashes.get(key)
            and row.deployed_files
            and all(
                path.startswith(".github/instructions/") and path in row.deployed_file_hashes
                for path in row.deployed_files
            )
            and info is not None
            and info.package_type is PackageType.APM_PACKAGE
            and package is not None
            and not package.get_all_mcp_dependencies()
            and not package.get_lsp_dependencies()
            and primitives.is_dir()
            and {entry.name for entry in primitives.iterdir()} == {"instructions"}
        ):
            peers.add(key)
    return frozenset(peers)


def require_loose_patch_route(
    ctx: InstallContext, materialized: list[tuple[DependencySource, Materialization]]
) -> None:
    """Admit only the project-scoped loose-file route verified by this checkpoint."""
    from apm_cli.core.scope import InstallScope
    from apm_cli.install.package_resolution import effective_dependency_selection
    from apm_cli.integration.copilot_app_project import derive_repo_context
    from apm_cli.integration.copilot_app_workflow_integrator import _is_workflow_shape
    from apm_cli.integration.skill_integrator import SkillIntegrator
    from apm_cli.models.patch_registration import parse_patch
    from apm_cli.utils.yaml_io import load_frontmatter

    from .patch_consent import is_native_patch_source

    keys = selected_patch_keys(ctx)
    affected = keys | ctx.retired_patch_keys
    targets = [
        set(target.primitives) | ({"prompts"} if "commands" in target.primitives else set())
        for target in ctx.targets or ()
    ]
    target_names = {target.name for target in ctx.targets or ()}
    peers = (
        _unchanged_instruction_peers(ctx, materialized, affected)
        if target_names == {"copilot"}
        else frozenset()
    )
    admitted = affected | peers
    app_only = target_names == {"copilot-app"}
    cowork_only = target_names == {"copilot-cowork"}
    user_skills = (
        ctx.scope is InstallScope.USER
        and bool(targets)
        and all(target == {"skills"} for target in targets)
    )
    loose_suffixes = {
        "agents": (".agent.md",),
        "instructions": (".instructions.md",),
        "prompts": (".prompt.md",),
    }
    if target_names == {"copilot"}:
        loose_suffixes["hooks"] = (".json", ".sh", ".ps1")
        loose_suffixes["extensions"] = (".mjs",)
    if (
        ctx.scope
        is not (
            InstallScope.USER
            if user_skills or ctx.retained_claude_key or ctx.retained_codex_key
            else InstallScope.PROJECT
        )
        or not targets
        or (
            not (app_only or cowork_only or ctx.retained_claude_key or ctx.retained_codex_key)
            and any(target.lockfile_uri_schemes for target in ctx.targets or ())
        )
        or (app_only and derive_repo_context(ctx.project_root) is None)
        or any(dep.get_unique_key() not in admitted for dep in ctx.deps_to_install)
        or not ctx.update_plan_complete_dep_keys <= admitted
        or (
            (
                ctx.apm_dir
                if user_skills or ctx.retained_claude_key or ctx.retained_codex_key
                else ctx.project_root
            )
            / ".apm"
        ).is_dir()
        or ctx.apm_package is None
        or ctx.apm_package.get_all_mcp_dependencies()
        or (
            (app_only or user_skills or ctx.source_root != ctx.project_root)
            and ctx.apm_package.get_lsp_dependencies()
        )
    ):
        refuse_patch_activation(keys)
    selected_primitives: set[str] = set()
    for source, result in materialized:
        if source.dep_key in ctx.retired_patch_keys or source.dep_key in peers:
            continue
        primitives = result.install_path / ".apm"
        selection = effective_dependency_selection(source.dep_ref, ctx)
        if (
            source.dep_ref.virtual_path
            or selection.target_subset
            or selection.skill_subset
            or selection.skill_pairing
        ):
            refuse_patch_activation(keys)
        if source.dep_key in (
            ctx.retained_copilot_key,
            ctx.retained_claude_key,
            ctx.retained_codex_key,
        ):
            continue
        files = parse_patch(ctx.patch_intents[source.dep_key].artifact)
        skill_roots = tuple(SkillIntegrator.skill_source_paths(result.install_path).values())
        changed_primitives = set()
        for item in files:
            path = result.install_path / item.path
            if any(
                path == skill / "SKILL.md"
                or (
                    path.suffix.lower() in {".md", ".txt", ".json", ".yaml", ".yml", ".csv"}
                    and (
                        path.is_relative_to(skill / "references")
                        or path.is_relative_to(skill / "assets")
                    )
                )
                for skill in skill_roots
            ):
                changed_primitives.add("skills")
                continue
            parts = PurePosixPath(item.path).parts
            if (
                len(parts) < 3
                or parts[0] != ".apm"
                or parts[1] not in loose_suffixes
                or not item.path.endswith(loose_suffixes[parts[1]])
            ):
                refuse_patch_activation(keys)
            if parts[1] == "prompts":
                workflow = _is_workflow_shape(load_frontmatter(str(path)).metadata)
                if workflow != app_only:
                    refuse_patch_activation(keys)
            if parts[1] == "extensions":
                from apm_cli.core.experimental import is_enabled

                if (
                    len(parts) != 4
                    or parts[-1] != "extension.mjs"
                    or not is_enabled("canvas", create_config=False)
                ):
                    refuse_patch_activation(keys)
                _require_package_canvas_route(ctx, source.dep_key)
                changed_primitives.add("canvas")
            else:
                changed_primitives.add(parts[1])
        if (
            (result.install_path / "SKILL.md").exists()
            or is_native_patch_source(source.install_path)
            or (
                primitives.is_dir()
                and any(
                    child.name not in {*loose_suffixes, "skills"} for child in primitives.iterdir()
                )
            )
            or not changed_primitives <= set().union(*targets)
        ):
            refuse_patch_activation(keys)
        if "hooks" in changed_primitives:
            hooks_dir = primitives / "hooks"
            _require_package_hook_route(
                ctx,
                source.dep_key,
                hooks_dir,
                {result.install_path / edit.path for edit in files},
            )
        selected_primitives.update(changed_primitives)
        package = result.package_info.package if result.package_info is not None else None
        if (
            user_skills
            and package is not None
            and (package.get_all_mcp_dependencies() or package.get_lsp_dependencies())
        ):
            refuse_patch_activation(keys)
        if package is not None and package.get_all_mcp_dependencies():
            _require_package_mcp_route(ctx, package, source.dep_key)
        if package is not None and package.get_lsp_dependencies():
            _require_package_lsp_route(ctx, package.get_lsp_dependencies(), source.dep_key)
    if not (ctx.retained_copilot_key or ctx.retained_claude_key or ctx.retained_codex_key) and any(
        not selected_primitives & target for target in targets
    ):
        refuse_patch_activation(keys)
    if ctx.existing_lockfile is not None and (
        any(
            ctx.existing_lockfile.mcp_config_provenance.get(name) not in keys
            for name in ctx.existing_lockfile.mcp_servers
        )
        or any(
            ctx.existing_lockfile.lsp_config_provenance.get(server)
            not in {"project:.", *(f"package:{key}" for key in keys)}
            for server in ctx.existing_lockfile.lsp_servers
        )
        or any(key not in admitted for key in ctx.existing_lockfile.dependencies if key != ".")
        or any(
            row.native_plugin
            for key, row in ctx.existing_lockfile.dependencies.items()
            if key not in {ctx.retained_claude_key, ctx.retained_copilot_key}
        )
    ):
        refuse_patch_activation(keys)


def _require_package_canvas_route(ctx, key: str) -> None:
    from apm_cli.install.template import effective_allow_map
    from apm_cli.security.executables import exec_map_authorizes_all, package_type_approved

    allow_map = effective_allow_map(ctx)
    if exec_map_authorizes_all(allow_map) or not package_type_approved(allow_map, (key,), "canvas"):
        refuse_patch_activation(frozenset({key}))


def _require_package_hook_route(ctx, key: str, hooks_dir: Path, edited: set[Path]) -> None:
    import json
    import re

    from apm_cli.install.template import effective_allow_map
    from apm_cli.security.executables import exec_map_authorizes_all, package_type_approved

    allow_map = effective_allow_map(ctx)
    if exec_map_authorizes_all(allow_map) or not package_type_approved(allow_map, (key,), "hooks"):
        refuse_patch_activation(frozenset({key}))
    configs = list(hooks_dir.rglob("*.json"))
    if len(configs) != 1 or configs[0].parent != hooks_dir:
        refuse_patch_activation(frozenset({key}))
    try:
        hooks = json.loads(configs[0].read_bytes())["hooks"]
        declarations = [entry for entries in hooks.values() for entry in entries]
        if not declarations or any(
            set(entry) not in ({"type", "bash"}, {"type", "powershell"})
            or entry.get("type") != "command"
            or any(
                not re.fullmatch(rf"\./[A-Za-z0-9_-]+\.{suffix}", entry[shell])
                or not (hooks_dir / entry[shell]).is_file()
                for shell, suffix in (("bash", "sh"), ("powershell", "ps1"))
                if shell in entry
            )
            for entry in declarations
        ):
            refuse_patch_activation(frozenset({key}))
        referenced = {
            hooks_dir / entry[shell]
            for entry in declarations
            for shell in ("bash", "powershell")
            if shell in entry
        }
        if any(
            path.is_relative_to(hooks_dir) and path not in referenced and path != configs[0]
            for path in edited
        ):
            refuse_patch_activation(frozenset({key}))
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise PatchEvidenceRefusal(f"{key}: cannot verify retained hook configuration.") from exc


def _require_package_mcp_route(ctx, package, key: str) -> None:
    from apm_cli.install.template import effective_allow_map
    from apm_cli.models.apm_package import package_target_declaration
    from apm_cli.security.executables import exec_map_authorizes_all, package_type_approved

    dependencies = package.get_mcp_dependencies()
    allow_map = effective_allow_map(ctx)
    if (
        len(dependencies) != 1
        or len(selected_patch_keys(ctx)) != 1
        or ctx.apm_package.get_lsp_dependencies()
        or package.get_lsp_dependencies()
        or not ctx.install_mcp
        or ctx.mcp_runtime not in (None, "intellij")
        or (
            ctx.mcp_runtime == "intellij"
            and package_target_declaration(ctx.apm_package).restriction() != ["copilot"]
        )
        or ctx.lsp_preflight is None
        or ctx.lsp_preflight.exclude
        or ctx.trust_transitive_mcp
        or {target.name for target in ctx.targets or ()} not in ({"copilot"}, {"claude"})
        or ctx.source_root != ctx.project_root
        or package.get_dev_mcp_dependencies()
        or any(
            not dep.is_self_defined
            or dep.transport not in (None, "stdio")
            or not dep.command
            or not dep.command.startswith("./")
            or dep.args
            or dep.env
            or dep.cwd
            or dep.targets
            or dep.extra
            for dep in dependencies
        )
        or exec_map_authorizes_all(allow_map)
        or not package_type_approved(allow_map, (key,), "mcp")
    ):
        refuse_patch_activation(frozenset({key}))


def _require_package_lsp_route(ctx, dependencies, key: str) -> None:
    from apm_cli.install.template import effective_allow_map
    from apm_cli.security.executables import exec_map_authorizes_all, package_type_approved

    allow_map = effective_allow_map(ctx)
    if (
        len(dependencies) != 1
        or len(selected_patch_keys(ctx)) != 1
        or ctx.lsp_preflight is None
        or {target.name for target in ctx.targets or ()}
        not in ({"copilot"}, {"claude"}, {"opencode"})
        or ctx.lsp_preflight.runtime
        or ctx.lsp_preflight.exclude
        or ctx.source_root != ctx.project_root
        or ctx.apm_package.get_lsp_dependencies()
        or any(
            not dep.command
            or not dep.command.startswith("./")
            or dep.args
            or dep.env
            or dep.workspace_folder
            or dep.settings
            or dep.initialization_options
            for dep in dependencies
        )
        or exec_map_authorizes_all(allow_map)
        or not package_type_approved(allow_map, (key,), "lsp")
    ):
        refuse_patch_activation(frozenset({key}))


def _upstream_evidence(
    source: DependencySource, materialization: Materialization
) -> VerifiedPackageSource:
    ctx, key = source.ctx, source.dep_key
    if source.dep_ref.is_local or source.dep_ref.replacement is not None:
        raise PatchEvidenceRefusal(f"Retained patch for {key} requires its original remote source.")
    locked = ctx.existing_lockfile.get_dependency(key) if ctx.existing_lockfile else None
    framed = records_framed_content_hashes(ctx.existing_lockfile)
    digest = ctx.package_hashes.get(key)
    info = materialization.package_info
    resolved = info.resolved_reference if info is not None else None
    pin = getattr(resolved, "resolved_commit", None)

    acquired = (
        isinstance(source, FreshDependencySource)
        or key in ctx.callback_downloaded
        or key in ctx.pre_downloaded_keys
    )
    if not acquired:
        if locked is None or not locked.content_hash or locked.content_hash != digest:
            raise PatchEvidenceRefusal(
                f"Retained patch for {key} requires verified upstream cache evidence."
            )
        pin = locked.resolved_commit or locked.version
    elif source.dep_ref.source == "registry":
        pin = next(
            (
                row.registry_resolution.version
                for row in reversed(ctx.installed_packages)
                if row.dep_ref.get_unique_key() == key and row.registry_resolution is not None
            ),
            None,
        )
    if not digest or not pin or pin == "cached":
        raise PatchEvidenceRefusal(
            f"Retained patch for {key} requires verified upstream identity and hash."
        )
    return VerifiedPackageSource(
        key,
        pin,
        digest,
        framed,
        ctx.package_framed_hashes.get(key),
        ctx.package_carried_licenses.get(key, ()),
    )


def patch_package_boundary(ref: DependencyReference) -> dict[str, str]:
    if ref.is_virtual_subdirectory():
        return {"repository_prefix": ref.virtual_path}
    if ref.is_virtual_file():
        name = PurePosixPath(ref.virtual_path).name
        return {"package_file": f".apm/{virtual_file_subdirectory(name)}/{name}"}
    return {}


def _prepare_source(
    stack: ExitStack,
    source: DependencySource,
    materialization: Materialization,
    intent: PatchIntent,
) -> Materialization:
    info = materialization.package_info
    if info is None:
        raise PatchEvidenceRefusal(f"Retained patch for {source.dep_key} has no acquired package.")
    try:
        image = stack.enter_context(
            patched_source_image(
                materialization.install_path,
                _upstream_evidence(source, materialization),
                intent.artifact,
                allow_unused=intent.allow_unused,
                **patch_package_boundary(source.dep_ref),
            )
        )
    except ValueError as exc:
        raise PatchEvidenceRefusal(str(exc)) from exc
    if image.patch_hash != intent.digest:
        raise PatchEvidenceRefusal(f"Retained patch digest changed for {source.dep_key}.")
    evidence = PreparedPatchEvidence(
        LockedPatchEvidence(
            source.dep_key, intent.path, image.patch_hash, image.image_hash, image.skipped
        ),
        image.upstream.content_hash,
    )
    locked = source.ctx.existing_lockfile
    prior = locked.get_dependency(source.dep_key) if locked is not None else None
    if prior is not None and prior.patch is not None:
        from .service import InstallService

        if (
            InstallService.frozen_disposition(source.ctx).replay
            or prior.content_hash == evidence.upstream_content_hash
        ):
            try:
                evidence.bind(prior)
            except ValueError as exc:
                raise PatchEvidenceRefusal(
                    f"Retained patch image for {source.dep_key}: {exc}"
                ) from exc
    if image.skipped and source.ctx.logger is not None:
        source.ctx.logger.warning(
            f"{source.dep_key}: retained patch skipped because its preimage no longer matches."
        )
    package = replace(info.package, package_path=image.path) if info.package is not None else None
    return replace(
        materialization,
        install_path=image.path,
        package_info=replace(info, install_path=image.path, package=package),
        patch_evidence=evidence,
    )


@contextmanager
def prepare_patch_batch(
    ctx: InstallContext, materialized: list[tuple[DependencySource, Materialization]]
) -> Iterator[list[tuple[DependencySource, Materialization]]]:
    """Prepare every selected image before making any available for admission."""
    pending = set(selected_patch_keys(ctx))
    with ExitStack() as stack:
        prepared = []
        for source, materialization in materialized:
            intent = ctx.patch_intents.get(source.dep_key)
            if intent is not None:
                if source.dep_key not in pending:
                    raise PatchEvidenceRefusal(
                        f"Ambiguous retained patch source for {source.dep_key}."
                    )
                materialization = _prepare_source(stack, source, materialization, intent)
                pending.remove(source.dep_key)
            prepared.append((source, materialization))
        if pending:
            raise PatchEvidenceRefusal(
                f"Unable to acquire retained patch source for {', '.join(sorted(pending))}."
            )
        yield prepared


def prepared_service_sources(
    materialized: list[tuple[DependencySource, Materialization]],
) -> dict[str, EffectiveServiceSource]:
    """Expose only complete images owned by the current preparation stack."""
    return {
        source.dep_key: EffectiveServiceSource(result.install_path, result.patch_evidence)
        for source, result in materialized
        if result.patch_evidence is not None
    }


def _verify_frozen_native_patch(ctx: InstallContext, key: str, source: Path) -> None:
    from apm_cli.core.scope import is_user_scope, manifest_root

    from .audit_patches import AuditPatchReplay, PatchReplayError
    from .service import InstallService

    lock = InstallService.frozen_replay_lockfile(ctx)
    if lock is None or ctx.apm_modules_dir is None:
        return
    row = lock.get_dependency(key)
    if row is None or row.patch is None:
        return
    user_scope = is_user_scope(ctx.scope)
    source_root = manifest_root(ctx.source_root or ctx.apm_dir, user_scope=user_scope)
    try:
        replay = AuditPatchReplay(source_root, lock, enabled=True)
        if not replay.has_native_installation(row, source, ctx.apm_modules_dir):
            return
        replay.verify_registered_native(
            row,
            source,
            ctx.apm_modules_dir,
            project_root=ctx.project_root,
            user_scope=user_scope,
            policy=getattr(ctx.policy_fetch, "policy", None),
        )
        replay.verify_live_loose_claims(key, ctx.project_root, tuple(ctx.targets or ()))
    except (PatchReplayError, OSError, ValueError) as exc:
        raise PatchEvidenceRefusal(str(exc)) from exc


def _admits_copilot_patch(ctx: InstallContext, key: str, info) -> bool:
    from apm_cli.core.scope import InstallScope

    return (
        info.package_type is PackageType.AGENT_PLUGIN
        and ctx.scope is InstallScope.PROJECT
        and {target.name for target in ctx.targets or ()} == {"copilot"}
        and ctx.source_root == ctx.project_root
        and key in ctx.update_plan_complete_dep_keys
        and ctx.retained_copilot_key is None
        and ctx.apm_package is not None
        and not ctx.apm_package.get_lsp_dependencies()
    )


def _admits_claude_patch(ctx: InstallContext, key: str, info) -> bool:
    from apm_cli.core.scope import InstallScope

    return (
        info.package_type is PackageType.MARKETPLACE_PLUGIN
        and (info.install_path / ".claude-plugin/plugin.json").is_file()
        and ctx.scope is InstallScope.USER
        and {target.name for target in ctx.targets or ()} == {"claude"}
        and ctx.update_plan_complete_dep_keys == {key}
        and ctx.apm_package is not None
        and not ctx.apm_package.get_all_mcp_dependencies()
        and not ctx.apm_package.get_lsp_dependencies()
    )


def _admits_codex_patch(ctx: InstallContext, key: str, info) -> bool:
    from apm_cli.codex_plugins.manifest import is_codex_compatibility_manifest
    from apm_cli.core.scope import InstallScope
    from apm_cli.models.validation import detect_package_type

    return (
        ctx.scope is InstallScope.USER
        and {target.name for target in ctx.targets or ()} == {"codex"}
        and ctx.update_plan_complete_dep_keys == {key}
        and ctx.apm_package is not None
        and not ctx.apm_package.get_all_mcp_dependencies()
        and not ctx.apm_package.get_lsp_dependencies()
        and is_codex_compatibility_manifest(
            info.install_path, detect_package_type(info.install_path)[1]
        )
    )


def guard_patch_admission(
    ctx: InstallContext, materialized: list[tuple[DependencySource, Materialization]]
) -> None:
    """Require a verified image pin in addition to the existing executable gates."""
    from apm_cli.security.executables import dependency_approval_key

    from .patch_consent import is_native_patch_source, require_patch_consent
    from .template import effective_allow_map

    effective_allow_map(ctx)
    for source, materialization in materialized:
        if source.dep_key not in ctx.patch_intents:
            continue
        info = materialization.package_info
        if info is None or materialization.patch_evidence is None:
            raise PatchEvidenceRefusal(
                f"Retained patch for {source.dep_key} has no admitted image."
            )
        native = info.package_type in {PackageType.AGENT_PLUGIN, PackageType.MARKETPLACE_PLUGIN}
        native = native or is_native_patch_source(info.install_path)
        if materialization.patch_evidence.record.package != source.dep_key:
            raise PatchEvidenceRefusal(f"Retained patch identity mismatch for {source.dep_key}.")
        try:
            require_patch_consent(
                EffectiveServiceSource(info.install_path, materialization.patch_evidence),
                source.install_path,
                lambda: ctx.exec_trust_ctx,
                approval_key=dependency_approval_key(source.dep_ref),
                native=native,
            )
        except ValueError as exc:
            raise PatchEvidenceRefusal(str(exc)) from exc
        if native and _admits_copilot_patch(ctx, source.dep_key, info):
            ctx.retained_copilot_key = source.dep_key
        elif native and _admits_claude_patch(ctx, source.dep_key, info):
            ctx.retained_claude_key = source.dep_key
        elif native and _admits_codex_patch(ctx, source.dep_key, info):
            ctx.retained_codex_key = source.dep_key
        elif native:
            _verify_frozen_native_patch(ctx, source.dep_key, source.install_path)
            raise PatchEvidenceRefusal(
                f"Retained patch for {source.dep_key} requires native plugin source verification."
            )


def preflight_patch_materializations(
    ctx: InstallContext, materialized: list[tuple[DependencySource, Materialization]]
) -> list[tuple[DependencySource, Materialization]]:
    from apm_cli.install.commit_gate import check_prepared_patch_services
    from apm_cli.install.service import InstallService
    from apm_cli.install.transaction import resolution_for_context
    from apm_cli.integration.service_sources import ServiceSourceError

    if ctx.retired_patch_keys:
        verify_patch_removal(ctx, materialized)
    patch_keys = selected_patch_keys(ctx)
    if patch_keys:
        resolution_for_context(ctx)
        materialized = ctx.transaction.prepared_sources.enter_context(
            prepare_patch_batch(ctx, materialized)
        )
        guard_patch_admission(ctx, materialized)
        require_loose_patch_route(ctx, materialized)
        _scan_patch_plans(ctx, materialized, patch_keys)
        try:
            from apm_cli.install.service_integration import _persistent_package_service_sources

            ctx.effective_patch_sources = _persistent_package_service_sources(
                prepared_service_sources(materialized),
                ctx.apm_modules_dir,
                publish=not InstallService.frozen_disposition(ctx).withhold_lockfile_writes,
            )
            check_prepared_patch_services(ctx, ctx.effective_patch_sources)
        except ServiceSourceError as exc:
            raise PatchEvidenceRefusal(str(exc)) from exc
    return materialized


def _scan_patch_plans(ctx: InstallContext, patched: list, keys: frozenset[str]) -> None:
    from apm_cli.install.errors import DirectDependencyError
    from apm_cli.install.helpers.security_scan import _pre_deploy_security_scan
    from apm_cli.install.template import preflight_skill_materializations

    plans, _ = preflight_skill_materializations(ctx, patched)
    for key in sorted(keys & plans.keys()):
        plan = plans[key].source_plan
        if plan is not None and not _pre_deploy_security_scan(
            plan, ctx.diagnostics, package_name=key, force=ctx.force, logger=ctx.logger
        ):
            raise DirectDependencyError(f"Security scan blocked the retained patch for {key}.")
