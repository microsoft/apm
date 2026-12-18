"""OCSP revocation check for a signer certificate (#6989 step 4).

Responses are real: built and signed in-test with cryptography's
OCSPResponseBuilder, by the issuer or by a delegated responder. The network is a
fake ``post`` callable, so the tests never open a socket.
"""

from __future__ import annotations

import datetime as dt

import pytest

pytest.importorskip("cryptography")

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.x509 import ocsp

from apm_cli.deps.oci.trust_ocsp import OCSP_REQUEST, check_ocsp
from tests.unit.deps.oci.test_trust_oms import der, issue, pki

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-SPEC-oci-signer-revocation-ocsp")]

URL = "http://ocsp.registry.test"
NOW = dt.datetime.now(dt.UTC).replace(microsecond=0)


def response(
    cert,
    issuer,
    signer,
    *,
    status=ocsp.OCSPCertStatus.GOOD,
    this=None,
    nxt=dt.timedelta(days=1),
    embed=None,
) -> bytes:
    """Sign a BasicOCSPResponse about *cert* with *signer* = (cert, key)."""
    this_update = this or NOW - dt.timedelta(minutes=5)
    revoked = status is ocsp.OCSPCertStatus.REVOKED
    b = (
        ocsp.OCSPResponseBuilder()
        .add_response(
            cert=cert,
            issuer=issuer,
            algorithm=hashes.SHA1(),  # noqa: S303 -- RFC 6960 CertID; what responders use
            cert_status=status,
            this_update=this_update,
            next_update=None if nxt is None else this_update + nxt,
            revocation_time=NOW - dt.timedelta(hours=1) if revoked else None,
            revocation_reason=x509.ReasonFlags.key_compromise if revoked else None,
        )
        .responder_id(ocsp.OCSPResponderEncoding.HASH, signer[0])
    )
    if embed is not None:
        b = b.certificates([embed])
    return b.sign(signer[1], hashes.SHA384()).public_bytes(serialization.Encoding.DER)


class Post:
    def __init__(self, body: bytes | Exception):
        self.body, self.calls = body, []

    def __call__(self, url, data, content_type):
        self.calls.append((url, content_type, ocsp.load_der_ocsp_request(data).serial_number))
        if isinstance(self.body, Exception):
            raise self.body
        return self.body


@pytest.fixture
def chain():
    return pki(ocsp_url=URL)


def test_good_answer_signed_by_the_issuer(chain):
    leaf, ica = chain["leaf"][0], chain["ica"][0]
    post = Post(response(leaf, ica, chain["ica"]))

    r = check_ocsp(der(leaf), der(ica), post)

    assert (r.status, r.responder) == ("good", "CN=Test ICA")
    assert post.calls == [(URL, OCSP_REQUEST, leaf.serial_number)]
    assert r.cache_until == r.next_update and r.next_update > r.this_update


def test_good_answer_from_a_delegated_ocsp_signing_responder(chain):
    leaf, ica = chain["leaf"][0], chain["ica"][0]
    responder = issue(
        "Test OCSP Responder", chain["ica"], ca=False, eku=[x509.ExtendedKeyUsageOID.OCSP_SIGNING]
    )

    r = check_ocsp(der(leaf), der(ica), Post(response(leaf, ica, responder, embed=responder[0])))

    assert (r.status, r.responder) == ("good", "CN=Test OCSP Responder")


def test_revoked_answer_carries_the_revocation_time(chain):
    leaf, ica = chain["leaf"][0], chain["ica"][0]

    r = check_ocsp(
        der(leaf),
        der(ica),
        Post(response(leaf, ica, chain["ica"], status=ocsp.OCSPCertStatus.REVOKED)),
    )

    assert r.status == "revoked"
    assert r.revoked_at is not None and r.revoked_at < NOW.timestamp()


@pytest.mark.parametrize(
    ("case", "needle"),
    [
        ("other-cert", "another certificate"),
        ("delegate-without-eku", "OCSPSigning"),
        ("delegate-of-other-ca", "not issued by the certificate's issuer"),
        ("unrelated-signer", "neither the issuer nor a delegated responder"),
        ("bad-signature", "signature does not verify"),
        ("stale", "stale"),
        ("future", "in the future"),
        ("no-next-update", "no nextUpdate"),
    ],
)
def test_unauthentic_or_unusable_answers_are_errors(chain, case, needle):
    leaf, ica = chain["leaf"][0], chain["ica"][0]
    if case == "other-cert":
        body = response(issue("Someone Else", chain["ica"], ca=False)[0], ica, chain["ica"])
    elif case == "delegate-without-eku":
        d = issue("Responder No EKU", chain["ica"], ca=False)
        body = response(leaf, ica, d, embed=d[0])
    elif case == "delegate-of-other-ca":
        foreign_ca = issue("Foreign CA", None, ca=True)
        d = issue(
            "Foreign Responder", foreign_ca, ca=False, eku=[x509.ExtendedKeyUsageOID.OCSP_SIGNING]
        )
        body = response(leaf, ica, d, embed=d[0])
    elif case == "unrelated-signer":
        body = response(leaf, ica, issue("Unrelated CA", None, ca=True))
    elif case == "bad-signature":
        raw = bytearray(response(leaf, ica, chain["ica"]))
        raw[-3] ^= 0x01
        body = bytes(raw)
    elif case == "stale":
        body = response(leaf, ica, chain["ica"], this=NOW - dt.timedelta(days=3))
    elif case == "future":
        body = response(leaf, ica, chain["ica"], this=NOW + dt.timedelta(hours=2))
    else:
        body = response(leaf, ica, chain["ica"], nxt=None)

    r = check_ocsp(der(leaf), der(ica), Post(body))

    assert r.status == "error", r
    assert needle in r.detail
    assert r.cache_until is None


def test_unsuccessful_responder_status_is_an_error(chain):
    body = ocsp.OCSPResponseBuilder.build_unsuccessful(
        ocsp.OCSPResponseStatus.UNAUTHORIZED
    ).public_bytes(serialization.Encoding.DER)

    r = check_ocsp(der(chain["leaf"][0]), der(chain["ica"][0]), Post(body))

    assert (r.status, r.detail) == ("error", "responder status UNAUTHORIZED")


def test_transport_failure_is_unavailable_not_good(chain):
    r = check_ocsp(der(chain["leaf"][0]), der(chain["ica"][0]), Post(OSError("connection refused")))

    assert r.status == "unavailable"
    assert "OSError" in r.detail


def test_certificate_without_a_responder_is_not_queried():
    p = pki()
    post = Post(b"")

    r = check_ocsp(der(p["leaf"][0]), der(p["ica"][0]), post)

    assert (r.status, post.calls) == ("error", [])
    assert "names no OCSP responder" in r.detail
