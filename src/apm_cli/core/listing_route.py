"""Route an anonymous GitHub git failure whose 403 body git hid (#5643).

Git prints ``returned error: 403`` without the response body, so a throttled
anonymous listing looks like an access refusal. Before any credential lookup,
one anonymous probe of the same repository decides: only an auth challenge
lets the caller resolve a credential; a throttle, an open repository, or an
unknown answer never does.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TypeVar

from apm_cli.core.auth_outcome import hides_forbidden_body
from apm_cli.deps.github_rate_limit import ListingProbe, listing_throttle_error, probe_listing

T = TypeVar("T")

ESCALATE = object()
"""The failure may need a credential: the caller continues its escalation."""

_GITHUB_CLASS_KINDS = frozenset({"github", "ghe_cloud", "ghes"})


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
            raise listing_throttle_error(probe, host_info.host) from retry_exc
    raise listing_throttle_error(probe, host_info.host) from exc
