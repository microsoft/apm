"""Version checking and update notification utilities."""

import os
import re
import sys
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlparse

# The auth, mirror and throttle owners load inside the fetch: the daily-check gate
# (should_check_for_updates) runs after every command, the no-op install included.
if TYPE_CHECKING:
    import requests

    from ..core.auth import AuthResolver

_DEFAULT_REPO = "microsoft/apm"
_PUBLIC_GITHUB_URL = "https://github.com"
_PUBLIC_API_BASE = "https://api.github.com"
_VERSION_CHECK_AUTH_RESOLVER: "AuthResolver | None" = None
_VERSION_CHECK_AUTH_RESOLVER_LOCK = threading.RLock()


def _get_air_gap_github_url() -> str:
    """Return the normalised GITHUB_URL, or the public GitHub URL.

    An invalid value is a release-metadata configuration error, raised before
    any request (R119).
    """
    from ..core.host_providers import InvalidGitHubUrlError, configured_github_url

    try:
        return configured_github_url()
    except InvalidGitHubUrlError as exc:
        raise ReleaseMetadataError("configuration", str(exc)) from None


def release_route_hosts(github_url: str | None) -> frozenset[str]:
    """Every host the release and self-update routes contact for *github_url*.

    The installer and release assets use the configured host; release
    metadata uses :func:`_releases_api_root`. The no-direct gate classifies
    exactly these hosts, so gate and route share one derivation.
    """
    from ..core.host_providers import bare_host, parse_github_url

    url = parse_github_url(github_url)
    hosts = (urlparse(url).hostname, urlparse(_releases_api_root(url)).hostname)
    return frozenset(bare_host(host) for host in hosts if host)


def _get_air_gap_repo() -> str:
    """Return APM_REPO env var, or the default microsoft/apm repository."""
    return os.environ.get("APM_REPO", _DEFAULT_REPO)


def _get_air_gap_version() -> str | None:
    """Return VERSION env var if set and non-empty, otherwise None."""
    v = os.environ.get("VERSION", "")
    return v if v else None


def _build_releases_api_url(
    github_url: str, repo: str, release_metadata_url: str | None = None
) -> str:
    """Build the release metadata URL for the given host and repository.

    ``APM_RELEASE_METADATA_URL`` wins when configured so enterprise mirrors can
    publish a static ``latest.json`` without emulating the GitHub API path. For
    public GitHub, targets api.github.com directly; for GHE.com, the
    ``api.<subdomain>.ghe.com`` host. For GitHub Enterprise Server (any other
    GITHUB_URL value), uses the /api/v3 prefix on the configured host.
    """
    if release_metadata_url is not None:
        return release_metadata_url
    return f"{_releases_api_root(github_url)}/repos/{repo}/releases/latest"


def _build_releases_list_api_url(github_url: str, repo: str) -> str:
    """Build the release-list metadata URL for prerelease channel lookup."""
    return f"{_releases_api_root(github_url)}/repos/{repo}/releases?per_page=5"


def _releases_api_root(github_url: str) -> str:
    """API root for *github_url*, derived through the host-provider owner (#5592).

    The hostname is normalised (case, trailing dot) by ``bare_host`` before the
    owner decides: github.com -> api.github.com, ``<sub>.ghe.com`` ->
    ``https://api.<sub>.ghe.com``. GHES keeps the configured scheme, port and
    path prefix with ``/api/v3``.
    """
    if github_url == _PUBLIC_GITHUB_URL:
        return _PUBLIC_API_BASE
    from ..core.host_providers import bare_host, github_api_base, url_authority

    try:
        parsed = urlparse(github_url)
        host = bare_host(parsed.hostname or "")
        if host == "github.com" or host.endswith(".ghe.com"):
            return github_api_base(host)
        port = parsed.port
    except ValueError:
        raise ReleaseMetadataError(
            "configuration",
            "Invalid release metadata host configuration. Check GITHUB_URL for a valid HTTPS URL.",
        ) from None
    path = parsed.path.rstrip("/")
    return f"{parsed.scheme.lower() or 'https'}://{url_authority(host, port)}{path}/api/v3"


def _get_version_check_auth_resolver() -> "AuthResolver":
    """Return the reusable resolver for non-blocking version checks."""
    global _VERSION_CHECK_AUTH_RESOLVER
    from ..core.auth import AuthResolver

    with _VERSION_CHECK_AUTH_RESOLVER_LOCK:
        if _VERSION_CHECK_AUTH_RESOLVER is None:
            _VERSION_CHECK_AUTH_RESOLVER = AuthResolver(allow_external_fallback=False)
        return _VERSION_CHECK_AUTH_RESOLVER


def _reset_version_check_auth_resolver_for_tests() -> None:
    """Reset the cached version-check resolver for isolated unit tests."""
    global _VERSION_CHECK_AUTH_RESOLVER
    with _VERSION_CHECK_AUTH_RESOLVER_LOCK:
        _VERSION_CHECK_AUTH_RESOLVER = None


def _get_github_token(github_url: str | None = None, repo: str | None = None) -> str | None:
    """Return a GitHub token through AuthResolver, or None.

    Version checks only need environment-scoped tokens. Disabling external
    fallback avoids invoking gh or git credential helpers from the non-blocking
    startup update check while keeping the token precedence centralized.
    """
    from ..core.host_providers import bare_host

    try:
        parsed = urlparse(github_url or _get_air_gap_github_url())
        host = bare_host(parsed.hostname or "") or "github.com"
    except ValueError:
        raise ReleaseMetadataError(
            "configuration",
            "Invalid release metadata host configuration. Check GITHUB_URL for a valid HTTPS URL.",
        ) from None
    effective_repo = repo or _get_air_gap_repo()
    org = effective_repo.split("/", 1)[0] if "/" in effective_repo else None
    with _VERSION_CHECK_AUTH_RESOLVER_LOCK:
        resolver = _get_version_check_auth_resolver()
        # Version checks run in env-sensitive startup/test paths; reuse the
        # resolver object but refresh contexts so token env changes are visible.
        resolver.clear_cache()
        context = resolver.resolve(host, org=org)
    return context.token


def _normalize_release_tag(tag_name: str) -> str | None:
    """Normalize and validate a GitHub release tag."""
    if tag_name.startswith("v"):
        tag_name = tag_name[1:]
    if re.match(r"^\d+\.\d+\.\d+(a\d+|b\d+|rc\d+)?$", tag_name):
        return tag_name
    return None


class ReleaseMetadataError(RuntimeError):
    """A token-free, actionable release-discovery failure."""

    def __init__(self, reason: str, message: str) -> None:
        self.reason = reason
        super().__init__(message)


def _release_http_error(response: "requests.Response") -> ReleaseMetadataError | None:
    """Classify HTTP failures without exposing server bodies or credentials."""
    from ..deps.github_rate_limit import classify_github_throttle

    status = response.status_code
    if status == 200:
        return None
    headers = response.headers
    message = None
    try:
        body = response.json()
        if isinstance(body, dict):
            message = body.get("message")
    except ValueError:
        pass
    throttle = classify_github_throttle(
        status, headers if isinstance(headers, Mapping) else None, message=message
    )
    if throttle is not None:
        return ReleaseMetadataError(
            "rate-limit",
            f"Release metadata rate limit (HTTP {status}). Wait for the limit to reset; "
            "for anonymous shared-IP limits, configure an accepted GitHub token.",
        )
    if status in (401, 403):
        return ReleaseMetadataError(
            "auth",
            f"Release metadata authentication/authorization failed (HTTP {status}). "
            "Check the credential's validity and repository access, or pin VERSION.",
        )
    if 300 <= status < 400:
        return ReleaseMetadataError(
            "redirect",
            f"Release metadata redirects are not followed (HTTP {status}). "
            "Set APM_RELEASE_METADATA_URL to the final JSON endpoint, or pin VERSION.",
        )
    return ReleaseMetadataError(
        "http",
        f"Release metadata request failed (HTTP {status}). "
        "Check the configured host/repository or metadata mirror, or pin VERSION.",
    )


def get_latest_version_from_github(
    repo: str | None = None,
    timeout: int = 2,
    *,
    include_prerelease: bool = False,
    raise_errors: bool = False,
) -> str | None:
    """Fetch the latest release version from GitHub or a configured mirror.

    Respects the following environment variables (matching install.sh semantics):
      - ``VERSION``: when set, the API call is skipped entirely and the pinned
        version is returned directly.  Required for fully air-gapped setups.
      - ``APM_RELEASE_METADATA_URL``: exact mirror URL for release metadata.
      - ``APM_NO_DIRECT_FALLBACK``: when set to ``1``/``true``/``yes``/``on``,
        public GitHub metadata is not queried unless a mirror URL or ``VERSION``
        is configured.
      - ``GITHUB_URL``: base URL of the GitHub host (default
        ``https://github.com``).  A non-default value is treated as a GitHub
        Enterprise Server instance and the API is addressed at
        ``{GITHUB_URL}/api/v3``.
      - ``APM_REPO``: repository in ``owner/repo`` form (default
        ``microsoft/apm``).

    Also sends an Authorization header when a GitHub token is present in the
    environment (GITHUB_APM_PAT > GITHUB_TOKEN > GH_TOKEN) and no metadata
    mirror is configured. Rejected credentials get one anonymous retry only for
    canonical public microsoft/apm metadata, never for a throttle or an operator
    host/repository/mirror override. The token value is never logged or echoed.

    Args:
        repo: Repository override in ``owner/repo`` form.  When *None* (the
            default), the value of ``APM_REPO`` env var is used, falling back
            to ``microsoft/apm``.
        timeout: Request timeout in seconds (default: 2 for non-blocking).
        raise_errors: Raise actionable errors for explicit self-update; background
            checks retain their quiet ``None`` result on lookup failures.

    Returns:
        Version string (e.g., ``"0.6.3"``) or ``None`` if unable to fetch.
    """
    from ..bootstrap_mirror import (
        get_release_metadata_url,
        no_direct_fallback_enabled,
        release_metadata_public_lookup_blocked,
    )

    # When VERSION is pinned, skip the network call entirely.
    pinned = _get_air_gap_version()
    if pinned is not None:
        return _normalize_release_tag(pinned)

    try:
        import requests
    except ImportError:
        return None

    try:
        effective_repo = _get_air_gap_repo() if repo is None else repo
        github_url = _get_air_gap_github_url()
        release_metadata_url = get_release_metadata_url()
        if release_metadata_public_lookup_blocked(github_url):
            return None
        if include_prerelease and release_metadata_url is None:
            url = _build_releases_list_api_url(github_url, effective_repo)
        else:
            url = _build_releases_api_url(github_url, effective_repo, release_metadata_url)
        token = (
            _get_github_token(github_url, effective_repo) if release_metadata_url is None else None
        )
        headers = {"Authorization": f"token {token}"} if token else {}

        def fetch(request_headers: dict[str, str]) -> requests.Response:
            # Explicit auth suppresses requests' ambient .netrc lookup, including
            # on the anonymous retry and mirrors. Do not follow metadata redirects.
            return requests.get(
                url,
                headers=request_headers,
                timeout=timeout,
                auth=lambda request: request,
                allow_redirects=False,
            )

        response = fetch(headers)
        error = _release_http_error(response)
        if (
            error is not None
            and error.reason == "auth"
            and headers
            and github_url == _PUBLIC_GITHUB_URL
            and effective_repo == _DEFAULT_REPO
            and release_metadata_url is None
            and not no_direct_fallback_enabled()
        ):
            response = fetch({})
            error = _release_http_error(response)
        if error is not None:
            raise error

        try:
            data = response.json()
        except ValueError:
            raise ReleaseMetadataError(
                "malformed",
                "Invalid release metadata JSON. Check the source or publish a valid latest.json mirror.",
            ) from None
        if include_prerelease and release_metadata_url is None:
            if not isinstance(data, list):
                raise ReleaseMetadataError(
                    "malformed",
                    "Invalid release metadata; expected a release list. Check the source or pin VERSION.",
                )
            for release in data:
                if not isinstance(release, dict):
                    continue
                if release.get("draft"):
                    continue
                if not release.get("prerelease"):
                    continue
                normalized = _normalize_release_tag(str(release.get("tag_name", "")))
                if normalized is not None:
                    return normalized
            return None

        tag_name = data.get("tag_name") if isinstance(data, dict) else None
        normalized = _normalize_release_tag(tag_name) if isinstance(tag_name, str) else None
        if normalized is None:
            raise ReleaseMetadataError(
                "malformed",
                "Invalid release metadata; expected a valid tag_name. "
                "Check the source or publish a valid latest.json mirror, or pin VERSION.",
            )
        return normalized
    except (requests.RequestException, OSError):
        if raise_errors:
            raise ReleaseMetadataError(
                "network",
                "Release metadata network request failed. Check connectivity, proxy and TLS settings, then retry.",
            ) from None
        return None
    except ReleaseMetadataError:
        if raise_errors:
            raise
        return None


def parse_version(version_str: str) -> tuple[int, int, int, str] | None:
    """
    Parse a semantic version string into components.

    Args:
        version_str: Version string like "0.6.3" or "0.7.0a1"

    Returns:
        Tuple of (major, minor, patch, prerelease) or None if invalid
        prerelease is empty string for stable releases
    """
    # Match version pattern: major.minor.patch[prerelease]
    match = re.match(r"^(\d+)\.(\d+)\.(\d+)(a\d+|b\d+|rc\d+)?$", version_str)
    if not match:
        return None

    major = int(match.group(1))
    minor = int(match.group(2))
    patch = int(match.group(3))
    prerelease = match.group(4) or ""

    return (major, minor, patch, prerelease)


_RELEASE_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:(a|b|rc)(\d+))?(?:\+[0-9A-Za-z.-]+)?$")
_PRERELEASE_RANK = {"a": 0, "b": 1, "rc": 2}
_STABLE_RANK = 3


def release_precedence(version: str) -> tuple[int, int, int, int, int] | None:
    """Return a sortable key for an APM release version, or ``None`` if invalid.

    Accepts ``X.Y.Z`` and the ``aN`` / ``bN`` / ``rcN`` prereleases APM
    publishes. Prereleases sort before their release and numerically within
    a kind (``a9 < a10``). ``+build`` metadata is accepted and ignored.
    """
    match = _RELEASE_RE.match(version)
    if not match:
        return None
    major, minor, patch, kind, number = match.groups()
    rank = _PRERELEASE_RANK[kind] if kind else _STABLE_RANK
    return (int(major), int(minor), int(patch), rank, int(number) if number else 0)


def is_newer_version(current: str, latest: str) -> bool:
    """
    Compare two semantic versions.

    Args:
        current: Current version string
        latest: Latest version string

    Returns:
        True if latest is newer than current
    """
    current_key = release_precedence(current)
    latest_key = release_precedence(latest)

    # If either version is invalid, assume no update needed
    if current_key is None or latest_key is None:
        return False
    return latest_key > current_key


def get_update_cache_path() -> Path:
    """Get path to version update cache file."""
    # Use a cache directory in user's home
    if sys.platform == "win32":
        cache_dir = Path.home() / "AppData" / "Local" / "apm" / "cache"
    else:
        # Unix-like systems (macOS, Linux)
        cache_dir = Path.home() / ".cache" / "apm"

    cache_dir.mkdir(parents=True, exist_ok=True)
    return cache_dir / "last_version_check"


def should_check_for_updates() -> bool:
    """
    Determine if we should check for updates based on cache.

    Checks at most once per day to avoid slowing down CLI.

    Returns:
        True if we should check for updates
    """
    try:
        cache_path = get_update_cache_path()

        if not cache_path.exists():
            return True

        # Check file age
        import time

        file_age_seconds = time.time() - cache_path.stat().st_mtime

        # Check once per day (86400 seconds)
        return file_age_seconds > 86400
    except Exception:
        # If any error, allow check
        return True


def save_version_check_timestamp():
    """Save timestamp of last version check to cache."""
    try:
        cache_path = get_update_cache_path()
        cache_path.touch()
    except Exception:
        # Silently fail if unable to save
        pass


def check_for_updates(current_version: str) -> str | None:
    """
    Check if a newer version is available.

    This function is designed to be non-blocking and cache-aware.

    Args:
        current_version: Current installed version

    Returns:
        Latest version string if update available, None otherwise
    """
    # Skip check if done recently
    if not should_check_for_updates():
        return None

    # Fetch latest version from GitHub
    latest_version = get_latest_version_from_github()

    # Save check timestamp regardless of result
    save_version_check_timestamp()

    if not latest_version:
        return None

    # Compare versions
    if is_newer_version(current_version, latest_version):
        return latest_version

    return None
