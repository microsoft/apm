"""A request for a package apm.yml declares over SSH is probed over SSH (#7772)."""

from __future__ import annotations

import pytest

from apm_cli.deps.transport_selection import initial_transport_scheme
from apm_cli.install.skill_pin_identity import probe_reference
from apm_cli.models.apm_package import DependencyReference

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-outcome.transport_parity")]


@pytest.mark.parametrize(
    ("request_spec", "declared", "scheme", "port"),
    [
        ("acme/tools", {"git": "ssh://git@github.com/acme/tools.git"}, "ssh", None),
        (
            "gitea.example.org:2222/acme/tools",
            {"git": "ssh://deploy@gitea.example.org:2222/acme/tools.git"},
            "ssh",
            2222,
        ),
        ("gitlab.com/acme/tools", "git@gitlab.com:acme/tools.git", "ssh", None),
        ("acme/tools", {"git": "https://github.com/acme/tools.git"}, "https", None),
        ("acme/tools", "acme/tools", "https", None),
        ("acme/other", {"git": "ssh://git@github.com/acme/tools.git"}, "https", None),
        ("https://github.com/acme/tools.git", "git@github.com:acme/tools.git", "https", None),
    ],
    ids=[
        "declared-ssh",
        "declared-ssh-port-user",
        "declared-scp",
        "declared-https",
        "declared-shorthand",
        "other-package",
        "request-names-https",
    ],
)
def test_probe_reference_takes_the_declared_ssh_transport(
    request_spec: str, declared, scheme: str, port: int | None
) -> None:
    dep_ref = DependencyReference.parse(request_spec)

    probed = probe_reference(dep_ref, None, [declared])

    assert initial_transport_scheme(probed) == scheme
    assert probed.port == port
    assert dep_ref.explicit_scheme == DependencyReference.parse(request_spec).explicit_scheme
    if port is not None:
        assert probed.ssh_user == "deploy"


def test_probe_reference_keeps_the_declared_ref_and_ssh_under_a_registry() -> None:
    """With a default registry the declared git entry also supplies the ref (#7646)."""
    declared = DependencyReference.parse_from_dict(
        {"git": "ssh://git@github.com/acme/tools.git", "ref": "v1"}
    )
    dep_ref = DependencyReference.parse("acme/tools")

    probed = probe_reference(dep_ref, declared, [])

    assert (initial_transport_scheme(probed), probed.reference) == ("ssh", "v1")
    assert (dep_ref.explicit_scheme, dep_ref.reference) == (None, None)


def test_probe_reference_keeps_a_catalog_request_on_its_own_source() -> None:
    """A request a catalog resolved names its own source: it does not borrow the
    SSH transport of an apm.yml entry for the same package."""
    dep_ref = DependencyReference.parse("acme/tools")

    probed = probe_reference(
        dep_ref,
        None,
        [{"git": "ssh://git@github.com/acme/tools.git"}],
        catalog_source=True,
    )

    assert initial_transport_scheme(probed) == "https"
    assert probed.explicit_scheme is None
    assert probed.port is None
