"""GitLab direct-shorthand resolution for install package validation."""

from apm_cli.core.auth import AuthResolver
from apm_cli.install.errors import SshProbeConnectionError
from apm_cli.install.validation import _validate_package_exists
from apm_cli.models.apm_package import DependencyReference
from apm_cli.policy.install_preflight import identity_policy_refuses

_GITLAB_DIRECT_SHORTHAND_UNRESOLVED = (
    "Direct GitLab host/path did not resolve to a reachable repository with an "
    "installable package path. Use an explicit 'git' URL with a 'path' field "
    "for a deeper project or subdirectory."
)


def _try_resolve_gitlab_direct_shorthand(
    package: str,
    auth_resolver,
    verbose: bool = False,
):
    """Resolve GitLab host/path shorthand to the first reachable repo boundary."""
    if auth_resolver is None:
        auth_resolver = AuthResolver()

    parts = DependencyReference.split_gitlab_direct_shorthand_parts(package)
    if not parts:
        return None
    host, segments, ref = parts
    for (
        repo_url,
        virtual_suffix,
    ) in DependencyReference.iter_gitlab_direct_shorthand_boundary_candidates(segments):
        candidate = DependencyReference.from_gitlab_shorthand_probe(
            host, repo_url, virtual_suffix, ref
        )
        if identity_policy_refuses(candidate):
            return candidate
        try:
            reachable = _validate_package_exists(
                package,
                verbose=verbose,
                auth_resolver=auth_resolver,
                dep_ref=candidate,
            )
        except SshProbeConnectionError as exc:
            # Every candidate is on the same host: name the cause once and reject
            # only this package (the caller rejects on ValueError) (#7448).
            raise ValueError(str(exc)) from exc
        if reachable:
            return candidate
    return None
