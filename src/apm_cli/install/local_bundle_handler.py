"""CLI handler for ``apm install <local-bundle-path>`` (issue #1098).

Extracted from :mod:`apm_cli.commands.install` to keep that module under the
architecture invariant LOC budget enforced by
``tests/unit/install/test_architecture_invariants.py``.

The handler owns the imperative deploy path for local bundles. It does not go
through the dependency resolver or registry, but it must admit the bundle
through :func:`apm_cli.install.bundle_admission.admit_bundle` (policy and
integrity) before any deployment.
Local bundles remain a separate path because they short-circuit package network
I/O (proven by the air-gap E2E test).

Legacy MCP wiring (#1207): Claude bundles MAY ship a ``.mcp.json`` describing
MCP servers. After the per-target deploy loop, the handler routes those entries
through :func:`MCPIntegrator.install`. Native Agent Plugins fail before this
legacy parser or writer. The bundle's ``.mcp.json`` itself is metadata and is
never deployed.
"""

from __future__ import annotations

import functools
import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..agent_plugins.constants import COM_MICROSOFT_APM_NAMESPACE
from ..bundle.formats import BundleFormat
from ..core.remediation import (
    BUNDLE_INSTRUCTIONS_STAGED,
    PACKED_BUNDLE_PLUGIN_ROOT_MCP,
    runnable_compile,
)
from .deployed_paths import log_bundle_deployed
from .local_bundle_flags import refuse_rejected_flags
from .local_bundle_paths import home_relative_claims as _home_relative_claims
from .local_bundle_paths import list_dry_run, refused_preview
from .local_bundle_pending import BundleRecordStage, write_ahead
from .phases.targets import deploy_with_selected_roots
from .skill_path_migration import migrate_bundle_legacy_skills
from .skill_read_overlap import report_skill_read_overlap
from .transaction_journal import note_bundle_recorded

if TYPE_CHECKING:
    from apm_cli.models.dependency.mcp import MCPDependency
    from apm_cli.policy.models import LocalBundleSubjects


def _warn_staged_instructions(logger, staged, targets, project_root, global_: bool) -> None:
    """Issue #1207 D2.b: the compile hint for a bundle's staged instructions, a command
    that runs (its work is the team's AGENTS.md, so under an empty team it stays plain)."""
    names = sorted({t.name for t in targets})
    remedy = (
        BUNDLE_INSTRUCTIONS_STAGED
        if global_
        else runnable_compile(BUNDLE_INSTRUCTIONS_STAGED, Path(project_root), names)
    )
    logger.warning(
        f"Bundle staged {len(staged)} instruction(s) "
        f"for compile (target: {', '.join(names)}). "
        f"{remedy.sentence()} "
        "Reference: https://microsoft.github.io/apm/consumer/choose-harnesses/#compiled-outputs"
    )


def _deploy_with_hook_summary(
    before_deploy: Callable[[], None], deploy: Callable[[], dict]
) -> dict:
    """Include approval changes from both the scope recheck and deployment."""
    from .local_bundle_hook_retirement import collect_changed_sidecars

    with collect_changed_sidecars() as changed:
        before_deploy()
        result = deploy()
    for folder, sidecar in changed.items():
        integrated = result["hook_paths"]
        state = result["hook_state"]
        if sidecar in integrated or sidecar in state:
            continue
        if folder in integrated:
            integrated.insert(integrated.index(folder) + 1, sidecar)
        else:
            state.append(sidecar)
    return result


def install_local_bundle(  # noqa: PLR0913
    *,
    bundle_info,
    bundle_arg: str,
    target,
    global_: bool,
    force: bool,
    dry_run: bool,
    verbose: bool,
    no_policy: bool,
    alias: str | None,
    logger,
    legacy_skill_paths: bool = False,
    rejected_flags: dict[str, object],
    allow_executables: dict | None = None,
    create_config: bool = True,
    policy_fetch_result=None,
    before_deploy=lambda: None,
) -> None:
    """Deploy a local bundle into project / user scope.

    Validates rejected flags, verifies bundle integrity, resolves install
    targets, deploys files, and persists ``local_deployed_files`` to the
    (project or user) lockfile.  Cleans up tarball extraction on exit.
    """
    from ..bundle.local_bundle import check_target_mismatch
    from ..core.scope import InstallScope, get_manifest_path, get_source_root, manifest_root
    from ..core.target_detection import (
        EffectiveTargetDecision,
        resolve_manifest_target_decision,
    )
    from ..deps.lockfile import LockFile, get_lockfile_path
    from ..install.services import (
        enforce_agent_plugin_deployment_boundary,
        integrate_local_bundle,
    )
    from ..integration.targets import resolve_targets

    refuse_rejected_flags(rejected_flags, bundle_arg)

    # ``verbose`` reaches the InstallLogger at construction; the handler never checks it.
    del verbose

    scope = InstallScope.USER if global_ else InstallScope.PROJECT
    project_root = Path.home() if global_ else Path.cwd()
    source_root = get_source_root(scope)

    logger.start(f"Installing local bundle from {bundle_arg}")

    try:
        enforce_agent_plugin_deployment_boundary(bundle_info=bundle_info)

        # Resolve targets before policy preflight so target restrictions apply to
        # the actual deployment set, auto-detected targets included. The bundle never
        # edits apm.yml; its targets still restrict where files land (--target >
        # apm.yml > apm config > auto-detect).
        explicit = resolve_manifest_target_decision(
            project_root,
            manifest_path=get_manifest_path(scope),
            explicit_target=target or None,
            user_scope=global_,
            auto_detect=False,
            create_config=create_config,
        ).value
        targets = resolve_targets(
            project_root,
            user_scope=global_,
            explicit_target=explicit,
            create_config=create_config,
        )
        from .target_hints import emit_disabled_experimental_target_hint

        requested = [explicit] if isinstance(explicit, str) else list(explicit or [])
        disabled_requested = [
            requested_target
            for requested_target in requested
            if emit_disabled_experimental_target_hint(
                requested_target,
                targets,
                logger,
                create_config=create_config,
            )
        ]

        if not targets:
            if disabled_requested:
                logger.info("No files were installed. Enable the experimental flag and retry.")
                return
            logger.warning(
                "No active targets resolved -- nothing will be deployed. "
                "Pass --target to select one explicitly."
            )
            return

        # Apply --legacy-skill-paths before policy: target names stay canonical, paths change.
        if legacy_skill_paths:
            from ..integration.skill_layout import resolve_skill_layout

            targets = resolve_skill_layout(targets, legacy_skill_paths=True)

        from .bundle_admission import (
            admit_bundle,
            bundle_policy_subjects,
            filter_bundle_services,
            plugin_bundle_integrity,
            refuse_unmanaged_bundle_files,
            warn_all,
            with_path_subject,
        )

        policy_subjects = bundle_policy_subjects(bundle_info)
        verify_integrity = plugin_bundle_integrity(bundle_info, logger, bundle_arg=bundle_arg)
        integrity_verified = False

        def integrity_check(require_hashes: bool) -> None:
            nonlocal integrity_verified
            if not integrity_verified:
                verify_integrity(require_hashes)
                integrity_verified = bundle_info.lockfile is not None

        if bundle_info.lockfile is not None:
            # A bundle with a manifest is verified whatever the policy says: refuse a
            # tampered one before the executables gate offers to approve it (RA-035).
            # admit_bundle reuses this verdict.
            integrity_check(False)
        _refuse_corrupt_bundle_hashes(global_, logger)

        from ..bundle.local_bundle import bundle_declares_mcp

        bundle_mcp_deps: list[MCPDependency] = (
            _parse_legacy_bundle_mcp_servers(
                bundle_info.source_dir,
                bundle_format=bundle_info.format,
                lockfile=bundle_info.lockfile,
            )
            if bundle_declares_mcp(bundle_info) and bundle_info.source_dir is not None
            else []
        )
        bundle_lsp_deps = (
            _parse_bundle_lsp_servers(bundle_info.source_dir)
            if bundle_info.source_dir is not None
            else []
        )
        bundle_approval_key = _bundle_approval_key(bundle_info, allow_executables)
        bundle_record = _stage_bundle_executables(
            bundle_info,
            str(alias or bundle_info.package_id),
            bundle_approval_key,
            (bundle_mcp_deps, bundle_lsp_deps),
            scope_dir=None if dry_run else _bundle_lock_root(global_),
            create_config=create_config,
            policy_subjects=policy_subjects,
            source=bundle_arg,
            state_root=project_root,
            logger=logger,
            user_scope=global_,
        )
        before_deploy = write_ahead(bundle_record, before_deploy, logger, user_scope=global_)
        bundle_mcp_deps, bundle_lsp_deps, approval_notices = filter_bundle_services(
            bundle_mcp_deps,
            bundle_lsp_deps,
            bundle_info=bundle_info,
            allow_executables=allow_executables,
            approval_key=bundle_approval_key,
            user_scope=global_,
        )
        deployment_decision = EffectiveTargetDecision(
            [resolved.name for resolved in targets], "bundle deployment targets"
        )
        bundle_policy = admit_bundle(
            policy_root=manifest_root(source_root, user_scope=global_),
            apm_deps=(),
            mcp_deps=bundle_mcp_deps,
            target_decision=deployment_decision,
            integrity_check=integrity_check,
            no_policy=no_policy,
            logger=logger,
            dry_run=dry_run,
            fetch_result=policy_fetch_result,
            bundled_deps=with_path_subject(policy_subjects, bundle_arg),
        )
        _refuse_plugin_root_bundle_mcp(
            bundle_info,
            bundle_arg,
            bundle_mcp_deps,
            targets,
            manifest_path=get_manifest_path(scope),
            user_scope=global_,
        )
        warn_all(logger, approval_notices)  # only once policy admits the bundle (#7341)
        from .commit_gate import judge_bundle_manifest_scripts

        judge_bundle_manifest_scripts(
            bundle_policy, get_manifest_path(scope), dry_run=dry_run, logger=logger
        )

        # Warn on bundle/install target mismatch.
        warning = check_target_mismatch(
            bundle_targets=bundle_info.pack_targets,
            install_targets=[t.name for t in targets],
        )
        if warning:
            logger.warning(warning)

        if bundle_lsp_deps:
            from apm_cli.install.lsp.integration import require_lsp_capable_target
            from apm_cli.integration.lsp_integrator import LSPIntegrator

            target_names = [resolved.name for resolved in targets]
            require_lsp_capable_target(
                LSPIntegrator.supported_target_runtimes(target_names), bundle=True
            )

        _refuse_bundle_owner_conflicts(bundle_info, bundle_mcp_deps, bundle_lsp_deps, global_)
        deploy = functools.partial(
            integrate_local_bundle,
            bundle_info,
            project_root,
            targets=targets,
            force=force,
            diagnostics=None,
            scope=scope,
            alias=alias,
            allow_executables=allow_executables,
            approval_key=bundle_approval_key,
        )
        refuse_unmanaged_bundle_files(
            bundle_policy,
            deploy,
            user_scope=global_,
            logger=logger,
            dry_run=dry_run,
            service_writes=(bundle_mcp_deps, bundle_lsp_deps, [t.name for t in targets]),
        )
        if dry_run and refused_preview(logger):
            return  # under a block verdict the dry run shows only the refusal (#7426)
        # Only after admission may the scope recheck write (#7229).
        result = _deploy_with_hook_summary(
            before_deploy,
            lambda: deploy_with_selected_roots(
                deploy, targets, project_root, explicit, dry_run, logger, create_config
            ),
        )

        deployed, deployed_hashes = (
            result.get("deployed_files", []),
            result.get("deployed_file_hashes", {}),
        )
        if global_:
            # The user lock resolves bundle claims against $HOME, as audit and
            # --frozen replay read them; absolute claims never resolve there.
            deployed, deployed_hashes = _home_relative_claims(
                deployed, deployed_hashes, project_root
            )
        skipped = result.get("skipped", 0)

        # #1207 D2.b: instructions staged under apm_modules/<slug>/.apm/instructions/ for
        # targets without native instructions are compile input, never claims (#3705).
        staged_instructions = result.get("staged_files", [])
        # #1207 D2.c: Claude bundle MCP goes through MCPIntegrator.install and always
        # reconciles its owner, so a reinstall shipping none retires earlier servers (#3956).
        bundle_mcp_present = (
            bool(bundle_mcp_deps) or bundle_info.format == BundleFormat.CLAUDE_PLUGIN.value
        )

        if dry_run:
            return list_dry_run(
                logger,
                (*deployed, *staged_instructions, *result.get("hook_config_files", [])),
                deploys=len(deployed) + len(staged_instructions),
                home=project_root,
                rendered=deployed_hashes,
                user_reach=global_ and not legacy_skill_paths,
                mcp=(bundle_mcp_deps, targets, global_),
            )

        if bundle_mcp_present and bundle_info.source_dir is not None:
            from apm_cli.install.mcp.write_receipts import journal_mcp_writes

            # The bundle's MCP writes are recorded like any install's (#4801).
            with journal_mcp_writes(project_root, user_scope=global_, logger=logger, bundle=True):
                _wire_legacy_bundle_mcp_servers(
                    bundle_format=bundle_info.format,
                    targets=targets,
                    project_root=project_root,
                    user_scope=global_,
                    verbose=getattr(logger, "verbose", False),
                    logger=logger,
                    deps=bundle_mcp_deps,
                    owner=_bundle_owner_key(bundle_info),
                )
        # A kept user LSP entry fails install only after files and receipts are recorded (#4628).
        lsp_conflict = (
            _wire_bundle_lsp_servers(
                bundle_dir=bundle_info.source_dir,
                targets=targets,
                project_root=project_root,
                user_scope=global_,
                verbose=getattr(logger, "verbose", False),
                logger=logger,
                deps=bundle_lsp_deps,
                owner=_bundle_owner_key(bundle_info),
                force=force,
            )
            if bundle_info.source_dir is not None
            else None
        )

        # Persist into project lockfile -- never edit an existing apm.yml.
        staged_fallbacks = result.get("staged_file_fallback_hashes", {})
        if deployed or staged_instructions or staged_fallbacks:
            from ..deps.lockfile import migrate_lockfile_if_needed

            migrate_lockfile_if_needed(_bundle_lock_root(global_))
            lockfile_path = get_lockfile_path(_bundle_lock_root(global_))
            lockfile = LockFile.read(lockfile_path) or LockFile()
            from ..core.deployment_ledger import DeploymentLedgerCodec, record_bundle_receipts
            from ..integration.cleanup import DeploymentEvidence
            from ..utils.diagnostics import DiagnosticCollector

            # Evidence for migration deletes is bound to the pre-install lock (#3701).
            migration_diagnostics = DiagnosticCollector()
            migration_evidence = DeploymentEvidence.collect(
                project_root,
                user_scope=global_,
                lockfile=lockfile,
                lockfile_root=lockfile_path.parent,
                diagnostics=migration_diagnostics,
                # Not an integrating install: nothing was kept this run.
                kept=(),
            )
            # The bytes just deployed from this bundle are its render (#4360).
            migration_evidence.add_rendered(
                {
                    Path(record) if Path(record).is_absolute() else project_root / record: value
                    for record, value in deployed_hashes.items()
                }
            )
            DeploymentLedgerCodec.record_local_bundle_files(
                lockfile,
                deployed,
                deployed_hashes,
                scope=scope,
                staged=staged_instructions,
                staged_hashes=result.get("staged_file_hashes", {}),
                staged_fallback_hashes=staged_fallbacks,
                targets=_external_claim_targets(deployed, targets),
            )
            # Receipts are a bundle file's only deletion evidence (#4223); a
            # dry run writes nothing, so it reports no written files.
            record_bundle_receipts(
                project_root,
                scope=scope,
                targets=targets,
                written=result.get("written_files", []),
                lockfile=lockfile,
            )

            _kept_legacy = (
                []
                if legacy_skill_paths
                else migrate_bundle_legacy_skills(
                    lockfile,
                    project_root,
                    migration_evidence,
                    migration_diagnostics,
                    logger,
                    user_scope=global_,
                    rendered=deployed_hashes,
                )
            )

            if not global_:
                _bootstrap_project_manifest(logger)
            lockfile.write(lockfile_path)
            note_bundle_recorded()  # a later failure keeps what this lockfile records
            # The lockfile write commits this install; the pending record joins it.
            if bundle_record is not None:
                bundle_record.commit()
            if _kept_legacy:
                _refuse_unproven_legacy(_kept_legacy, logger, user_scope=global_)

        _commit_bundle_record(bundle_record, logger, user_scope=global_)
        msg = f"Installed {len(deployed) + len(staged_instructions)} file(s) from local bundle"
        if skipped:
            msg += f" ({skipped} skipped)"
        log_bundle_deployed(logger, msg, deployed, targets, result)
        report_skill_read_overlap(logger, deployed, (t.name for t in targets), root=project_root)
        # Policy warnings this entry collected render as the pipeline's do (#4957).
        logger.render_summary()
        from apm_cli.install.mcp.write_receipts import announce_kept_mcp_writes

        lock_path = get_lockfile_path(_bundle_lock_root(global_))
        announce_kept_mcp_writes(
            lock_path, project_root=project_root, user_scope=global_, exclude=None, logger=logger
        )
        if lsp_conflict is not None:
            raise lsp_conflict

        # Issue #1207 D2.b: post-install compile hint for staged instructions.
        if staged_instructions and not dry_run:
            _warn_staged_instructions(logger, staged_instructions, targets, project_root, global_)

        # Issue #1207 D2.c: route bundle ``mcp.json`` / ``.mcp.json`` (Anthropic plugin
        # format) through the MCP integrator, so each resolved target's native MCP config
        # gets the servers in its own format and location. ``MCPIntegrator.install`` does
        # the per-target dispatch (the same path as ``apm.yml mcp_dependencies``).
    finally:
        # Tarball cleanup (caller-owned per LocalBundleInfo contract).
        if bundle_info.temp_dir is not None and bundle_info.temp_dir.exists():
            shutil.rmtree(bundle_info.temp_dir, ignore_errors=True)


def _commit_bundle_record(bundle_record, logger, *, user_scope: bool) -> None:
    """Commit the bundle's record, if any; say once when its source could not be kept."""
    if bundle_record is None:
        return
    bundle_record.commit()
    if not bundle_record.source_kept:
        from .local_bundle_pending import unkept_source_warning

        logger.warning(unkept_source_warning(bundle_record.slug, user_scope=user_scope))


def _refuse_plugin_root_bundle_mcp(
    bundle_info,
    bundle_arg: str,
    mcp_deps,
    targets,
    *,
    manifest_path: Path,
    user_scope: bool,
) -> None:
    """Refuse a packed plugin-root MCP server this route cannot install (#6823).

    The bundle route writes MCP entries loose with no plugin root bound, so a
    ``${CLAUDE_PLUGIN_ROOT}`` server would be reported configured yet never
    start. Refuse before any deployment write and name the declared-path
    route, which binds the root, instead. Servers trust or policy already
    withheld, and servers no resolved target receives, do not refuse.
    """
    import re
    import shlex

    from apm_cli.deps.plugin_root_render import contains_plugin_root
    from apm_cli.utils.diagnostics import printable_ascii_text

    from .errors import DirectDependencyError

    target_names = {target.name for target in targets}
    blocked = [
        dep
        for dep in mcp_deps
        if contains_plugin_root(dep.to_dict())
        and (not dep.targets or target_names.intersection(dep.targets))
    ]
    if not blocked:
        return

    if bundle_info.is_archive:
        root_name = bundle_info.source_dir.name
        declared = str(Path.cwd() / root_name) if user_scope else f"./{root_name}"
        shown_arg = shlex.quote(printable_ascii_text(bundle_arg))
        extract = (
            f"python3 -m zipfile -e {shown_arg} ."
            if bundle_arg.lower().endswith(".zip")
            else f"tar -xzf {shown_arg}"
        )
        steps = f"extract the bundle in this folder with '{extract}', then "
    else:
        declared = bundle_source(bundle_arg) if user_scope else bundle_arg
        steps = ""
    shown_declared = printable_ascii_text(declared)
    yaml_path = (
        shown_declared
        if re.fullmatch(r"[A-Za-z0-9_./-]+", shown_declared)
        else json.dumps(shown_declared)
    )
    manifest = "apm.yml" if not user_scope else printable_ascii_text(str(manifest_path))
    steps += f"add '- path: {yaml_path}' under dependencies.apm in {manifest}"
    servers = ", ".join(f"'{printable_ascii_text(dep.name)}'" for dep in blocked)
    remedy = PACKED_BUNDLE_PLUGIN_ROOT_MCP.bind(steps=steps, servers=servers)
    raise DirectDependencyError(
        f"Cannot install MCP server {servers} from this packed Claude bundle: "
        "it runs from ${CLAUDE_PLUGIN_ROOT}, which the bundle install route "
        "cannot resolve, so the server would not start. "
        f"Nothing was installed. {remedy.sentence()}"
    )


def _refuse_bundle_owner_conflicts(bundle_info, mcp_deps, lsp_deps, user_scope: bool) -> None:
    """Refuse server names another owner holds before the bundle writes anything (#7232)."""
    if bundle_info.source_dir is None or not (mcp_deps or lsp_deps):
        return
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path
    from apm_cli.install.lsp.integration import refuse_bundle_lsp_owner_conflicts
    from apm_cli.install.mcp.ownership import refuse_mcp_owner_conflicts
    from apm_cli.integration.mcp_config_view import bundle_mcp_owner_token
    from apm_cli.integration.mcp_integrator import MCPIntegrator

    lockfile = LockFile.read(get_lockfile_path(_bundle_lock_root(user_scope))) or LockFile()
    owner = _bundle_owner_key(bundle_info)
    names = MCPIntegrator.get_server_names(list(mcp_deps))
    refuse_mcp_owner_conflicts(lockfile, names, bundle_mcp_owner_token(owner))
    refuse_bundle_lsp_owner_conflicts(lockfile, lsp_deps, owner)


def _refuse_corrupt_bundle_hashes(global_: bool, logger) -> None:
    """A malformed recorded bundle hash refuses first (R140); v0.39.2 failed later."""
    from ..core.deployment_ledger import DeploymentLedgerCodec
    from ..core.deployment_state import MalformedBundleHashError
    from ..deps.lockfile import LockFile, get_lockfile_path
    from .errors import InstallFailureAlreadyRendered

    lock_path = get_lockfile_path(_bundle_lock_root(global_))
    try:
        lockfile = LockFile.read(lock_path)
        if lockfile is not None:
            DeploymentLedgerCodec.local_bundle_paths(lockfile)
    except MalformedBundleHashError as exc:
        logger.error(exc.at(lock_path))
        raise InstallFailureAlreadyRendered("corrupt local bundle hash") from None


def _refuse_unproven_legacy(kept: list[str], logger, *, user_scope: bool) -> None:
    """Fail on legacy skill files no evidence proves APM deployed (#4360): the lockfile
    keeps their rows and the files stay on disk for the user."""
    from ..integration.base_integrator import kept_edit_message
    from .errors import InstallFailureAlreadyRendered

    for path in kept:
        logger.error(kept_edit_message(path, user_scope=user_scope, proven_edit=False))
    raise InstallFailureAlreadyRendered(f"{len(kept)} legacy skill file(s) kept")


def _parse_legacy_bundle_mcp_servers(
    bundle_dir: Path,
    *,
    bundle_format: str,
    lockfile: dict[str, Any] | None = None,
) -> list[MCPDependency]:
    """Parse legacy bundle MCP metadata into self-defined dependencies.

    Returns an empty list when the file is missing, malformed, or has no
    ``mcpServers`` map.  Per-server parsing errors are logged at debug
    level and the offending entry is dropped so a single bad entry does
    not block the rest of the bundle's MCP wiring.
    """
    _require_legacy_bundle_mcp_format(bundle_format)
    from urllib.parse import urlparse

    from apm_cli.bundle.local_bundle import packed_mcp_targets
    from apm_cli.models.dependency.mcp import MCPDependency

    # Case-insensitive lookup, like the rest of bundle metadata filtering (HFS+/NTFS folding).
    mcp_path: Path | None = None
    for entry in bundle_dir.iterdir() if bundle_dir.is_dir() else []:
        if (
            entry.is_file()
            and not entry.is_symlink()
            and entry.name.lower() in {"mcp.json", ".mcp.json"}
        ):
            mcp_path = entry
            break
    if mcp_path is None:
        return []

    try:
        data = json.loads(mcp_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        # json.JSONDecodeError is a ValueError; the wider set also fails closed on deeply
        # nested JSON (RecursionError) or an oversized-integer literal (ValueError).
        return []
    if not isinstance(data, dict):
        return []
    servers = data.get("mcpServers")
    if not isinstance(servers, dict):
        return []

    limits = packed_mcp_targets(lockfile)  # the author's targets: limits (#7332)
    out: list[MCPDependency] = []
    for name, cfg in servers.items():
        if not isinstance(name, str) or not isinstance(cfg, dict):
            continue
        spec = {**cfg, **limits.get(name, {})}
        transport = str(spec.get("type") or spec.get("transport") or "").strip().lower()
        if transport in {"http", "sse", "streamable-http"}:
            url = spec.get("url")
            if not isinstance(url, str) or not url:
                continue
            parsed = urlparse(url)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                continue
            if parsed.username or parsed.password or parsed.fragment:
                continue
        spec["name"] = name
        spec["registry"] = False
        try:
            out.append(MCPDependency.from_dict(spec))
        except (ValueError, TypeError):
            continue
    return out


def effective_bundle_allow_map(
    project_root: Path,
    *,
    user_scope: bool,
    no_policy: bool,
    logger: Any,
    migrate_user_legacy: bool = True,
    dry_run: bool = False,
    policy_fetch_result=None,
) -> dict[str, dict[str, bool]]:
    """Resolve local-bundle trust through the canonical trust owner.

    Org policy resolves from *project_root* as for a package install; the
    bundle policy preflight reports its outcome, so this read does not repeat
    it. *policy_fetch_result* is the install's one policy discovery, which the
    preflight reuses. The grants are read from the scope's manifest (``$APM_HOME/apm.yml``
    under ``-g``), never from the working directory's ``apm.yml`` at user
    scope.
    """
    from ..core.scope import manifest_root, scope_manifest_path
    from ..policy.outcome_routing import resolve_trust_policy
    from ..security.executables import (
        exec_trust_context_for_project,
        materialize_exec_map,
    )

    policy = resolve_trust_policy(
        manifest_root(project_root, user_scope=user_scope),
        consult_policy=not no_policy,
        announce=False,
        raise_blocking_errors=not dry_run,
        fetch_result=policy_fetch_result,
    )
    grants_manifest = scope_manifest_path(project_root, user_scope=user_scope)
    return materialize_exec_map(
        exec_trust_context_for_project(
            grants_manifest,
            policy=policy,
            logger=logger,
            migrate_user_legacy=migrate_user_legacy,
        )
    )


def bundle_type_denied(allow_executables: Any, approval_key: str, exec_type: str) -> bool:
    """Whether a deny of this exact bundle, not a missing approval, withholds *exec_type*."""
    from ..security.trust import package_denies_type

    context = getattr(allow_executables, "trust_context", None)
    return package_denies_type(context, (approval_key,), exec_type)


def bundle_denied_hint(
    approval_key: str, exec_type: str, *, user_scope: bool, allow_executables: Any = None
) -> str:
    """Name the deny and the user's own command that lifts it (RA-041).

    The one wording for a denied local bundle's hooks, MCP and LSP: a deny is
    never reported as a pending approval. The command lifts it in the store that
    holds it (``--user`` for a personal deny), as explain prints it.
    """
    from ..core.remediation import LOCAL_BUNDLE_EXECUTABLES_DENIED
    from ..security.executables import LAYER_PROJECT_DENY, LAYER_USER_DENY
    from ..security.executables_support import ORG_DENY_REMEDY, deny_decision, lift_deny_command

    install = "apm install -g <bundle-path>" if user_scope else "apm install <bundle-path>"
    ctx = getattr(allow_executables, "trust_context", None)
    decision = deny_decision(ctx, approval_key, exec_type) if ctx is not None else None
    layer = decision.deciding_layer if decision is not None else LAYER_PROJECT_DENY
    if layer not in (LAYER_USER_DENY, LAYER_PROJECT_DENY):  # an org rule: no approve lifts it
        return f"{exec_type} is denied for this exact bundle ({approval_key}) by org policy; {ORG_DENY_REMEDY}."
    command = lift_deny_command(layer, approval_key, user_scope=user_scope)
    remedy = LOCAL_BUNDLE_EXECUTABLES_DENIED.bind(
        key=approval_key, exec_type=exec_type, install=install
    ).with_command(command)
    return (
        f"{exec_type} is denied for this exact bundle ({approval_key}). "
        f"To {remedy.fixes_promise}, run:\n    {remedy.command}\nthen {remedy.then}."
    )


def _bundle_approval_key(bundle_info, allow_executables) -> str | None:
    """The exact-content approval key, or None when the gate admits everything."""
    from ..security.executables import exec_map_authorizes_all, local_bundle_approval_key

    if exec_map_authorizes_all(allow_executables):
        return None
    return local_bundle_approval_key(
        bundle_info.package_id,
        str(bundle_info.plugin_json.get("version") or ""),
        bundle_info.source_dir,
        bundle_info.lockfile,
    )


def _stage_bundle_executables(
    bundle_info,
    slug: str,
    approval_key: str | None,
    service_deps: tuple[list, list],
    *,
    scope_dir: Path | None,
    create_config: bool,
    policy_subjects: LocalBundleSubjects,
    source: str,
    state_root: Path,
    logger,
    user_scope: bool,
) -> BundleRecordStage | None:
    """Stage this install's exact-content key and executable types; not on dry runs.

    ``apm approve --pending`` lists the types trust still parks (#4221);
    ``apm approve <key>`` grants only a key an install recorded (#4437).
    The record is written only when the install commits (#4492).
    """
    from .local_bundle_paths import declared_bundle_exec_types
    from .local_bundle_pending import BundleRecordStage, BundleSource

    if scope_dir is None:
        return None
    declared = declared_bundle_exec_types(bundle_info, *service_deps, create_config=create_config)
    stage = BundleRecordStage(
        scope_dir,
        slug,
        approval_key,
        tuple(declared) if approval_key else (),
        policy_subjects if approval_key else None,
        BundleSource.of(source) if declared else None,
        state_root,
    )
    stage.refuse_replaced_source(logger, user_scope=user_scope)
    return stage


def bundle_source(bundle_arg: str) -> str:
    """The resolved path a bundle argument names: install records it, deny and
    uninstall match it (the one owner; see ``BundleSource.of``)."""
    import os

    return os.path.realpath(os.path.expanduser(bundle_arg))


def _bundle_owner_key(bundle_info) -> str:
    """Return the version-independent service owner for a legacy local bundle."""
    return bundle_info.package_id


def _require_legacy_bundle_mcp_format(bundle_format: str) -> None:
    """Reject native Agent Plugins before any legacy MCP interpretation."""
    if bundle_format == BundleFormat.AGENT_PLUGIN.value:
        from apm_cli.agent_plugins.errors import AgentPluginLegacyBoundaryError

        raise AgentPluginLegacyBoundaryError(
            "Native Agent Plugin MCP must not enter legacy MCP integration"
        )
    if bundle_format != BundleFormat.CLAUDE_PLUGIN.value:
        raise ValueError("Legacy MCP helpers require a Claude plugin bundle format")


def _external_claim_targets(deployed: list[str], targets: Any) -> dict[str, str]:
    """Name the target whose absolute static root holds each absolute claim.

    A claim under an external root (``$CODEX_HOME`` outside ``$HOME``) stays
    absolute and its path prefix names no target; without this its ledger
    row is unattributed and audit cannot resolve it (#3714).
    """
    from ..utils.path_security import PathTraversalError, ensure_path_within

    attributed: dict[str, str] = {}
    for claim in deployed:
        if not Path(claim).is_absolute():
            continue
        for target in targets:
            root = target.managed_deploy_root
            if root is None or target.resolved_deploy_root is not None:
                continue
            try:
                ensure_path_within(Path(claim), root)
            except PathTraversalError:
                continue
            attributed[claim] = target.name
            break
    return attributed


def _bootstrap_project_manifest(logger) -> None:
    """Create the bootstrap apm.yml a bundle install needs to be auditable (RA-017).

    A project lockfile without apm.yml fails ``apm audit --ci``
    (manifest-missing), so a bundle installed into a directory with no
    manifest gets the same minimal one ``apm install <pkg>`` creates. An
    existing apm.yml is never edited.
    """
    from ..constants import APM_YML_FILENAME
    from ..core.project_name import resolve_bootstrap_project_name
    from ..core.scope import InstallScope, get_manifest_path
    from ..models.manifest_bootstrap import bootstrap_config, write_minimal_manifest

    manifest_path = get_manifest_path(InstallScope.PROJECT)
    if manifest_path.exists():
        return
    project_name = resolve_bootstrap_project_name(manifest_path.parent.name)
    write_minimal_manifest(bootstrap_config(project_name), target_path=manifest_path)
    logger.success(f"Created {APM_YML_FILENAME}")


def _bundle_lock_root(user_scope: bool) -> Path:
    """The scope's lockfile directory, apart from where files deploy.

    At user scope files deploy under ``$HOME`` but the lock lives in
    ``$APM_HOME`` with the user manifest, where ``install -g --frozen`` and
    audit read it.
    """
    from ..core.scope import InstallScope, get_apm_dir

    return get_apm_dir(InstallScope.USER if user_scope else InstallScope.PROJECT)


def _wire_legacy_bundle_mcp_servers(
    *,
    bundle_format: str,
    targets,
    project_root: Path,
    user_scope: bool,
    verbose: bool,
    logger,
    deps: list[MCPDependency],
    owner: str | None = None,
) -> int:
    """Wire bundle MCP servers (warning on pack sentinels); return the count configured."""
    _require_legacy_bundle_mcp_format(bundle_format)
    if not deps and owner is None:
        return 0

    target_names = [t.name for t in targets]
    from apm_cli.install.mcp.write_receipts import journaled_mcp_names
    from apm_cli.install.transaction_journal import after_bundle_outcome
    from apm_cli.models.dependency.mcp import warn_pack_redacted

    try:
        if owner is None:
            from apm_cli.integration.mcp_integrator import MCPIntegrator

            count = MCPIntegrator.install(
                deps,
                verbose=verbose,
                apm_config={"targets": target_names, "scripts": {}},
                project_root=project_root,
                user_scope=user_scope,
                explicit_target=target_names,
                logger=logger,
                fail_on_write_error=True,
            )
        else:
            from apm_cli.deps.lockfile import get_lockfile_path
            from apm_cli.install.mcp.integration import run_owned_mcp_integration

            count = run_owned_mcp_integration(
                dependencies=deps,
                owner=owner,
                lock_path=get_lockfile_path(_bundle_lock_root(user_scope)),
                target_runtimes=target_names,
                verbose=verbose,
                project_root=project_root,
                user_scope=user_scope,
                logger=logger,
            )
    finally:
        # Only servers this run wrote: never a skipped or unchanged one (#7335), and
        # also when a later write failed after earlier ones landed (#7356). Its wording
        # follows the journal's decision: kept, or put back so a rerun deploys (#7294).
        names = journaled_mcp_names()
        written = [d for d in deps if d.name in names]
        after_bundle_outcome(lambda kept: warn_pack_redacted(written, logger, failed=not kept))

    if count:
        joined = ", ".join(target_names)
        logger.success(f"Wired {count} MCP server(s) from bundle .mcp.json (target(s): {joined})")
    elif deps:  # none applied (all gated out or already configured): a paper trail
        joined = ", ".join(target_names)
        logger.info(
            f"Bundle .mcp.json declared {len(deps)} server(s); "
            f"no new MCP config changes for target(s): {joined}"
        )
    return count


def _parse_bundle_lsp_servers(
    bundle_dir: Path,
):
    """Parse ``<bundle>/lsp.json`` or ``<bundle>/com.microsoft.apm/lsp.json`` into LSP deps."""
    lsp_path: Path | None = None
    for entry in bundle_dir.iterdir() if bundle_dir.is_dir() else []:
        if (
            entry.is_file()
            and not entry.is_symlink()
            and entry.name.lower() in {"lsp.json", ".lsp.json"}
        ):
            lsp_path = entry
            break
        if entry.is_dir() and not entry.is_symlink() and entry.name == COM_MICROSOFT_APM_NAMESPACE:
            candidate = entry / "lsp.json"
            if candidate.is_file() and not candidate.is_symlink():
                lsp_path = candidate
                break
    if lsp_path is None:
        return []

    try:
        data = json.loads(lsp_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return []
    if not isinstance(data, dict):
        return []
    servers = data.get("lspServers")
    if not isinstance(servers, dict):
        servers = data
    if not isinstance(servers, dict):
        return []

    from apm_cli.deps.plugin_parser import lsp_servers_to_apm_deps
    from apm_cli.models.dependency.lsp import LSPDependency

    return [
        LSPDependency.from_dict(spec)
        for spec in lsp_servers_to_apm_deps(servers, lsp_path, warn_on_invalid=False)
    ]


def _wire_bundle_lsp_servers(
    *,
    bundle_dir: Path,
    targets,
    project_root: Path,
    user_scope: bool,
    verbose: bool,
    logger,
    deps,
    owner: str,
    force: bool = False,
):
    """Wire bundle LSP servers through the canonical owned lifecycle; return the
    ``LSPUserEntryConflictError`` the caller raises once the bundle's other writes are
    recorded, or ``None``."""
    from apm_cli.deps.lockfile import get_lockfile_path
    from apm_cli.install.errors import LSPUserEntryConflictError
    from apm_cli.install.lsp.integration import run_owned_lsp_integration
    from apm_cli.integration.lsp_integrator import LSPIntegrator

    target_names = [t.name for t in targets]
    lsp_target_names = LSPIntegrator.supported_target_runtimes(target_names)
    try:
        count = run_owned_lsp_integration(
            dependencies=deps,
            owner=owner,
            lock_path=get_lockfile_path(_bundle_lock_root(user_scope)),
            project_root=project_root,
            user_scope=user_scope,
            logger=logger,
            target_runtimes=lsp_target_names,
            fail_on_write_error=True,
            force=force,
        )
    except LSPUserEntryConflictError as exc:
        return exc

    if count:
        logger.success(
            f"Wired {count} LSP server(s) from bundle lsp.json (target(s): {', '.join(lsp_target_names)})"
        )
    elif deps:
        logger.info(
            f"Bundle lsp.json declared {len(deps)} server(s); no new LSP config changes for target(s): {', '.join(lsp_target_names)}"
        )
    return None
