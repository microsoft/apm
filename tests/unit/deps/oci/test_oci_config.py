"""User-scope OCI trust configuration (#6989 steps 5-7).

Trust anchors come only from ``$APM_HOME/oci.yml`` and fingerprint-named
material files; editing the YAML alone can never widen trust.
"""

from __future__ import annotations

import datetime as dt
import hashlib

import pytest

pytest.importorskip("cryptography")

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from apm_cli.deps.oci.config import add_trust, load_oci_settings, load_user_config
from apm_cli.deps.oci.outcomes import OciError, OciOutcome

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-SPEC-oci-user-trust-anchors")]


def _root_der() -> bytes:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Test Root")])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now)
        .not_valid_after(now + dt.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.DER)


def test_add_trust_stores_a_rule_and_its_root_and_settings_load_it(tmp_path):
    der = _root_der()
    fp = "sha256:" + hashlib.sha256(der).hexdigest()

    added = add_trust("reg.test/skills/*", "oms-payload", roots=[(der, fp)], home=tmp_path)
    settings = load_oci_settings(home=tmp_path)

    assert added.rule.roots == (fp,) and added.root_subjects == ("CN=Test Root",)
    assert (tmp_path / "oci-trust" / "roots" / fp.split(":")[1]).read_bytes() == der
    assert [r.path_glob for r in settings.trust_rules] == ["reg.test/skills/*"]
    assert settings.anchor_certs == (der,)


def test_a_root_file_swapped_after_pinning_is_ignored(tmp_path):
    der = _root_der()
    fp = "sha256:" + hashlib.sha256(der).hexdigest()
    add_trust("reg.test/*", "oms-payload", roots=[(der, fp)], home=tmp_path)
    (tmp_path / "oci-trust" / "roots" / fp.split(":")[1]).write_bytes(_root_der())

    settings = load_oci_settings(home=tmp_path)

    assert settings.anchor_certs == ()
    assert settings.trust_rules[0].roots == (fp,)


def test_root_with_another_fingerprint_is_refused_and_nothing_is_written(tmp_path):
    with pytest.raises(OciError) as err:
        add_trust(
            "reg.test/*", "oms-payload", roots=[(_root_der(), "sha256:" + "1" * 64)], home=tmp_path
        )

    assert err.value.outcome is OciOutcome.SIGNER_UNTRUSTED
    assert load_user_config(tmp_path) == {}


def test_plain_http_mirror_outside_loopback_is_refused(tmp_path):
    (tmp_path / "oci.yml").write_text("mirrors:\n  nvcr.io: [http://mirror.example.com]\n")

    with pytest.raises(OciError) as err:
        load_oci_settings(home=tmp_path)

    assert err.value.outcome is OciOutcome.INSECURE_TRANSPORT
    (tmp_path / "oci.yml").write_text(
        "mirrors:\n  nvcr.io: [http://127.0.0.1:5000, https://m.example.com]\n"
    )
    assert load_oci_settings(home=tmp_path).mirrors == {
        "nvcr.io": ("http://127.0.0.1:5000", "https://m.example.com")
    }


@pytest.mark.parametrize(
    ("text", "needle"),
    [
        ("trust: nope\n", "trust must be a list"),
        (
            "trust:\n  - path: x/*\n    evidence: signature\n    keys: [sha256:" + "a" * 64 + "]\n",
            "evidence must be",
        ),
        ("status:\n  on_unknown: maybe\n", "on_unknown"),
        ("- just a list\n", "must be a mapping"),
        ("status:\n  sources: {match: '*'}\n", "status.sources must be a list"),
        ("status:\n  sources:\n    - match: '*'\n      url: https://s.test/x\n", "{digest}"),
    ],
)
def test_malformed_config_is_a_configuration_error(tmp_path, text, needle):
    (tmp_path / "oci.yml").write_text(text)

    with pytest.raises(OciError) as err:
        load_oci_settings(home=tmp_path)

    assert err.value.outcome is OciOutcome.INVALID_REFERENCE
    assert needle in err.value.detail


@pytest.mark.promise("P-SPEC-oci-status-bad-record-blocks")
def test_a_status_source_outside_https_or_loopback_is_rejected_not_unavailable(tmp_path):
    from apm_cli.deps.oci.status import StatusEndpointRejected

    (tmp_path / "oci.yml").write_text(
        "status:\n  sources:\n    - match: 'reg.test/**'\n      url: http://s.example.com/{digest}\n"
    )
    source = load_oci_settings(home=tmp_path).status_source

    with pytest.raises(StatusEndpointRejected):
        source.fetch("reg.test/skills/x", "sha256:" + "a" * 64)
    assert source.fetch("other.test/skills/x", "sha256:" + "a" * 64) == []


@pytest.mark.parametrize(
    ("pattern", "covers"),
    [
        ("nvcr.io/nvidia/*", False),  # '*' never crosses '/' (Section 6.5)
        ("nvcr.io/nvidia/**", True),
        ("nvcr.io/nvidia/skills/*", True),
        ("nvcr.io/nvidia/skills/openfold3-n?m", False),  # '?' is literal
    ],
)
def test_trust_and_status_patterns_use_the_section_6_5_grammar(tmp_path, pattern, covers):
    """Spec round 2 F35: no fnmatch; one grammar for trust paths, refusals and status sources."""
    from apm_cli.deps.oci.org_policy import RefusedRule
    from apm_cli.deps.oci.status import StatusEndpointRejected
    from apm_cli.deps.oci.trust import TrustRule

    origin = "nvcr.io/nvidia/skills/openfold3-nim"
    (tmp_path / "oci.yml").write_text(
        f"status:\n  sources:\n    - match: '{pattern}'\n      url: http://s.example.com/{{digest}}\n"
    )
    source = load_oci_settings(home=tmp_path).status_source

    assert TrustRule(pattern, "manifest", keys=("sha256:" + "a" * 64,)).matches(origin) is covers
    assert RefusedRule(pattern, "refused").matches(origin) is covers
    if covers:  # a matched non-https, non-loopback source is refused, never contacted
        with pytest.raises(StatusEndpointRejected, match="only for loopback"):
            source.fetch(origin, "sha256:" + "a" * 64)
    else:
        assert source.fetch(origin, "sha256:" + "a" * 64) == []
