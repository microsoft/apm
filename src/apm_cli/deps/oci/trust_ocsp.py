"""OCSP revocation check for an artifact signer certificate (#6989 step 4).

:func:`check_ocsp` asks the responder named in the certificate's Authority
Information Access extension about ONE certificate and accepts the answer only
when every part of it is authentic:

* the response is SUCCESSFUL and its single response names exactly the asked
  certificate (serial, issuer name hash and issuer key hash);
* it is signed by the issuer itself, or by a delegated responder certificate
  that the issuer signed directly and that carries ``id-kp-OCSPSigning``;
* the signature verifies, and ``thisUpdate <= now <= nextUpdate`` (with a
  bounded clock skew; a response without ``nextUpdate`` cannot be cached and is
  rejected).

The network is the caller's ``post(url, body, content_type) -> bytes``, so this
module never opens a socket. It never raises: problems come back as
``status="error"`` with a detail. Mapping a result to an install outcome is the
status layer's job.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from apm_cli.deps.oci.trust import CryptoUnavailable, load_crypto

OCSP_REQUEST = "application/ocsp-request"
DEFAULT_SKEW_S = 300

PostFn = Callable[[str, bytes, str], bytes]


@dataclass(frozen=True)
class OcspResult:
    """``status`` is good | revoked | unknown | error | unavailable | unsupported-platform."""

    status: str
    detail: str
    this_update: float | None = None
    next_update: float | None = None
    responder: str | None = None
    revoked_at: float | None = None

    @property
    def cache_until(self) -> float | None:
        """A verified good/revoked answer may be reused until ``next_update``."""
        return self.next_update if self.status in ("good", "revoked") else None


class _Fail(Exception):
    pass


def _responder_url(c: Any, cert: Any) -> str:
    try:
        aia = cert.extensions.get_extension_for_class(c.x509.AuthorityInformationAccess).value
    except c.x509.ExtensionNotFound:
        raise _Fail("certificate names no OCSP responder") from None
    for desc in aia:
        if desc.access_method == c.x509.oid.AuthorityInformationAccessOID.OCSP:
            return desc.access_location.value
    raise _Fail("certificate names no OCSP responder")


def _signer_cert(c: Any, resp: Any, issuer: Any) -> Any:
    """Return the certificate whose key signed *resp*: the issuer or a delegate."""
    rid_name, rid_hash = resp.responder_name, resp.responder_key_hash
    issuer_key_hash = c.x509.SubjectKeyIdentifier.from_public_key(issuer.public_key()).digest
    if rid_name == issuer.subject or rid_hash == issuer_key_hash:
        return issuer
    for cand in resp.certificates:
        cand_hash = c.x509.SubjectKeyIdentifier.from_public_key(cand.public_key()).digest
        if rid_name != cand.subject and rid_hash != cand_hash:
            continue
        try:
            cand.verify_directly_issued_by(issuer)
            eku = cand.extensions.get_extension_for_class(c.x509.ExtendedKeyUsage).value
        except (ValueError, TypeError, c.InvalidSignature, c.x509.ExtensionNotFound):
            raise _Fail(
                "delegated responder is not issued by the certificate's issuer with OCSPSigning"
            ) from None
        if c.x509.ExtendedKeyUsageOID.OCSP_SIGNING not in eku:
            raise _Fail("delegated responder lacks id-kp-OCSPSigning")
        return cand
    raise _Fail("response is signed by neither the issuer nor a delegated responder it carries")


def _verify_signature(c: Any, signer: Any, resp: Any) -> None:
    key = signer.public_key()
    try:
        if isinstance(key, c.ec.EllipticCurvePublicKey):
            key.verify(
                resp.signature, resp.tbs_response_bytes, c.ec.ECDSA(resp.signature_hash_algorithm)
            )
        elif isinstance(key, c.rsa.RSAPublicKey):
            key.verify(
                resp.signature,
                resp.tbs_response_bytes,
                c.padding.PKCS1v15(),
                resp.signature_hash_algorithm,
            )
        else:
            raise _Fail(f"unsupported responder key type {type(key).__name__}")
    except (c.InvalidSignature, TypeError, ValueError):
        raise _Fail("response signature does not verify") from None


def _check_single(resp: Any, req: Any) -> None:
    """The single response must name exactly the certificate we asked about."""
    singles = list(resp.responses)
    if len(singles) != 1:
        raise _Fail(f"expected 1 single response, got {len(singles)}")
    s = singles[0]
    asked = (req.serial_number, req.issuer_name_hash, req.issuer_key_hash, req.hash_algorithm.name)
    got = (s.serial_number, s.issuer_name_hash, s.issuer_key_hash, s.hash_algorithm.name)
    if got != asked:
        raise _Fail("response is about another certificate")


def _window(resp: Any, now: float, skew: int) -> tuple[float, float]:
    this = resp.this_update_utc.timestamp()
    nxt = resp.next_update_utc
    if this > now + skew:
        raise _Fail("thisUpdate is in the future")
    if nxt is None:
        raise _Fail("response has no nextUpdate")
    if now > nxt.timestamp() + skew:
        raise _Fail("response is stale (nextUpdate passed)")
    return this, nxt.timestamp()


def _query(c: Any, cert: Any, issuer: Any, post: PostFn, now: float, skew: int) -> OcspResult:
    url = _responder_url(c, cert)
    req = c.ocsp.OCSPRequestBuilder().add_certificate(cert, issuer, c.hashes.SHA1()).build()
    try:
        raw = post(url, req.public_bytes(c.serialization.Encoding.DER), OCSP_REQUEST)
        resp = c.ocsp.load_der_ocsp_response(raw)
    except Exception as exc:  # the transport is the caller's; any failure is unavailability
        return OcspResult(
            "unavailable", f"responder {url} did not answer usably ({exc.__class__.__name__})"
        )
    if resp.response_status != c.ocsp.OCSPResponseStatus.SUCCESSFUL:
        raise _Fail(f"responder status {resp.response_status.name}")
    _check_single(resp, req)
    signer = _signer_cert(c, resp, issuer)
    _verify_signature(c, signer, resp)
    this, nxt = _window(resp, now, skew)
    status = resp.certificate_status.name.lower()
    revoked_at = resp.revocation_time_utc.timestamp() if resp.revocation_time_utc else None
    return OcspResult(
        status, f"{status} per {url}", this, nxt, signer.subject.rfc4514_string(), revoked_at
    )


def check_ocsp(
    cert: bytes,
    issuer: bytes,
    post: PostFn,
    *,
    now: float | None = None,
    skew_s: int = DEFAULT_SKEW_S,
) -> OcspResult:
    """Ask the OCSP responder about *cert* (DER), issued by *issuer* (DER)."""
    try:
        c = load_crypto()
    except CryptoUnavailable as exc:
        return OcspResult("unsupported-platform", exc.evidence().detail)
    when = time.time() if now is None else now
    try:
        cert_obj = c.x509.load_der_x509_certificate(cert)
        issuer_obj = c.x509.load_der_x509_certificate(issuer)
        return _query(c, cert_obj, issuer_obj, post, when, skew_s)
    except _Fail as exc:
        return OcspResult("error", str(exc))
    except ValueError as exc:
        return OcspResult("error", f"unparsable certificate or response ({exc.__class__.__name__})")
