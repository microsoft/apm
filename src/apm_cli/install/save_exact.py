"""Select explicit Git releases before the journaled manifest merge."""

from dataclasses import replace

from apm_cli.deps.revision_pins import is_full_revision_pin
from apm_cli.deps.transport_selection import TransportSelector
from apm_cli.models.dependency.reference import DependencyReference
from apm_cli.policy.install_preflight import identity_policy_refuses

from .helpers.ref_reuse import maybe_resolve_git_semver
from .package_resolution import get_existing_dep_ref_for_identity
from .reference_support import _scoped_lockfile
from .registry_wiring import should_skip_github_probe_for_dep


def select_release(dep, entries, releases, registry, auth, protocol, logger, scope):
    """Keep the declared Git source while selecting against the CLI constraint."""
    identity = dep.get_identity()
    existing = get_existing_dep_ref_for_identity(
        entries, identity, dependency_reference_cls=DependencyReference
    )
    if existing is not None:
        dep = replace(existing, reference=dep.reference)
        if should_skip_github_probe_for_dep(dep, registry):
            lock = _scoped_lockfile(scope)
            row = lock.get_dependency(dep.get_unique_key()) if lock else None
            if (
                row
                and row.source in {None, "github", "git"}
                and row.depth == 1
                and not row.registry_prefix
                and not row.discovered_via
                and is_full_revision_pin(row.resolved_commit)
                and row.matches_replacement(dep)
            ):
                dep.source = "git"
    if (
        dep.is_local
        or dep.source == "registry"
        or dep.artifactory_prefix
        or dep.is_insecure
        or not dep.reference
        or dep.is_marketplace
        or should_skip_github_probe_for_dep(dep, registry)
    ):
        raise ValueError("--save-exact requires a direct Git range or release tag")
    if identity in releases:
        raise ValueError(f"Duplicate --save-exact selection for {identity}")
    if identity_policy_refuses(dep):
        raise ValueError(f"Policy denied {identity}")
    release = maybe_resolve_git_semver(
        dep_ref=dep,
        existing_lockfile=None,
        update_refs=True,
        auth_resolver=auth,
        protocol_pref=protocol,
        transport_selector=TransportSelector(),
        save_exact=True,
    )
    if (
        not release
        or not is_full_revision_pin(release.resolved_sha)
        or len(release.resolved_sha) != 40
    ):
        raise ValueError(f"No stable Git release for {identity}")
    releases[identity] = release
    logger.progress(f"--save-exact {identity}#{release.constraint} -> {release.resolved_tag}")
    return replace(dep, reference=release.resolved_tag)


def bind_release(dep, releases):
    """Use build_download_ref's immutable fetch pin, retaining the manifest tag."""
    selected = releases.get(dep.get_identity())
    if not selected or dep.reference != selected.resolved_tag:
        return None
    dep.fetch_commit = selected.resolved_sha
    # A bare release parses as semver. Reuse its exact tag even when a v-prefixed
    # release has the same version, and record only the saved constraint.
    if dep.ref_kind == "semver":
        return replace(selected, constraint=selected.resolved_tag)
    return None


def verify_releases(ctx):
    """Refuse a stale checkout or a tag moved between enumeration and fetch."""
    if not getattr(ctx, "exact_releases", None):
        return
    installed = {pkg.dep_ref.get_identity(): pkg for pkg in ctx.installed_packages}
    for identity, release in ctx.exact_releases.items():
        package = installed.get(identity)
        if package is None or package.resolved_commit != release.resolved_sha:
            raise ValueError(f"--save-exact could not verify {identity}#{release.resolved_tag}")
