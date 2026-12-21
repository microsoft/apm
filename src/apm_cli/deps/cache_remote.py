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

from collections.abc import Callable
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
    if auth_resolver is None:
        return _cache_remote(dep_ref, _new_auth_resolver, cli_pref)
    return _cache_remote(dep_ref, lambda: auth_resolver, cli_pref)


class CacheRemotes:
    """:func:`cache_remote` for many dependencies, sharing one ``AuthResolver``.

    The resolver is built on the first dependency that needs one, never per lookup.
    """

    def __init__(self, auth_resolver: Any = None, cli_pref: Any = None) -> None:
        self._auth_resolver = auth_resolver
        self._cli_pref = cli_pref  # the writer's --ssh preference, so reads key alike

    def __call__(self, dep_ref: DependencyReference) -> str:
        return _cache_remote(dep_ref, self._resolver, self._cli_pref)

    def _resolver(self) -> Any:
        if self._auth_resolver is None:
            self._auth_resolver = _new_auth_resolver()
        return self._auth_resolver


def _new_auth_resolver() -> Any:
    from ..core.auth import AuthResolver

    return AuthResolver()


def _cache_remote(
    dep_ref: DependencyReference, resolver_of: Callable[[], Any], cli_pref: Any = None
) -> str:
    from ..utils.github_host import default_host
    from .host_backends import (
        backend_for,
        noted_ssh_reference,
        ssh_derived_https_port,
        ssh_flag_moves_port,
        ssh_port_reference,
    )
    from .transport_selection import ProtocolPreference, initial_transport_scheme

    # A lock row without its scheme, on a port an ssh:// source of this run declared,
    # is that SSH dependency: it keys the remote its install filled.
    dep_ref = noted_ssh_reference(dep_ref)
    canonical = dep_ref.to_github_url()
    # Only a shorthand whose port --ssh moves keys the SSH remote; every other --ssh
    # dependency keeps main's canonical cache key and remote (#7304), except Azure DevOps
    # which must key and contact its SSH remote when SSH is selected (#7307).
    prefer_ssh = ssh_flag_moves_port(dep_ref, prefer_ssh=cli_pref == ProtocolPreference.SSH)
    scheme = initial_transport_scheme(dep_ref, cli_pref)
    if dep_ref.artifactory_prefix or (
        initial_transport_scheme(dep_ref) != "ssh" and not prefer_ssh and scheme != "ssh"
    ):
        return canonical
    backend = backend_for(dep_ref, resolver_of(), fallback_host=dep_ref.host or default_host())
    if backend.kind == "ado" and scheme == "ssh":
        return backend.build_clone_ssh_url(ssh_port_reference(dep_ref, prefer_ssh=prefer_ssh))
    if initial_transport_scheme(dep_ref) != "ssh" and not prefer_ssh:
        return canonical
    if (
        backend.is_github_family
        and not ssh_derived_https_port(dep_ref)
        and not prefer_ssh
    ):
        return canonical
    return backend.build_clone_ssh_url(ssh_port_reference(dep_ref, prefer_ssh=prefer_ssh))
