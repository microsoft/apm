"""Mutation-resistant tests for GitHub's typed throttle classifier."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from apm_cli.deps.github_rate_limit import (
    GitHubThrottleError,
    classify_github_throttle,
    github_throttle_error,
    listing_repo_url,
)

pytestmark = pytest.mark.unit


def _response(status_code: int, headers: dict[str, str] | None = None) -> SimpleNamespace:
    """Build the smallest response shape consumed by the classifier."""
    return SimpleNamespace(status_code=status_code, headers=headers or {})


@pytest.mark.parametrize(
    ("status_code", "headers", "signal"),
    (
        (429, {}, "http-429"),
        (403, {"X-RateLimit-Remaining": "0"}, "remaining-zero"),
        (403, {"Retry-After": "60"}, "retry-after"),
    ),
)
def test_classifier_accepts_only_each_confirmed_throttle_signal(
    status_code: int,
    headers: dict[str, str],
    signal: str,
) -> None:
    """Each positive branch is independently load-bearing."""
    throttle = classify_github_throttle(status_code, headers)

    assert throttle is not None
    assert throttle.signal == signal


@pytest.mark.parametrize(
    ("status_code", "headers"),
    (
        (401, {"X-RateLimit-Remaining": "0"}),
        (403, {}),
        (403, {"X-RateLimit-Remaining": "1"}),
        (403, {"X-RateLimit-Remaining": "invalid"}),
        (403, {"Retry-After": "0"}),
        (403, {"Retry-After": "invalid"}),
        (403, {"Retry-After": "inf"}),
        (403, {"Retry-After": "1e309"}),
        (404, {"X-RateLimit-Remaining": "0"}),
    ),
)
def test_classifier_rejects_auth_missing_and_ambiguous_responses(
    status_code: int,
    headers: dict[str, str],
) -> None:
    """No non-confirmed response can unlock the sparse-Git fallback."""
    assert classify_github_throttle(status_code, headers) is None


def test_typed_error_contains_no_response_header_or_credential_value() -> None:
    """The public error contains only the safe host and status."""
    response = _response(403, {"Retry-After": "60", "Authorization": "secret-value"})

    error = github_throttle_error(response, "github.com")

    assert isinstance(error, GitHubThrottleError)
    assert str(error) == "GitHub API throttle for github.com (HTTP 403)"


@pytest.mark.parametrize(
    "message",
    [
        "API rate limit exceeded for this address.",
        "You have exceeded a secondary rate limit.",
        "You have triggered an abuse detection mechanism.",
    ],
)
def test_bootstrap_can_opt_into_body_throttle_signals(message: str) -> None:
    """Body evidence is classified here, without changing header-only callers."""
    throttle = classify_github_throttle(403, {}, message=message)
    assert throttle is not None
    assert throttle.signal == "message"
    assert classify_github_throttle(403, {}) is None
    assert classify_github_throttle(401, {}, message=message) is None


# Non-throttle 403 bodies GitHub sends (verbatim where docs.github.com quotes them:
# troubleshooting-the-rest-api "Resource not accessible"). The last row is a
# near-miss: a real error body whose documentation_url contains "rate" and
# "limit" but none of the throttle phrases, so widening the phrase set to a bare
# "rate" or "limit" substring fails here (R27 mutation partner, #5552).
_NON_THROTTLE_403_BODIES = (
    "Bad credentials",
    "Resource not accessible by integration",
    "Resource not accessible by personal access token",
    "Resource protected by organization SAML enforcement. You must grant your "
    "Personal Access token access to this organization.",
    '{"message": "Resource not accessible by integration", "documentation_url": '
    '"https://docs.github.com/rest/using-the-rest-api/rate-limits-for-the-rest-api"}',
    # Synthetic over-match sentinel: names a rate limit without any documented
    # throttle phrase, so a bare "rate limit" signal also fails here.
    "Resource not accessible by integration; this is not a rate limit response.",
)


@pytest.mark.parametrize(
    "message",
    _NON_THROTTLE_403_BODIES,
    ids=(
        "bad-credentials",
        "integration",
        "fine-grained-pat",
        "saml",
        "rate-near-miss",
        "rate-limit-sentinel",
    ),
)
def test_body_signals_never_classify_an_auth_or_permission_403(message: str) -> None:
    """Only the throttle phrases classify a body; auth and permission 403s stay challenges."""
    assert classify_github_throttle(403, {}, message=message) is None
    response = SimpleNamespace(status_code=403, headers={}, text=message)
    assert github_throttle_error(response, "github.com", read_body=True) is None


@pytest.mark.parametrize(
    ("host", "port", "expected"),
    [
        ("GitHub.COM", None, "https://github.com/owner/repo.git"),
        ("github.com", None, "https://github.com/owner/repo.git"),
        ("GHES.Example.COM", 8443, "https://ghes.example.com:8443/owner/repo.git"),
        ("::1", 8443, "https://[::1]:8443/owner/repo.git"),
    ],
)
def test_the_listing_probe_url_folds_the_host_case_as_before(
    host: str, port: int | None, expected: str
) -> None:
    """A host written in capitals asks the same URL, and keys the same memo, as its
    lowercase form (#7236 keeps main's case folding here)."""
    assert listing_repo_url(host, port, "owner/repo.git") == expected
