"""APM install command and dependency installation engine."""

import builtins
import contextlib
import os
import sys
import time
from pathlib import Path
from typing import Any

import click

from apm_cli.agent_plugins.errors import (
    AgentPluginError,
    enforce_agent_plugin_deployment_boundary,
)
from apm_cli.core.remediation import (
    BUNDLE_REPACK_PLUGIN,
    FROZEN_UPDATE_CONFLICT,
    LEGACY_BUNDLE_UNPACK,
    PROJECT_MANIFEST_BOOTSTRAP,
    PROJECT_MANIFEST_MISSING,
    REGISTRY_PACKAGE_INSTALL,
    USER_MANIFEST_MISSING,
    either_sentence,
)

# Re-export the pre-deploy security scan so that bare-name call sites inside
# this module and ``tests/unit/test_install_scanning.py``'s direct import
# (``from apm_cli.commands.install import _pre_deploy_security_scan``) keep
# working without modification.
from apm_cli.core.scope import InstallScope as _InstallScope
from apm_cli.core.scope import get_apm_dir as _get_apm_dir
from apm_cli.core.scope import manifest_file
from apm_cli.core.scope import manifest_root as _scope_manifest_root
from apm_cli.deps.lockfile_generator import (
    LockfileGeneratorError,
    check_current_cli,
    refusal_exit,
)
from apm_cli.deps.lockfile_write_authority import LockfileWriter, lockfile_writer
from apm_cli.deps.registry.feature_gate import UserRegistryConfigDisabledError
from apm_cli.install.argv import (
    _get_invocation_argv,
    _split_argv_at_double_dash,
)
from apm_cli.install.artifactory_resolver import _resolve_artifactory_boundary
from apm_cli.install.command_context import InstallContext
from apm_cli.install.dry_run_plan import ProspectiveInstallPlan
from apm_cli.install.errors import (
    AuthenticationError,
    DirectDependencyError,
    FrozenInstallError,
    InstallFailureAlreadyRendered,
    install_failure_message,
    log_authentication_error,
    log_frozen_install_error,
    reject_manifest_before_write,
    render_apm_dependency_failure,
)
from apm_cli.install.finalization import (
    close_install_contexts,
    owes_elapsed_line,
    restore_apm_verbose,
)
from apm_cli.install.gitlab_resolver import _try_resolve_gitlab_direct_shorthand
from apm_cli.install.helpers.gitattributes import keeps_generated_marking
from apm_cli.install.helpers.ref_reuse import is_git_semver_resolution_eligible
from apm_cli.install.helpers.security_scan import _pre_deploy_security_scan  # noqa: F401
from apm_cli.install.insecure_policy import (
    InsecureDependencyPolicyError,
    _allow_insecure_host_callback,
    _check_insecure_dependencies,
    _collect_insecure_dependency_infos,  # noqa: F401 -- re-exported; test_architecture_invariants checks importability
    _format_insecure_dependency_requirements,
    _format_insecure_dependency_warning,  # noqa: F401 -- re-exported; test_architecture_invariants checks importability
    _get_insecure_dependency_url,
    _guard_transitive_insecure_dependencies,  # noqa: F401 -- re-exported; test_architecture_invariants checks importability
    _InsecureDependencyInfo,  # noqa: F401 -- re-exported; test_architecture_invariants checks importability
)
from apm_cli.install.locking import serialized_lifecycle_unless_fresh_preview
from apm_cli.install.lsp.integration import LspPreflight
from apm_cli.install.manifest_helpers import (
    _build_prospective_package,
    _load_manifest_for_add,
    _merge_packages_into_yml,
    _prepare_dry_run_manifest_path,
    _prepare_user_scope_for_install,
    bootstrap_install_manifest,
    preflight_bootstrap_targets,
)
from apm_cli.install.manifest_journal import retry_options

# Re-export MCP add/build helpers under their underscore-prefixed legacy
# names. Aliases live in mcp/writer.py and mcp/entry.py respectively.
from apm_cli.install.mcp.entry import _build_mcp_entry  # noqa: F401
from apm_cli.install.mcp.writer import _add_mcp_to_apm_yml  # noqa: F401
from apm_cli.install.outcome import frozen_verified_line
from apm_cli.install.package_resolution import (
    apply_cli_skill_pin,
    borrow_cross_section_declarations,
    cli_skill_subset,
    dependency_reference_to_yaml_entry,
    dependency_sections,
    persist_dependency_list_if_changed,
    propagate_existing_registry_source,
    resolve_parsed_dependency_reference,
    settle_cross_section_declarations,
    try_update_existing_dependency_entry,
    user_scope_rejection_reason,
)
from apm_cli.install.package_selection import (
    existing_dependency_identities as _check_package_conflicts,
)
from apm_cli.install.package_selection import only_packages_from_validation

# Re-export local-content leaf helpers so that callers inside this module
# (e.g. _install_apm_dependencies) and any future test patches against
# "apm_cli.commands.install._copy_local_package" keep working.
from apm_cli.install.phases.local_content import (
    _copy_local_package,  # noqa: F401 -- re-exported; test_architecture_invariants checks importability
    _has_local_apm_content,  # noqa: F401 -- re-exported; test_architecture_invariants checks importability
    _project_has_root_primitives,
)

# Re-export lockfile hash helper so existing call sites and the regression
# test pinned in #762 (test_hash_deployed_is_module_level_and_works) keep
# working via "apm_cli.commands.install._hash_deployed".
from apm_cli.install.phases.lockfile import compute_deployed_hashes as _hash_deployed  # noqa: F401
from apm_cli.install.pipeline_entry import install_pipeline_options, pipeline_preview
from apm_cli.install.reference_support import _reject, _scoped_lockfile
from apm_cli.install.repository_access import probe_failure_reason
from apm_cli.install.scope_guards import refuse_project_install_in_apm_home

# Re-export DI-seam helpers from the install services module so that test
# patches against ``apm_cli.commands.install._integrate_*`` keep working.
from apm_cli.install.services import (
    _integrate_local_content,  # noqa: F401 -- re-exported; test_architecture_invariants checks importability
    _integrate_package_primitives,  # noqa: F401 -- re-exported; tests import/patch from apm_cli.commands.install
)
from apm_cli.install.summary import render_post_install_summary as _post_install_summary
from apm_cli.install.transaction import (
    InstallTransaction,
    journaled_local_bundle,
)

# Re-export validation leaf helpers so that existing test patches like
# @patch("apm_cli.commands.install._validate_package_exists") keep working.
# _validate_and_add_packages_to_apm_yml stays co-located (module lookup keeps @patch working).
from apm_cli.install.validation import (
    _generic_host_ambiguous_subpath_hint as _ambiguous_subpath_hint,
)
from apm_cli.install.validation import (
    _local_path_failure_reason,
    _local_path_no_markers_hint,  # noqa: F401 -- re-exported; test_architecture_invariants checks importability
    _validate_package_exists,
)
from apm_cli.install.verdict_attest import attest_clean_install
from apm_cli.marketplace.errors import MarketplaceFreshnessError
from apm_cli.marketplace.version_pins import staged_ref_pin_keys, withdraw_ref_pins
from apm_cli.models.dependency.replacement import project_manifest_dependencies
from apm_cli.models.results import InstallDisposition, InstallResult
from apm_cli.policy.install_preflight import identity_policy_refuses, identity_policy_scope
from apm_cli.policy.outcome_routing import discover_trust_policy
from apm_cli.utils.diagnostics import DiagnosticCollector  # noqa: F401
from apm_cli.utils.github_host import refuse_unusable_github_host

from ..constants import (
    APM_YML_FILENAME,
    InstallMode,
)
from ..core.auth import AuthResolver
from ..core.command_logger import InstallLogger, _ValidationOutcome
from ..core.project_name import (
    resolve_bootstrap_project_name as _resolve_bootstrap_project_name,
)
from ..core.target_catalog import target_all_exclusion_help, target_help_fragment
from ..core.target_detection import (
    TargetParamType,
    install_runtime_option,
    merge_repeated_target_option,
)
from ..install.mcp.args import parse_env_pairs as _parse_mcp_env_pairs
from ..install.mcp.args import parse_header_pairs as _parse_mcp_header_pairs

# MCP --mcp helpers (module-level re-exports for test patches); must stay at
# import time per comments in the original mid-file block.
from ..install.mcp.command import mcp_retry_args
from ..install.mcp.command import refuse_mcp_entry_manifest as _refuse_mcp_entry_manifest
from ..install.mcp.command import run_mcp_install as _run_mcp_install
from ..install.mcp.command import (
    run_mcp_policy_preflight as _run_mcp_policy_preflight,
)
from ..install.mcp.registry import resolve_registry_url as _resolve_registry_url
from ..install.mcp.registry import validate_mcp_dry_run_entry as _validate_mcp_dry_run_entry
from ..marketplace.reconcile import reconcile_user_marketplaces_or_exit
from ..utils.console import (  # noqa: F401 -- _rich_success re-exported; tests patch commands.install._rich_success
    _rich_echo,
    _rich_error,
    _rich_info,
    _rich_success,
)
from ._helpers import (
    explicit_policy_option,
    mcp_options,
    transport_options,
    trust_transitive_mcp_option,
)

# CRITICAL: Shadow Python builtins that share names with Click commands
set = builtins.set
list = builtins.list
dict = builtins.dict

# APM Dependencies (conditional import for graceful degradation)
APM_DEPS_AVAILABLE = False
_APM_IMPORT_ERROR = None
try:
    from ..deps.lockfile import (
        LockFile,
        LockfileSymlinkError,
        get_lockfile_path,
        migrate_lockfile_if_needed,
    )
    from ..install.scoped_resolver import _ScopedInstallDependencyResolver
    from ..integration.mcp_integrator import (
        MCPIntegrator,  # noqa: F401 -- re-exported; tests patch commands.install.MCPIntegrator
    )
    from ..models.apm_package import APMPackage, DependencyReference

    APM_DEPS_AVAILABLE = True
except ImportError as e:
    _APM_IMPORT_ERROR = str(e)
    _ScopedInstallDependencyResolver = None  # type: ignore[misc,assignment]


def _git_package_accessible(package, *, dep_ref, **probe):
    """Whether Git serves *dep_ref*; a semver range is left to tag resolution."""
    return is_git_semver_resolution_eligible(dep_ref) or _validate_package_exists(
        package, dep_ref=dep_ref, **probe
    )


def _resolve_package_references(
    packages,
    current_deps,
    existing_identities,
    *,
    auth_resolver=None,
    logger=None,
    scope=None,
    allow_insecure=False,
    skill_subset=None,
    skill_subset_from_cli=False,
    default_registry=None,
    dry_run=False,
    updated_packages_out=None,
    protocol_pref=None,
    allow_protocol_fallback: bool | None = None,
    existing_lockfile=None,
):
    """Validate, canonicalize, and resolve package references.

    Handles marketplace refs, canonical parsing, insecure-URL guards,
    local-at-user-scope rejection, and accessibility checks.

    *existing_identities* is mutated (new identities are added to prevent
    duplicates within the same batch).

    Returns the validation outcomes, manifest entries, and change state.
    """
    from ..install.registry_wiring import should_skip_github_probe_for_dep, validate_registry_ref

    valid_outcomes = []  # (canonical, already_present) tuples
    invalid_outcomes = []  # (package, reason) tuples
    # Marketplace ref pins each requested package staged while it resolved.
    pins_by_package: dict[str, frozenset] = {}
    _marketplace_provenance = {}  # unique key -> {discovered_via, marketplace_plugin_name}
    _apm_yml_entries = {}  # canonical -> apm.yml entry (str or dict for HTTP deps)
    validated_packages = []
    dependencies_changed = False
    manifest_identities = builtins.set(existing_identities)

    if logger:
        logger.validation_start(len(packages))

    for package in packages:
        requested_entries = {}
        # --- Marketplace pre-parse intercept ---
        # If input has no slash and is not a local path, check if it is a
        # marketplace ref (NAME@MARKETPLACE).  If so, resolve it to a
        # canonical owner/repo[#ref] string before entering the standard
        # parse path.  Anything that doesn't match is rejected as an
        # invalid format.
        marketplace_provenance = None
        marketplace_dep_ref = None
        if "/" not in package and not DependencyReference.is_local_path(package):
            try:
                from ..marketplace.catalog_origin import require_locked_catalog_origin
                from ..marketplace.dependency_confusion import admit_marketplace_resolution
                from ..marketplace.resolver import (
                    parse_marketplace_ref,
                    resolve_marketplace_plugin,
                )

                mkt_ref = parse_marketplace_ref(package)
            except ImportError:
                mkt_ref = None

            if mkt_ref is not None:
                plugin_name, marketplace_name, version_spec = mkt_ref
                try:
                    warning_handler = None
                    if logger:

                        def warning_handler(msg):
                            return logger.warning(msg)

                        logger.verbose_detail(
                            f"    Resolving {plugin_name}@{marketplace_name} via marketplace..."
                        )
                    # #3959: a rebound alias fails closed before any catalog I/O.
                    if existing_lockfile is None:
                        existing_lockfile = _scoped_lockfile(scope)
                    require_locked_catalog_origin(
                        marketplace_name,
                        plugin_name,
                        existing_lockfile,
                        user_scope=scope == _InstallScope.USER,
                    )
                    pins_before = staged_ref_pin_keys()
                    resolution = resolve_marketplace_plugin(
                        plugin_name,
                        marketplace_name,
                        version_spec=version_spec,
                        auth_resolver=auth_resolver,
                        warning_handler=warning_handler,
                    )
                    canonical_str, _resolved_plugin = resolution
                    pins_by_package[canonical_str] = staged_ref_pin_keys() - pins_before
                    if logger:
                        logger.verbose_detail(f"    Resolved to: {canonical_str}")
                    # #1326: refuse before any outbound validation probe.
                    admit_marketplace_resolution(resolution)
                    marketplace_provenance = resolution.provenance(marketplace_name, plugin_name)
                    package = canonical_str
                    marketplace_dep_ref = getattr(resolution, "dependency_reference", None)
                except MarketplaceFreshnessError:
                    # An explicit refresh that cannot be verified fails the
                    # whole command; it never installs the rest (#3279).
                    raise
                except Exception as mkt_err:
                    reason = str(mkt_err)
                    _reject(invalid_outcomes, logger, package, reason)
                    continue
            else:
                # No slash, not a local path, and not a marketplace ref
                reason = "invalid format -- use 'owner/repo' or 'plugin-name@marketplace'"
                _reject(invalid_outcomes, logger, package, reason)
                continue

        # Canonicalize input
        try:
            dep_ref, direct_virtual_resolved = resolve_parsed_dependency_reference(
                package,
                marketplace_dep_ref,
                dependency_reference_cls=DependencyReference,
                try_resolve_gitlab_direct_shorthand=_try_resolve_gitlab_direct_shorthand,
                resolve_artifactory_boundary=_resolve_artifactory_boundary,
                auth_resolver=auth_resolver,
                verbose=bool(logger and logger.verbose),
                logger=logger,
                allow_insecure=allow_insecure,
            )
            from apm_cli.install import skill_pin_identity as declared_pins

            canonical = dep_ref.to_canonical()
            identity = dep_ref.get_identity()
            explicit_source = marketplace_dep_ref is not None or direct_virtual_resolved
            # A catalog names its own source, structured or not: never the default registry.
            catalog_source = explicit_source or marketplace_provenance is not None
            if not catalog_source:
                identity = declared_pins.skill_pin_identity(
                    dep_ref,
                    current_deps,
                    default_registry,
                    dependency_reference_cls=DependencyReference,
                    folds_casing=bool(skill_subset) or not dep_ref.reference,
                )
            existing_source_is_registry = propagate_existing_registry_source(
                dep_ref,
                current_deps,
                identity,
                dependency_reference_cls=DependencyReference,
                logger=logger,
            )
            declared_ref = declared_pins.adopt_declared_version(
                dep_ref,
                current_deps,
                identity,
                default_registry,
                catalog_source=catalog_source,
                selecting=skill_subset_from_cli,
                dependency_reference_cls=DependencyReference,
            )
            kept_declaration = apply_cli_skill_pin(
                dep_ref,
                skill_subset,
                skill_subset_from_cli,
                current_deps,
                requested_entries,
                dependency_reference_cls=DependencyReference,
                default_registry=None if catalog_source else default_registry,
                logger=logger,
            )
            declared_pins.refuse_unrouted_skill_pin(dep_ref, declared_ref)
            if (
                existing_source_is_registry
                or declared_ref is not None
                or (skill_subset and dep_ref.source == "registry")
            ):
                # Routing can fold the casing; the install selects by this key.
                canonical = dep_ref.to_canonical()
                routed_identity = dep_ref.get_identity()
                if identity in manifest_identities:
                    # A later request in this batch may use the routed identity.
                    manifest_identities.add(routed_identity)
                    existing_identities.add(routed_identity)
                else:
                    identity = routed_identity
            if explicit_source:
                requested_entries.setdefault(canonical, dependency_reference_to_yaml_entry(dep_ref))
        except ValueError as e:
            reason = str(e)
            _reject(invalid_outcomes, logger, package, reason)
            continue

        if dep_ref.is_insecure:
            if not allow_insecure:
                # The reason embeds the full URL; logger.error avoids the URL
                # rendering twice via logger.validation_fail's "{package} -- ".
                reason = _format_insecure_dependency_requirements(
                    _get_insecure_dependency_url(dep_ref)
                )
                invalid_outcomes.append((package, reason))
                if logger:
                    logger.error(reason)
                continue
            dep_ref.allow_insecure = True
            if kept_declaration:  # a named --skill keeps the declared entry (#7664)
                requested_entries[canonical]["allow_insecure"] = True
            else:
                requested_entries[canonical] = dep_ref.to_apm_yml_entry()

        scope_reject = user_scope_rejection_reason(dep_ref, scope)
        if scope_reject:
            _reject(invalid_outcomes, logger, package, scope_reject)
            continue

        if skill_subset and canonical not in requested_entries:
            requested_entries[canonical] = dep_ref.to_apm_yml_entry()

        # Check if package is already in dependencies (by identity)
        already_in_deps = identity in existing_identities

        verbose = bool(logger and logger.verbose)
        # Registry routing is authoritative: it validates its own version
        # selectors before git semver eligibility can defer the raw-ref probe.
        # A catalog entry routed to a registry is never probed on Git (#4009).
        denied = identity_policy_refuses(dep_ref)  # never contact a denied source
        if not denied and (
            dep_ref.source == "registry"
            or existing_source_is_registry
            or should_skip_github_probe_for_dep(dep_ref, default_registry)
        ):
            ref_ok, ref_err = validate_registry_ref(declared_ref or dep_ref)
            if not ref_ok:
                _reject(invalid_outcomes, logger, package, ref_err)
                continue
            package_accessible = True
        elif denied:
            package_accessible = True
        else:
            from ..install.errors import SshProbeConnectionError
            from ..utils.git_env import GitUrlRewriteError, GitUrlRewriteProbeError

            try:
                package_accessible = _git_package_accessible(
                    package,
                    verbose=verbose,
                    auth_resolver=auth_resolver,
                    logger=logger,
                    dep_ref=declared_pins.probe_reference(dep_ref, declared_ref),
                    protocol_pref=protocol_pref,
                    allow_protocol_fallback=allow_protocol_fallback,
                )
            except (GitUrlRewriteError, GitUrlRewriteProbeError, SshProbeConnectionError) as exc:
                reason = str(exc)
                _reject(invalid_outcomes, logger, package, reason)
                continue
        if package_accessible:
            updates_existing_entry, update_error = try_update_existing_dependency_entry(
                current_deps,
                already_in_deps=identity in manifest_identities,
                apm_yml_entries=requested_entries,
                canonical=canonical,
                dep_ref=dep_ref,
                identity=identity,
                dependency_reference_cls=DependencyReference,
                default_registry=default_registry,
                logger=logger,
                # install <pkg>#<ref> alone changes only the entry's ref (#5154).
                ref_only=bool(dep_ref.reference)
                and not skill_subset_from_cli
                and marketplace_dep_ref is None,
            )
            if update_error:
                _reject(invalid_outcomes, logger, package, update_error)
                continue
            _apm_yml_entries.update(requested_entries)
            _apm_yml_entries.setdefault(canonical, dep_ref.to_apm_yml_entry())
            selector = declared_pins.install_selector(dep_ref, declared_ref, canonical)
            valid_outcomes.append((selector, already_in_deps))
            if logger:
                logger.validation_pass(canonical, already_in_deps, updates_existing_entry, dry_run)
            if not already_in_deps:
                validated_packages.append(canonical)
                existing_identities.add(identity)
            dependencies_changed = dependencies_changed or updates_existing_entry
            if updates_existing_entry and updated_packages_out is not None:
                updated_packages_out.append(canonical)
            if marketplace_provenance:
                # Keyed like the lock and the policy gate (host-qualified on GHE).
                _marketplace_provenance[dep_ref.get_unique_key()] = marketplace_provenance
        else:
            reason = _local_path_failure_reason(dep_ref) or _ambiguous_subpath_hint(dep_ref)
            if not reason:
                _kw = {"scope": scope, "protocol_pref": protocol_pref}
                reason = probe_failure_reason(dep_ref, package, auth_resolver, verbose, **_kw)
            _reject(invalid_outcomes, logger, package, reason)

    # A package that will not install records no ref pin (#4322).
    for rejected, _reason in invalid_outcomes:
        withdraw_ref_pins(pins_by_package.get(rejected, frozenset()))

    return (
        valid_outcomes,
        invalid_outcomes,
        validated_packages,
        _marketplace_provenance,
        _apm_yml_entries,
        dependencies_changed,
    )


def _validate_and_add_under_identity_policy(no_policy, *args, **kwargs):
    """Validate packages while a blocking org policy refuses denied identities unprobed."""
    manifest_path = kwargs.get("manifest_path") or manifest_file(Path("."))
    with identity_policy_scope(manifest_path.parent, no_policy=no_policy):
        return _validate_and_add_packages_to_apm_yml(*args, **kwargs)


def _validate_and_add_packages_to_apm_yml(
    packages,
    dry_run=False,
    dev=False,
    logger=None,
    manifest_path=None,
    auth_resolver=None,
    scope=None,
    allow_insecure=False,
    skill_subset=None,
    skill_subset_from_cli=False,
    protocol_pref=None,
    allow_protocol_fallback: bool | None = None,
    create_config=True,
    manifest_display=None,
    source_root=None,
):
    """Validate packages exist and can be accessed, then add to apm.yml dependencies section.

    Implements normalize-on-write: any input form (HTTPS URL, SSH URL, FQDN, shorthand)
    is canonicalized before storage. Default host (github.com) is stripped;
    non-default hosts are preserved. Duplicates are detected by identity.

    Args:
        packages: Package specifiers to validate and add.
        dry_run: If True, only show what would be added.
        dev: If True, write to devDependencies instead of dependencies.
        logger: InstallLogger for structured output.
        manifest_path: Explicit path to apm.yml (defaults to cwd/apm.yml).
        auth_resolver: Shared auth resolver for caching credentials.
        scope: InstallScope controlling project vs user deployment.

    Returns:
        Tuple of (validated_packages list, _ValidationOutcome).
    """
    from pathlib import Path

    apm_yml_path = manifest_path or manifest_file(Path("."))

    data, manifest_host = _load_manifest_for_add(apm_yml_path, logger)

    from ..install.registry_wiring import get_effective_default_registry

    _default_registry_for_cli = get_effective_default_registry(data, create_config=create_config)

    from ..core.scope import InstallScope
    from ..marketplace.project_marketplaces import bind_project_marketplaces
    from ..marketplace.user_manifest import validate_marketplaces_declaration

    # ``plugin@name`` resolves through the root ``marketplaces:`` map (#2903).
    project_marketplaces = bind_project_marketplaces(
        validate_marketplaces_declaration(data, apm_yml_path),
        user_scope=scope is InstallScope.USER,
    )
    # Shorthand packages and existing entries resolve against this manifest's
    # ``default_host:``, and new entries strip only that host (req-mf-019).
    with manifest_host, project_marketplaces:
        dep_section, current_deps, other_deps = dependency_sections(data, dev=dev)
        from apm_cli.install.skill_pin_identity import declared_skill_pin_requests

        declared_requests = declared_skill_pin_requests(
            packages,
            other_deps,
            _default_registry_for_cli,
            selecting=bool(skill_subset),
            dependency_reference_cls=DependencyReference,
        )
        cross_section = borrow_cross_section_declarations(
            declared_requests, current_deps, other_deps, dev=dev
        )
        existing_identities = _check_package_conflicts(current_deps)

        # Validate and canonicalize all package references
        updated_packages = []
        (
            valid_outcomes,
            invalid_outcomes,
            validated_packages,
            _marketplace_provenance,
            _apm_yml_entries,
            dependencies_changed,
        ) = _resolve_package_references(
            packages,
            current_deps,
            existing_identities,
            auth_resolver=auth_resolver,
            logger=logger,
            scope=scope,
            allow_insecure=allow_insecure,
            skill_subset=skill_subset,
            skill_subset_from_cli=skill_subset_from_cli,
            default_registry=_default_registry_for_cli,
            dry_run=dry_run,
            updated_packages_out=updated_packages,
            protocol_pref=protocol_pref,
            allow_protocol_fallback=allow_protocol_fallback,
        )
        dependencies_changed |= settle_cross_section_declarations(
            cross_section, current_deps, other_deps, dry_run=dry_run, logger=logger
        )

    prospective_package = None
    if dry_run and valid_outcomes:
        prospective_package = _build_prospective_package(
            data,
            dep_section,
            [*current_deps, *(_apm_yml_entries.get(p, p) for p in validated_packages)],
            manifest_path=apm_yml_path,
            source_root=source_root or apm_yml_path.parent,
            create_config=create_config,
        )

    outcome = _ValidationOutcome(
        valid=valid_outcomes,
        invalid=invalid_outcomes,
        marketplace_provenance=_marketplace_provenance or None,
        prospective_package=prospective_package,
        updated_packages=tuple(updated_packages),
    )

    if logger:
        should_continue = logger.validation_summary(outcome)
        if not should_continue:
            return [], outcome

    if logger is not None and hasattr(logger, "record_adding"):
        # A refused add is never kept in apm.yml; policy hints must not name it (RA-015b).
        logger.record_adding(validated_packages)
    if not validated_packages:
        if dry_run:
            if logger:
                if dependencies_changed:
                    logger.progress(
                        "Dry run: Would update dependency entries in "
                        f"{manifest_display or APM_YML_FILENAME}"
                    )
                else:
                    logger.progress("No new packages to add")
        # If all packages already exist in apm.yml, that's OK - we'll reinstall them.
        if not dry_run:
            persist_dependency_list_if_changed(
                dependencies_changed=dependencies_changed,
                data=data,
                dep_section=dep_section,
                current_deps=current_deps,
                apm_yml_path=apm_yml_path,
                apm_yml_filename=APM_YML_FILENAME,
                logger=logger,
                rich_error=_rich_error,
                sys_exit=sys.exit,
            )
        return [], outcome

    if dry_run:
        if logger:
            package_label = "package" if len(validated_packages) == 1 else "packages"
            logger.progress(
                "Dry run: Would add "
                f"{len(validated_packages)} {package_label} to "
                f"{manifest_display or APM_YML_FILENAME}"
            )
            for pkg in validated_packages:
                logger.verbose_detail(f"  + {pkg}")
        return validated_packages, outcome

    # Persist validated packages to apm.yml
    _merge_packages_into_yml(
        validated_packages,
        _apm_yml_entries,
        current_deps,
        data,
        dep_section,
        apm_yml_path,
        dev=dev,
        logger=logger,
    )

    return validated_packages, outcome


# ---------------------------------------------------------------------------
# MCP CLI helpers (W3 --mcp flag)
# ---------------------------------------------------------------------------

# F7 / F5 install-time MCP warnings live in apm_cli/install/mcp/warnings.py (LOC
# budget); names stay re-bound for tests patching ``apm_cli.commands.install._warn_*``.


@lockfile_writer(LockfileWriter.INSTALL_MCP)
def _handle_mcp_install(  # noqa: PLR0913
    *,
    mcp_name,
    transport,
    url,
    env_pairs,
    header_pairs,
    mcp_version,
    command_argv,
    dev,
    force,
    runtime,
    target,
    exclude,
    verbose,
    logger,
    no_policy,
    validated_registry_url,
    scope,
):
    """Resolve and execute the direct ``--mcp`` install path."""
    from ..core.scope import get_apm_dir, get_deploy_root, get_manifest_path, is_user_scope

    # CLI > env > apm config > default; dry runs announce here, real installs in the integrator.
    resolved_registry_url, registry_source = _resolve_registry_url(
        validated_registry_url,
        logger=logger,
        announce=logger.dry_run,
        create_config=not logger.dry_run,
    )
    mcp_manifest_path, mcp_apm_dir = get_manifest_path(scope), get_apm_dir(scope)
    _refuse_mcp_entry_manifest(mcp_manifest_path, target or runtime, scope)
    from ..core.target_detection import resolve_manifest_target_decision

    target_decision = resolve_manifest_target_decision(
        Path.cwd(),
        manifest_path=mcp_manifest_path,
        explicit_target=target or runtime,
        user_scope=is_user_scope(scope),
        create_config=not logger.dry_run,
    )
    if is_user_scope(scope):
        from ..core.target_detection import EffectiveTargetDecision
        from ..integration.mcp_user_scope_runtimes import (
            discover_user_scope_mcp_runtimes,
            filter_excluded_mcp_runtimes,
            partition_user_scope_runtimes,
            unavailable_user_scope_targets_message,
        )

        scoped_runtime_targets = target_decision.runtime_targets_for_scope(user_scope=True)
        if scoped_runtime_targets is None:
            supported_runtimes, skipped_runtimes = discover_user_scope_mcp_runtimes(
                get_deploy_root(scope), exclude=exclude
            )
        else:
            scoped_runtime_targets = filter_excluded_mcp_runtimes(
                list(scoped_runtime_targets), exclude
            )
            supported_runtimes, skipped_runtimes = partition_user_scope_runtimes(
                list(scoped_runtime_targets)
            )
        if skipped_runtimes and supported_runtimes:
            logger.warning(
                "Skipped workspace-only runtimes at user scope: "
                f"{', '.join(sorted(skipped_runtimes))} -- omit --global to install these"
            )
        if not supported_runtimes:
            if exclude:
                raise click.UsageError(
                    f"All selected MCP runtimes were removed by --exclude {exclude}; "
                    "choose another target or remove the exclusion"
                )
            raise click.UsageError(
                unavailable_user_scope_targets_message(
                    target_decision, scoped_runtime_targets, skipped_runtimes
                )
            )
        target_decision = EffectiveTargetDecision(supported_runtimes, target_decision.source)
    _run_mcp_policy_preflight(
        policy_root=_scope_manifest_root(Path.cwd(), user_scope=scope is _InstallScope.USER),
        mcp_name=mcp_name,
        transport=transport,
        url=url,
        command_argv=command_argv,
        no_policy=no_policy,
        logger=logger,
        target_decision=target_decision,
        registry=(resolved_registry_url, registry_source),
        mcp_version=mcp_version,
        dev=dev,
    )
    from ..install.commit_gate import judge_mcp_install_files

    entry = (runtime, exclude, target_decision)
    judge_mcp_install_files(
        scope, no_policy=no_policy, logger=logger, dry_run=logger.dry_run, mcp_entry=entry
    )
    if logger.dry_run:
        _validate_mcp_dry_run_entry(
            mcp_name,
            transport=transport,
            url=url,
            env=_parse_mcp_env_pairs(env_pairs),
            headers=_parse_mcp_header_pairs(header_pairs),
            version=mcp_version,
            command_argv=command_argv,
            registry_url=resolved_registry_url,
        )

    if is_user_scope(scope):
        from ..install.mcp.command import user_manifest_bootstrap_config as _bootstrap

        initial_manifest_config = _bootstrap(mcp_manifest_path, supported_runtimes, target, runtime)
    else:
        initial_manifest_config = None
    retry_args = mcp_retry_args(mcp_version, target or runtime, scope)
    _run_mcp_install(
        mcp_name=mcp_name,
        transport=transport,
        url=url,
        env_pairs=env_pairs,
        header_pairs=header_pairs,
        mcp_version=mcp_version,
        command_argv=command_argv,
        dev=dev,
        force=force,
        runtime=runtime,
        target=target_decision.value,
        target_decision=target_decision,
        exclude=exclude,
        logger=logger,
        apm_dir=mcp_apm_dir,
        scope=scope,
        registry_url=resolved_registry_url,
        registry_allow_http=registry_source == "flag",
        registry_source=registry_source,
        initial_manifest_config=initial_manifest_config,
        retry_args=retry_args,
        no_policy=no_policy,
    )
    # Policy warnings this entry collected render as the pipeline's do (#4957).
    logger.render_summary()


@click.command(
    help="Install APM, MCP, and LSP dependencies (supports APM packages, Claude skills (SKILL.md), and plugin collections (plugin.json); auto-creates apm.yml; use --allow-insecure for http:// packages)",
    short_help="Install APM, MCP, and LSP dependencies",
)
@click.argument("packages", nargs=-1)
@install_runtime_option
@click.option("--exclude", help="Exclude one runtime from the resolved MCP/LSP target set")
@click.option(
    "--only",
    type=click.Choice(["apm", "mcp"]),
    help="Install only APM packages or MCP/LSP service dependencies",
)
@click.option(
    "--update",
    is_flag=True,
    help="Update dependencies to latest Git references (deprecated: prefer 'apm update' for an interactive plan, or 'apm update --yes' for CI). Unlike --refresh, --update restructures the entire dependency graph.",
)
@click.option("--dry-run", is_flag=True, help="Show what would change without writing files")
@click.option(
    "--force",
    is_flag=True,
    help="Overwrite locally-authored files on collision and deploy despite critical security findings (does NOT refresh refs; use 'apm update' for that)",
)
@click.option(
    "--frozen/--no-frozen",
    default=None,
    help=(
        "Refuse to install when apm.lock.yaml is missing or out of sync with "
        "apm.yml, including Git source, ref, host provider, transport, and MCP "
        "config state, or when deployed files do not match the hashes it records "
        "(CI-safe; mutually exclusive with --update, --mcp, and positional packages). "
        "Default when CI is truthy and apm.lock.yaml exists; --no-frozen opts out."
    ),
)
@click.option("--verbose", "-v", is_flag=True, help="Show detailed installation information")
@trust_transitive_mcp_option
@click.option(
    "--parallel-downloads",
    type=int,
    default=4,
    show_default=True,
    help="Max concurrent package downloads (0 to disable parallelism)",
)
@click.option(
    "--dev",
    is_flag=True,
    default=False,
    help="Install as development dependency (devDependencies)",
)
@click.option(
    "--target",
    "-t",
    "target",
    type=TargetParamType(preserve_tokens=True),
    multiple=True,
    callback=merge_repeated_target_option,
    default=None,
    help=f"Target harness(es) to deploy to. Use commas or repeat the flag for multiple "
    f"targets. {target_help_fragment('install')} "
    "'intellij' writes JetBrains MCP config once apm.yml exists (file primitives use the "
    "Copilot profile) and is never recorded in apm.yml; record 'copilot' for JetBrains. "
    f"{target_all_exclusion_help()}. Combine explicit-only targets when needed. "
    "Experimental targets require their feature flags. "
    "Target resolution: --runtime/--target > apm.yml targets: > apm config set target ... > "
    "auto-detect (only when no higher-priority selection exists). With nothing to detect, install "
    "exits 2 with a teaching message. For 'apm compile', use '--all'; '--target all' "
    "is deprecated.",
)
@click.option(
    "--allow-insecure",
    "allow_insecure",
    is_flag=True,
    default=False,
    help="Allow HTTP (insecure) dependencies. Required when dependencies use http:// URLs.",
)
@click.option(
    "--allow-insecure-host",
    "allow_insecure_hosts",
    multiple=True,
    callback=_allow_insecure_host_callback,
    metavar="HOSTNAME",
    help="Allow transitive HTTP (insecure) dependencies from this hostname. Repeat for multiple hosts.",
)
@click.option(
    "--global",
    "-g",
    "global_",
    is_flag=True,
    default=False,
    help="Install to the APM user home ($APM_HOME, default ~/.apm) instead of the current project. Direct MCP installs create or update the user manifest. APM_HOME controls metadata but not target deployment. Mixed selections warn and skip workspace-only runtimes; selections with no global-capable runtime exit 2 before changing the user manifest, lockfile, or runtime configuration. Runtimes without user-scope support are skipped with a warning that lists the supported ones.",
)
@transport_options
@click.option(
    "--mcp",
    "mcp_name",
    default=None,
    metavar="NAME",
    help=(
        "Add an MCP server entry to apm.yml. Use with --transport, --url, --env, "
        "--header, --mcp-version, or a stdio command after `--`. Resolves active "
        "targets as --runtime/--target > apm.yml targets: > apm config set target ... > auto-detect "
        "(only when no higher-priority selection exists); writes only for active targets."
    ),
)
@mcp_options
@click.option(
    "--skill",
    "skill_names",
    multiple=True,
    metavar="NAME",
    help="Install only named skill(s) from a SKILL_BUNDLE. Repeatable. Persisted in apm.yml and apm.lock so bare 'apm install' is deterministic. Additive across installs: a later --skill X adds X to the existing pin (union) rather than replacing it. Use --skill '*' (quote the asterisk in your shell) to reset to all skills; to drop a single skill, edit the skills: list in apm.yml then re-run apm install.",
)
@click.option(
    "--no-policy",
    "no_policy",
    is_flag=True,
    default=False,
    help="Skip org policy enforcement for this invocation. Does NOT bypass apm audit --ci.",
)
@explicit_policy_option
@click.option(
    "--audit",
    "audit_mode",
    type=click.Choice(["off", "warn", "block"], case_sensitive=False),
    default=None,
    help=(
        "Run 'apm audit' over deployed files during install: off, warn, or block. "
        "Overrides config/policy. Requires 'apm experimental enable external-scanners'. "
        "An org policy 'block' cannot be relaxed below by this flag."
    ),
)
@click.option(
    "--no-audit",
    "no_audit",
    is_flag=True,
    default=False,
    help="Disable the install-time audit for this invocation (equivalent to --audit off).",
)
@click.option(
    "--refresh",
    is_flag=True,
    default=False,
    help="Re-fetch all dependencies from upstream and re-resolve all ref pins. Marketplaces are "
    "revalidated; the install fails rather than use stale marketplace data. Use 'apm update' for "
    "interactive upgrade planning.",
)
@click.option(
    "--legacy-skill-paths",
    "legacy_skill_paths",
    is_flag=True,
    default=False,
    help=(
        "Deploy skill files to per-client paths (e.g. .cursor/skills/) instead of "
        "the shared .agents/skills/ directory. Compatibility flag for projects that "
        "need per-client skill layouts."
    ),
)
@click.option(
    "--as",
    "alias",
    default=None,
    metavar="ALIAS",
    help=(
        "Override the log/display label when installing a local bundle "
        "(directory, .zip, or .tar.gz produced by 'apm pack'). Only valid for "
        "local-bundle installs; passing --as without a local bundle path is rejected."
    ),
)
@click.option(
    "--trust-bin/--no-trust-bin",
    "trust_bin",
    default=None,
    help=(
        "Allow or skip bin/ executable deployment for this invocation. "
        "--trust-bin deploys bin/ executables (suppresses the trust warning). "
        "--no-trust-bin skips bin/ deployment even when policy allows it. "
        "Default: deploys bin/ but emits a warning; non-interactive contexts "
        "skip bin/ by default. Use 'apm approve' for persistent per-package trust."
    ),
)
@click.option(
    "--accept-ref-change",
    is_flag=True,
    help="Accept marketplace plugins whose ref changed since it was pinned (a possible ref swap).",
)
@click.option(
    "--root",
    "root",
    type=click.Path(file_okay=False, resolve_path=True),
    default=None,
    metavar="DIR",
    help=(
        "Install into DIR instead of $PWD: apm_modules/, apm.lock.yaml, "
        ".claude/, .codex/, .agents/, .opencode/ are written under DIR "
        "while sources (apm.yml, .apm/, local-path packages) continue "
        "resolving from $PWD. Mirrors 'pip install --target' / "
        "'npm install --prefix'. Project scope only; not valid with --global."
    ),
)
@click.pass_context
@refuse_unusable_github_host  # before the lifecycle lock: a refusal writes nothing
@refuse_project_install_in_apm_home
@serialized_lifecycle_unless_fresh_preview("dry_run")
@keeps_generated_marking(defer_to_frozen=True)
def install(  # noqa: PLR0913
    ctx,
    packages,
    runtime,
    exclude,
    only,
    update,
    dry_run,
    force,
    frozen,
    verbose,
    trust_transitive_mcp,
    parallel_downloads,
    dev,
    target,
    allow_insecure,
    allow_insecure_hosts,
    global_,
    use_ssh,
    use_https,
    allow_protocol_fallback,
    auth_first,
    mcp_name,
    transport,
    url,
    env_pairs,
    header_pairs,
    mcp_version,
    registry_url,
    skill_names,
    no_policy,
    audit_mode,
    no_audit,
    refresh,
    legacy_skill_paths,
    alias,
    trust_bin,
    accept_ref_change,
    root,
):
    """Install APM and MCP dependencies from apm.yml (like npm install).

    Detects AI runtimes from your apm.yml scripts and installs MCP servers for
    all detected runtimes; also installs APM package dependencies from GitHub.
    --only filters to APM packages or MCP/LSP service dependencies.

    Examples:
        apm install                             # Install existing deps from apm.yml
        apm install org/pkg1#1.0.0              # Add package to apm.yml and install
        apm install --exclude codex             # Install for all except Codex CLI
        apm install --only=apm                  # Install only APM packages
        apm update                              # Update dependencies to latest Git refs
        apm install --dry-run                   # Show what would change
        apm install --policy ./org-policy.yml   # Also enforce a vendored policy
        apm install -g org/pkg1                 # Install to user scope (~/.apm/)
        apm install --allow-insecure http://...  # HTTP URL (needs allow_insecure)
        apm install --skill my-skill org/bundle  # Install one skill from bundle
        apm install --mcp io.github.github/github-mcp-server   # MCP registry
        apm install --mcp api --url https://example.com/mcp    # MCP remote
        apm install --mcp fetch -- npx -y @mcp/server-fetch    # MCP stdio
        apm install ./build/my-bundle           # Deploy a local bundle (directory)
        apm install ./my-bundle.zip             # Deploy a local bundle (archive)
        apm install ./my-bundle.tar.gz          # Deploy a local bundle (legacy archive)
        apm install ./bundle --as custom-name   # Local bundle with custom log label

    Environment variables:
        APM_PROGRESS    Animated install UI: auto (default; TTY only,
                        off in CI), always (force on -- never set in CI),
                        never (disable; also implied for non-TTY stdout).
    """
    # C1 #856: defaults BEFORE try so the finally clause never sees an
    # UnboundLocalError if InstallLogger(...) raises during construction.
    _apm_verbose_prev = os.environ.get("APM_VERBOSE")
    # F5 (#1116): elapsed wall time covers EVERY exit path. Captured
    # before logger construction so `finally` can render a timing line
    # even if logger init itself raised.
    install_started_at = time.perf_counter()
    summary_rendered = False
    usage_refusal = False
    logger = dry_run_manifest_tmp = None
    command_result: InstallResult | None = None
    transaction: InstallTransaction | None = None
    from ..install.service import InstallService, resolve_frozen

    # One CLI selection whatever its spelling (--runtime is the single-value --target):
    # every preflight and the team/personal split judge it; only --target bootstraps apm.yml.
    selection = target or runtime
    # A lone --runtime IS the selection: the services and LSP read it through the
    # target decision (team-projected), never again as a raw runtime filter (FX8G9).
    runtime_filter = runtime if target else None
    frozen = resolve_frozen(frozen, update or refresh or packages or mcp_name, global_, root)
    ctx.with_resource(InstallService.frozen_writes(frozen))
    ctx.with_resource(
        InstallService.catalog_freshness(update_refs=update, refresh=refresh, frozen=frozen)
    )
    from ..integration.targets import user_scope_link_policy

    ctx.with_resource(user_scope_link_policy(global_))
    from ..core.remediation import bind_remedy_scope

    bind_remedy_scope(user_scope=global_)  # every remedy in this scope's form (#7365)
    try:
        if mcp_name is not None:
            InstallService.reject_frozen_mutation(frozen, "--mcp")
        elif packages:
            InstallService.reject_frozen_mutation(frozen, "positional packages")
    except FrozenInstallError as exc:
        raise click.ClickException(str(exc)) from exc
    if frozen and update:
        raise click.UsageError(
            f"--frozen and --update are mutually exclusive. {FROZEN_UPDATE_CONFLICT.sentence()}"
        )
    if root and global_:
        raise click.UsageError("--root is not valid with --global (user scope)")
    from ..core.install_audit import resolve_audit_override_from_cli
    from ..install.root_redirect import install_root_redirect

    try:
        audit_override = resolve_audit_override_from_cli(no_audit, audit_mode)
    except ValueError as exc:
        raise click.UsageError(str(exc)) from exc

    try:
        InstallService.reject_missing_frozen_root(frozen, root)
    except FrozenInstallError as exc:
        raise click.ClickException(str(exc)) from exc
    # Pure argv checks, before the first write (#6736). The post-`--` argv is
    # computed BEFORE Click's silent handling: see _split_argv_at_double_dash().
    from .install_argv import check_install_argv

    _, command_argv = _split_argv_at_double_dash(_get_invocation_argv())
    validated_registry_url = check_install_argv(
        packages=packages,
        command_argv=command_argv,
        mcp_name=mcp_name,
        skill_names=skill_names,
        registry_url=registry_url,
        mcp_flags={
            "transport": transport,
            "url": url,
            "env": env_pairs,
            "headers": header_pairs,
            "mcp_version": mcp_version,
        },
        only=only,
        update=update,
        any_transport_flag=use_ssh or use_https or allow_protocol_fallback,
    )
    # Refuse a --target apm.yml cannot record before any write (#3878).
    manifest_targets = preflight_bootstrap_targets(
        packages, target, mcp_name=mcp_name, global_=global_
    )
    _source_root = Path.cwd()
    _root_redirect = install_root_redirect(root, dry_run=dry_run)
    _created_root = _root_redirect.__enter__()
    try:
        check_current_cli(
            _get_apm_dir(_InstallScope.USER if global_ else _InstallScope.PROJECT),
            command="apm install",
            preview=dry_run,  # before --mcp or a bundle writes anything (#5549, #6224)
        )
        is_partial = bool(packages)
        logger = InstallLogger(verbose=verbose, dry_run=dry_run, partial=is_partial)
        # Resolve --legacy-skill-paths: CLI flag wins, then env var fallback.
        if not legacy_skill_paths:
            from ..integration.targets import should_use_legacy_skill_paths

            legacy_skill_paths = should_use_legacy_skill_paths()

        create_user_config = not dry_run
        from apm_cli.install import commit_gate

        # Before any entry (bundle, --mcp, pipeline) writes: deny, <VAR> (#6297), replay (#4863).
        _entry_scope = _InstallScope.USER if global_ else _InstallScope.PROJECT
        commit_gate.refuse_denied_install_entry(
            _entry_scope,
            no_policy=no_policy,
            dry_run=dry_run,
            logger=logger,
            cli_target=None if mcp_name else selection,  # --mcp keeps its own errors
            packages=bool(packages),
        )
        from ..install.removed_placeholders import prepare_install_entry

        prepare_install_entry(_entry_scope, dry_run=dry_run, logger=logger)

        if len(packages) == 1 and not mcp_name and (_probe := Path(packages[0])).exists():
            from ..bundle.local_bundle import clean_up_on_exit, detect_local_bundle

            try:
                _bundle_info = detect_local_bundle(_probe)
            except AgentPluginError:
                raise
            except ValueError as exc:
                raise click.UsageError(f"Bundle security check failed: {exc}") from exc
            if _bundle_info is not None:
                clean_up_on_exit(ctx, _bundle_info)  # every exit, a refusal before the handler too
                enforce_agent_plugin_deployment_boundary(bundle_info=_bundle_info)
                from ..install.local_bundle_handler import (
                    effective_bundle_allow_map as _effective_bundle_allow_map,
                )
                from ..install.local_bundle_handler import install_local_bundle as _install_lb
                from ..install.local_bundle_hooks import (
                    preflight_scope_manifest,
                    recheck_scope_bundle_hooks,
                )

                # The scope manifest is parsed (or refused) before policy discovery reads it.
                _bundle_project_root, _scope_package = (
                    _source_root,
                    preflight_scope_manifest(user_scope=global_, logger=logger),
                )
                # One policy discovery, at the scope manifest root, serves the
                # trust map and the bundle policy preflight.
                _allow_execs_for_bundle = _effective_bundle_allow_map(
                    _bundle_project_root,
                    user_scope=global_,
                    no_policy=no_policy,
                    logger=logger,
                    migrate_user_legacy=not dry_run,
                    dry_run=dry_run,
                    policy_fetch_result=(
                        _bundle_policy := None
                        if no_policy
                        else discover_trust_policy(
                            _scope_manifest_root(_bundle_project_root, user_scope=global_)
                        )
                    ),
                )
                lockfile_writer(LockfileWriter.INSTALL_BUNDLE)(journaled_local_bundle(_install_lb))(
                    bundle_info=_bundle_info,
                    bundle_arg=packages[0],
                    target=target,
                    global_=global_,
                    force=force,
                    dry_run=dry_run,
                    verbose=verbose,
                    no_policy=no_policy,
                    alias=alias,
                    logger=logger,
                    legacy_skill_paths=legacy_skill_paths,
                    allow_executables=_allow_execs_for_bundle,
                    create_config=create_user_config,
                    policy_fetch_result=None if global_ else _bundle_policy,
                    # An explicit bundle install skips the pipeline's trust re-check (#5667).
                    before_deploy=lambda: recheck_scope_bundle_hooks(
                        _scope_package,
                        user_scope=global_,
                        no_policy=no_policy,
                        logger=logger,
                        dry_run=dry_run,
                    ),
                    # Rejected-flag context for consolidated UsageError:
                    rejected_flags={
                        "--update": update,
                        "--only": only,
                        "--runtime": runtime,
                        "--exclude": exclude,
                        "--dev": dev,
                        "--ssh": use_ssh,
                        "--https": use_https,
                        "--allow-protocol-fallback": allow_protocol_fallback,
                        "--auth-first": auth_first,
                        "--mcp": mcp_name,
                        "--registry": registry_url,
                        "--skill": bool(skill_names),
                        "--parallel-downloads": parallel_downloads != 4,
                        "--allow-insecure": allow_insecure,
                        "--allow-insecure-host": bool(allow_insecure_hosts),
                    },
                )
                # The local-bundle handler renders its own success summary.
                summary_rendered = True
                return
            # IM7: path exists but isn't a recognised bundle.  For archive
            # extensions (.zip / .tar.gz / .tgz) raise a targeted UsageError
            # instead of falling through to the registry clone path.
            # For bare directories we still fall through, because
            # ``apm install ./packages/source-pkg`` is a supported local-path
            # install that goes through the dependency-resolver pipeline.
            _suffix = _probe.name.lower()
            if _probe.is_file() and _suffix.endswith((".zip", ".tar.gz", ".tgz")):
                # Distinguish legacy --format apm bundles (apm.lock.yaml
                # present, plugin.json absent) from arbitrary tarballs so
                # the error message guides the user to the right next step.
                from ..bundle.local_bundle import _looks_like_legacy_apm_bundle

                if _looks_like_legacy_apm_bundle(_probe):
                    raise click.UsageError(
                        f"'{packages[0]}' was packed with '--format apm' (legacy format). "
                        "'apm install <bundle>' requires the plugin format. "
                        f"{either_sentence(BUNDLE_REPACK_PLUGIN, LEGACY_BUNDLE_UNPACK)}"
                    )
                raise click.UsageError(
                    f"'{packages[0]}' is not a valid APM bundle archive "
                    "(no plugin.json found at the bundle root). "
                    f"{either_sentence(REGISTRY_PACKAGE_INSTALL, BUNDLE_REPACK_PLUGIN)}"
                )
        # IM8: --as is only meaningful for local-bundle installs.  If we get
        # here, no local bundle was detected, so reject --as instead of
        # silently ignoring it.
        if alias:
            raise click.UsageError(
                "--as requires a local bundle path (directory, .zip, or .tar.gz "
                "produced by 'apm pack'). It has no effect on registry installs."
            )
        # HACK(#852): surface --verbose to deeper auth layers via env var until
        # AuthResolver gains a first-class verbose channel. Restored in finally
        # below to keep the mutation scoped to this command invocation.
        if verbose:
            os.environ["APM_VERBOSE"] = "1"

        from ..core.scope import InstallScope

        scope = InstallScope.USER if global_ else InstallScope.PROJECT
        # Normalize --skill: '*' means all (same as absent).
        _skill_subset = cli_skill_subset(skill_names)

        if mcp_name is not None:
            _handle_mcp_install(
                mcp_name=mcp_name,
                transport=transport,
                url=url,
                env_pairs=env_pairs,
                header_pairs=header_pairs,
                mcp_version=mcp_version,
                command_argv=command_argv,
                dev=dev,
                force=force,
                runtime=runtime,
                target=target,
                exclude=exclude,
                verbose=verbose,
                logger=logger,
                no_policy=no_policy,
                validated_registry_url=validated_registry_url,
                scope=scope,
            )
            summary_rendered = True
            return

        # Resolve transport selection inputs.
        from ..deps.transport_selection import ProtocolPreference

        if use_ssh and use_https:
            _rich_error("Options --ssh and --https are mutually exclusive.", symbol="error")
            sys.exit(2)
        if use_ssh:
            protocol_pref = ProtocolPreference.SSH
        elif use_https:
            protocol_pref = ProtocolPreference.HTTPS
        else:
            # Precedence: APM_GIT_PROTOCOL env var > apm config ssh > git insteadOf
            from ..config import get_apm_protocol_pref as _get_apm_protocol_pref

            _pref_str = _get_apm_protocol_pref(create_config=not dry_run)
            protocol_pref = ProtocolPreference.from_str(_pref_str)
        # CLI flag > env var (APM_ALLOW_PROTOCOL_FALLBACK) > apm config > default.
        # get_apm_allow_protocol_fallback() already encodes env > config > False.
        from ..config import get_apm_allow_protocol_fallback as _get_apm_apf

        allow_protocol_fallback = allow_protocol_fallback or _get_apm_apf(create_config=not dry_run)

        # Resolve scope
        from ..core.scope import (
            ensure_user_dirs,
            get_apm_dir,
            get_deploy_root,
            get_manifest_path,
            get_modules_dir,
        )

        if scope is InstallScope.USER:
            _prepare_user_scope_for_install(
                dry_run=dry_run,
                logger=logger,
                ensure_user_dirs=ensure_user_dirs,
            )

        # Scope-aware paths
        manifest_path = get_manifest_path(scope)
        manifest_dir = manifest_path.parent  # Dry runs may redirect the manifest to a temp file.
        apm_dir = logger.watching_lockfile(get_apm_dir(scope))
        # Display name for messages (short for project scope, full for user scope)
        manifest_display = str(manifest_path) if scope is InstallScope.USER else APM_YML_FILENAME
        manifest_path, dry_run_manifest_tmp = _prepare_dry_run_manifest_path(
            manifest_path,
            dry_run=dry_run,
            has_packages=bool(packages),
        )

        project_root = get_deploy_root(scope)

        # Create shared auth resolver for all downloads in this CLI invocation
        # to ensure credentials are cached and reused (prevents duplicate auth popups)
        # issue #2545: --auth-first is CLI-scoped here; AuthResolver falls back to
        # APM_GITHUB_AUTH_FIRST / apm config github-auth-first when not passed.
        auth_resolver = AuthResolver(github_auth_first=auth_first)
        # F2/F3 #856: thread the InstallLogger into AuthResolver so the verbose
        # auth-source line and the deferred stale-PAT [!] warning route through
        # CommandLogger / DiagnosticCollector instead of stderr/inline writes.
        auth_resolver.set_logger(logger)

        transaction = InstallTransaction(
            manifest_path=manifest_path,
            apm_modules_dir=get_modules_dir(scope),
            validation=None,
            logger=logger,
            acquire_lock=not dry_run,
            journal_packages=packages,
            accept_ref_changes=accept_ref_change,
            journal_options=retry_options(
                user_scope=scope is InstallScope.USER,
                dev=dev,
                skills=skill_names,
                target=target,
                root=root,
            ),
        )
        # Capture manifest state after a killed install's apm.yml was restored
        # and before this attempt can auto-create apm.yml.
        apm_yml_exists = manifest_path.exists()

        if not apm_yml_exists and packages:
            derived_project_name = (
                Path.cwd() if scope is InstallScope.PROJECT else Path.home()
            ).name
            project_name = _resolve_bootstrap_project_name(derived_project_name)
            bootstrap_install_manifest(
                derived_project_name=derived_project_name,
                project_name=project_name,
                manifest_path=manifest_path,
                manifest_display=manifest_display,
                manifest_targets=manifest_targets,
                target=target,
                logger=logger,
                dry_run=dry_run,
                transaction=transaction,
            )

        if not apm_yml_exists and not packages:
            logger.error(f"No {manifest_display} found")
            if scope is InstallScope.USER:
                logger.progress(USER_MANIFEST_MISSING.sentence())
            else:
                logger.progress(
                    either_sentence(PROJECT_MANIFEST_MISSING, PROJECT_MANIFEST_BOOTSTRAP)
                )
            sys.exit(1)

        reconcile_user_marketplaces_or_exit(manifest_path, scope, logger=logger, dry_run=dry_run)
        outcome = None
        if packages:
            _validated_packages, outcome = _validate_and_add_under_identity_policy(
                no_policy,
                packages,
                dry_run,
                dev=dev,
                logger=logger,
                manifest_path=manifest_path,
                auth_resolver=auth_resolver,
                scope=scope,
                allow_insecure=allow_insecure,
                skill_subset=_skill_subset,
                skill_subset_from_cli=bool(skill_names),
                protocol_pref=protocol_pref,
                allow_protocol_fallback=allow_protocol_fallback,
                create_config=create_user_config,
                manifest_display=manifest_display,
                source_root=manifest_dir,
            )
            transaction.record_validation(outcome)
            command_result = transaction.validation_result()
            if command_result is not None:
                summary_rendered = True
            # Note: Empty validated_packages is OK if packages are already in apm.yml;
            # only_packages is derived from validation outcomes below.

        if command_result is None:
            install_ctx = InstallContext(
                scope=scope,
                manifest_path=manifest_path,
                manifest_display=manifest_display,
                apm_dir=apm_dir,
                project_root=project_root,
                logger=logger,
                auth_resolver=auth_resolver,
                verbose=verbose,
                force=force,
                dry_run=dry_run,
                update=update,
                dev=dev,
                runtime=runtime_filter,
                exclude=exclude,
                target=selection,
                parallel_downloads=parallel_downloads,
                allow_insecure=allow_insecure,
                allow_insecure_hosts=allow_insecure_hosts,
                protocol_pref=protocol_pref,
                allow_protocol_fallback=allow_protocol_fallback,
                trust_transitive_mcp=trust_transitive_mcp,
                no_policy=no_policy,
                audit_override=audit_override,
                install_mode=InstallMode(only) if only else InstallMode.ALL,
                packages=packages,
                transaction=transaction,
                refresh=refresh,
                only_packages=only_packages_from_validation(packages, outcome),
                legacy_skill_paths=legacy_skill_paths,
                frozen=frozen,
                plan_callback=None,
                skill_subset=_skill_subset,
                skill_subset_from_cli=bool(skill_names),
                trust_bin=trust_bin,
                create_config=create_user_config,
            )

            apm_count, mcp_count, lsp_count, apm_diagnostics = _install_apm_packages(
                install_ctx,
                outcome,
            )

            from apm_cli.install.outcome import finalize_install_result

            command_result = install_ctx.install_result or InstallResult(
                installed_count=apm_count,
                diagnostics=apm_diagnostics,
            )
            command_result.installed_count = apm_count
            command_result.diagnostics = apm_diagnostics
            if dry_run and command_result.disposition is not InstallDisposition.FAILED:
                command_result.disposition = InstallDisposition.DRY_RUN
            command_result = finalize_install_result(
                command_result,
                force=force,
            )
            command_result = transaction.complete(command_result)

            command_result = attest_clean_install(
                _post_install_summary(
                    logger=logger,
                    apm_count=apm_count,
                    mcp_count=mcp_count,
                    lsp_count=lsp_count,
                    apm_diagnostics=apm_diagnostics,
                    force=force,
                    elapsed_seconds=time.perf_counter() - install_started_at,
                    result=command_result,
                ),
                dry_run=dry_run,
            )
            summary_rendered = True

            if (
                frozen
                and command_result.exit_code == 0
                and getattr(command_result, "disposition", None) is not InstallDisposition.FAILED
                and getattr(_scoped_lockfile(scope), "dependencies", None)
            ):
                # --frozen verified lockfile structure and deployed hashes (req-lk-017),
                # also on a converged run that installs nothing (#4184).
                logger.info(frozen_verified_line(command_result), symbol="info")

    except AgentPluginError as e:
        logger.error(str(e))
        command_result = (
            transaction.fail(e)
            if transaction is not None
            else InstallResult(disposition=InstallDisposition.FAILED, exit_code=1, error=e)
        )
    except (
        InsecureDependencyPolicyError,
        InstallFailureAlreadyRendered,
        LockfileGeneratorError,
    ) as e:
        if isinstance(e, LockfileGeneratorError):
            # The shared refusal renderer: [x] on stderr, like every other command.
            refusal_exit(e).show()
        command_result = (
            transaction.fail(e)
            if transaction is not None
            else InstallResult(disposition=InstallDisposition.FAILED, exit_code=1, error=e)
        )
    except AuthenticationError as e:
        log_authentication_error(e, logger)
        command_result = (
            transaction.fail(e)
            if transaction is not None
            else InstallResult(disposition=InstallDisposition.FAILED, exit_code=1, error=e)
        )
    except FrozenInstallError as e:
        log_frozen_install_error(e, logger)
        command_result = (
            transaction.fail(e)
            if transaction is not None
            else InstallResult(disposition=InstallDisposition.FAILED, exit_code=1, error=e)
        )
    except DirectDependencyError as e:
        logger.error(str(e))
        command_result = (
            transaction.fail(e)
            if transaction is not None
            else InstallResult(disposition=InstallDisposition.FAILED, exit_code=1, error=e)
        )
    except SystemExit as e:
        # Refusals raised as SystemExit(2) (e.g. "No harness detected") are
        # usage refusals, not interruptions (#7954, #6986).
        if e.code == 2:
            usage_refusal = True
        raise
    except click.UsageError:
        # Conflict matrix / argv parser raises UsageError -- let Click
        # render with exit code 2 and the standard "Usage: ..." prefix.
        # A refusal is not an interruption (#6986).
        usage_refusal = True
        raise
    except Exception as e:
        failure_logger = logger or InstallLogger(verbose=verbose, dry_run=dry_run)
        failure_logger.exception(install_failure_message(e))
        command_result = (
            transaction.fail(e)
            if transaction is not None
            else InstallResult(disposition=InstallDisposition.FAILED, exit_code=1, error=e)
        )
    finally:
        # Restore cwd before summary rendering, regardless of the exit path.
        # Always close the transaction even if root restoration fails.
        close_install_contexts(_root_redirect, transaction, _created_root, command_result)
        if dry_run_manifest_tmp is not None:
            dry_run_manifest_tmp.cleanup()
        # F5 (#1116): an exit path without the full summary renders the elapsed
        # time. Best-effort: a render failure never masks the original exit.
        if owes_elapsed_line(summary_rendered, logger):
            with contextlib.suppress(Exception):
                elapsed = time.perf_counter() - install_started_at
                if (
                    command_result is not None
                    and command_result.disposition is InstallDisposition.FAILED
                ):
                    logger.install_failed(elapsed_seconds=elapsed)
                elif usage_refusal:
                    logger.install_refused(elapsed_seconds=elapsed)
                else:
                    logger.install_interrupted(elapsed_seconds=elapsed)
        # HACK(#852) cleanup: restore APM_VERBOSE so it stays scoped to this call.
        restore_apm_verbose(_apm_verbose_prev)

    if command_result is not None:
        from apm_cli.install.outcome import apply_install_command_outcome

        outcome = apply_install_command_outcome(command_result)
        ctx.exit(outcome.exit_code)


@lockfile_writer(LockfileWriter.INSTALL)
def _install_apm_packages(ctx, outcome):
    """Execute the APM + transitive MCP installation pipeline.

    Install packages and transitive MCP servers, updating non-frozen lock state.
    Args:
        ctx: :class:`InstallContext` with configuration and environment.
        outcome: Package validation result, or ``None`` without explicit packages.
    Returns:
        Tuple of ``(apm_count, mcp_count, lsp_count, apm_diagnostics)``.
    """
    logger = ctx.logger

    logger.resolution_start(
        to_install_count=len(ctx.only_packages or []) if ctx.packages else 0,
        lockfile_count=0,  # Refined later inside _install_apm_dependencies
        update_count=len(outcome.updated_packages) if outcome is not None else 0,
    )

    try:
        apm_package = APMPackage.from_apm_yml(
            ctx.manifest_path,
            create_config=ctx.create_config,
        )
        if ctx.dry_run and outcome is not None and outcome.prospective_package is not None:
            apm_package = outcome.prospective_package
    except click.UsageError:
        raise
    except UserRegistryConfigDisabledError as e:
        logger.error(str(e))
        raise InstallFailureAlreadyRendered("Registry configuration needs registries") from e
    except Exception as e:
        logger.error(f"Failed to parse {ctx.manifest_display}: {e}")
        raise InstallFailureAlreadyRendered("Failed to parse install manifest") from e

    apm_deps = apm_package.get_apm_dependencies()
    dev_apm_deps = apm_package.get_dev_apm_dependencies()
    prod_mcp_deps = apm_package.get_mcp_dependencies()
    dev_mcp_deps = apm_package.get_dev_mcp_dependencies()
    mcp_deps = apm_package.get_all_mcp_dependencies()
    if not isinstance(mcp_deps, builtins.list):
        logger.verbose_detail("MCP dependencies were not a list; defaulting to empty")
        mcp_deps = []

    logger.verbose_detail(
        f"Parsed {APM_YML_FILENAME}: {len(apm_deps)} APM deps, "
        f"{len(prod_mcp_deps)} MCP deps"
        + (f", {len(dev_apm_deps)} dev APM deps" if dev_apm_deps else "")
        + (f", {len(dev_mcp_deps)} dev MCP deps" if dev_mcp_deps else "")
    )

    has_any_apm_deps = bool(apm_deps) or bool(dev_apm_deps)

    from apm_cli.install.service import InstallService

    frozen_disposition = InstallService.frozen_disposition(ctx)
    if frozen_disposition.replay:
        from apm_cli.install.request import InstallRequest

        InstallService.enforce_frozen(
            InstallRequest.frozen_preflight(
                apm_package,
                scope=ctx.scope,
                trust_transitive_mcp=ctx.trust_transitive_mcp,
                no_policy=ctx.no_policy,
                target=ctx.target or ctx.runtime,
                install_mcp=ctx.install_mode != InstallMode.APM,
            ),
            allow_pending_mcp=ctx.install_mode != InstallMode.MCP,
        )

    should_install_apm = ctx.install_mode != InstallMode.MCP
    should_install_mcp = ctx.install_mode != InstallMode.APM

    from apm_cli.install.helpers.no_work import local_rows_need_reconciling

    def _local_cleanup_pending(lockfile: "LockFile | None", *, changes_only: bool = False) -> bool:
        return should_install_apm and local_rows_need_reconciling(
            lockfile,
            ctx.project_root,
            apm_package,
            target=ctx.target or ctx.runtime,
            scope=ctx.scope,
            changes_only=changes_only,
        )

    pipeline_options = install_pipeline_options(
        ctx,
        outcome,
        logger=logger,
        install_mcp=should_install_mcp,
        lsp_preflight=LspPreflight.for_install(ctx),
    ) | {"frozen": frozen_disposition.replay}

    if ctx.dry_run:
        preview, own = None, _project_has_root_primitives(ctx.project_root)
        if should_install_apm and (has_any_apm_deps or own) and APM_DEPS_AVAILABLE:
            preview = pipeline_preview(
                lambda: _install_apm_dependencies(
                    apm_package,
                    ctx.update,
                    ctx.verbose,
                    ctx.only_packages,
                    **pipeline_options,
                    dry_run=True,
                ),
                logger,
            )
        prospective_plan = ProspectiveInstallPlan.from_install_context(
            apm_package,
            ctx,
            should_install_apm=should_install_apm,
            should_install_mcp=should_install_mcp,
            updated_packages=outcome.updated_packages if outcome is not None else (),
            preview=preview,
        )
        _check_insecure_dependencies(
            prospective_plan.selected_apm_dependencies,
            ctx.allow_insecure,
            logger,
        )
        from apm_cli.install.template import preflight_agent_plugin_dry_run

        if should_install_apm:
            skips = preflight_agent_plugin_dry_run(
                ctx, list(prospective_plan.selected_apm_dependencies), apm_package=apm_package
            )
            prospective_plan = prospective_plan.with_agent_plugin_skips(skips)
        logger.record_dry_run_incomplete(bool(prospective_plan.dependency_preview_errors))
        logger.record_dry_run_apm_updates(prospective_plan.updated_apm_dependency_count)
        if preview is None:
            from apm_cli.install.pipeline_entry import preview_declared_policy

            preview_declared_policy(ctx, prospective_plan, logger, apm_package)

        from apm_cli.install.presentation.dry_run import preview_personal_mcp, render_and_exit

        preview_personal_mcp(ctx, apm_package, logger, should_install_mcp)
        render_and_exit(
            logger=logger,
            plan=prospective_plan,
            update=ctx.update,
            apm_dir=ctx.apm_dir,
            # The preview names only what would change, never a kept edit (Copilot on #6923).
            local_cleanup_pending=lambda lock: _local_cleanup_pending(lock, changes_only=True),
            project_root=None if ctx.scope is _InstallScope.USER else ctx.project_root,
            no_policy=ctx.no_policy,
            scope=ctx.scope,
        )
        return (*prospective_plan.dependency_counts, None)

    _check_insecure_dependencies(
        project_manifest_dependencies(apm_package), ctx.allow_insecure, logger
    )
    from apm_cli.core.scope import is_user_scope, manifest_root
    from apm_cli.install.pipeline_entry import enforce_explicit_policy_without_deps

    # -g checks the source at the scope manifest root ($APM_HOME), never the deploy root.
    policy_root = manifest_root(ctx.project_root, user_scope=is_user_scope(ctx.scope))
    enforce_explicit_policy_without_deps(policy_root, apm_package, logger, no_policy=ctx.no_policy)
    apm_count = 0

    reject_manifest_before_write(  # before hooks, scripts or the lock
        apm_package, logger, cli_target=ctx.target, create_config=ctx.create_config, scope=ctx.scope
    )
    from apm_cli.install.local_bundle_hook_trust import reconcile_scope_bundle_hooks

    reconcile_scope_bundle_hooks(
        ctx.scope,
        apm_package,
        no_policy=ctx.no_policy,
        logger=logger,
        dry_run=bool(getattr(ctx, "dry_run", False)),
    )
    if migrate_lockfile_if_needed(ctx.apm_dir) and ctx.transaction is not None:
        ctx.transaction.undo_lockfile_migration_on_rollback(ctx.apm_dir)

    # Preserve MCP fields across APM lockfile regeneration, even with --only=apm.
    old_mcp_servers: builtins.set = builtins.set()
    old_mcp_configs: builtins.dict = {}
    old_mcp_provenance: builtins.dict = {}
    old_mcp_target_servers: builtins.dict = {}
    old_mcp_target_servers_present = True
    _lock_path = get_lockfile_path(ctx.apm_dir)
    if _lock_path.is_symlink() and not _lock_path.exists():
        raise LockfileSymlinkError(_lock_path)
    _existing_lock = LockFile.read(_lock_path)
    if _existing_lock:
        old_mcp_servers = builtins.set(_existing_lock.mcp_servers)
        old_mcp_configs = builtins.dict(_existing_lock.mcp_configs)
        old_mcp_provenance = builtins.dict(_existing_lock.mcp_config_provenance)
        old_mcp_target_servers = builtins.dict(_existing_lock.mcp_target_servers)
        old_mcp_target_servers_present = _existing_lock._mcp_target_servers_present

    # Enter the APM install path when there are deps, local .apm/ primitives
    # (#714), orphan deps to clean up, or replacement intent to persist.
    from apm_cli.core.scope import get_deploy_root as _get_deploy_root
    from apm_cli.deps.lockfile import _SELF_KEY as _LOCK_SELF_KEY
    from apm_cli.install.plan import lockfile_satisfies_replacements

    _cli_project_root = _get_deploy_root(ctx.scope)
    _has_orphan_deps_in_lock = bool(
        _existing_lock
        and not has_any_apm_deps
        and any(k != _LOCK_SELF_KEY for k in _existing_lock.dependencies)
    )
    from apm_cli.install.service_integration import ServiceReconciliation

    def _adopt(install_result: InstallResult) -> None:
        ctx.target_decision = install_result.target_decision
        ctx.exec_allow_map = install_result.exec_allow_map
        ctx.exec_allow_resolved = install_result.exec_allow_resolved
        ctx.mcp_policy_enforced = install_result.mcp_policy_enforced

    def _service_options(install_result: InstallResult | None) -> dict[str, Any]:
        if install_result is not None:
            _adopt(install_result)
        return dict(
            diagnostics=install_result.diagnostics if install_result is not None else None,
            explicit_target=ctx.target or ctx.runtime,
            target_decision=ctx.target_decision,
            active_package_keys=(
                install_result.active_package_keys if install_result is not None else None
            ),
            claude_native_keys=(
                install_result.claude_native_keys if install_result is not None else frozenset()
            ),
        )

    reconcile_services = ServiceReconciliation(
        ctx,
        _service_options,
        apm_package=apm_package,
        mcp_deps=mcp_deps,
        lock_path=_lock_path,
        existing_lock=_existing_lock,
        old_mcp_servers=old_mcp_servers,
        old_mcp_configs=old_mcp_configs,
        old_mcp_provenance=old_mcp_provenance,
        old_mcp_target_servers=old_mcp_target_servers,
        old_mcp_target_servers_present=old_mcp_target_servers_present,
        frozen_disposition=frozen_disposition,
    )
    # Reconciled before native registration commits the lockfile (#4329); --frozen writes none.
    if not frozen_disposition.withhold_lockfile_writes:
        pipeline_options["reconcile_services"] = reconcile_services
    apm_diagnostics = None
    install_result = None
    if should_install_apm and (
        has_any_apm_deps
        or _project_has_root_primitives(_cli_project_root)
        or _has_orphan_deps_in_lock
        or _local_cleanup_pending(_existing_lock)
        or not lockfile_satisfies_replacements(_existing_lock, apm_package.replace_rules)[0]
    ):
        if not APM_DEPS_AVAILABLE:
            logger.error("APM dependency system not available")
            logger.progress(f"Import error: {_APM_IMPORT_ERROR}")
            raise InstallFailureAlreadyRendered("APM dependency system not available")

        try:
            install_result = _install_apm_dependencies(
                apm_package, ctx.update, ctx.verbose, ctx.only_packages, **pipeline_options
            )
            if not isinstance(install_result, InstallResult):
                install_result = InstallResult(
                    installed_count=int(getattr(install_result, "installed_count", 0)),
                    diagnostics=getattr(install_result, "diagnostics", None),
                )
            apm_count = install_result.installed_count
            apm_diagnostics = install_result.diagnostics
            _adopt(install_result)
            if install_result.disposition not in {
                InstallDisposition.SUCCESS,
                InstallDisposition.PARTIAL_SUCCESS,
            }:
                ctx.install_result = install_result
                return apm_count, 0, 0, apm_diagnostics
        except (InsecureDependencyPolicyError, InstallFailureAlreadyRendered, click.UsageError):
            raise
        except Exception as e:
            raise render_apm_dependency_failure(e, logger, verbose=ctx.verbose) from e
    elif should_install_apm and not has_any_apm_deps:
        from apm_cli.install.helpers.no_work import settle_dependency_free

        settle_dependency_free(_cli_project_root, ctx.scope, apm_package, logger)

    service_result = reconcile_services.settle(install_result)
    ctx.target_decision = service_result.target_decision
    mcp_count = service_result.mcp_count
    lsp_count = service_result.lsp_count
    if install_result is not None and install_result.post_install is not None:
        install_result.post_install()
    if should_install_apm and install_result is None and not has_any_apm_deps:  # settled
        from apm_cli.install.helpers.no_work import retire_after_settle

        held = frozen_disposition.withhold_lockfile_writes  # --frozen: nothing personal
        retire_after_settle(_cli_project_root, ctx.scope, logger, held=held)

    # Local .apm/ integration already ran inside the package pipeline.

    from apm_cli.install.outcome import finalize_install_result

    command_result = install_result or InstallResult()
    command_result.installed_count = apm_count
    command_result.diagnostics = apm_diagnostics
    ctx.install_result = finalize_install_result(command_result, force=ctx.force)
    return apm_count, mcp_count, lsp_count, apm_diagnostics


# ---------------------------------------------------------------------------
# Install engine
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Pipeline entry point -- thin re-export preserving the patch path
# ``apm_cli.commands.install._install_apm_dependencies`` used by tests.
# The real implementation lives in ``apm_cli.install.pipeline`` (F2).
# ---------------------------------------------------------------------------
def _install_apm_dependencies(
    apm_package: "APMPackage",
    update_refs: bool = False,
    verbose: bool = False,
    only_packages: "builtins.list | None" = None,
    **options: Any,
) -> InstallResult:
    """Thin wrapper -- builds an :class:`InstallRequest` and delegates to
    :class:`apm_cli.install.service.InstallService`.

    Kept here so that ``@patch("apm_cli.commands.install._install_apm_dependencies")``
    continues to intercept calls from the Click handler.  The service
    itself is the typed Application Service entry point for any future
    programmatic callers.
    """
    if not APM_DEPS_AVAILABLE:
        raise RuntimeError("APM dependency system not available")

    from apm_cli.install.request import InstallRequest
    from apm_cli.install.service import InstallService

    request = InstallRequest(
        apm_package=apm_package,
        update_refs=update_refs,
        verbose=verbose,
        only_packages=only_packages,
        **options,
    )
    return InstallService().run(request)
