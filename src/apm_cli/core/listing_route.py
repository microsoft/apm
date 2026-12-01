"""Route an anonymous GitHub git failure whose 403 body git hid (#5643).

Git prints ``returned error: 403`` without the response body, so a throttled
anonymous listing looks like an access refusal. Before any credential lookup,
one anonymous probe of the same repository decides: only an auth challenge
lets the caller resolve a credential; a throttle, an open repository, or an
unknown answer never does. The probe takes proxy and CA settings from the
standard environment, not git config; when it cannot get an answer it reports
UNKNOWN, which never unlocks a credential.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TypeVar

from apm_cli.core.auth_outcome import hides_forbidden_body
from apm_cli.deps.github_rate_limit import (
    GitHubThrottleError,
    ListingProbe,
    listing_throttle_error,
    probe_listing,
)

T = TypeVar("T")

ESCALATE = object()
"""The failure may need a credential: the caller continues its escalation."""

_GITHUB_CLASS_KINDS = frozenset({"github", "ghe_cloud", "ghes"})


class ListingThrottledError(GitHubThrottleError):
    """A git listing or clone the probe typed as not needing a credential; names the
    repository and the remedy wherever it surfaces (a throttle to every handler)."""

    def __init__(self, probe: ListingProbe, host: str, path: str) -> None:
        base = listing_throttle_error(probe, host)
        super().__init__(base.throttle, base.host)
        self.path = path
        self.args = (
            f"{path}: anonymous git access to {base.host} was refused (HTTP 403) and no "
            "credential was sent. Set APM_GITHUB_AUTH_FIRST=1 to authenticate GitHub "
            "requests up front (recommended for batch and CI runs), or retry after the "
            "rate limit resets.",
        )


def route_hidden_forbidden(
    host_info, path: str | None, exc: BaseException, retry: Callable[[], T]
) -> T | object:
    """``ESCALATE``, or the anonymous retry's result; raises a typed throttle error.

    *retry* repeats the anonymous attempt once, used only when the repository
    answers anonymously (the 403 was transient).
    """
    if host_info.kind not in _GITHUB_CLASS_KINDS or not path or not hides_forbidden_body(exc):
        return ESCALATE
    probe = probe_listing(host_info.host, host_info.port, path)
    if probe is ListingProbe.CHALLENGE:
        return ESCALATE
    if probe is ListingProbe.OPEN:
        try:
            return retry()
        except Exception as retry_exc:
            if not hides_forbidden_body(retry_exc):
                raise  # e.g. a missing ref: reported as is, never as a rate limit
            raise ListingThrottledError(probe, host_info.host, path) from retry_exc
    raise ListingThrottledError(probe, host_info.host, path) from exc
