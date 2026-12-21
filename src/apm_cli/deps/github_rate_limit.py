"""Typed, token-free classification of GitHub API throttles."""

from __future__ import annotations

import contextlib
import math
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum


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
        # The one table of GitHub throttle wording lives in auth_outcome.
        from apm_cli.core.auth_outcome import GITHUB_THROTTLE_BODY_SIGNALS

        if any(signal in normalized for signal in GITHUB_THROTTLE_BODY_SIGNALS):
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


class ListingProbe(StrEnum):
    """What one anonymous ``info/refs`` request says about a git-hidden 403 (#5643)."""

    THROTTLED = "throttled"  # a header or documented body throttle signal
    OPEN = "open"  # anonymous access works now: the 403 was transient
    CHALLENGE = "challenge"  # 401 or WWW-Authenticate: the repository needs auth
    UNKNOWN = "unknown"  # anything else, including a network error or timeout


_PROBE_MEMO = "github-listing-probes"
_ADVERTISEMENT_MEMO = "github-listing-advertisements"
_PROBE_TIMEOUT = (5, 10)


def probe_listing(host: str, port: int | None, repo_path: str) -> ListingProbe:
    """Type an anonymous git 403 whose body git never shows (#5643, D1).

    Git reports only "returned error: 403", so a body-only GitHub throttle
    would read as an auth challenge and unlock a credential. One anonymous
    ``info/refs`` GET for the dependency's logical origin reads the answer
    instead: no credential header, no ``.netrc``, no redirect hop. Proxy and CA
    come from the standard environment; an ``insteadOf`` rewrite to a mirror
    means the canonical host is asked, which can only withhold a credential.
    Only CHALLENGE may unlock one. THROTTLED is memoised per origin (every
    later repository there is withheld too) and OPEN per repository, both for
    the command.
    """
    url = listing_repo_url(host, port, repo_path)
    return ListingProbe.UNKNOWN if url is None else probe_listing_url(url)


def listing_repo_url(host: str, port: int | None, repo_path: str) -> str | None:
    """The logical ``https`` repository URL :func:`probe_listing` asks, or ``None``.

    The host is case-folded as it always was here (memo keys and ``insteadOf``
    prefixes read it); :func:`url_authority` adds the port and IPv6 brackets.
    """
    from apm_cli.core.host_providers import bare_host, url_authority

    parts = [part for part in repo_path.strip("/").split("/") if part]
    if len(parts) < 2:
        return None
    owner, repo = parts[0], parts[1].removesuffix(".git")
    return f"https://{url_authority(bare_host(host), port)}/{owner}/{repo}.git"


def probe_listing_url(repo_url: str) -> ListingProbe:
    """:func:`probe_listing` for the repository URL git contacts (after ``insteadOf``).

    Anything but a plain ``https`` URL (ssh, file, userinfo, query) is
    ``UNKNOWN`` with no request: it never unlocks a credential. Every answer is
    this URL's own: a throttle is memoised for the whole origin only on an
    origin-wide signal (429, ``X-RateLimit-Remaining: 0``, ``Retry-After``); a
    body-only throttle, like OPEN, is memoised for this repository URL only, so
    another repository's auth challenge on the origin is never masked.
    """
    import urllib.parse

    from apm_cli.core.host_providers import url_authority
    from apm_cli.core.invocation_memo import invocation_memo

    try:
        parts = urllib.parse.urlsplit(repo_url)
        port = parts.port
    except ValueError:
        return ListingProbe.UNKNOWN
    if (
        parts.scheme.lower() != "https"
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
    ):
        return ListingProbe.UNKNOWN
    authority = url_authority(parts.hostname, port)
    path = parts.path.rstrip("/")
    key = (authority, _repository_key_path(parts.hostname, path))
    memo = invocation_memo(_PROBE_MEMO)
    if memo is not None and (authority in memo or key in memo):
        return memo.get(authority) or memo[key]
    probe, signal, advertisement = _probe(
        f"https://{authority}{path}/info/refs?service=git-upload-pack"
    )
    if memo is not None and probe is ListingProbe.THROTTLED and signal in _ORIGIN_WIDE:
        memo[authority] = probe  # an origin-wide rate limit covers every repository
    elif memo is not None and probe in (ListingProbe.THROTTLED, ListingProbe.OPEN):
        memo[key] = probe
    advertisements = invocation_memo(_ADVERTISEMENT_MEMO)
    if advertisements is not None and probe is ListingProbe.OPEN and advertisement is not None:
        advertisements[key] = advertisement  # the listing that follows reuses it (#5691)
    return probe


def probed_advertisement(repo_url: str) -> bytes | None:
    """The anonymous ref advertisement an OPEN probe of *repo_url* read in this command.

    Only a smart-HTTP advertisement the repository served anonymously, keyed
    by the URL git contacts (origin and repository path), within one command
    (#5691). ``None`` otherwise: the caller lists with git as before.
    """
    import urllib.parse

    from apm_cli.core.host_providers import url_authority
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo(_ADVERTISEMENT_MEMO)
    if not memo:
        return None
    try:
        parts = urllib.parse.urlsplit(repo_url)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme.lower() != "https" or not parts.hostname or parts.username is not None:
        return None
    authority = url_authority(parts.hostname, port)
    return memo.get((authority, _repository_key_path(parts.hostname, parts.path.rstrip("/"))))


def _repository_key_path(host: str, path: str) -> str:
    """The repository path as a memo key: case-folded only where the host ignores case.

    GitHub-class hosts (github.com, GHE Cloud, GHES) resolve ``Org/Repo`` and
    ``org/repo`` to one repository; any other host or mirror may not, so its
    path is kept exact and two such repositories never share an answer.
    """
    from apm_cli.core.host_providers import classify_host_provider

    kind = classify_host_provider(host).kind
    return path.lower() if kind in {"github", "ghe_cloud", "ghes"} else path


_ORIGIN_WIDE = frozenset({"http-429", "remaining-zero", "retry-after"})


def _probe(url: str) -> tuple[ListingProbe, str | None, bytes | None]:
    """``(answer, throttle signal, advertisement)`` of one anonymous request to *url*.

    An OPEN answer that is a smart-HTTP ref advertisement is read (size and
    time capped) so the listing that follows needs no second request (#5691).
    """
    from apm_cli.utils.http_credentials import CredentialScopedSession, origin_bounded_request

    try:
        with (
            CredentialScopedSession(ambient_credentials=False) as session,
            origin_bounded_request(
                session,
                "GET",
                url,
                base_url=url,
                max_hops=0,
                ambient_credentials=False,
                timeout=_PROBE_TIMEOUT,
                stream=True,
            ) as response,
        ):
            status = response.status_code
            if status == 401:
                return ListingProbe.CHALLENGE, None, None  # this URL's own challenge
            throttle = github_throttle_error(response, "", read_body=True)
            if throttle is not None:  # a throttle never unlocks a credential (D1(a))
                return ListingProbe.THROTTLED, throttle.throttle.signal, None
            if response.headers.get("WWW-Authenticate") is not None:
                return ListingProbe.CHALLENGE, None, None
            if 200 <= status < 300:
                return ListingProbe.OPEN, None, _advertisement(response)
            return ListingProbe.UNKNOWN, None, None
    except Exception:  # a probe failure is never evidence for a credential
        return ListingProbe.UNKNOWN, None, None


def _advertisement(response) -> bytes | None:
    """The body of a 200 smart-HTTP ref advertisement, or ``None`` (never an error)."""
    import time

    from apm_cli.deps.anonymous_ref_listing import (
        _ADVERTISEMENT_TYPE,
        _DEADLINE_SECONDS,
        _read_body,
    )

    content_type = response.headers.get("Content-Type", "").split(";")[0].strip()
    if response.status_code != 200 or content_type != _ADVERTISEMENT_TYPE:
        return None
    try:
        return _read_body(response, time.monotonic() + _DEADLINE_SECONDS)
    except Exception:  # an unread body only costs the listing its own request
        return None


def listing_throttle_error(probe: ListingProbe, host: str) -> GitHubThrottleError:
    """The typed throttle a non-CHALLENGE listing probe stands for (no credential)."""
    return GitHubThrottleError(GitHubThrottle(403, f"listing-probe-{probe.value}"), host)


def non_auth_failure_advice(error: object, host: str, *, subject: str = "") -> str:
    """The next step for a public GitHub failure that is not an auth challenge.

    A throttle is named as one, first, with the opt-in that authenticates
    GitHub requests up front: APM never sends a credential on a rate limit
    (D1, #5643). *subject* (``" while ..."``) names what the request was for.
    Anything else is a connectivity problem.
    """
    if is_rate_limited(error):
        if credential_was_presented(error):
            # An authenticated request was throttled: authenticating up front cannot help.
            return (
                f"The GitHub API rate limit for {host} is exhausted for the authenticated "
                f"request{subject}; retry after it resets."
            )
        unconfirmed = _unconfirmed_listing_refusal(error)
        status = "HTTP 429" if _is_http_429(error) else "HTTP 403 rate limit"
        cause = (
            f"GitHub refused the anonymous request to {host}{subject} (HTTP 403) without "
            "an auth challenge, so APM sent no credential"
            if unconfirmed
            else f"GitHub rate-limited the anonymous request to {host}{subject} ({status}), "
            "and APM sends no credential on a rate limit"
        )
        return (
            f"{cause}. Set APM_GITHUB_AUTH_FIRST=1 to authenticate GitHub requests up "
            "front (recommended for batch and CI runs), or retry after the rate limit resets."
        )
    return (
        f"Could not connect to {host} (network error, not an auth failure). "
        "Check your internet connection and proxy settings. "
        "Run with --verbose for details."
    )


_CREDENTIAL_PRESENTED = "apm_credential_presented"


def mark_credential_presented(error: BaseException) -> None:
    """Record that the request *error* answered carried a credential (throttle wording)."""
    with contextlib.suppress(AttributeError, TypeError):
        setattr(error, _CREDENTIAL_PRESENTED, True)


def credential_was_presented(error: object) -> bool:
    """Whether :func:`mark_credential_presented` marked *error*."""
    return getattr(error, _CREDENTIAL_PRESENTED, False) is True


def _is_http_429(error: object) -> bool:
    from apm_cli.core.auth_outcome import reports_http_429

    seen: set[int] = set()
    current = error
    while isinstance(current, BaseException) and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, GitHubThrottleError):
            return current.throttle.signal == "http-429"
        current = current.__cause__ or current.__context__
    return reports_http_429(error)


def is_rate_limited(error: object) -> bool:
    """Whether *error* is a GitHub throttle that withheld every credential (D1)."""
    from apm_cli.core.auth_outcome import AuthOutcomeKind, classify_auth_outcome

    return classify_auth_outcome(host_kind="github", error=error).kind is AuthOutcomeKind.THROTTLED


def _unconfirmed_listing_refusal(error: object) -> bool:
    """Whether *error* is a listing 403 the probe could not confirm as a rate limit."""
    seen: set[int] = set()
    current = error
    while isinstance(current, BaseException) and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, GitHubThrottleError):
            signal = current.throttle.signal
            return signal.startswith("listing-probe-") and signal != "listing-probe-throttled"
        current = current.__cause__ or current.__context__
    return False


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
            f"API rate limit for {throttle.host} is exhausted "
            f"(HTTP {throttle.throttle.status_code}) and git ls-remote also failed "
            f"({reason}). APM does not lock a dependency without its commit. {remedy}"
        )


def raise_for_github_throttle(response: object, host: str, *, read_body: bool = False) -> None:
    """Raise ``GitHubThrottleError`` when *response* is conclusively throttled."""
    error = github_throttle_error(response, host, read_body=read_body)
    if error is not None:
        raise error
