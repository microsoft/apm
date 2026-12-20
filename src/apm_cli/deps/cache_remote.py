"""The one remote the persistent Git cache keys and contacts for a dependency (#7269).

A writer that fills the cache from one URL and a reader that looks it up by
another miss each other, and a reader that misses fetches again from the URL it
asked with. Every persistent Git cache call (checkout, recorded refs, bare
lookups) asks :func:`cache_remote` for the same dependency, so they agree.

An SSH-declared dependency on a host whose HTTPS clone would differ (a host
other than the GitHub family and Azure DevOps, or any declared SSH port) keeps
its SSH URL, so a cold cache never tries another transport first (#3513);
every other dependency uses its canonical repository URL.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..models.dependency.reference import DependencyReference


def cache_remote(
    dep_ref: DependencyReference, auth_resolver: Any = None, cli_pref: Any = None
) -> str:
    """The URL the persistent Git cache keys and contacts for *dep_ref*.

    Under an SSH preference (``--ssh``) the cache contacts the SSH URL on every host,
    on the port :func:`host_backends.ssh_port_reference` picks (#7304).
    """
    from ..utils.github_host import default_host
    from .host_backends import backend_for, ssh_derived_https_port, ssh_port_reference
    from .transport_selection import ProtocolPreference, initial_transport_scheme

    canonical = dep_ref.to_github_url()
    prefer_ssh = cli_pref == ProtocolPreference.SSH and not dep_ref.explicit_scheme
    if dep_ref.artifactory_prefix or (
        initial_transport_scheme(dep_ref) != "ssh" and not prefer_ssh
    ):
        return canonical
    if auth_resolver is None:
        from ..core.auth import AuthResolver

        auth_resolver = AuthResolver()
    backend = backend_for(dep_ref, auth_resolver, fallback_host=dep_ref.host or default_host())
    if (
        (backend.is_github_family or backend.kind == "ado")
        and not ssh_derived_https_port(dep_ref)
        and not prefer_ssh
    ):
        return canonical
    return backend.build_clone_ssh_url(ssh_port_reference(dep_ref, prefer_ssh=prefer_ssh))
