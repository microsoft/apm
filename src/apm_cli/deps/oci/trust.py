"""Trust verifiers for the OCI source (#6989 step 4): shared types and helpers.

Three verifiers decide whether a pinned artifact is authentic before anything
is unpacked:

* :func:`apm_cli.deps.oci.trust_manifest.verify_manifest_evidence` checks a
  signature over the MANIFEST digest (cosign simple signing, sigstore bundle
  v0.3, Notation JWS), before config or layer are fetched;
* :func:`apm_cli.deps.oci.trust_oms.verify_oms_payload` checks the OpenSSF
  Model Signing bundle that travels inside the payload, in memory;
* :func:`apm_cli.deps.oci.trust_ocsp.check_ocsp` checks a signer certificate's
  revocation status.

``cryptography`` is imported lazily, inside functions only, so commands that
never meet an ``oci://`` dependency never load it. Where it cannot be imported
(no wheel for macOS x86_64 since cryptography 49.0.0) every verifier returns
``unsupported-platform``, which names the platform and is never reported as a
publisher evidence problem.
"""

from __future__ import annotations

import contextlib
import datetime
import hashlib
import json
import os
import platform
import re
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from apm_cli.deps.oci.outcomes import OciError, OciOutcome

_FINGERPRINT_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
EVIDENCE_KINDS = ("manifest", "oms-payload")
# At most leaf + one intermediate + root (review C4): bounds path building on
# certificates taken from an untrusted envelope.
MAX_CHAIN_CERTS = 3
DEFAULT_CACHE_TTL_S = 24 * 3600

# Problem words that MISSING_EVIDENCE details name (one per rejected candidate).
SIGNATURE_INVALID = "signature-invalid"
NO_KEY = "no-key"
UNRELATED = "unrelated"
UNSUPPORTED_FORMAT = "unsupported-format"


def sha256_fingerprint(data: bytes) -> str:
    """Return the ``sha256:<hex>`` fingerprint of *data*."""
    return "sha256:" + hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class TrustRule:
    """Policy for the artifacts whose origin matches ``path_glob``.

    ``keys`` are ``sha256:`` fingerprints of DER SubjectPublicKeyInfo of pinned
    signing keys; ``roots`` are ``sha256:`` fingerprints of DER root
    certificates. ``signer_subjects`` (RFC 4514 strings), when set, restricts
    certificate-based signers to those leaf subjects.
    """

    path_glob: str
    evidence: str
    keys: tuple[str, ...] = ()
    roots: tuple[str, ...] = ()
    signer_subjects: tuple[str, ...] | None = None

    def __post_init__(self) -> None:
        if self.evidence not in EVIDENCE_KINDS:
            raise ValueError(f"evidence must be one of {EVIDENCE_KINDS}, not {self.evidence!r}")
        bad = [f for f in (*self.keys, *self.roots) if not _FINGERPRINT_RE.match(f)]
        if bad:
            raise ValueError(f"fingerprints must be sha256:<64 lowercase hex>: {bad}")
        if not self.keys and not self.roots:
            raise ValueError("a trust rule needs at least one pinned key or root")

    def matches(self, origin: str) -> bool:
        """True when *origin* (``host[:port]/repository``) matches this Section 6.5 pattern.

        ``*`` stays within one ``/`` segment, ``**`` crosses segments, all else is literal.
        """
        from ...policy.matcher import matches_pattern

        return matches_pattern(origin, self.path_glob)

    @property
    def policy_hash(self) -> str:
        """Stable hash of the rule; part of every crypto-cache key."""
        canon = json.dumps(
            {
                "path_glob": self.path_glob,
                "evidence": self.evidence,
                "keys": sorted(self.keys),
                "roots": sorted(self.roots),
                "signer_subjects": None
                if self.signer_subjects is None
                else sorted(self.signer_subjects),
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        return sha256_fingerprint(canon.encode())


@dataclass(frozen=True)
class Evidence:
    """Result of one verifier.

    ``outcome`` is ``OciOutcome.OK`` when authentic; otherwise one of
    MISSING_EVIDENCE, SIGNER_UNTRUSTED or UNSUPPORTED_PLATFORM. ``problems``
    lists one entry per rejected candidate (``<problem>: <why>``).
    """

    outcome: OciOutcome
    detail: str
    scheme: str | None = None
    signer: str | None = None
    problems: tuple[str, ...] = ()
    cached: bool = False
    # Content-only evidence: the digest the signature names as subject over the
    # covered payload files (the signed content digest; re-packing keeps it).
    subject_digest: str | None = None

    @property
    def ok(self) -> bool:
        return self.outcome is OciOutcome.OK

    def raise_for_outcome(self) -> None:
        """Raise :class:`OciError` unless authentic."""
        if not self.ok:
            raise OciError(self.outcome, self.detail)


def missing(problems: list[str], what: str) -> Evidence:
    """MISSING_EVIDENCE naming every rejected candidate."""
    if not problems:
        return Evidence(OciOutcome.MISSING_EVIDENCE, f"no {what} found")
    return Evidence(
        OciOutcome.MISSING_EVIDENCE,
        f"no acceptable {what}: " + "; ".join(problems),
        problems=tuple(problems),
    )


def untrusted(scheme: str, detail: str, problems: tuple[str, ...] = ()) -> Evidence:
    return Evidence(OciOutcome.SIGNER_UNTRUSTED, detail, scheme=scheme, problems=problems)


# --------------------------------------------------------------------------- platform


def platform_label() -> str:
    """``<sys.platform> <machine>``, e.g. ``darwin x86_64``."""
    return f"{sys.platform} {platform.machine() or 'unknown'}"


class CryptoUnavailable(Exception):
    """``cryptography`` cannot be imported on this platform."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason

    def evidence(self) -> Evidence:
        return Evidence(
            OciOutcome.UNSUPPORTED_PLATFORM,
            f"signature verification is not available on {platform_label()}: {self.reason}; "
            "this is a limitation of this client, not of the artifact or its publisher",
        )


def load_crypto() -> Any:
    """Import and return the ``cryptography`` names the verifiers use.

    Raises :class:`CryptoUnavailable` when the package is missing, so callers
    report ``unsupported-platform`` and fail closed.
    """
    try:
        from cryptography import exceptions, x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa, utils
        from cryptography.x509 import ocsp, verification
    except ImportError as exc:  # no wheel for this platform (review C1)
        if sys.platform == "darwin" and platform.machine() == "x86_64":
            reason = "the 'cryptography' package publishes no macOS x86_64 wheel since 49.0.0"
        else:
            reason = f"the 'cryptography' package cannot be imported ({exc.__class__.__name__})"
        raise CryptoUnavailable(reason) from None

    class _Crypto:
        pass

    c = _Crypto()
    c.x509, c.ocsp, c.verification = x509, ocsp, verification
    c.hashes, c.serialization, c.ec, c.utils = hashes, serialization, ec, utils
    c.padding, c.rsa = padding, rsa
    c.InvalidSignature = exceptions.InvalidSignature
    return c


# --------------------------------------------------------------------------- keys and signatures


def public_key_fingerprint(c: Any, public_key: Any) -> str:
    der = public_key.public_bytes(
        c.serialization.Encoding.DER, c.serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return sha256_fingerprint(der)


def load_pinned_keys(c: Any, rule: TrustRule, public_keys: dict[str, bytes] | None) -> dict:
    """Return ``{fingerprint: key}`` for pinned keys whose PEM matches its fingerprint.

    A PEM that does not hash to the fingerprint it is filed under is ignored, so
    key material can never widen the policy.
    """
    keys = {}
    for fp, pem in (public_keys or {}).items():
        if fp not in rule.keys:
            continue
        try:
            key = c.serialization.load_pem_public_key(pem)
        except ValueError:
            continue
        if public_key_fingerprint(c, key) == fp:
            keys[fp] = key
    return keys


def _hash_for_curve(c: Any, key: Any) -> Any:
    size = key.curve.key_size
    if size <= 256:
        return c.hashes.SHA256()
    if size <= 384:
        return c.hashes.SHA384()
    return c.hashes.SHA512()


def ecdsa_verify(c: Any, key: Any, signature: bytes, data: bytes, hash_alg: Any = None) -> bool:
    """Verify a DER ECDSA signature; False on any mismatch or non-EC key."""
    if not isinstance(key, c.ec.EllipticCurvePublicKey):
        return False
    alg = hash_alg or _hash_for_curve(c, key)
    try:
        key.verify(signature, data, c.ec.ECDSA(alg))
    except (c.InvalidSignature, ValueError):
        return False
    return True


# --------------------------------------------------------------------------- X.509 path


def _require_digital_signature(_policy: Any, _cert: Any, ext: Any) -> None:
    if ext is None or not ext.digital_signature:
        raise ValueError("leaf key usage must include digitalSignature")


def _eku_for_signing(c: Any):
    allowed = {
        c.x509.ExtendedKeyUsageOID.CODE_SIGNING,
        c.x509.ExtendedKeyUsageOID.ANY_EXTENDED_KEY_USAGE,
    }

    def check(_policy: Any, _cert: Any, ext: Any) -> None:
        if ext is not None and not allowed.intersection(ext):
            raise ValueError("leaf extended key usage, when present, must allow code signing")

    return check


def signing_leaf_policy(c: Any) -> Any:
    """End-entity policy for artifact signers (review C4).

    Starts from the Web PKI end-entity defaults and changes only what a
    signing certificate legitimately differs in: no subjectAltName required,
    extendedKeyUsage optional but code signing when present, keyUsage required
    with digitalSignature.
    """
    v = c.verification
    return (
        v.ExtensionPolicy.webpki_defaults_ee()
        .may_be_present(c.x509.SubjectAlternativeName, v.Criticality.AGNOSTIC, None)
        .may_be_present(c.x509.ExtendedKeyUsage, v.Criticality.AGNOSTIC, _eku_for_signing(c))
        .require_present(c.x509.KeyUsage, v.Criticality.AGNOSTIC, _require_digital_signature)
    )


@dataclass
class ChainResult:
    ok: bool
    detail: str
    signer: str | None = None
    anchor: str | None = None
    not_after: float | None = None


def _anchor_for(c: Any, certs: list, rule: TrustRule) -> tuple[Any, str] | tuple[None, None]:
    for cert in certs:
        fp = sha256_fingerprint(cert.public_bytes(c.serialization.Encoding.DER))
        if fp in rule.roots:
            return cert, fp
    return None, None


def verify_chain(
    c: Any,
    leaf_der: bytes,
    chain_der: list[bytes],
    rule: TrustRule,
    *,
    anchor_der: tuple[bytes, ...] = (),
    now: float | None = None,
) -> ChainResult:
    """Validate *leaf* to a pinned root with the signing policy and depth cap.

    *chain_der* are the certificates the envelope carried after the leaf (may
    include the root); *anchor_der* are extra root candidates from local
    policy. A root is a trust anchor only when its DER fingerprint is pinned.
    """
    if 1 + len(chain_der) > MAX_CHAIN_CERTS:
        return ChainResult(
            False, f"envelope carries {1 + len(chain_der)} certificates (max {MAX_CHAIN_CERTS})"
        )
    try:
        leaf = c.x509.load_der_x509_certificate(leaf_der)
        carried = [c.x509.load_der_x509_certificate(d) for d in chain_der]
        local = [c.x509.load_der_x509_certificate(d) for d in anchor_der]
    except ValueError as exc:
        return ChainResult(False, f"unparsable certificate ({exc})")
    anchor, anchor_fp = _anchor_for(c, carried + local, rule)
    if anchor is None:
        return ChainResult(False, "no certificate in the chain matches a pinned root")
    intermediates = [x for x in carried if x != anchor]
    when = time.time() if now is None else now
    builder = (
        c.verification.PolicyBuilder()
        .store(c.verification.Store([anchor]))
        .max_chain_depth(MAX_CHAIN_CERTS - 2)
        .time(datetime.datetime.fromtimestamp(when, tz=datetime.UTC).replace(tzinfo=None))
        .extension_policies(
            ca_policy=c.verification.ExtensionPolicy.webpki_defaults_ca(),
            ee_policy=signing_leaf_policy(c),
        )
    )
    try:
        builder.build_client_verifier().verify(leaf, intermediates)
    except c.verification.VerificationError as exc:
        return ChainResult(False, f"path validation failed: {str(exc)[:160]}")
    subject = leaf.subject.rfc4514_string()
    if rule.signer_subjects is not None and subject not in rule.signer_subjects:
        return ChainResult(False, f"signer {subject!r} is not in the pinned signer subjects")
    return ChainResult(
        True, "chain verified", subject, anchor_fp, leaf.not_valid_after_utc.timestamp()
    )


# --------------------------------------------------------------------------- crypto-result cache


@dataclass
class CryptoResultCache:
    """Positive crypto results, keyed by what was proven.

    Key = sha256(signature-object digest | trust anchor or key fingerprint |
    policy hash). Only the expensive cryptographic step is reused; evidence
    DISCOVERY (listing referrers, fetching envelopes, comparing digests) runs on
    every install, so a warm cache can never mask missing evidence at a new
    endpoint. Entries expire at the earliest of the signer certificate's
    notAfter and ``ttl_s``.

    Law C (QL carve-out G): a positive result is a good entry, so :meth:`put`
    only holds it in memory; :meth:`commit` writes it once the install commits.
    A corrupt or partial file reads as empty, never as good.
    """

    root: Path
    ttl_s: int = DEFAULT_CACHE_TTL_S
    _mem: dict = field(default_factory=dict, repr=False)
    _dirty: bool = field(default=False, repr=False)

    @staticmethod
    def key(signature_object_digest: str, anchor: str, rule: TrustRule) -> str:
        return sha256_fingerprint(f"{signature_object_digest}|{anchor}|{rule.policy_hash}".encode())

    def _path(self) -> Path:
        return self.root / "oci-trust-cache.json"

    def _load(self) -> dict:
        if not self._mem:
            try:
                loaded = json.loads(self._path().read_text(encoding="utf-8"))
            except (OSError, ValueError):
                loaded = {}
            self._mem = loaded if isinstance(loaded, dict) else {}
        return self._mem

    def get(self, key: str, now: float | None = None) -> str | None:
        """Return the cached signer for *key*, or None when absent or expired."""
        entry = self._load().get(key)
        when = time.time() if now is None else now
        if not isinstance(entry, dict) or not isinstance(entry.get("expires"), (int, float)):
            return None
        if when >= entry["expires"]:
            return None
        return str(entry.get("signer") or "")

    def put(
        self, key: str, signer: str, not_after: float | None = None, now: float | None = None
    ) -> None:
        when = time.time() if now is None else now
        expires = when + self.ttl_s
        if not_after is not None:
            expires = min(expires, not_after)
        self._load()[key] = {"signer": signer, "expires": expires}
        self._dirty = True

    def commit(self) -> bool:
        """Write the held entries (temp file + replace); ``False`` when nothing changed."""
        if not self._dirty:
            return False
        self.root.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.root, prefix=".oci-trust-cache.")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(self._mem, fh, sort_keys=True)
            os.replace(tmp, self._path())
        except OSError:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise
        self._dirty = False
        return True
