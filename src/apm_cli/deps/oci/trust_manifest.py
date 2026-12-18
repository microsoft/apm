"""Manifest-level signature evidence for the OCI source (#6989 step 4).

:func:`verify_manifest_evidence` decides whether a signature over the
artifact's MANIFEST digest satisfies a :class:`TrustRule`. It runs right after
the manifest and BEFORE the config or layer are fetched, so a refused artifact
costs no payload download.

Accepted envelopes (one acceptable candidate is enough; unrelated referrers,
other artifact types, other subjects and unpinned keys are ignored and named):

* cosign simple signing, as an OCI 1.1 referrer or under the legacy
  ``sha256-<hex>.sig`` tag, verified with a pinned public key;
* sigstore bundle v0.3, keyed (``verificationMaterial.publicKey``), with a
  ``messageSignature`` over the manifest digest or a DSSE in-toto statement
  whose subject is the digest. No transparency-log entry is required in v1;
  keyless (certificate) bundles are reported as an unsupported format;
* Notation JWS (``notary.x509`` signing scheme), ECDSA or RSA-PSS, with the
  ``x5c`` chain validated to a pinned root. Notation COSE envelopes are
  reported as an unsupported format (gap).

Evidence discovery is never cached; only the cryptographic step is
(:class:`CryptoResultCache`).
"""

from __future__ import annotations

import base64
import datetime
import json
import time
from typing import Any, Protocol

from apm_cli.deps.oci.outcomes import OciError, OciOutcome
from apm_cli.deps.oci.trust import (
    NO_KEY,
    SIGNATURE_INVALID,
    UNRELATED,
    UNSUPPORTED_FORMAT,
    CryptoResultCache,
    CryptoUnavailable,
    Evidence,
    TrustRule,
    ecdsa_verify,
    load_crypto,
    load_pinned_keys,
    missing,
    sha256_fingerprint,
    untrusted,
    verify_chain,
)

COSIGN_SIG_ARTIFACT = "application/vnd.dev.cosign.artifact.sig.v1+json"
SIMPLESIGNING = "application/vnd.dev.cosign.simplesigning.v1+json"
COSIGN_SIG_ANNOTATION = "dev.cosignproject.cosign/signature"
SIGSTORE_BUNDLE = "application/vnd.dev.sigstore.bundle.v0.3+json"
NOTATION_ARTIFACT = "application/vnd.cncf.notary.signature"
NOTATION_JWS = "application/jose+json"
NOTATION_COSE = "application/cose"
INTOTO = "application/vnd.in-toto+json"
NOTARY_PAYLOAD = "application/vnd.cncf.notary.payload.v1+json"
_NOTARY_CRIT = {
    "io.cncf.notary.signingScheme",
    "io.cncf.notary.expiry",
    "io.cncf.notary.authenticSigningTime",
}
_MAX_ENVELOPE = 256 * 1024


class EvidenceSource(Protocol):
    """What the verifier needs from a registry client (step 2 provides it)."""

    def list_referrers(self, digest: str) -> list[dict]: ...

    def get_manifest(self, digest: str) -> bytes: ...

    def get_blob(self, descriptor: dict) -> bytes: ...

    def get_legacy_cosign_signature_manifest(self, digest: str) -> bytes | None: ...


class _Reject(Exception):
    def __init__(self, problem: str, why: str):
        super().__init__(f"{problem}: {why}")
        self.problem, self.why = problem, why


class _Untrusted(Exception):
    """A valid signature by a signer the rule does not trust."""


class _Ctx:
    def __init__(self, c: Any, digest: str, rule: TrustRule, keys: dict, cache, anchors, now):
        self.c, self.digest, self.rule, self.keys = c, digest, rule, keys
        self.cache, self.anchors, self.now = cache, anchors, now


def _b64(s: str) -> bytes:
    # cosign wraps the signature annotation at 64 columns (NGC ships "...\n...").
    return base64.b64decode("".join(s.split()), validate=True)


def _b64url(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _checked_blob(source: EvidenceSource, desc: dict) -> bytes:
    data = source.get_blob(desc)
    if len(data) > _MAX_ENVELOPE or len(data) != desc.get("size"):
        raise _Reject(SIGNATURE_INVALID, f"blob {str(desc.get('digest'))[:19]} size mismatch")
    if sha256_fingerprint(data) != desc.get("digest"):
        raise _Reject(SIGNATURE_INVALID, f"blob {str(desc.get('digest'))[:19]} digest mismatch")
    return data


def _cached(ctx: _Ctx, sig_obj: str, anchor: str) -> str | None:
    if ctx.cache is None:
        return None
    return ctx.cache.get(CryptoResultCache.key(sig_obj, anchor, ctx.rule), ctx.now)


def _remember(ctx: _Ctx, sig_obj: str, anchor: str, signer: str, not_after=None) -> None:
    if ctx.cache is not None:
        ctx.cache.put(CryptoResultCache.key(sig_obj, anchor, ctx.rule), signer, not_after, ctx.now)


def _keyed_verify(ctx: _Ctx, sig_obj: str, verify_one) -> tuple[str, bool]:
    """Try every pinned key; return (signer fingerprint, cached)."""
    if not ctx.keys:
        raise _Reject(NO_KEY, "the rule pins no public key material for keyed signatures")
    for fp in ctx.keys:
        if _cached(ctx, sig_obj, fp) is not None:
            return fp, True
    for fp, key in ctx.keys.items():
        if verify_one(key):
            _remember(ctx, sig_obj, fp, fp)
            return fp, False
    raise _Reject(NO_KEY, "not signed by any pinned key (or the signature is invalid)")


# --------------------------------------------------------------------------- cosign simple signing


def _simple_signing_verifier(c: Any, sig: bytes, payload: bytes):
    """cosign signs SHA-256 by default; accept the curve-matched hash too."""

    def verify(key: Any) -> bool:
        return ecdsa_verify(c, key, sig, payload, c.hashes.SHA256()) or ecdsa_verify(
            c, key, sig, payload
        )

    return verify


def _cosign_layers(ctx: _Ctx, source: EvidenceSource, manifest: dict) -> tuple[str, bool]:
    layers = [x for x in manifest.get("layers") or [] if x.get("mediaType") == SIMPLESIGNING]
    if not layers:
        raise _Reject(UNRELATED, "no simple-signing layer")
    last = _Reject(UNRELATED, "no layer binds this digest")
    for layer in layers:
        try:
            payload = _checked_blob(source, layer)
            crit = json.loads(payload).get("critical") or {}
            if crit.get("type") != "cosign container image signature":
                raise _Reject(UNRELATED, "payload is not a cosign image signature")
            if (crit.get("image") or {}).get("docker-manifest-digest") != ctx.digest:
                raise _Reject(UNRELATED, "payload binds another manifest digest")
            sig = _b64((layer.get("annotations") or {}).get(COSIGN_SIG_ANNOTATION, ""))
            return _keyed_verify(
                ctx,
                f"{layer['digest']}|{sha256_fingerprint(sig)}",
                _simple_signing_verifier(ctx.c, sig, payload),
            )
        except (ValueError, TypeError, AttributeError) as exc:
            last = _Reject(
                SIGNATURE_INVALID, f"malformed simple-signing layer ({exc.__class__.__name__})"
            )
        except _Reject as exc:
            last = exc
    raise last


# --------------------------------------------------------------------------- sigstore bundle v0.3


def _statement_binds(ctx: _Ctx, payload: bytes) -> None:
    stmt = json.loads(payload)
    want = ctx.digest.split(":", 1)[1]
    if not any((s.get("digest") or {}).get("sha256") == want for s in stmt.get("subject") or []):
        raise _Reject(UNRELATED, "in-toto statement subject is not this digest")


def _pae(payload_type: str, payload: bytes) -> bytes:
    ptype = payload_type.encode()
    return b"DSSEv1 %d %s %d %s" % (len(ptype), ptype, len(payload), payload)


def _bundle_content(ctx: _Ctx, bundle: dict) -> tuple[bytes, Any]:
    """Return (signature, verify-callable taking a key) for the bundle content."""
    c = ctx.c
    if "messageSignature" in bundle:
        ms = bundle["messageSignature"]
        md = ms.get("messageDigest") or {}
        if (
            md.get("algorithm") != "SHA2_256"
            or _b64(md.get("digest", "")).hex() != ctx.digest.split(":", 1)[1]
        ):
            raise _Reject(UNRELATED, "messageDigest is not this manifest digest")
        sig, digest_bytes = _b64(ms.get("signature", "")), _b64(md["digest"])
        prehashed = c.utils.Prehashed(c.hashes.SHA256())
        return sig, lambda k: ecdsa_verify(c, k, sig, digest_bytes, prehashed)
    env = bundle.get("dsseEnvelope")
    if not isinstance(env, dict) or env.get("payloadType") != INTOTO:
        raise _Reject(
            UNSUPPORTED_FORMAT, "bundle content is neither messageSignature nor in-toto DSSE"
        )
    payload = _b64(env.get("payload", ""))
    _statement_binds(ctx, payload)
    sigs = env.get("signatures") or []
    if len(sigs) != 1:
        raise _Reject(SIGNATURE_INVALID, f"expected 1 DSSE signature, got {len(sigs)}")
    sig, pae = _b64(sigs[0].get("sig", "")), _pae(INTOTO, payload)
    return sig, lambda k: ecdsa_verify(c, k, sig, pae)


def _sigstore_bundle(ctx: _Ctx, source: EvidenceSource, manifest: dict) -> tuple[str, bool]:
    layers = [x for x in manifest.get("layers") or [] if x.get("mediaType") == SIGSTORE_BUNDLE]
    if len(layers) != 1:
        raise _Reject(UNRELATED, "no single sigstore bundle layer")
    raw = _checked_blob(source, layers[0])
    try:
        bundle = json.loads(raw)
        if bundle.get("mediaType") != SIGSTORE_BUNDLE:
            raise _Reject(UNSUPPORTED_FORMAT, f"bundle mediaType {bundle.get('mediaType')!r}")
        vm = bundle.get("verificationMaterial") or {}
        if "publicKey" not in vm:
            raise _Reject(
                UNSUPPORTED_FORMAT, "keyless (certificate) sigstore bundles are not supported in v1"
            )
        sig, verify = _bundle_content(ctx, bundle)
    except (ValueError, TypeError, AttributeError, KeyError) as exc:
        raise _Reject(
            SIGNATURE_INVALID, f"malformed sigstore bundle ({exc.__class__.__name__})"
        ) from None
    hint = str((vm.get("publicKey") or {}).get("hint") or "")
    sig_obj = f"{layers[0]['digest']}|{sha256_fingerprint(sig)}"
    try:
        return _keyed_verify(ctx, sig_obj, verify)
    except _Reject as exc:
        if hint in ctx.keys:
            raise _Reject(
                SIGNATURE_INVALID, f"signature does not verify with pinned key {hint[:19]}"
            ) from None
        raise exc from None


# --------------------------------------------------------------------------- Notation JWS


def _jws_signature_ok(c: Any, key: Any, alg: str, sig: bytes, signing_input: bytes) -> bool:
    hashes = {"256": c.hashes.SHA256(), "384": c.hashes.SHA384(), "512": c.hashes.SHA512()}
    h = hashes.get(alg[2:])
    if h is None:
        return False
    if alg.startswith("ES"):
        half = len(sig) // 2
        der = c.utils.encode_dss_signature(
            int.from_bytes(sig[:half], "big"), int.from_bytes(sig[half:], "big")
        )
        return ecdsa_verify(c, key, der, signing_input, h)
    if alg.startswith("PS"):
        if not isinstance(key, c.rsa.RSAPublicKey):
            return False
        try:
            key.verify(sig, signing_input, c.padding.PSS(c.padding.MGF1(h), h.digest_size), h)
        except c.InvalidSignature:
            return False
        return True
    return False


def _notation_header(ctx: _Ctx, env: dict) -> tuple[dict, dict]:
    protected = json.loads(_b64url(env["protected"]))
    unknown = set(protected.get("crit") or []) - _NOTARY_CRIT
    if unknown:
        raise _Reject(UNSUPPORTED_FORMAT, f"unknown critical headers {sorted(unknown)}")
    if protected.get("io.cncf.notary.signingScheme") != "notary.x509":
        raise _Reject(UNSUPPORTED_FORMAT, "only the notary.x509 signing scheme is supported")
    if protected.get("cty") != NOTARY_PAYLOAD:
        raise _Reject(UNSUPPORTED_FORMAT, f"payload content type {protected.get('cty')!r}")
    expiry = protected.get("io.cncf.notary.expiry")
    now = time.time() if ctx.now is None else ctx.now
    if expiry and _rfc3339(expiry) <= now:
        raise _Reject(SIGNATURE_INVALID, f"signature expired at {expiry}")
    payload = json.loads(_b64url(env["payload"]))
    if (payload.get("targetArtifact") or {}).get("digest") != ctx.digest:
        raise _Reject(UNRELATED, "targetArtifact is another digest")
    return protected, payload


def _rfc3339(value: str) -> float:
    return datetime.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def _notation(ctx: _Ctx, source: EvidenceSource, manifest: dict) -> tuple[str, bool]:
    layers = manifest.get("layers") or []
    if len(layers) != 1:
        raise _Reject(UNRELATED, "notation signature needs exactly one layer")
    if layers[0].get("mediaType") == NOTATION_COSE:
        raise _Reject(
            UNSUPPORTED_FORMAT, "Notation COSE envelopes are not supported yet (JWS only)"
        )
    if layers[0].get("mediaType") != NOTATION_JWS:
        raise _Reject(UNRELATED, f"layer media type {layers[0].get('mediaType')!r}")
    raw = _checked_blob(source, layers[0])
    try:
        env = json.loads(raw)
        protected, _payload = _notation_header(ctx, env)
        x5c = [_b64(x) for x in (env.get("header") or {}).get("x5c") or []]
        sig = _b64url(env["signature"])
        leaf = ctx.c.x509.load_der_x509_certificate(x5c[0])
    except (ValueError, TypeError, KeyError, IndexError, AttributeError) as exc:
        raise _Reject(
            SIGNATURE_INVALID, f"malformed Notation JWS ({exc.__class__.__name__})"
        ) from None
    signing_input = f"{env['protected']}.{env['payload']}".encode()
    if not _jws_signature_ok(
        ctx.c, leaf.public_key(), str(protected.get("alg")), sig, signing_input
    ):
        raise _Reject(SIGNATURE_INVALID, "JWS signature does not verify with the x5c leaf key")
    sig_obj = f"{layers[0]['digest']}|{sha256_fingerprint(sig)}"
    for root in ctx.rule.roots:
        signer = _cached(ctx, sig_obj, root)
        if signer:
            return signer, True
    chain = verify_chain(ctx.c, x5c[0], x5c[1:], ctx.rule, anchor_der=ctx.anchors, now=ctx.now)
    if not chain.ok:
        raise _Untrusted(f"notation-jws: {chain.detail}")
    _remember(ctx, sig_obj, chain.anchor, chain.signer, chain.not_after)
    return chain.signer, False


# --------------------------------------------------------------------------- driver


_SCHEMES = {
    COSIGN_SIG_ARTIFACT: ("cosign-simplesigning", _cosign_layers),
    SIGSTORE_BUNDLE: ("sigstore-bundle-v0.3", _sigstore_bundle),
    NOTATION_ARTIFACT: ("notation-jws", _notation),
}


def _candidates(
    source: EvidenceSource, digest: str, problems: list[str]
) -> list[tuple[str, bytes, bool]]:
    """Discover signature manifests: [(descriptor digest, bytes, legacy)]. Never cached."""
    found = []
    try:
        for desc in source.list_referrers(digest) or []:
            at = desc.get("artifactType")
            if at not in _SCHEMES:
                problems.append(
                    f"{UNRELATED}: referrer {str(desc.get('digest'))[:19]} artifactType {at}"
                )
                continue
            found.append((desc["digest"], source.get_manifest(desc["digest"]), False))
        legacy = source.get_legacy_cosign_signature_manifest(digest)
    except OciError as exc:
        if exc.outcome is OciOutcome.INSECURE_TRANSPORT:
            raise
        problems.append(f"unavailable: {exc.outcome.value}")
        return found
    if legacy:
        found.append((sha256_fingerprint(legacy), legacy, True))
    return found


def _check_candidate(ctx: _Ctx, source: EvidenceSource, desc_digest: str, raw: bytes, legacy: bool):
    if sha256_fingerprint(raw) != desc_digest:
        raise _Reject(SIGNATURE_INVALID, f"referrer manifest {desc_digest[:19]} digest mismatch")
    try:
        manifest = json.loads(raw)
    except ValueError:
        raise _Reject(
            SIGNATURE_INVALID, f"referrer manifest {desc_digest[:19]} is not JSON"
        ) from None
    if legacy:
        return ("cosign-simplesigning-tag", *_cosign_layers(ctx, source, manifest))
    if (manifest.get("subject") or {}).get("digest") != ctx.digest:
        raise _Reject(UNRELATED, f"referrer {desc_digest[:19]} has another subject")
    # Notation writes no artifactType; OCI image-spec 1.1 then types the artifact by config.mediaType.
    artifact_type = manifest.get("artifactType") or (manifest.get("config") or {}).get("mediaType")
    scheme, check = _SCHEMES.get(artifact_type, (None, None))
    if check is None:
        raise _Reject(
            UNRELATED, f"referrer {desc_digest[:19]} artifactType {manifest.get('artifactType')}"
        )
    return (scheme, *check(ctx, source, manifest))


def verify_manifest_evidence(
    fetch: EvidenceSource,
    digest: str,
    rule: TrustRule,
    *,
    public_keys: dict[str, bytes] | None = None,
    anchor_certs: tuple[bytes, ...] = (),
    cache: CryptoResultCache | None = None,
    now: float | None = None,
) -> Evidence:
    """Verify a manifest-level signature for *digest* under *rule*.

    *public_keys* maps pinned key fingerprints to PEM; a PEM that does not
    hash to its fingerprint is ignored. *anchor_certs* are DER root
    candidates from local policy, used only when their fingerprint is pinned.
    """
    try:
        c = load_crypto()
    except CryptoUnavailable as exc:
        return exc.evidence()
    ctx = _Ctx(c, digest, rule, load_pinned_keys(c, rule, public_keys), cache, anchor_certs, now)
    problems: list[str] = []
    untrusted_hits: list[str] = []
    for desc_digest, raw, legacy in _candidates(fetch, digest, problems):
        try:
            scheme, signer, cached = _check_candidate(ctx, fetch, desc_digest, raw, legacy)
        except _Reject as exc:
            problems.append(f"{exc.problem}: {exc.why}")
            continue
        except _Untrusted as exc:
            untrusted_hits.append(str(exc))
            continue
        return Evidence(
            OciOutcome.OK,
            f"{scheme} signature over {digest[:19]}... by {signer}",
            scheme=scheme,
            signer=signer,
            problems=tuple(problems),
            cached=cached,
        )
    if untrusted_hits:
        return untrusted(
            "manifest",
            "valid signature, untrusted signer: " + "; ".join(untrusted_hits),
            tuple(problems),
        )
    return missing(problems, "manifest signature")
