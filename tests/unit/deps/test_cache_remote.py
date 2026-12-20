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
