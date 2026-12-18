"""In-payload OpenSSF Model Signing evidence for the OCI source (#6989 step 4).

NVIDIA's Agent Package Spec skills carry a sigstore bundle v0.3 (DSSE, in-toto
statement, predicate ``https://model_signing/signature/v1.0``) inside the
payload, e.g. ``payload/skill.oms.sig``. :func:`verify_oms_payload` checks it on
the decompressed payload held in memory, before anything is written:

1. the certificate chain (at most 3 certificates) validates to a pinned root
   under the signing end-entity policy (keyUsage digitalSignature required);
2. the DSSE PAE signature verifies with the leaf key (ECDSA);
3. the statement's resources are exactly the payload files (same names, same
   sha256), and the subject digest is sha256 over their raw digests sorted by
   name.

The crypto-result cache may skip steps 1 and 2 for the same bundle bytes,
anchor and policy; step 3 runs on every install.
"""

from __future__ import annotations

import base64
import hashlib
import json
from typing import Any

from apm_cli.deps.oci.outcomes import OciOutcome
from apm_cli.deps.oci.trust import (
    SIGNATURE_INVALID,
    UNSUPPORTED_FORMAT,
    CryptoResultCache,
    CryptoUnavailable,
    Evidence,
    TrustRule,
    ecdsa_verify,
    load_crypto,
    missing,
    sha256_fingerprint,
    untrusted,
    verify_chain,
)

SCHEME = "openssf-model-signing"
OMS_BUNDLE = "application/vnd.dev.sigstore.bundle.v0.3+json"
OMS_PREDICATE = "https://model_signing/signature/v1.0"
INTOTO = "application/vnd.in-toto+json"
DEFAULT_SIG_PATH = "skill.oms.sig"
_MAX_BUNDLE = 256 * 1024


class _Bad(Exception):
    def __init__(self, problem: str, why: str):
        super().__init__(f"{problem}: {why}")
        self.problem, self.why = problem, why


def _parse_bundle(raw: bytes) -> tuple[dict, bytes, bytes, list[bytes]]:
    """Return (statement, payload bytes, signature, chain DER) or raise _Bad."""
    if len(raw) > _MAX_BUNDLE:
        raise _Bad(SIGNATURE_INVALID, "bundle larger than 256 KiB")
    try:
        bundle = json.loads(raw)
        if bundle.get("mediaType") != OMS_BUNDLE:
            raise _Bad(UNSUPPORTED_FORMAT, f"bundle mediaType {bundle.get('mediaType')!r}")
        env = bundle["dsseEnvelope"]
        if env.get("payloadType") != INTOTO:
            raise _Bad(UNSUPPORTED_FORMAT, f"DSSE payloadType {env.get('payloadType')!r}")
        payload = base64.b64decode(env["payload"], validate=True)
        sigs = env.get("signatures") or []
        if len(sigs) != 1:
            raise _Bad(SIGNATURE_INVALID, f"expected 1 DSSE signature, got {len(sigs)}")
        sig = base64.b64decode(sigs[0]["sig"], validate=True)
        material = bundle.get("verificationMaterial") or {}
        certs = (material.get("x509CertificateChain") or {}).get("certificates") or []
        chain = [base64.b64decode(c["rawBytes"], validate=True) for c in certs]
        statement = json.loads(payload)
    except _Bad:
        raise
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        raise _Bad(SIGNATURE_INVALID, f"malformed bundle ({exc.__class__.__name__})") from None
    if not chain:
        raise _Bad(UNSUPPORTED_FORMAT, "bundle has no x509 certificate chain (keyless or key-only)")
    return statement, payload, sig, chain


def _covered_files(
    statement: dict, files: dict[str, bytes], sig_path: str, subject_name: str | None
) -> str:
    """The signed content digest; raise _Bad unless the statement covers exactly *files*.

    The digest is ``sha256:`` over the covered files' raw sha256 digests in name
    order: it names the signed files, not the layer, so a re-pack keeps it.
    """
    if statement.get("predicateType") != OMS_PREDICATE:
        raise _Bad(UNSUPPORTED_FORMAT, f"predicateType {statement.get('predicateType')!r}")
    resources = (statement.get("predicate") or {}).get("resources") or []
    claimed = {}
    for res in resources:
        if res.get("algorithm") != "sha256" or res.get("name") in claimed:
            raise _Bad(
                SIGNATURE_INVALID, f"resource {res.get('name')!r} is not a unique sha256 entry"
            )
        claimed[res["name"]] = res.get("digest")
    actual = {
        name: hashlib.sha256(data).hexdigest() for name, data in files.items() if name != sig_path
    }
    if set(claimed) != set(actual):
        diff = sorted(set(claimed) ^ set(actual))
        raise _Bad(SIGNATURE_INVALID, f"signed resources differ from the payload files: {diff[:5]}")
    changed = sorted(n for n in actual if actual[n] != claimed[n])
    if changed:
        raise _Bad(
            SIGNATURE_INVALID, f"payload files differ from their signed digests: {changed[:5]}"
        )
    subject_digest = hashlib.sha256(
        b"".join(bytes.fromhex(claimed[n]) for n in sorted(claimed))
    ).hexdigest()
    subjects = statement.get("subject") or []
    if len(subjects) != 1 or (subjects[0].get("digest") or {}).get("sha256") != subject_digest:
        raise _Bad(SIGNATURE_INVALID, "statement subject digest does not bind these resources")
    if subject_name is not None and subjects[0].get("name") != subject_name:
        raise _Bad(
            SIGNATURE_INVALID, f"statement subject {subjects[0].get('name')!r} != {subject_name!r}"
        )
    return "sha256:" + subject_digest


def _pae(payload: bytes) -> bytes:
    ptype = INTOTO.encode()
    return b"DSSEv1 %d %s %d %s" % (len(ptype), ptype, len(payload), payload)


def _crypto_step(
    c: Any,
    rule: TrustRule,
    raw: bytes,
    chain: list[bytes],
    payload: bytes,
    sig: bytes,
    anchor_certs: tuple[bytes, ...],
    cache: CryptoResultCache | None,
    now: float | None,
) -> Evidence | tuple[str, bool]:
    sig_obj = sha256_fingerprint(raw)
    if cache is not None:
        for root in rule.roots:
            signer = cache.get(CryptoResultCache.key(sig_obj, root, rule), now)
            if signer:
                return signer, True
    result = verify_chain(c, chain[0], chain[1:], rule, anchor_der=anchor_certs, now=now)
    if not result.ok:
        return untrusted(SCHEME, f"{SCHEME}: {result.detail}")
    leaf = c.x509.load_der_x509_certificate(chain[0])
    if not ecdsa_verify(c, leaf.public_key(), sig, _pae(payload)):
        return missing(
            [f"{SIGNATURE_INVALID}: DSSE signature does not verify with the leaf key"],
            "payload signature",
        )
    if cache is not None:
        cache.put(
            CryptoResultCache.key(sig_obj, result.anchor, rule),
            result.signer,
            result.not_after,
            now,
        )
    return result.signer, False


def verify_oms_payload(
    files: dict[str, bytes],
    sig_bundle_bytes: bytes | None,
    rule: TrustRule,
    *,
    sig_path: str = DEFAULT_SIG_PATH,
    subject_name: str | None = None,
    anchor_certs: tuple[bytes, ...] = (),
    cache: CryptoResultCache | None = None,
    now: float | None = None,
) -> Evidence:
    """Verify the in-payload OMS bundle against the decompressed *files*.

    *files* maps payload-relative paths (``SKILL.md``, ``references/api.md``)
    to bytes; the entry at *sig_path*, if present, is the bundle itself and is
    not a covered resource. Nothing is read from or written to disk.
    """
    if not sig_bundle_bytes:
        return missing([], "payload signature (no OMS bundle in the payload)")
    try:
        c = load_crypto()
    except CryptoUnavailable as exc:
        return exc.evidence()
    try:
        statement, payload, sig, chain = _parse_bundle(sig_bundle_bytes)
        subject_digest = _covered_files(statement, files, sig_path, subject_name)
    except _Bad as exc:
        return missing([f"{exc.problem}: {exc.why}"], "payload signature")
    step = _crypto_step(c, rule, sig_bundle_bytes, chain, payload, sig, anchor_certs, cache, now)
    if isinstance(step, Evidence):
        return step
    signer, cached = step
    return Evidence(
        OciOutcome.OK,
        f"{SCHEME}: {len(files) - (sig_path in files)} files signed by {signer}",
        scheme=SCHEME,
        signer=signer,
        cached=cached,
        subject_digest=subject_digest,
    )
