"""Prepare positional Git and registry requests for the install manifest merge."""

import click

from apm_cli.models.dependency.reference import DependencyReference

from .insecure_policy import _format_insecure_dependency_requirements, _get_insecure_dependency_url
from .package_resolution import (
    apply_cli_skill_pin,
    dependency_reference_to_yaml_entry,
    propagate_existing_registry_source,
    user_scope_rejection_reason,
)
from .reference_support import _reject

save_exact_option = click.option(
    "--save-exact",
    is_flag=True,
    help="Save the stable release tag selected by each explicit Git range in apm.yml. Keeps exact tags and never widens the range. Supports -g.",
)


def exact_release_request(save_exact, packages, update, refresh, frozen, mcp_name, only):
    """Reject incompatible modes before bootstrap or local bundle dispatch."""
    if save_exact and (
        not packages
        or update
        or refresh
        or frozen
        or mcp_name
        or only == "mcp"
        or any(
            "/" not in p or "#" not in p or DependencyReference.is_local_path(p) for p in packages
        )
    ):
        raise click.UsageError(
            "--save-exact requires explicit direct Git ranges or release tags without --update, --refresh, --frozen or MCP-only installation"
        )
    return {} if save_exact else None


def prepare_requested_entry(
    dep_ref,
    current_deps,
    requested_entries,
    skill_subset,
    skill_subset_from_cli,
    structured,
    exact_releases,
    default_registry,
    auth_resolver,
    protocol_pref,
    logger,
    scope,
    dependency_reference_cls,
):
    """Resolve source and ref before serializing the merged skill selection."""
    canonical = dep_ref.to_canonical()
    identity = dep_ref.get_identity()
    existing_source_is_registry = propagate_existing_registry_source(
        dep_ref,
        current_deps,
        identity,
        dependency_reference_cls=dependency_reference_cls,
        logger=logger,
    )
    if exact_releases is not None:
        from .save_exact import select_release

        dep_ref = select_release(
            dep_ref,
            current_deps,
            exact_releases,
            default_registry,
            auth_resolver,
            protocol_pref,
            logger,
            scope,
        )
        canonical = dep_ref.to_canonical()
    apply_cli_skill_pin(
        dep_ref,
        skill_subset,
        skill_subset_from_cli,
        current_deps,
        requested_entries,
        dependency_reference_cls=dependency_reference_cls,
        logger=logger,
    )
    if exact_releases is not None and (default_registry or dep_ref.alias):
        requested_entries[canonical] = dependency_reference_to_yaml_entry(dep_ref)
    if structured:
        requested_entries.setdefault(canonical, dependency_reference_to_yaml_entry(dep_ref))
    return dep_ref, canonical, identity, existing_source_is_registry


def admit_requested_entry(
    dep_ref,
    package,
    canonical,
    requested_entries,
    invalid_outcomes,
    allow_insecure,
    skill_subset,
    scope,
    logger,
):
    """Apply transport and user-scope admission before the accessibility probe."""
    if dep_ref.is_insecure:
        if not allow_insecure:
            # The reason embeds the full URL; logger.error avoids the URL
            # rendering twice via logger.validation_fail's "{package} -- ".
            reason = _format_insecure_dependency_requirements(_get_insecure_dependency_url(dep_ref))
            invalid_outcomes.append((package, reason))
            if logger:
                logger.error(reason)
            return False
        dep_ref.allow_insecure = True
        requested_entries[canonical] = dep_ref.to_apm_yml_entry()

    scope_reject = user_scope_rejection_reason(dep_ref, scope)
    if scope_reject:
        _reject(invalid_outcomes, logger, package, scope_reject)
        return False

    if skill_subset and canonical not in requested_entries:
        requested_entries[canonical] = dep_ref.to_apm_yml_entry()

    return True
