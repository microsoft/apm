"""The oci:// dependency reference kind (#6989, promise: digest is the identity)."""

import pytest

from apm_cli.deps.oci.outcomes import OciError, OciOutcome, pilot_code
from apm_cli.deps.oci.reference import InvalidOciReference, parse_oci_reference
from apm_cli.models.apm_package import routes_unscoped_to_registry
from apm_cli.models.dependency.reference import DependencyReference

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-SPEC-oci-source-digest-identity")]

DIGEST = "sha256:00a7cce11baaea7b0153285d570aac4462117cda21b35a073b1a6901ab6f6a81"
NGC = f"oci://nvcr.io/nvidia/skills/openfold3-nim:0.1.0@{DIGEST}"


def test_pinned_reference_round_trips_through_apm_yml():
    dep = DependencyReference.parse(NGC)

    assert (dep.source, dep.host, dep.repo_url, dep.reference, dep.oci_tag) == (
        "oci",
        "nvcr.io",
        "nvidia/skills/openfold3-nim",
        DIGEST,
        "0.1.0",
    )
    assert dep.to_apm_yml_entry() == NGC
    assert str(dep) == NGC
    assert DependencyReference.parse(dep.to_apm_yml_entry()) == dep


def test_identity_ignores_tag_and_digest():
    tagged = DependencyReference.parse(NGC)
    other_pin = DependencyReference.parse(
        f"oci://nvcr.io/nvidia/skills/openfold3-nim@sha256:{'b' * 64}"
    )

    assert (
        tagged.get_identity() == other_pin.get_identity() == "nvcr.io/nvidia/skills/openfold3-nim"
    )


def test_registry_port_is_kept_and_scheme_case_folds():
    ref = parse_oci_reference(f"OCI://LocalHost:5000/team/skill@{DIGEST}")

    assert (ref.host, ref.port, ref.tag) == ("localhost", 5000, None)
    assert ref.resolved_url() == f"oci://localhost:5000/team/skill@{DIGEST}"


@pytest.mark.parametrize(
    "entry",
    [
        {"git": f"oci://nvcr.io/nvidia/skills/openfold3-nim@{DIGEST}"},
        {"git": f"OCI://nvcr.io/nvidia/skills/openfold3-nim@{DIGEST}", "ref": "main"},
        {"oci": f"oci://nvcr.io/nvidia/skills/openfold3-nim@{DIGEST}"},
    ],
)
def test_the_reserved_object_forms_of_an_oci_reference_are_refused(entry):
    """Spec F18 (req-oci-002): only the plain string form carries an oci:// reference."""
    with pytest.raises(ValueError):
        DependencyReference.parse_from_dict(entry)


def test_the_https_default_port_is_not_identity_but_a_loopback_443_is_kept():
    """Spec F9: ``:443`` is omitted from the identity; other ports are kept."""
    explicit = DependencyReference.parse(f"oci://NVCR.io:443/nvidia/skills/openfold3-nim@{DIGEST}")
    loopback = parse_oci_reference(f"oci://127.0.0.1:443/team/skill@{DIGEST}")

    assert explicit.get_unique_key() == DependencyReference.parse(NGC).get_unique_key()
    assert explicit.port is None
    assert (loopback.port, loopback.registry) == (443, "127.0.0.1:443")  # plain HTTP there


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ("oci://nvcr.io/nvidia/skills/openfold3-nim:0.1.0", "not pinned by digest"),
        (f"oci://nvcr.io@{DIGEST}", "no repository"),
        (f"oci://nvcr.io/Upper/case@{DIGEST}", "invalid repository"),
        (f"oci://nvcr.io/x@sha512:{'a' * 128}", "only sha256"),
        ("oci://nvcr.io/x@sha256:ABC", "malformed digest"),
        (f"oci://nvcr.io/x:-bad@{DIGEST}", "invalid tag"),
        (f"oci://nvcr.io/x#main@{DIGEST}", "cannot hold"),
        (f"oci://bad_host!/x@{DIGEST}", "invalid registry host"),
    ],
)
def test_malformed_references_are_refused_before_any_fetch(raw, message):
    with pytest.raises(InvalidOciReference, match=message):
        DependencyReference.parse(raw)


def test_credentials_in_the_registry_are_refused_without_echoing_them():
    with pytest.raises(InvalidOciReference) as caught:
        parse_oci_reference(f"oci://alice:s3cret@nvcr.io/x@{DIGEST}")

    assert "s3cret" not in str(caught.value)
    assert "alice" not in str(caught.value)


def test_a_default_registry_never_claims_an_oci_entry():
    assert routes_unscoped_to_registry(DependencyReference.parse(NGC)) is False


def test_only_the_four_pilot_codes_have_a_pilot_code():
    assert {o.value for o in OciOutcome if pilot_code(o)} == {
        "withdrawn",
        "unknown",
        "missing-evidence",
        "override-recorded",
    }
    assert OciError(OciOutcome.DIGEST_MISMATCH, "x").pilot_code is None
