"""Every persistent Git cache call keys and contacts one remote per dependency (#7269)."""

from __future__ import annotations

import pytest

from apm_cli.deps.cache_remote import cache_remote
from apm_cli.models.dependency.reference import DependencyReference

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-host-reference-coordinates")]


@pytest.mark.parametrize(
    ("declared", "remote"),
    [
        ("o/r", "https://github.com/o/r"),
        ("git@github.com:o/r.git", "https://github.com/o/r"),
        ("ssh://git@github.com/o/r.git", "https://github.com/o/r"),
        ("https://git.example.com:8443/team/repo.git", "https://git.example.com:8443/team/repo"),
        # A declared port keeps its transport: the cache never fills or looks up
        # through the HTTPS URL on that port.
        ("ssh://git@github.com:2222/o/r.git", "ssh://git@github.com:2222/o/r.git"),
        (
            "ssh://git@git.example.com:2222/team/repo.git",
            "ssh://git@git.example.com:2222/team/repo.git",
        ),
    ],
)
def test_one_remote_per_dependency(declared: str, remote: str) -> None:
    assert cache_remote(DependencyReference.parse(declared)) == remote


def test_a_lock_row_with_an_unrecovered_transport_stays_on_its_https_url() -> None:
    """A locked https://host:8443 row whose declaration was not recovered keeps no scheme:
    it may be a real HTTPS origin, so the cache never treats it as an SSH remote."""
    from dataclasses import replace

    row = replace(
        DependencyReference.parse("https://git.example.com:8443/team/repo.git"),
        explicit_scheme=None,
        transport_unknown=True,
    )

    assert cache_remote(row) == "https://git.example.com:8443/team/repo"


@pytest.fixture
def _fresh_ssh_origins():
    from apm_cli.core import ssh_origins

    saved = set(ssh_origins._ORIGINS)
    ssh_origins._ORIGINS.clear()
    yield ssh_origins._ORIGINS
    ssh_origins._ORIGINS.clear()
    ssh_origins._ORIGINS.update(saved)


def test_a_lock_row_on_a_port_an_ssh_source_declared_keys_its_ssh_remote(
    _fresh_ssh_origins,
) -> None:
    """The replay reads a scheme-less lock row: on a port an ssh:// source of the run
    declared, it keys the SSH remote the install filled, so the replay finds the cache."""
    from dataclasses import replace

    declared = DependencyReference.parse("ssh://git@git.noted.example:2222/team/repo.git")
    row = replace(declared, explicit_scheme=None, ssh_user=None, transport_unknown=True)

    assert (
        cache_remote(row)
        == cache_remote(declared)
        == "ssh://git@git.noted.example:2222/team/repo.git"
    )
    _fresh_ssh_origins.clear()
    assert cache_remote(row) == "https://git.noted.example:2222/team/repo"


def test_many_lookups_share_one_auth_resolver() -> None:
    """One resolver for every lookup, built only once a dependency needs it."""
    from apm_cli.deps.cache_remote import CacheRemotes

    remotes = CacheRemotes()
    assert remotes(DependencyReference.parse("o/r")) == "https://github.com/o/r"
    assert remotes._auth_resolver is None
    first = DependencyReference.parse("ssh://git@git.example.com:2222/team/r0.git")
    assert remotes(first) == "ssh://git@git.example.com:2222/team/r0.git"
    shared = remotes._auth_resolver
    for i in range(1, 3):
        ref = DependencyReference.parse(f"ssh://git@git.example.com:2222/team/r{i}.git")
        assert remotes(ref) == f"ssh://git@git.example.com:2222/team/r{i}.git"
    assert shared is not None and remotes._auth_resolver is shared
