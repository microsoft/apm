"""Typed, token-free classification of GitHub API throttles."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class GitHubThrottle:
    """A confirmed GitHub API throttle, without credentials or response body."""

    status_code: int
    signal: str
    retry_after_seconds: float | None = None


class GitHubThrottleError(RuntimeError):
    """Raised when a GitHub API response conclusively signals throttling."""

    def __init__(self, throttle: GitHubThrottle, host: str) -> None:
        self.throttle = throttle
        self.host = host
        super().__init__(f"GitHub API throttle for {host} (HTTP {throttle.status_code})")


def classify_github_throttle(
    status_code: int,
    headers: Mapping[str, str] | None,
    *,
    message: str | None = None,
) -> GitHubThrottle | None:
    """Return a throttle only for GitHub's unambiguous exhaustion signals."""
    values = headers or {}
    retry_after_seconds = _positive_retry_after_seconds(values)
    if status_code == 429:
        return GitHubThrottle(status_code, "http-429", retry_after_seconds)
    if status_code != 403:
        return None

    remaining = values.get("X-RateLimit-Remaining")
    if isinstance(remaining, str) and remaining.strip() == "0":
        return GitHubThrottle(status_code, "remaining-zero")

    if retry_after_seconds is not None:
        return GitHubThrottle(status_code, "retry-after", retry_after_seconds)
    # Public bootstrap can opt into documented body signals when proxies strip
    # rate-limit headers. Package transport retains its header-only contract.
    if isinstance(message, str):
        normalized = message.lower()
        # "secondary rate limit": docs.github.com rate-limits-for-the-rest-api
        # ("an error message that indicates that you exceeded a secondary rate
        # limit"); the other two are GitHub's primary-limit and legacy
        # secondary-limit bodies (docs silent). Never widen to a bare word.
        if any(
            signal in normalized
            for signal in (
                "api rate limit exceeded",
                "secondary rate limit",
                "abuse detection mechanism",
            )
        ):
            return GitHubThrottle(status_code, "message")
    return None


def _positive_retry_after_seconds(headers: Mapping[str, str]) -> float | None:
    """Return a finite positive Retry-After value, or ``None`` when absent/invalid."""
    retry_after = headers.get("Retry-After")
    if not isinstance(retry_after, str):
        return None
    try:
        delay = float(retry_after)
    except ValueError:
        return None
    return delay if math.isfinite(delay) and delay > 0 else None


def github_throttle_error(
    response: object, host: str, *, read_body: bool = False
) -> GitHubThrottleError | None:
    """Create the typed throttle error for a response, or return ``None``.

    *read_body* also reads a 403 body for GitHub's throttle phrases (a
    secondary limit may carry neither rate-limit header). A false positive
    only withholds a credential.
    """
    status_code = getattr(response, "status_code", None)
    if not isinstance(status_code, int):
        return None
    headers = getattr(response, "headers", None)
    if not isinstance(headers, Mapping):
        headers = None
    # Only a 403 can carry a body-only signal; never consume another body.
    body = getattr(response, "text", None) if read_body and status_code == 403 else None
    throttle = classify_github_throttle(
        status_code,
        headers,
        message=body if isinstance(body, str) else None,
    )
    return GitHubThrottleError(throttle, host) if throttle is not None else None


class CommitResolutionThrottledError(RuntimeError):
    """A ref could not resolve to a commit: the API throttled and ``git ls-remote`` failed.

    Deliberately not a ``GitHubThrottleError``: the download throttle fallback
    must not treat it as a retryable file-API throttle. APM never locks the
    dependency without its commit.
    """

    def __init__(
        self,
        dependency: str,
        ref: str,
        throttle: GitHubThrottleError,
        reason: str,
        *,
        anonymous: bool = True,
    ) -> None:
        self.dependency = dependency
        self.ref = ref
        self.throttle = throttle
        kind = "anonymous " if anonymous else ""
        remedy = (
            "Set APM_GITHUB_AUTH_FIRST=1 to authenticate GitHub API calls up front "
            "(recommended for batch and CI runs), or retry after the rate limit resets."
            if anonymous
            else "Retry after the rate limit resets."
        )
        super().__init__(
            f"Could not resolve {dependency} (ref {ref}) to a commit: the {kind}"
            f"GitHub API rate limit for {throttle.host} is exhausted "
            f"(HTTP {throttle.throttle.status_code}) and git ls-remote also failed "
            f"({reason}). APM does not lock a dependency without its commit. {remedy}"
        )


def raise_for_github_throttle(response: object, host: str, *, read_body: bool = False) -> None:
    """Raise ``GitHubThrottleError`` when *response* is conclusively throttled."""
    error = github_throttle_error(response, host, read_body=read_body)
    if error is not None:
        raise error
