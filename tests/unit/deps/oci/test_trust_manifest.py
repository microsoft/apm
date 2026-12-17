"""Manifest-level signature evidence (#6989 step 4).

Most envelopes are built by hand from the published formats (cosign simple
signing payload and ``dev.cosignproject.cosign/signature`` annotation; sigstore
protobuf-specs bundle v0.3; Notary Project JWS envelope with ``x5c``); every
signature is real, with keys and certificates generated in-test. The last
section verifies bytes made by the cosign and notation CLIs
(``tests/fixtures/oci/trust/cli/``).
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
from pathlib import Path

import pytest

pytest.importorskip("cryptography")

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import (
    Prehashed,
    decode_dss_signature,
)

from apm_cli.deps.oci.outcomes import OciError, OciOutcome
from apm_cli.deps.oci.trust import CryptoResultCache, TrustRule
from apm_cli.deps.oci.trust_manifest import (
    COSIGN_SIG_ARTIFACT,
    NOTARY_PAYLOAD,
    NOTATION_ARTIFACT,
    NOTATION_COSE,
    NOTATION_JWS,
    SIGSTORE_BUNDLE,
    SIMPLESIGNING,
    verify_manifest_evidence,
)
from tests.unit.deps.oci.test_trust_oms import (
    der,
    fingerprint,
    key_fingerprint,
    key_pem,
    pki,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-SPEC-oci-manifest-evidence")]

MANIFEST_MT = "application/vnd.oci.image.manifest.v1+json"
SUBJECT_BYTES = b'{"schemaVersion":2,"artifactType":"application/vnd.agentpackage.skill.v1"}'
DIGEST = "sha256:" + hashlib.sha256(SUBJECT_BYTES).hexdigest()
OTHER = "sha256:" + "e" * 64


def _d(b: bytes) -> str:
    return "sha256:" + hashlib.sha256(b).hexdigest()


def _b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


class FakeRegistry:
    """In-memory EvidenceSource that records every call."""

    def __init__(self):
        self.manifests, self.blobs, self.referrers, self.legacy, self.calls = {}, {}, [], None, []

    def blob(self, data: bytes, media_type: str, annotations: dict | None = None) -> dict:
        self.blobs[_d(data)] = data
        desc = {"mediaType": media_type, "digest": _d(data), "size": len(data)}
        if annotations:
            desc["annotations"] = annotations
        return desc

    def referrer(self, artifact_type: str, layers: list[dict], subject: str = DIGEST) -> str:
        cfg = self.blob(b"{}", "application/vnd.oci.empty.v1+json")
        raw = json.dumps(
            {
                "schemaVersion": 2,
                "mediaType": MANIFEST_MT,
                "artifactType": artifact_type,
                "config": cfg,
                "layers": layers,
                "subject": {
                    "mediaType": MANIFEST_MT,
                    "digest": subject,
                    "size": len(SUBJECT_BYTES),
                },
            }
        ).encode()
        self.manifests[_d(raw)] = raw
        self.referrers.append(
            {
                "mediaType": MANIFEST_MT,
                "digest": _d(raw),
                "size": len(raw),
                "artifactType": artifact_type,
            }
        )
        return _d(raw)

    def list_referrers(self, digest):
        self.calls.append(("referrers", digest))
        return list(self.referrers)

    def get_manifest(self, digest):
        self.calls.append(("manifest", digest))
        return self.manifests[digest]

    def get_blob(self, desc):
        self.calls.append(("blob", desc["digest"]))
        return self.blobs[desc["digest"]]

    def get_legacy_cosign_signature_manifest(self, digest):
        self.calls.append(("legacy", digest))
        return self.legacy


def cosign_layer(reg: FakeRegistry, key, binds: str = DIGEST) -> dict:
    payload = json.dumps(
        {
            "critical": {
                "identity": {"docker-reference": "registry.test/skills/demo"},
                "image": {"docker-manifest-digest": binds},
                "type": "cosign container image signature",
            },
            "optional": None,
        },
        separators=(",", ":"),
    ).encode()
    sig = key.sign(payload, ec.ECDSA(hashes.SHA256()))
    return reg.blob(
        payload,
        SIMPLESIGNING,
        {"dev.cosignproject.cosign/signature": base64.b64encode(sig).decode()},
    )


def keyed_rule(*keys) -> tuple[TrustRule, dict]:
    rule = TrustRule("registry.test/*", "manifest", keys=tuple(key_fingerprint(k) for k in keys))
    return rule, {key_fingerprint(k): key_pem(k) for k in keys}


# --------------------------------------------------------------------------- cosign simple signing


def test_cosign_referrer_signed_by_the_pinned_key_verifies_before_any_payload_fetch():
    reg, key = FakeRegistry(), ec.generate_private_key(ec.SECP256R1())
    reg.referrer(COSIGN_SIG_ARTIFACT, [cosign_layer(reg, key)])
    rule, pems = keyed_rule(key)

    ev = verify_manifest_evidence(reg, DIGEST, rule, public_keys=pems)

    assert (ev.outcome, ev.scheme, ev.signer) == (
        OciOutcome.OK,
        "cosign-simplesigning",
        key_fingerprint(key),
    )
    fetched = {d for kind, d in reg.calls if kind == "blob"}
    assert fetched == {d for d in reg.blobs if reg.blobs[d] != b"{}"}  # signature payload only


def test_cosign_signature_by_an_unpinned_key_is_missing_evidence_no_key():
    reg = FakeRegistry()
    reg.referrer(COSIGN_SIG_ARTIFACT, [cosign_layer(reg, ec.generate_private_key(ec.SECP256R1()))])
    rule, pems = keyed_rule(ec.generate_private_key(ec.SECP256R1()))

    ev = verify_manifest_evidence(reg, DIGEST, rule, public_keys=pems)

    assert ev.outcome is OciOutcome.MISSING_EVIDENCE
    assert "no-key" in ev.detail


def test_pem_filed_under_the_wrong_fingerprint_is_ignored():
    reg, signer = FakeRegistry(), ec.generate_private_key(ec.SECP256R1())
    reg.referrer(COSIGN_SIG_ARTIFACT, [cosign_layer(reg, signer)])
    pinned = ec.generate_private_key(ec.SECP256R1())
    rule = TrustRule("registry.test/*", "manifest", keys=(key_fingerprint(pinned),))

    ev = verify_manifest_evidence(
        reg, DIGEST, rule, public_keys={key_fingerprint(pinned): key_pem(signer)}
    )

    assert ev.outcome is OciOutcome.MISSING_EVIDENCE


def test_unrelated_referrers_are_ignored_and_named():
    reg, key = FakeRegistry(), ec.generate_private_key(ec.SECP256R1())
    reg.referrer("application/spdx+json", [reg.blob(b'{"spdx":1}', "application/spdx+json")])
    reg.referrer(COSIGN_SIG_ARTIFACT, [cosign_layer(reg, key, binds=OTHER)])
    rule, pems = keyed_rule(key)

    ev = verify_manifest_evidence(reg, DIGEST, rule, public_keys=pems)

    assert ev.outcome is OciOutcome.MISSING_EVIDENCE
    assert ev.detail.count("unrelated") == 2
    assert "spdx" in ev.detail and "another manifest digest" in ev.detail


def test_tampered_signature_payload_blob_is_refused():
    reg, key = FakeRegistry(), ec.generate_private_key(ec.SECP256R1())
    layer = cosign_layer(reg, key)
    reg.referrer(COSIGN_SIG_ARTIFACT, [layer])
    reg.blobs[layer["digest"]] = reg.blobs[layer["digest"]].replace(b"cosign", b"cosigm")
    rule, pems = keyed_rule(key)

    ev = verify_manifest_evidence(reg, DIGEST, rule, public_keys=pems)

    assert ev.outcome is OciOutcome.MISSING_EVIDENCE
    assert "signature-invalid" in ev.detail and "digest mismatch" in ev.detail


def test_legacy_cosign_tag_signature_verifies():
    reg, key = FakeRegistry(), ec.generate_private_key(ec.SECP256R1())
    layer = cosign_layer(reg, key)
    reg.legacy = json.dumps(
        {"schemaVersion": 2, "mediaType": MANIFEST_MT, "layers": [layer]}
    ).encode()
    rule, pems = keyed_rule(key)

    ev = verify_manifest_evidence(reg, DIGEST, rule, public_keys=pems)

    assert (ev.outcome, ev.scheme) == (OciOutcome.OK, "cosign-simplesigning-tag")


# --------------------------------------------------------------------------- sigstore bundle v0.3 (keyed)


def sigstore_layer(
    reg: FakeRegistry, key, hint: str, *, binds: str = DIGEST, keyless: bool = False
) -> dict:
    digest_bytes = bytes.fromhex(binds.split(":", 1)[1])
    sig = key.sign(digest_bytes, ec.ECDSA(Prehashed(hashes.SHA256())))
    material = {"certificate": {"rawBytes": "AAAA"}} if keyless else {"publicKey": {"hint": hint}}
    bundle = {
        "mediaType": SIGSTORE_BUNDLE,
        "verificationMaterial": {**material, "tlogEntries": []},
        "messageSignature": {
            "messageDigest": {
                "algorithm": "SHA2_256",
                "digest": base64.b64encode(digest_bytes).decode(),
            },
            "signature": base64.b64encode(sig).decode(),
        },
    }
    return reg.blob(json.dumps(bundle).encode(), SIGSTORE_BUNDLE)


def test_keyed_sigstore_bundle_verifies_without_a_tlog_entry():
    reg, key = FakeRegistry(), ec.generate_private_key(ec.SECP256R1())
    reg.referrer(SIGSTORE_BUNDLE, [sigstore_layer(reg, key, key_fingerprint(key))])
    rule, pems = keyed_rule(key)

    ev = verify_manifest_evidence(reg, DIGEST, rule, public_keys=pems)

    assert (ev.outcome, ev.scheme) == (OciOutcome.OK, "sigstore-bundle-v0.3")


def test_sigstore_bundle_naming_a_pinned_key_with_a_bad_signature_is_signature_invalid():
    reg, key = FakeRegistry(), ec.generate_private_key(ec.SECP256R1())
    impostor = ec.generate_private_key(ec.SECP256R1())
    reg.referrer(SIGSTORE_BUNDLE, [sigstore_layer(reg, impostor, key_fingerprint(key))])
    rule, pems = keyed_rule(key)

    ev = verify_manifest_evidence(reg, DIGEST, rule, public_keys=pems)

    assert ev.outcome is OciOutcome.MISSING_EVIDENCE
    assert "signature-invalid" in ev.detail


def test_keyless_sigstore_bundle_is_reported_as_unsupported_in_v1():
    reg, key = FakeRegistry(), ec.generate_private_key(ec.SECP256R1())
    reg.referrer(SIGSTORE_BUNDLE, [sigstore_layer(reg, key, "", keyless=True)])
    rule, pems = keyed_rule(key)

    ev = verify_manifest_evidence(reg, DIGEST, rule, public_keys=pems)

    assert ev.outcome is OciOutcome.MISSING_EVIDENCE
    assert "unsupported-format" in ev.detail and "keyless" in ev.detail


# --------------------------------------------------------------------------- Notation JWS


def notation_layer(reg: FakeRegistry, chain: list, leaf_key, *, target: str = DIGEST) -> dict:
    protected = {
        "alg": "ES384",
        "crit": ["io.cncf.notary.signingScheme"],
        "cty": NOTARY_PAYLOAD,
        "io.cncf.notary.signingScheme": "notary.x509",
        "io.cncf.notary.signingTime": "2026-12-17T22:00:00Z",
    }
    payload = {
        "targetArtifact": {"mediaType": MANIFEST_MT, "digest": target, "size": len(SUBJECT_BYTES)}
    }
    p64, pl64 = _b64u(json.dumps(protected).encode()), _b64u(json.dumps(payload).encode())
    r, s = decode_dss_signature(leaf_key.sign(f"{p64}.{pl64}".encode(), ec.ECDSA(hashes.SHA384())))
    env = {
        "payload": pl64,
        "protected": p64,
        "header": {"x5c": [base64.b64encode(der(c)).decode() for c in chain]},
        "signature": _b64u(r.to_bytes(48, "big") + s.to_bytes(48, "big")),
    }
    return reg.blob(json.dumps(env).encode(), NOTATION_JWS)


def test_notation_jws_chained_to_the_pinned_root_verifies():
    reg, p = FakeRegistry(), pki()
    reg.referrer(
        NOTATION_ARTIFACT,
        [notation_layer(reg, [p["leaf"][0], p["ica"][0], p["root"][0]], p["leaf"][1])],
    )

    ev = verify_manifest_evidence(
        reg, DIGEST, TrustRule("registry.test/*", "manifest", roots=(fingerprint(p["root"][0]),))
    )

    assert (ev.outcome, ev.scheme, ev.signer) == (OciOutcome.OK, "notation-jws", "CN=Test Signer")


def test_notation_jws_chained_to_another_root_is_signer_untrusted():
    reg, p, q = FakeRegistry(), pki(), pki()
    reg.referrer(
        NOTATION_ARTIFACT,
        [notation_layer(reg, [p["leaf"][0], p["ica"][0], p["root"][0]], p["leaf"][1])],
    )

    ev = verify_manifest_evidence(
        reg, DIGEST, TrustRule("registry.test/*", "manifest", roots=(fingerprint(q["root"][0]),))
    )

    assert ev.outcome is OciOutcome.SIGNER_UNTRUSTED
    assert "notation-jws" in ev.detail


def test_notation_for_another_artifact_is_unrelated():
    reg, p = FakeRegistry(), pki()
    reg.referrer(
        NOTATION_ARTIFACT,
        [
            notation_layer(
                reg, [p["leaf"][0], p["ica"][0], p["root"][0]], p["leaf"][1], target=OTHER
            )
        ],
    )

    ev = verify_manifest_evidence(
        reg, DIGEST, TrustRule("registry.test/*", "manifest", roots=(fingerprint(p["root"][0]),))
    )

    assert ev.outcome is OciOutcome.MISSING_EVIDENCE
    assert "unrelated" in ev.detail and "targetArtifact" in ev.detail


def test_notation_cose_is_a_reported_gap():
    reg = FakeRegistry()
    reg.referrer(NOTATION_ARTIFACT, [reg.blob(b"\xd2\x84cose", NOTATION_COSE)])

    ev = verify_manifest_evidence(
        reg, DIGEST, TrustRule("registry.test/*", "manifest", roots=("sha256:" + "a" * 64,))
    )

    assert ev.outcome is OciOutcome.MISSING_EVIDENCE
    assert "unsupported-format" in ev.detail and "COSE" in ev.detail


# --------------------------------------------------------------------------- discovery and cache


def test_cache_reuses_crypto_but_never_discovery(tmp_path):
    reg, key = FakeRegistry(), ec.generate_private_key(ec.SECP256R1())
    reg.referrer(COSIGN_SIG_ARTIFACT, [cosign_layer(reg, key)])
    rule, pems = keyed_rule(key)
    cache = CryptoResultCache(tmp_path)

    first = verify_manifest_evidence(reg, DIGEST, rule, public_keys=pems, cache=cache)
    second = verify_manifest_evidence(reg, DIGEST, rule, public_keys=pems, cache=cache)
    mirror = FakeRegistry()  # same digest, endpoint without referrers (copied without -r)
    third = verify_manifest_evidence(mirror, DIGEST, rule, public_keys=pems, cache=cache)

    assert (first.cached, second.cached) == (False, True)
    assert [k for k, _ in reg.calls].count("referrers") == 2
    assert third.outcome is OciOutcome.MISSING_EVIDENCE
    assert third.detail == "no manifest signature found"


def test_cache_entry_expires(tmp_path):
    reg, key = FakeRegistry(), ec.generate_private_key(ec.SECP256R1())
    reg.referrer(COSIGN_SIG_ARTIFACT, [cosign_layer(reg, key)])
    rule, pems = keyed_rule(key)
    cache = CryptoResultCache(tmp_path, ttl_s=60)

    verify_manifest_evidence(reg, DIGEST, rule, public_keys=pems, cache=cache, now=1_000_000.0)
    late = verify_manifest_evidence(
        reg, DIGEST, rule, public_keys=pems, cache=cache, now=1_000_061.0
    )

    assert (late.outcome, late.cached) == (OciOutcome.OK, False)


def test_unavailable_referrers_are_missing_evidence_but_insecure_transport_propagates():
    class Down(FakeRegistry):
        def __init__(self, outcome):
            super().__init__()
            self.outcome = outcome

        def list_referrers(self, digest):
            raise OciError(self.outcome, "registry said no")

    rule = TrustRule("registry.test/*", "manifest", keys=("sha256:" + "b" * 64,))

    ev = verify_manifest_evidence(Down(OciOutcome.NETWORK), DIGEST, rule)
    assert ev.outcome is OciOutcome.MISSING_EVIDENCE and "unavailable: network" in ev.detail
    with pytest.raises(OciError) as err:
        verify_manifest_evidence(Down(OciOutcome.INSECURE_TRANSPORT), DIGEST, rule)
    assert err.value.outcome is OciOutcome.INSECURE_TRANSPORT


# --------------------------------------------------------------------------- CLI-made fixtures

CLI_FIXTURES = Path(__file__).parents[3] / "fixtures" / "oci" / "trust" / "cli"
CLI_SUBJECT = "sha256:fbe717a3b7b6e9198fa4480e91c9c3e0c5bb21927f6bc2aca96a372bfa76e973"
CLI_NOW = dt.datetime(2027, 1, 1, tzinfo=dt.UTC).timestamp()


class LayoutRegistry:
    """EvidenceSource over an OCI image layout exported with ``oras cp -r``.

    Referrers are answered as the distribution spec requires: each manifest
    whose ``subject`` is the digest, with ``artifactType`` falling back to the
    config media type.
    """

    def __init__(self, name: str):
        self.root = CLI_FIXTURES / name
        self.index = json.loads((self.root / "index.json").read_text(encoding="utf-8"))

    def _blob(self, digest: str) -> bytes:
        return (self.root / "blobs" / "sha256" / digest.split(":", 1)[1]).read_bytes()

    def list_referrers(self, digest):
        found = []
        for path in sorted((self.root / "blobs" / "sha256").iterdir()):
            raw = path.read_bytes()
            try:
                manifest = json.loads(raw)
            except ValueError:
                continue
            if (
                isinstance(manifest, dict)
                and (manifest.get("subject") or {}).get("digest") == digest
            ):
                found.append(
                    {
                        "mediaType": manifest["mediaType"],
                        "digest": _d(raw),
                        "size": len(raw),
                        "artifactType": manifest.get("artifactType")
                        or manifest["config"]["mediaType"],
                    }
                )
        return found

    def get_manifest(self, digest):
        return self._blob(digest)

    def get_blob(self, desc):
        return self._blob(desc["digest"])

    def get_legacy_cosign_signature_manifest(self, digest):
        tag = "sha256-" + digest.split(":", 1)[1] + ".sig"
        for desc in self.index["manifests"]:
            if (desc.get("annotations") or {}).get("org.opencontainers.image.ref.name") == tag:
                return self._blob(desc["digest"])
        return None


def _cli_cosign_rule() -> tuple[TrustRule, dict]:
    pem = (CLI_FIXTURES / "cosign.pub").read_bytes()
    spki = serialization.load_pem_public_key(pem).public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    fp = "sha256:" + hashlib.sha256(spki).hexdigest()
    return TrustRule("localhost:5000/*", "manifest", keys=(fp,)), {fp: pem}


@pytest.mark.parametrize(
    ("layout", "scheme"),
    [
        ("cosign-simplesigning", "cosign-simplesigning-tag"),
        ("cosign-bundle", "sigstore-bundle-v0.3"),
    ],
)
def test_cosign_cli_signature_verifies(layout, scheme):
    rule, pems = _cli_cosign_rule()

    ev = verify_manifest_evidence(
        LayoutRegistry(layout), CLI_SUBJECT, rule, public_keys=pems, now=CLI_NOW
    )

    assert (ev.outcome, ev.scheme, ev.signer) == (OciOutcome.OK, scheme, rule.keys[0])


def test_notation_cli_jws_signature_verifies():
    """notation v1.3.2 sets no manifest artifactType; config.mediaType types it."""
    root = x509.load_pem_x509_certificate((CLI_FIXTURES / "notation-test-root.crt").read_bytes())
    rule = TrustRule("localhost:5000/*", "manifest", roots=(fingerprint(root),))

    ev = verify_manifest_evidence(
        LayoutRegistry("notation-jws"), CLI_SUBJECT, rule, anchor_certs=(der(root),), now=CLI_NOW
    )

    assert (ev.outcome, ev.scheme) == (OciOutcome.OK, "notation-jws")
    assert ev.signer.startswith("CN=APM Test Signer")


def test_cosign_signature_wrapped_at_64_columns_verifies_and_an_unpinned_one_is_no_key():
    """NGC's legacy .sig carries the base64 signature split by a newline, as cosign writes it."""
    reg, key = FakeRegistry(), ec.generate_private_key(ec.SECP256R1())
    layer = cosign_layer(reg, key)
    flat = layer["annotations"]["dev.cosignproject.cosign/signature"]
    layer["annotations"]["dev.cosignproject.cosign/signature"] = flat[:64] + "\n" + flat[64:] + "\n"
    reg.legacy = json.dumps(
        {"schemaVersion": 2, "mediaType": MANIFEST_MT, "layers": [layer]}
    ).encode()
    rule, pems = keyed_rule(key)

    ok = verify_manifest_evidence(reg, DIGEST, rule, public_keys=pems)
    unpinned = verify_manifest_evidence(
        reg, DIGEST, keyed_rule(ec.generate_private_key(ec.SECP256R1()))[0]
    )

    assert (ok.outcome, ok.scheme) == (OciOutcome.OK, "cosign-simplesigning-tag")
    assert unpinned.outcome is OciOutcome.MISSING_EVIDENCE
    assert "no-key" in unpinned.detail and "malformed" not in unpinned.detail
