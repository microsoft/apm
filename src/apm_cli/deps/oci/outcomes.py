"""Outcome contract for the OCI source (#6989).

Every OCI failure carries one closed ``OciOutcome`` code. The four codes of the
CNCF pilot checks (cncf/toc#2377 issuecomment-7816997544) map to ``pilot_code``
verbatim so two clients can be compared on a field, never on message text.
"""

from __future__ import annotations

from enum import Enum


class OciOutcome(str, Enum):
    """Decisive outcome of one OCI dependency."""

    OK = "ok"
    WITHDRAWN = "withdrawn"
    UNKNOWN = "unknown"
    MISSING_EVIDENCE = "missing-evidence"
    OVERRIDE_RECORDED = "override-recorded"
    DIGEST_MISMATCH = "digest-mismatch"
    MEDIA_TYPE_REJECTED = "media-type-rejected"
    PROFILE_INVALID = "profile-invalid"
    UNSAFE_ARCHIVE = "unsafe-archive"
    LIMIT_EXCEEDED = "limit-exceeded"
    SIGNATURE_INVALID = "signature-invalid"
    SIGNER_UNTRUSTED = "signer-untrusted"
    TAG_MOVED = "tag-moved"
    INSECURE_TRANSPORT = "insecure-transport"
    INVALID_REFERENCE = "invalid-reference"
    # The signature verifier cannot run on this platform (no `cryptography`
    # wheel, e.g. macOS x86_64): a client limitation, not a publisher problem.
    UNSUPPORTED_PLATFORM = "unsupported-platform"
    # A rolled-back, conflicting, badly signed or unentitled status record (spec F14):
    # a hard block no override lifts. Its pilot_code is withdrawn or unknown.
    STATUS_INVALID = "status-invalid"
    NOT_FOUND = "not-found"
    AUTH_REQUIRED = "auth-required"
    NETWORK = "network"
    THROTTLED = "throttled"
    TLS = "tls"


PILOT_CODES = frozenset(
    {
        OciOutcome.WITHDRAWN,
        OciOutcome.UNKNOWN,
        OciOutcome.MISSING_EVIDENCE,
        OciOutcome.OVERRIDE_RECORDED,
    }
)

# Exit 2: invalid input or configuration found before any artifact is
# processed. Every other block exits 1.
CONFIGURATION_OUTCOMES = frozenset({OciOutcome.INVALID_REFERENCE})


def pilot_code(outcome: OciOutcome) -> str | None:
    """Return the pilot vocabulary code for *outcome*, or None outside it."""
    return outcome.value if outcome in PILOT_CODES else None


class OciError(Exception):
    """An OCI dependency was refused; nothing was written for it."""

    def __init__(self, outcome: OciOutcome, detail: str):
        super().__init__(f"{outcome.value}: {detail}")
        self.outcome = outcome
        self.detail = detail

    @property
    def pilot_code(self) -> str | None:
        if self.outcome is OciOutcome.STATUS_INVALID:  # the status verdict names it
            return getattr(getattr(self, "status", None), "pilot_code", None)
        return pilot_code(self.outcome)
