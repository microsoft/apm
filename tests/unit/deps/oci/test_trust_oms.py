"""In-payload OpenSSF Model Signing evidence (#6989 step 4).

Real signatures only: the NGC openfold3-nim payload (NVIDIA's own bundle) is the
positive control, and synthetic chains are generated in-test with
``cryptography``. This module also holds the small PKI builders the other trust
tests import.
"""

from __future__ import annotations

import base64
import datetime as dt
import gzip
import hashlib
import io
import json
import tarfile
from pathlib import Path

import pytest

pytest.importorskip("cryptography")

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from apm_cli.deps.oci.outcomes import OciOutcome
from apm_cli.deps.oci.trust import CryptoResultCache, TrustRule
from apm_cli.deps.oci.trust_oms import verify_oms_payload

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-SPEC-oci-oms-payload-evidence")]

FIXTURE = Path(__file__).resolve().parents[3] / "fixtures" / "oci" / "trust" / "ngc-openfold3-nim"
NGC_LAYER_DIGEST = "d0a18f6bfdb0150be1173609ab88362ecdcc2bca62f65f8c73bfda0bd7ccf402"
NGC_ROOT = "sha256:6f1bb875b77aea3fc878a7a3237497235c53657601375c0ef4bdcde69e843782"
NGC_NOW = dt.datetime(2026, 12, 17, 21, 0, tzinfo=dt.UTC).timestamp()
INTOTO = "application/vnd.in-toto+json"

# --------------------------------------------------------------------------- PKI builders (shared)


def der(cert: x509.Certificate) -> bytes:
    return cert.public_bytes(serialization.Encoding.DER)


def fingerprint(cert: x509.Certificate) -> str:
    return "sha256:" + hashlib.sha256(der(cert)).hexdigest()


def key_fingerprint(key) -> str:
    spki = key.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return "sha256:" + hashlib.sha256(spki).hexdigest()


def key_pem(key) -> bytes:
    return key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )


def _name(cn: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])


def issue(
    cn: str,
    issuer=None,
    *,
    ca: bool,
    curve=None,
    digital_signature: bool = True,
    eku=None,
    ocsp_url: str | None = None,
    days: int = 365,
):
    """Return (cert, key). *issuer* is (cert, key) or None for a self-signed root."""
    key = ec.generate_private_key(curve or ec.SECP384R1())
    now = dt.datetime.now(dt.UTC)
    issuer_cert, issuer_key = issuer if issuer else (None, key)
    b = (
        x509.CertificateBuilder()
        .subject_name(_name(cn))
        .issuer_name(issuer_cert.subject if issuer_cert else _name(cn))
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=days))
        .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_key.public_key()),
            critical=False,
        )
        .add_extension(
            x509.KeyUsage(
                digital_signature=digital_signature if not ca else False,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=ca,
                crl_sign=ca,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
    )
    if eku:
        b = b.add_extension(x509.ExtendedKeyUsage(eku), critical=False)
    if ocsp_url:
        b = b.add_extension(
            x509.AuthorityInformationAccess(
                [
                    x509.AccessDescription(
                        x509.AuthorityInformationAccessOID.OCSP,
                        x509.UniformResourceIdentifier(ocsp_url),
                    )
                ]
            ),
            critical=False,
        )
    return b.sign(issuer_key, hashes.SHA384()), key


def pki(**leaf_kw):
    """root -> ica -> leaf; returns dict of (cert, key)."""
    root = issue("Test Root CA", ca=True)
    ica = issue("Test ICA", root, ca=True)
    leaf = issue("Test Signer", ica, ca=False, **leaf_kw)
    return {"root": root, "ica": ica, "leaf": leaf}


# --------------------------------------------------------------------------- OMS builders


def pae(payload: bytes) -> bytes:
    t = INTOTO.encode()
    return b"DSSEv1 %d %s %d %s" % (len(t), t, len(payload), payload)


def oms_bundle(
    files: dict[str, bytes], leaf_key, chain: list[x509.Certificate], name: str = "test-skill"
) -> bytes:
    resources = [
        {"name": n, "digest": hashlib.sha256(files[n]).hexdigest(), "algorithm": "sha256"}
        for n in sorted(files)
    ]
    subject = hashlib.sha256(b"".join(bytes.fromhex(r["digest"]) for r in resources)).hexdigest()
    statement = {
        "_type": "https://in-toto.io/Statement/v1",
        "subject": [{"name": name, "digest": {"sha256": subject}}],
        "predicateType": "https://model_signing/signature/v1.0",
        "predicate": {
            "serialization": {"method": "files", "hash_type": "sha256"},
            "resources": resources,
        },
    }
    payload = json.dumps(statement).encode()
    sig = leaf_key.sign(pae(payload), ec.ECDSA(hashes.SHA384()))
    return json.dumps(
        {
            "mediaType": "application/vnd.dev.sigstore.bundle.v0.3+json",
            "verificationMaterial": {
                "x509CertificateChain": {
                    "certificates": [{"rawBytes": base64.b64encode(der(c)).decode()} for c in chain]
                },
                "tlogEntries": [],
            },
            "dsseEnvelope": {
                "payload": base64.b64encode(payload).decode(),
                "payloadType": INTOTO,
                "signatures": [{"sig": base64.b64encode(sig).decode()}],
            },
        }
    ).encode()


def ngc_files() -> dict[str, bytes]:
    raw = (FIXTURE / "layer.tar.gz").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == NGC_LAYER_DIGEST
    out = {}
    with tarfile.open(fileobj=io.BytesIO(gzip.decompress(raw))) as tf:
        for m in tf:
            if m.isreg():
                out[m.name.removeprefix("payload/")] = tf.extractfile(m).read()
    return out


FILES = {"SKILL.md": b"---\nname: test-skill\n---\nbody\n", "references/api.md": b"api\n"}


# --------------------------------------------------------------------------- NGC positive control


def test_ngc_payload_verifies_to_the_pinned_nvidia_root():
    files = ngc_files()
    rule = TrustRule("nvcr.io/nvidia/skills/*", "oms-payload", roots=(NGC_ROOT,))

    ev = verify_oms_payload(
        files, files["skill.oms.sig"], rule, subject_name="openfold3-nim", now=NGC_NOW
    )

    assert (ev.outcome, ev.scheme) == (OciOutcome.OK, "openssf-model-signing")
    assert ev.signer == "CN=NVIDIA Agent Skills Signing 001,O=NVIDIA Corporation,C=US"
    assert "11 files" in ev.detail


def test_ngc_payload_with_an_unpinned_root_is_signer_untrusted():
    files = ngc_files()
    rule = TrustRule("nvcr.io/*", "oms-payload", roots=("sha256:" + "1" * 64,))

    ev = verify_oms_payload(files, files["skill.oms.sig"], rule, now=NGC_NOW)

    assert ev.outcome is OciOutcome.SIGNER_UNTRUSTED
    assert "pinned root" in ev.detail


def test_ngc_payload_with_one_changed_byte_is_missing_evidence():
    files = ngc_files()
    files["SKILL.md"] = files["SKILL.md"].replace(b"OpenFold3", b"OpenFold4", 1)
    rule = TrustRule("nvcr.io/*", "oms-payload", roots=(NGC_ROOT,))

    ev = verify_oms_payload(files, files["skill.oms.sig"], rule, now=NGC_NOW)

    assert ev.outcome is OciOutcome.MISSING_EVIDENCE
    assert "signature-invalid" in ev.detail and "SKILL.md" in ev.detail


def test_ngc_payload_with_an_extra_file_is_missing_evidence():
    files = ngc_files()
    files["scripts/run.sh"] = b"#!/bin/sh\n"
    rule = TrustRule("nvcr.io/*", "oms-payload", roots=(NGC_ROOT,))

    ev = verify_oms_payload(files, files["skill.oms.sig"], rule, now=NGC_NOW)

    assert ev.outcome is OciOutcome.MISSING_EVIDENCE
    assert "scripts/run.sh" in ev.detail


# --------------------------------------------------------------------------- synthetic chains


def test_synthetic_chain_verifies_and_subject_pin_is_enforced():
    p = pki()
    bundle = oms_bundle(FILES, p["leaf"][1], [p["leaf"][0], p["ica"][0], p["root"][0]])
    ok_rule = TrustRule(
        "r/*",
        "oms-payload",
        roots=(fingerprint(p["root"][0]),),
        signer_subjects=("CN=Test Signer",),
    )
    other = TrustRule(
        "r/*",
        "oms-payload",
        roots=(fingerprint(p["root"][0]),),
        signer_subjects=("CN=Someone Else",),
    )

    assert verify_oms_payload(FILES, bundle, ok_rule).outcome is OciOutcome.OK
    denied = verify_oms_payload(FILES, bundle, other)
    assert denied.outcome is OciOutcome.SIGNER_UNTRUSTED
    assert "signer subjects" in denied.detail


def test_root_supplied_by_local_policy_when_the_bundle_omits_it():
    p = pki()
    bundle = oms_bundle(FILES, p["leaf"][1], [p["leaf"][0], p["ica"][0]])
    rule = TrustRule("r/*", "oms-payload", roots=(fingerprint(p["root"][0]),))

    assert verify_oms_payload(FILES, bundle, rule).outcome is OciOutcome.SIGNER_UNTRUSTED
    assert (
        verify_oms_payload(FILES, bundle, rule, anchor_certs=(der(p["root"][0]),)).outcome
        is OciOutcome.OK
    )


def test_chain_longer_than_three_certificates_is_refused():
    root = issue("Root", ca=True)
    ica1 = issue("ICA 1", root, ca=True)
    ica2 = issue("ICA 2", ica1, ca=True)
    leaf = issue("Leaf", ica2, ca=False)
    bundle = oms_bundle(FILES, leaf[1], [leaf[0], ica2[0], ica1[0], root[0]])

    ev = verify_oms_payload(
        FILES, bundle, TrustRule("r/*", "oms-payload", roots=(fingerprint(root[0]),))
    )

    assert ev.outcome is OciOutcome.SIGNER_UNTRUSTED
    assert "4 certificates (max 3)" in ev.detail


def test_leaf_without_digital_signature_key_usage_is_refused():
    p = pki(digital_signature=False)
    bundle = oms_bundle(FILES, p["leaf"][1], [p["leaf"][0], p["ica"][0], p["root"][0]])

    ev = verify_oms_payload(
        FILES, bundle, TrustRule("r/*", "oms-payload", roots=(fingerprint(p["root"][0]),))
    )

    assert ev.outcome is OciOutcome.SIGNER_UNTRUSTED
    assert "path validation failed" in ev.detail


def test_leaf_for_tls_only_is_refused():
    p = pki(eku=[x509.ExtendedKeyUsageOID.SERVER_AUTH])
    bundle = oms_bundle(FILES, p["leaf"][1], [p["leaf"][0], p["ica"][0], p["root"][0]])

    ev = verify_oms_payload(
        FILES, bundle, TrustRule("r/*", "oms-payload", roots=(fingerprint(p["root"][0]),))
    )

    assert ev.outcome is OciOutcome.SIGNER_UNTRUSTED


def test_signature_by_another_key_is_missing_evidence():
    p = pki()
    impostor = ec.generate_private_key(ec.SECP384R1())
    bundle = oms_bundle(FILES, impostor, [p["leaf"][0], p["ica"][0], p["root"][0]])

    ev = verify_oms_payload(
        FILES, bundle, TrustRule("r/*", "oms-payload", roots=(fingerprint(p["root"][0]),))
    )

    assert ev.outcome is OciOutcome.MISSING_EVIDENCE
    assert "signature-invalid" in ev.detail


def test_expired_signer_is_refused_at_validation_time():
    p = pki()
    bundle = oms_bundle(FILES, p["leaf"][1], [p["leaf"][0], p["ica"][0], p["root"][0]])
    later = (dt.datetime.now(dt.UTC) + dt.timedelta(days=400)).timestamp()

    ev = verify_oms_payload(
        FILES,
        bundle,
        TrustRule("r/*", "oms-payload", roots=(fingerprint(p["root"][0]),)),
        now=later,
    )

    assert ev.outcome is OciOutcome.SIGNER_UNTRUSTED


def test_absent_bundle_is_missing_evidence():
    ev = verify_oms_payload(
        FILES, None, TrustRule("r/*", "oms-payload", roots=("sha256:" + "a" * 64,))
    )

    assert ev.outcome is OciOutcome.MISSING_EVIDENCE
    assert "no OMS bundle" in ev.detail


def test_crypto_cache_reuses_only_the_signature_check(tmp_path):
    p = pki()
    bundle = oms_bundle(FILES, p["leaf"][1], [p["leaf"][0], p["ica"][0], p["root"][0]])
    rule = TrustRule("r/*", "oms-payload", roots=(fingerprint(p["root"][0]),))
    cache = CryptoResultCache(tmp_path / "state")

    first = verify_oms_payload(FILES, bundle, rule, cache=cache)
    assert not (tmp_path / "state" / "oci-trust-cache.json").exists()  # held until commit
    assert cache.commit() is True
    second = verify_oms_payload(FILES, bundle, rule, cache=CryptoResultCache(tmp_path / "state"))
    tampered = dict(FILES, **{"SKILL.md": b"changed\n"})
    third = verify_oms_payload(tampered, bundle, rule, cache=CryptoResultCache(tmp_path / "state"))

    assert (first.outcome, first.cached) == (OciOutcome.OK, False)
    assert (second.outcome, second.cached) == (OciOutcome.OK, True)
    assert third.outcome is OciOutcome.MISSING_EVIDENCE
    assert (tmp_path / "state" / "oci-trust-cache.json").exists()
