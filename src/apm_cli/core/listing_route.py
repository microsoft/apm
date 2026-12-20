"""Route an anonymous GitHub git failure whose 403 body git hid (#5643).

Git prints ``returned error: 403`` without the response body, so a throttled
anonymous listing looks like an access refusal. Before any credential lookup,
one anonymous probe of the same repository decides: only an auth challenge
lets the caller resolve a credential; a throttle, an open repository, or an
unknown answer never does. The probe asks the origin git contacted: the
dependency's URL after git's ``url.insteadOf`` rewrites, under the same
config the anonymous attempt used (R160). A rewrite to anything but plain
https is UNKNOWN with no request. The probe takes proxy and CA settings from
the standard environment, not git config; when it cannot get an answer it
reports UNKNOWN, which never unlocks a credential. A challenge from a mirror on
another origin never unlocks this host's credential (it could only be sent to
this host).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import TypeVar
from urllib.parse import urlsplit

from apm_cli.core.auth_outcome import AuthOutcomeKind, classify_auth_outcome, hides_forbidden_body
from apm_cli.deps.github_rate_limit import (
    GitHubThrottleError,
    ListingProbe,
    listing_throttle_error,
    probe_listing_url,
)

T = TypeVar("T")

ESCALATE = object()
"""The failure may need a credential: the caller continues its escalation."""

_GITHUB_CLASS_KINDS = frozenset({"github", "ghe_cloud", "ghes"})


class ListingThrottledError(GitHubThrottleError):
    """A git listing or clone the probe typed as not needing a credential; names the
    repository and the remedy wherever it surfaces (a throttle to every handler)."""

    def __init__(
        self, probe: ListingProbe, host: str, path: str, mirror: str | None = None
    ) -> None:
        base = listing_throttle_error(probe, host)
        super().__init__(base.throttle, base.host)
        self.path, self.mirror = path, mirror
        if mirror is None:
            message = (
                f"{path}: anonymous git access to {base.host} was refused (HTTP 403) and no "
                f"credential was sent. {_refused_listing_remedy(base.host)}"
            )
        else:  # the refusal came from the url.insteadOf mirror, not from the host
            message = (
                f"{path}: {mirror}, which git uses for {base.host} through a url.insteadOf "
                f"rewrite, refused anonymous access (HTTP 403) and no credential was sent. "
                f"Check the mirror, or remove the rewrite."
            )
        self.args = (message,)


def _refused_listing_remedy(host: str) -> str:
    """The next step for *host*: APM_GITHUB_AUTH_FIRST changes github.com only."""
    from apm_cli.core.host_providers import classify_host_provider
    from apm_cli.core.token_manager import credential_sources_hint

    provider = classify_host_provider(host)
    if provider.kind == "github":
        return (
            "Set APM_GITHUB_AUTH_FIRST=1 to authenticate GitHub requests up front "
            "(recommended for batch and CI runs), or retry after the rate limit resets."
        )
    return (
        f"Provide a token for {host} ({credential_sources_hint(provider.credential_purpose)}) "
        "if the repository needs access, or retry after the rate limit resets."
    )


class MirrorChallengeError(RuntimeError):
    """A ``url.insteadOf`` mirror on another origin asked for credentials."""

    def __init__(self, path: str, host: str, mirror: str) -> None:
        super().__init__(
            f"{path}: {mirror}, which git uses for {host} through a url.insteadOf rewrite, "
            f"asks for credentials; the {host} credential was not sent to it. Configure a "
            f"git credential helper for {mirror}, allow anonymous reads on the mirror, or "
            "remove the url.insteadOf rewrite."
        )
        self.path, self.mirror = path, mirror


def _origin(url: str) -> tuple[str, str, int | None]:
    from apm_cli.core.host_providers import bare_host

    parts = urlsplit(url)
    return parts.scheme.lower(), bare_host(parts.hostname or ""), parts.port or 443


def _effective_repository_url(host_info, path: str, env) -> tuple[str, str | None]:
    """``(logical URL, the URL git contacts after url.insteadOf or None)``."""
    from apm_cli.core.host_providers import bare_host, url_authority
    from apm_cli.utils.git_env import effective_git_url

    repo = path.strip("/").removesuffix(".git")
    # Case-folded as before: git matches url.<base>.insteadOf prefixes byte for byte.
    logical = f"https://{url_authority(bare_host(host_info.host), host_info.port)}/{repo}.git"
    try:
        return logical, effective_git_url(logical, dict(env) if env is not None else None)
    except Exception:  # an unreadable config never unlocks a credential
        return logical, None


def route_hidden_forbidden(
    host_info,
    path: str | None,
    exc: BaseException,
    retry: Callable[[], T],
    env: Mapping[str, str] | None = None,
) -> T | object:
    """``ESCALATE``, or the anonymous retry's result; raises a typed throttle error.

    *retry* repeats the anonymous attempt once, used only when the repository
    answers anonymously (the 403 was transient). *env* is the anonymous
    attempt's git env: its ``insteadOf`` rewrites pick the origin probed. A
    credential challenge git received from a mirror on another origin ends
    here too: this host's credential is never offered to it.
    """
    if host_info.kind not in _GITHUB_CLASS_KINDS or not path:
        return ESCALATE
    hidden = hides_forbidden_body(exc)
    if not hidden and not _git_challenged(exc):
        return ESCALATE
    logical, effective = _effective_repository_url(host_info, path, env)
    mirror = (
        urlsplit(effective).netloc if effective and _origin(effective) != _origin(logical) else None
    )
    if not hidden:
        if mirror is not None:
            raise MirrorChallengeError(path, host_info.host, mirror) from exc
        return ESCALATE
    probe = probe_listing_url(effective) if effective else ListingProbe.UNKNOWN
    if probe is ListingProbe.CHALLENGE:
        if mirror is not None:
            raise MirrorChallengeError(path, host_info.host, mirror) from exc
        return ESCALATE
    if probe is ListingProbe.OPEN:
        try:
            return retry()
        except Exception as retry_exc:
            if not _retry_hides_forbidden_body(retry_exc):
                raise  # e.g. a missing ref: reported as is, never as a rate limit
            raise ListingThrottledError(probe, host_info.host, path, mirror) from retry_exc
    raise ListingThrottledError(probe, host_info.host, path, mirror) from exc


def _git_challenged(exc: BaseException) -> bool:
    """Whether git reported a credential challenge (401) for the anonymous attempt."""
    outcome = classify_auth_outcome(host_kind="github", error=exc)
    return outcome.kind is AuthOutcomeKind.AUTH_REQUIRED and outcome.status in (401, None)


def _retry_hides_forbidden_body(retry_exc: BaseException) -> bool:
    """Whether the retry itself (not the 403 it was raised while handling) hid a 403 body."""
    context, retry_exc.__context__ = retry_exc.__context__, None
    try:
        return hides_forbidden_body(retry_exc)
    finally:
        retry_exc.__context__ = context
