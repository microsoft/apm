"""Fetch, parse, and cache marketplace.json from Git hosting repositories.

Dispatches over a ``_FETCHERS`` table keyed by ``source.kind``:

- ``github`` / ``gitlab`` -> host file API via ``_fetch_via_api`` (auth-routed
  through ``AuthResolver.try_with_fallback`` and the JSON sidecar cache).
- ``ado`` -> Azure DevOps REST items API (``_fetch_ado``, auth-routed through
  ``AuthResolver.try_with_fallback`` with the JSON sidecar cache), falling back
  to the generic-git path on any REST/transport failure.
- ``git`` -> generic git URL (Gitea, self-hosted, etc.) via subprocess
  through ``GitCache``; ``git ls-remote`` is the freshness check, no JSON
  sidecar cache.
- ``local`` -> bare repo (``git --git-dir=... show <ref>:<file>``), working
  directory, or direct manifest file (path-containment guard); no cache.
- ``url`` -> direct hosted ``marketplace.json`` over HTTPS with digest and
  ETag/Last-Modified cache metadata. A catalog bound by name sends only its
  ``APM_MARKETPLACE_*`` credential (``catalog_binding.catalog_credential``),
  never ambient ``.netrc``; a 401/403 or sign-in redirect raises
  :class:`MarketplaceAccessDeniedError` and is never served from cache.

When ``PROXY_REGISTRY_URL`` is set, GitHub/GHES fetches go through the
Artifactory Archive Entry Download proxy first. Cache lives at
``~/.apm/cache/marketplace/`` with a 1-hour TTL. Explicit freshness
(``require_fresh`` / :func:`catalog_freshness_scope`) revalidates instead of
trusting that TTL and never falls back to stale data (#3279).
"""

import contextlib
import dataclasses
import hashlib
import json
import logging
import os
import re
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import quote, urlsplit

import requests

from ..core.remediation import (
    MARKETPLACE_GIT_ACCESS_FAILED,
    MARKETPLACE_GIT_REWRITE_REJECTED,
)
from ..utils.http_credentials import (
    CredentialScopedSession,
    RedirectRefusedError,
    origin_bounded_request,
    origin_root,
)
from .errors import (
    MarketplaceAuthError,
    MarketplaceEgressRefusedError,
    MarketplaceError,
    MarketplaceFetchError,
    MarketplaceFreshnessError,
    MarketplaceNotCachedError,
)
from .models import (
    ORIGIN_PROJECT,
    MarketplaceManifest,
    MarketplacePlugin,
    MarketplaceSource,
    catalog_digest,
    parse_marketplace_json,
)
from .registry import get_registered_marketplaces

if TYPE_CHECKING:
    from ..core.catalog_credentials import CatalogCredential

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class FetchResult:
    """Cache-layer DTO for a direct remote marketplace.json fetch."""

    data: dict
    digest: str
    etag: str = ""
    last_modified: str = ""


_CACHE_TTL_SECONDS = 3600  # 1 hour
_SIDECAR_KINDS = frozenset({"github", "gitlab", "ado", "url"})
_MAX_MARKETPLACE_JSON_BYTES = 10 * 1024 * 1024
_HTTP_CHUNK_BYTES = 1024 * 1024
_CACHE_DIR_NAME = os.path.join("cache", "marketplace")
_HTTP_SESSION = CredentialScopedSession()

# Candidate locations for marketplace.json in a repository (priority order)
_MARKETPLACE_PATHS = [
    "marketplace.json",
    ".github/plugin/marketplace.json",
    ".claude-plugin/marketplace.json",
]

# Safe ref pattern: letters, digits, dot, slash, hyphen, underscore.
# Rejects empty, leading "-", colons, spaces, and shell metacharacters.
_SAFE_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/\-]*$")


def _validate_ref(ref: str, source_name: str) -> str:
    """Return *ref* unchanged if it matches the safe pattern; raise otherwise.

    Defends both ``_fetch_local`` (subprocess ``git show <ref>:<file>``) and
    ``_fetch_git`` (passes ref through to ``GitCache.get_checkout``) against
    ref-injection in user-supplied marketplace registrations.
    """
    if not _SAFE_REF_RE.match(ref or ""):
        raise MarketplaceFetchError(
            source_name,
            f"Invalid git ref '{ref}': refs must match {_SAFE_REF_RE.pattern}",
        )
    return ref


def _cache_dir() -> str:
    """Return the cache directory, creating it if needed."""
    from ..config import CONFIG_DIR

    d = os.path.join(CONFIG_DIR, _CACHE_DIR_NAME)
    if not _CACHE_READ_ONLY.get() and _CACHE_PENDING.get() is None:
        os.makedirs(d, exist_ok=True)
    return d


def _sanitize_cache_name(name: str) -> str:
    """Sanitize marketplace name for safe use in file paths."""
    from ..utils.path_security import PathTraversalError, validate_path_segments

    safe = re.sub(r"[^a-zA-Z0-9._-]", "_", name)
    # Prevent path traversal even after sanitization
    safe = safe.strip(".").strip("_") or "unnamed"
    # Defense-in-depth: validate with centralized path security
    try:
        validate_path_segments(safe, context="cache name")
    except PathTraversalError:
        safe = "unnamed"
    return safe


def _cache_key(source: MarketplaceSource) -> str:
    """Cache key that includes kind+host to avoid collisions across hosts."""
    kind = source.kind
    if source.origin == ORIGIN_PROJECT:
        # A project name is local to its apm.yml: key by catalog, never by
        # name, so it cannot share a cache entry with a same-named registration.
        identity = "\0".join((kind, source.url, source.ref, source.path))
        return f"project__{hashlib.sha256(identity.encode()).hexdigest()[:16]}"
    if kind == "url":
        return f"url__{hashlib.sha256(source.url.encode()).hexdigest()[:16]}"
    if kind == "local":
        return f"local__{_sanitize_cache_name(source.name)}"
    if kind in ("git", "ado"):
        # Generic git / ADO: include host so a.com/o/r vs b.com/o/r never
        # collapse, and prefix by kind so the same host on the two paths keeps
        # distinct sidecar files.
        host = source.host or "unknown"
        return f"{kind}__{_sanitize_cache_name(host)}__{_sanitize_cache_name(source.name)}"
    normalized_host = (source.host or "github.com").lower()
    if normalized_host == "github.com":
        return source.name
    return f"{_sanitize_cache_name(normalized_host)}__{source.name}"


def _cache_data_path(name: str) -> str:
    return os.path.join(_cache_dir(), f"{_sanitize_cache_name(name)}.json")


def _cache_meta_path(name: str) -> str:
    return os.path.join(_cache_dir(), f"{_sanitize_cache_name(name)}.meta.json")


def _read_cache(name: str) -> dict | None:
    """Read cached marketplace data if valid (not expired)."""
    data_path = _cache_data_path(name)
    meta_path = _cache_meta_path(name)
    if not os.path.exists(data_path) or not os.path.exists(meta_path):
        return None
    try:
        with open(meta_path, encoding="utf-8") as f:
            meta = json.load(f)
        fetched_at = meta.get("fetched_at", 0)
        ttl = meta.get("ttl_seconds", _CACHE_TTL_SECONDS)
        if time.time() - fetched_at > ttl:
            return None  # Expired
        with open(data_path, encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError, KeyError) as exc:
        logger.debug("Cache read failed for '%s': %s", name, exc)
        return None


def _read_stale_cache(name: str) -> dict | None:
    """Read cached data even if expired (stale-while-revalidate)."""
    data_path = _cache_data_path(name)
    if not os.path.exists(data_path):
        return None
    try:
        with open(data_path, encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return None


def _write_cache(
    name: str,
    data: dict,
    *,
    index_digest: str = "",
    etag: str = "",
    last_modified: str = "",
) -> None:
    """Write marketplace data and metadata to cache, unless reads are read-only.

    Inside :func:`catalog_cache_writes_on_success` the write is held and
    persisted only when that scope completes.
    """
    if _CACHE_READ_ONLY.get():
        return
    pending = _CACHE_PENDING.get()
    if pending is not None:
        pending.append(
            (
                name,
                data,
                {"index_digest": index_digest, "etag": etag, "last_modified": last_modified},
            )
        )
        return
    data_path = _cache_data_path(name)
    meta_path = _cache_meta_path(name)
    try:
        with open(data_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        meta = {"fetched_at": time.time(), "ttl_seconds": _CACHE_TTL_SECONDS}
        if index_digest:
            meta["index_digest"] = index_digest
        if etag:
            meta["etag"] = etag
        if last_modified:
            meta["last_modified"] = last_modified
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump(meta, f, indent=2)
    except OSError as exc:
        logger.debug("Cache write failed for '%s': %s", name, exc)


def _clear_cache(name: str) -> None:
    """Remove cached data for a marketplace."""
    for path in (_cache_data_path(name), _cache_meta_path(name)):
        with contextlib.suppress(OSError):
            os.remove(path)


def _read_stale_meta(name: str) -> dict | None:
    """Read cache metadata even when the data cache is expired."""
    meta_path = _cache_meta_path(name)
    if not os.path.exists(meta_path):
        return None
    try:
        with open(meta_path, encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return None


# ---------------------------------------------------------------------------
# Network fetch -- direct remote marketplace.json URL
# ---------------------------------------------------------------------------


def _http_get(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    follow_cross_origin_without_credentials: bool = True,
    base_url: str | None = None,
    **kwargs: object,
):
    """Issue HTTP GET through a shared session without persisting cookies.

    Redirects follow the shared origin-bounded owner: credentials are re-sent
    only within *base_url* (default: the request's origin), and by default a
    hop outside it is followed over HTTPS without any credential header.
    Callers whose redirects carry an auth signal (Azure DevOps sign-in) pass
    ``follow_cross_origin_without_credentials=False`` to get the refusal.
    """
    cookies = getattr(_HTTP_SESSION, "cookies", None)
    if cookies is not None:
        cookies.clear()
    response = origin_bounded_request(
        _HTTP_SESSION,
        "GET",
        url,
        base_url=base_url or origin_root(url),
        headers=headers,
        follow_cross_origin_without_credentials=follow_cross_origin_without_credentials,
        **kwargs,
    )
    if cookies is not None:
        cookies.clear()
    return response


def _read_bounded_response_bytes(resp, url: str, max_bytes: int) -> bytes:
    """Read response body from streaming chunks, enforcing *max_bytes*."""
    chunks: list[bytes] = []
    total = 0
    for chunk in resp.iter_content(chunk_size=_HTTP_CHUNK_BYTES):
        if not chunk:
            continue
        total += len(chunk)
        if total > max_bytes:
            raise MarketplaceFetchError(url, f"marketplace.json exceeds {max_bytes} bytes")
        chunks.append(chunk)
    return b"".join(chunks)


def _read_capped_json(resp, label: str) -> dict:
    """Read and parse a streamed JSON API response under the byte ceiling.

    The GitHub Contents / GitLab raw / ADO REST responses are
    attacker-influenceable (a compromised or MITM'd marketplace repo). The
    direct ``url`` path streams them through :func:`_read_bounded_response_bytes`;
    mirror that ``_MAX_MARKETPLACE_JSON_BYTES`` ceiling here so an oversized body
    cannot be buffered whole and OOM the installer. The caller MUST issue the
    request with ``stream=True`` so ``iter_content`` enforces the cap
    incrementally instead of ``requests`` pre-buffering the entire body before
    we ever see it. The response is closed when the read finishes.
    """
    try:
        content_length = resp.headers.get("Content-Length", "")
        if content_length:
            with contextlib.suppress(ValueError):
                if int(content_length) > _MAX_MARKETPLACE_JSON_BYTES:
                    raise MarketplaceFetchError(
                        label,
                        f"marketplace.json exceeds {_MAX_MARKETPLACE_JSON_BYTES} bytes",
                    )
        raw = _read_bounded_response_bytes(resp, label, _MAX_MARKETPLACE_JSON_BYTES)
    finally:
        close = getattr(resp, "close", None)
        if callable(close):
            close()
    try:
        return json.loads(raw.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError, TypeError, ValueError, RecursionError) as exc:
        raise ValueError(f"Invalid JSON in marketplace file: {exc}") from exc


def _fetch_url_direct(
    url: str,
    *,
    credential: "CatalogCredential",
    etag: str = "",
    last_modified: str = "",
) -> FetchResult | None:
    """Fetch a remote marketplace.json URL over HTTPS.

    *credential* (required) is the catalog's credential decision. Its header
    is sent only within its bound scope, re-checked on every redirect hop;
    hops outside it continue anonymously. Ambient ``.netrc`` credentials are
    never used, even for anonymous catalogs.

    Returns ``None`` for HTTP 304 so callers can serve cached data.
    """
    from .catalog_binding import access_denied_error

    parsed = urlsplit(url)
    if parsed.scheme.lower() != "https":
        raise MarketplaceFetchError(url, "remote marketplace.json URLs must use HTTPS")

    headers = {"User-Agent": "apm-cli"}
    if etag:
        headers["If-None-Match"] = etag
    if last_modified:
        headers["If-Modified-Since"] = last_modified
    headers.update(credential.headers())

    resp = None
    try:
        resp = _http_get(
            url,
            headers=headers,
            base_url=credential.scope_url if credential.presented else None,
            bind_query=credential.presented,
            ambient_credentials=False,
            # The allow-list judged this URL: a hop outside the registered
            # origin (or a bound credential's scope) is refused, never followed.
            follow_cross_origin_without_credentials=False,
            timeout=30,
            stream=True,
        )
    except requests.exceptions.RequestException as exc:
        raise MarketplaceFetchError(url, str(exc)) from exc

    try:
        denied = access_denied_error(credential, resp)
        if denied is not None:
            raise denied
        if resp.status_code == 304:
            return None
        if resp.status_code == 404:
            raise MarketplaceFetchError(url, "404 Not Found")

        try:
            resp.raise_for_status()
        except requests.exceptions.RequestException as exc:
            raise MarketplaceFetchError(url, str(exc)) from exc

        content_length = resp.headers.get("Content-Length", "")
        if content_length:
            with contextlib.suppress(ValueError):
                if int(content_length) > _MAX_MARKETPLACE_JSON_BYTES:
                    raise MarketplaceFetchError(
                        url,
                        f"marketplace.json exceeds {_MAX_MARKETPLACE_JSON_BYTES} bytes",
                    )

        raw = _read_bounded_response_bytes(resp, url, _MAX_MARKETPLACE_JSON_BYTES)
    finally:
        if resp is not None:
            close = getattr(resp, "close", None)
            if callable(close):
                close()

    digest = "sha256:" + hashlib.sha256(raw).hexdigest()

    try:
        data = json.loads(raw.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise MarketplaceFetchError(url, f"invalid JSON response: {exc}") from exc
    if not isinstance(data, dict):
        raise MarketplaceFetchError(url, "marketplace.json root must be an object")

    return FetchResult(
        data=data,
        digest=digest,
        etag=resp.headers.get("ETag", ""),
        last_modified=resp.headers.get("Last-Modified", ""),
    )


# ---------------------------------------------------------------------------
# Network fetch -- API path (GitHub / GitLab)
# ---------------------------------------------------------------------------


def _try_proxy_fetch_raw(
    owner: str,
    repo: str,
    file_path: str,
    ref: str,
) -> bytes | None:
    """Try to fetch a file as raw bytes via the registry proxy."""
    from ..deps.registry_proxy import RegistryConfig

    cfg = RegistryConfig.from_env()
    if cfg is None:
        return None

    from ..deps.artifactory_entry import fetch_entry_from_archive

    return fetch_entry_from_archive(
        host=cfg.authority,
        prefix=cfg.prefix,
        owner=owner,
        repo=repo,
        file_path=file_path,
        ref=ref,
        scheme=cfg.scheme,
        headers=cfg.get_headers(),
    )


def _try_proxy_fetch(
    source: MarketplaceSource,
    file_path: str,
) -> dict | None:
    """Try to fetch marketplace JSON via the registry proxy.

    Returns parsed JSON dict on success, ``None`` when no proxy is
    configured or the entry download fails.
    """
    content = _try_proxy_fetch_raw(source.owner, source.repo, file_path, source.ref)
    if content is None:
        return None

    if len(content) > _MAX_MARKETPLACE_JSON_BYTES:
        logger.debug(
            "Proxy returned oversized marketplace.json for %s/%s %s (%d bytes)",
            source.owner,
            source.repo,
            file_path,
            len(content),
        )
        return None

    try:
        return json.loads(content)
    except (json.JSONDecodeError, ValueError):
        logger.debug(
            "Proxy returned non-JSON for %s/%s %s",
            source.owner,
            source.repo,
            file_path,
        )
        return None


def _github_contents_url(source: MarketplaceSource, file_path: str, host_info) -> str:
    """Build the GitHub Contents API URL for a file (GitHub / GHES / generic)."""
    api_base = host_info.api_base.rstrip("/")
    encoded_path = quote(file_path, safe="/")
    encoded_ref = quote(source.ref, safe="")
    return (
        f"{api_base}/repos/{source.owner}/{source.repo}/contents/{encoded_path}?ref={encoded_ref}"
    )


def _gitlab_file_raw_url(source: MarketplaceSource, file_path: str, host_info) -> str:
    """Build the GitLab REST v4 repository file raw URL."""
    project_path = f"{source.owner}/{source.repo}"
    encoded_project = quote(project_path, safe="")
    encoded_file = quote(file_path, safe="")
    encoded_ref = quote(source.ref, safe="")
    api_base = host_info.api_base.rstrip("/")
    return (
        f"{api_base}/projects/{encoded_project}/repository/files/"
        f"{encoded_file}/raw?ref={encoded_ref}"
    )


def _github_headers(token: str | None) -> dict[str, str]:
    headers = {"Accept": "application/vnd.github.v3.raw", "User-Agent": "apm-cli"}
    from ..core.auth import AuthResolver

    headers.update(AuthResolver.github_rest_headers(token))
    return headers


def _gitlab_headers(token: str | None) -> dict[str, str]:
    from ..core.auth import AuthResolver

    headers = {"User-Agent": "apm-cli"}
    headers.update(AuthResolver.gitlab_rest_headers(token))
    return headers


def _fetch_via_api(
    source: MarketplaceSource,
    file_path: str,
    *,
    url_builder: Callable,
    header_builder: Callable[[str | None], dict[str, str]],
    host_info,
    auth_resolver,
) -> dict | None:
    """Shared API-fetch helper for github/gitlab kinds.

    Owns the common boilerplate: build URL, build headers, run
    ``try_with_fallback``, map 404 -> None, raise ``MarketplaceFetchError``
    on unexpected errors. Specialised callers pass kind-specific URL and
    header builders. The request is streamed and the body read through
    :func:`_read_capped_json` so an oversized marketplace.json cannot OOM the
    installer (the direct ``url`` path enforces the same ceiling).
    """
    url = url_builder(source, file_path, host_info)

    def _do_fetch(token, _git_env):
        # The allow-list judged this origin: a redirect elsewhere is refused.
        resp = _http_get(
            url,
            headers=header_builder(token),
            follow_cross_origin_without_credentials=False,
            timeout=30,
            stream=True,
        )
        try:
            if resp.status_code == 404:
                return None
            resp.raise_for_status()
            return _read_capped_json(resp, source.name)
        finally:
            close = getattr(resp, "close", None)
            if callable(close):
                close()

    try:
        return auth_resolver.try_with_fallback(
            source.host,
            _do_fetch,
            org=source.owner,
            port=source.port,
            path=f"{source.owner}/{source.repo}",
            unauth_first=False,
        )
    except Exception as exc:
        logger.debug("API fetch failed for '%s'", source.name, exc_info=True)
        raise MarketplaceFetchError(source.name, str(exc)) from exc


def _fetch_github(
    source: MarketplaceSource,
    file_path: str,
    *,
    host_info,
    auth_resolver,
) -> dict | None:
    """Fetch marketplace.json from GitHub / GHE Cloud / GHES via Contents API."""
    return _fetch_via_api(
        source,
        file_path,
        url_builder=_github_contents_url,
        header_builder=_github_headers,
        host_info=host_info,
        auth_resolver=auth_resolver,
    )


def _fetch_gitlab(
    source: MarketplaceSource,
    file_path: str,
    *,
    host_info,
    auth_resolver,
) -> dict | None:
    """Fetch marketplace.json from GitLab via REST v4 raw file API.

    ``_fetch_via_api`` already runs ``auth_resolver.try_with_fallback`` and
    handles 404/auth fallback internally, so there is no separate retry layer
    here -- adding one would double-wrap ``try_with_fallback`` and risk
    re-entering the fallback logic.
    """
    return _fetch_via_api(
        source,
        file_path,
        url_builder=_gitlab_file_raw_url,
        header_builder=_gitlab_headers,
        host_info=host_info,
        auth_resolver=auth_resolver,
    )


# ---------------------------------------------------------------------------
# Network fetch -- generic git path (ADO / Gitea / Bitbucket / self-hosted)
# ---------------------------------------------------------------------------


def _fetch_git(
    source: MarketplaceSource,
    file_path: str,
    *,
    host_info,
    auth_resolver,
) -> dict | None:
    """Fetch marketplace.json from a generic git URL via subprocess + GitCache.

    Sparse-cone clones only the requested manifest path. AuthResolver owns
    remote-aware credential selection and Git environment policy. ADO hosts
    route the checkout through ``AuthResolver.try_with_fallback`` with the
    repository path so path-scoped ``git credential fill`` can run after PAT
    and bearer authentication fail, while retaining the hardened Git base
    environment.
    """
    _validate_ref(source.ref, source.name)

    from ..cache.git_cache import GitCache
    from ..cache.paths import get_cache_root
    from ..core.auth import AdoAuthChainExhaustedError
    from ..utils.git_env import GitUrlRewriteError, GitUrlRewriteProbeError

    org = source.owner or None

    def _rewrite_policy_error(exc: ValueError) -> MarketplaceFetchError:
        reasons = {
            "credentials": "Git URL rewrite contains credentials",
            "credential-origin": "authenticated Git URL rewrite changes the remote origin",
            "https-downgrade": (
                "HTTPS Git remote was rejected because Git configuration "
                "rewrites it to insecure HTTP"
            ),
            "insecure-transport": "HTTPS Git URL rewrite selects an insecure transport",
        }
        reason = (
            reasons.get(exc.reason, "unsafe Git URL rewrite")
            if isinstance(exc, GitUrlRewriteError)
            else str(exc)
        )
        if isinstance(exc, GitUrlRewriteError):
            reason = f"{reason}; {exc.recovery_hint}"
        return MarketplaceFetchError(
            source.name,
            reason,
            retry_hint=MARKETPLACE_GIT_REWRITE_REJECTED.bind(name=source.name).sentence(),
        )

    cache = GitCache(get_cache_root(), refresh=False)

    def _checkout(_token, git_env):
        return cache.get_checkout(
            source.url,
            source.ref,
            env=git_env,
            sparse_paths=[file_path] if "/" in file_path else None,
        )

    ado_host = getattr(host_info, "kind", "") == "ado"
    git_env: dict | None = None
    ado_base_env: dict | None = None
    try:
        if ado_host:
            from ..utils.git_env import validate_git_url_rewrite_safety

            ado_base_env = auth_resolver.hardened_git_base_env()
            validate_git_url_rewrite_safety(source.url, ado_base_env)
        else:
            auth_ctx = (
                auth_resolver.resolve_for_remote(host_info.host, source.url, org, port=source.port)
                if source.port is not None
                else auth_resolver.resolve_for_remote(host_info.host, source.url, org)
            )
            git_env = auth_resolver.git_env_for_remote(auth_ctx, source.url)
    except (GitUrlRewriteError, GitUrlRewriteProbeError, ValueError) as exc:
        logger.debug(
            "Generic-git policy rejected '%s': %s",
            source.name,
            type(exc).__name__,
        )
        raise _rewrite_policy_error(exc) from exc

    try:
        if ado_host:
            fallback_kwargs = {
                "org": org,
                "path": urlsplit(source.url).path.lstrip("/"),
                "unauth_first": False,
            }
            if source.port is not None:
                fallback_kwargs["port"] = source.port
            fallback_kwargs["base_env"] = ado_base_env
            checkout_dir = auth_resolver.try_with_fallback(
                host_info.host,
                _checkout,
                **fallback_kwargs,
            )
        else:
            checkout_dir = _checkout(None, git_env)
    except (GitUrlRewriteError, GitUrlRewriteProbeError) as exc:
        logger.debug("Generic-git rewrite policy rejected '%s'", source.name)
        raise _rewrite_policy_error(exc) from exc
    except AdoAuthChainExhaustedError as exc:
        raise MarketplaceFetchError(
            source.name,
            str(exc),
            retry_hint=MARKETPLACE_GIT_ACCESS_FAILED.bind(name=source.name).sentence(),
        ) from exc
    except subprocess.CalledProcessError as exc:
        # Map "object not found" / "couldn't find remote ref" to None so the
        # caller's _auto_detect_path probe can try the next candidate path.
        # Sanitize stderr in case a custom credential helper echoed a secret
        # back through git's stderr stream.
        stderr_raw = (getattr(exc, "stderr", b"") or b"").decode("utf-8", errors="replace")
        if "not found" in stderr_raw.lower() or "does not exist" in stderr_raw.lower():
            return None
        raise MarketplaceFetchError(
            source.name,
            "git fetch failed; verify the remote, configured Git credentials, or SSH key",
            retry_hint=MARKETPLACE_GIT_ACCESS_FAILED.bind(name=source.name).sentence(),
        ) from exc
    except Exception as exc:
        logger.debug("Generic-git fetch failed for '%s': %s", source.name, type(exc).__name__)
        raise MarketplaceFetchError(
            source.name,
            "git fetch failed; verify the remote, configured Git credentials, or SSH key",
            retry_hint=MARKETPLACE_GIT_ACCESS_FAILED.bind(name=source.name).sentence(),
        ) from exc

    target = Path(checkout_dir) / file_path
    if not target.exists():
        return None
    from ..cache.checkout_verify import read_verified_file

    try:
        return json.loads(read_verified_file(Path(checkout_dir), file_path))
    except (OSError, ValueError, RecursionError, MemoryError, RuntimeError) as exc:
        raise MarketplaceFetchError(source.name, f"failed to read {file_path}: {exc}") from exc


# ---------------------------------------------------------------------------
# Network fetch -- Azure DevOps REST items API (fast path, git fallback)
# ---------------------------------------------------------------------------


class _AdoItemNotFound(Exception):
    """Sentinel: the ADO items API returned a confirmed 404 for the path.

    Distinguishes "the file is definitively absent at this ref" (map to
    ``None`` so ``_auto_detect_path`` can probe the next candidate) from a
    transport/auth failure (fall back to the generic-git clone path).
    """


def _fetch_ado_rest(
    source: MarketplaceSource,
    file_path: str,
    *,
    org: str,
    project: str,
    repo: str,
    host: str,
    port: int | None,
    auth_resolver,
) -> dict | None:
    """Read a single metadata file from Azure DevOps via the REST items API.

    Routes auth through ``AuthResolver.try_with_fallback`` for the ADO host so
    a resolved PAT (``ADO_APM_PAT``) is tried first and an AAD bearer (``az``)
    is the runtime fallback -- the same auth posture as the clone path. The
    token is never logged. Raises on any failure (network, auth, non-JSON,
    sign-in page) so the caller can fall back to the generic-git path; raises
    ``_AdoItemNotFound`` for a confirmed 404.
    """
    from ..utils.github_host import build_ado_api_url

    url = build_ado_api_url(
        org,
        project,
        repo,
        file_path,
        source.ref,
        host,
        port,
    )

    from ..core.auth_chain import authorization_headers
    from ..core.auth_outcome import raise_for_auth_outcome

    def _do_fetch(token, git_env):
        # Only the chain-selected credential is sent; ambient netrc never
        # replaces it. A sign-in redirect is the auth signal: it is refused,
        # not followed, and the classifier escalates on the refused 3xx.
        refused: RedirectRefusedError | None = None
        try:
            resp = _http_get(
                url,
                headers={"User-Agent": "apm-cli", **authorization_headers(git_env)},
                ambient_credentials=False,
                follow_cross_origin_without_credentials=False,
                timeout=30,
                stream=True,
            )
        except RedirectRefusedError as exc:
            if exc.response is None:
                raise
            refused, resp = exc, exc.response
        try:
            if refused is not None:
                # Sign-in redirects classify as auth failures; any other
                # refused hop is a plain transport failure.
                raise_for_auth_outcome(
                    resp,
                    host_kind="ado",
                    credential_presented=bool(token),
                )
                raise refused
            if resp.status_code == 404:
                # Not an auth outcome: the classifier never escalates on it.
                raise _AdoItemNotFound
            # 401/403, a sign-in redirect, and a 200/203 HTML sign-in page all
            # classify as auth failures so the chain escalates to the next
            # credential before we give up and clone.
            raise_for_auth_outcome(
                resp,
                host_kind="ado",
                credential_presented=bool(token),
            )
            resp.raise_for_status()
            return _read_capped_json(resp, source.name)
        finally:
            close = getattr(resp, "close", None)
            if callable(close):
                close()

    fallback_kwargs = {
        "org": org,
        "path": f"{org}/{project}/_git/{repo}",
        "unauth_first": False,
    }
    if port is not None:
        fallback_kwargs["port"] = port
    return auth_resolver.try_with_fallback(
        host,
        _do_fetch,
        **fallback_kwargs,
    )


def _fetch_ado(
    source: MarketplaceSource,
    file_path: str,
    *,
    host_info,
    auth_resolver,
) -> dict | None:
    """Fetch marketplace.json from Azure DevOps, REST-first with git fallback.

    Optional latency optimisation over the generic-git path: ADO single-file
    metadata reads go through ``GET .../_apis/git/repositories/{repo}/items``
    instead of a subprocess clone, matching the GitHub/GitLab fast path.

    Falls back to ``_fetch_git`` (the subprocess clone) on any REST/transport
    failure or offline condition so there is no regression vs. the prior
    behaviour. A confirmed 404 returns ``None`` (the file is absent at this
    path) so ``_auto_detect_path`` can probe the next candidate without paying
    for a clone that would also miss.
    """
    from ..utils.github_host import parse_ado_repo_url

    parsed = parse_ado_repo_url(source.url)
    if parsed is None:
        # URL does not decompose into org/project/repo (unusual ADO shape) --
        # nothing to REST against, so use the generic-git path directly.
        return _fetch_git(source, file_path, host_info=host_info, auth_resolver=auth_resolver)

    org, project, repo = parsed
    host = host_info.host if host_info is not None else "dev.azure.com"
    try:
        return _fetch_ado_rest(
            source,
            file_path,
            org=org,
            project=project,
            repo=repo,
            host=host,
            port=source.port,
            auth_resolver=auth_resolver,
        )
    except _AdoItemNotFound:
        return None
    except Exception as exc:
        # REST failed (network, auth exhausted, sign-in page, malformed JSON,
        # 5xx, ...). Fall back to the clone path so offline/unusual repos keep
        # working. Sanitize exception text because requests exceptions can
        # include URLs with query parameters.
        from ..cache.git_cache import _sanitize_url

        logger.info(
            "ADO REST metadata fetch unavailable for '%s'; falling back to git.", source.name
        )
        logger.debug(
            "ADO REST metadata fetch failed for '%s'; falling back to generic-git: %s",
            source.name,
            _sanitize_url(str(exc)),
        )
        return _fetch_git(source, file_path, host_info=host_info, auth_resolver=auth_resolver)


# ---------------------------------------------------------------------------
# Local fetch (filesystem path or file://)
# ---------------------------------------------------------------------------


def _fetch_local(
    source: MarketplaceSource,
    file_path: str,
    *,
    host_info=None,
    auth_resolver=None,
) -> dict | None:
    """Read marketplace.json from a local filesystem path.

    Supports two topologies:

    1. **Bare repository** (``.git`` dir with no working tree) -> use
       ``git --git-dir=<path> show <ref>:<file>`` to extract blob content.
       Symlink-safe because git addresses blobs by content hash.
    2. **Working directory** (regular checkout or unpacked tree) -> read the
       file directly after resolving the path and validating it stays within
       the repo root (``ensure_path_within``).
    """
    _validate_ref(source.ref, source.name)
    repo_path = Path(source.local_path or source.url).expanduser()
    try:
        repo_path = repo_path.resolve(strict=False)
    except OSError as exc:
        raise MarketplaceFetchError(source.name, f"failed to resolve local path: {exc}") from exc

    if not repo_path.exists():
        raise MarketplaceFetchError(
            source.name, f"local marketplace path does not exist: {repo_path}"
        )

    if repo_path.is_file():
        return _fetch_local_file(source, repo_path)

    # Detect bare repo: it's either a directory with HEAD + objects/ (bare layout)
    # or it ends in .git, or it has a .git subdirectory (worktree).
    is_bare = (repo_path / "HEAD").is_file() and (repo_path / "objects").is_dir()
    git_dir = (
        repo_path if is_bare else (repo_path / ".git" if (repo_path / ".git").exists() else None)
    )

    if git_dir is not None:
        return _fetch_local_via_git_show(source, file_path, git_dir)

    # Plain directory: read the file directly with symlink-escape guard.
    return _fetch_local_direct_read(source, file_path, repo_path)


def _fetch_local_file(source: MarketplaceSource, manifest_file: Path) -> dict | None:
    """Read an explicit local marketplace.json file.

    The parent directory is the containment boundary by design: unlike a
    directory source, a direct file source is a single user-selected file, so
    there is no broader marketplace root to enforce.
    """
    from ..utils.path_security import PathTraversalError, ensure_path_within

    try:
        safe_file = ensure_path_within(manifest_file, manifest_file.parent)
    except PathTraversalError as exc:
        raise MarketplaceFetchError(
            source.name, "local marketplace file escapes its parent"
        ) from exc

    try:
        with open(safe_file, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError, RecursionError, MemoryError) as exc:
        raise MarketplaceFetchError(source.name, f"failed to read {safe_file}: {exc}") from exc


def _fetch_local_via_git_show(
    source: MarketplaceSource, file_path: str, git_dir: Path
) -> dict | None:
    """Use ``git show <ref>:<file>`` against a bare repo or .git directory."""
    from ..utils.git_env import (
        get_git_executable,
        git_no_hooks_args,
        git_subprocess_env,
        redact_git_diagnostic,
    )

    cmd = [
        get_git_executable(),
        "--git-dir",
        str(git_dir),
        *git_no_hooks_args(),
        "show",
        f"{source.ref}:{file_path}",
    ]
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            check=False,
            timeout=30,
            env=git_subprocess_env(),
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        raise MarketplaceFetchError(source.name, f"git show failed for {file_path}: {exc}") from exc

    if result.returncode != 0:
        stderr = result.stderr.decode("utf-8", errors="replace").strip()
        # Missing path or ref -> None so _auto_detect_path can probe next candidate
        if (
            "does not exist" in stderr.lower()
            or "exists on disk, but not in" in stderr.lower()
            or "fatal: path" in stderr.lower()
        ):
            return None
        raise MarketplaceFetchError(
            source.name,
            f"git show failed: {redact_git_diagnostic(stderr)}",
        )

    try:
        return json.loads(result.stdout.decode("utf-8"))
    except (OSError, ValueError, RecursionError, MemoryError) as exc:
        raise MarketplaceFetchError(source.name, f"invalid JSON in {file_path}: {exc}") from exc


def local_catalog_present(source: MarketplaceSource) -> bool:
    """Whether a local marketplace's catalog file exists now (#6448).

    The topology is the one ``_fetch_local`` selects: a direct ``marketplace.json``
    file is present; a bare repository or a checkout with ``.git`` is read through
    git at the source ref, never from the working tree, so it counts as present;
    a plain directory needs one of the catalog locations on disk.
    """
    root = Path(source.local_path or source.url).expanduser()
    if root.is_file():
        return True  # a direct catalog file, as _fetch_local reads it
    if not root.is_dir():
        return False
    bare = (root / "HEAD").is_file() and (root / "objects").is_dir()
    if bare or (root / ".git").exists():
        return True  # read through git at the source ref, as _fetch_local does
    paths = (source.path,) if source.path else _MARKETPLACE_PATHS
    return any((root / path).is_file() for path in paths)


def _fetch_local_direct_read(
    source: MarketplaceSource, file_path: str, repo_root: Path
) -> dict | None:
    """Read a file directly from a working-dir local marketplace.

    Symlink-escape guard: resolves the target through ``Path.resolve`` and
    asserts it stays within ``repo_root`` via ``ensure_path_within``.
    """
    from ..utils.path_security import PathTraversalError, ensure_path_within

    candidate = (repo_root / file_path).resolve(strict=False)
    try:
        ensure_path_within(candidate, repo_root)
    except PathTraversalError as exc:
        raise MarketplaceFetchError(
            source.name, f"path escapes marketplace root: {file_path}"
        ) from exc

    if not candidate.exists():
        return None
    try:
        with open(candidate, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError, RecursionError, MemoryError) as exc:
        raise MarketplaceFetchError(source.name, f"failed to read {file_path}: {exc}") from exc


# ---------------------------------------------------------------------------
# Dispatch
# ---------------------------------------------------------------------------


_FETCHERS: dict[str, Callable] = {
    "github": _fetch_github,
    "gitlab": _fetch_gitlab,
    "ado": _fetch_ado,
    "git": _fetch_git,
    "local": _fetch_local,
}


def _github_raw_contents_url(host_info, owner: str, repo: str, file_path: str, ref: str) -> str:
    """Build the GitHub Contents API URL for an arbitrary file."""
    api_base = host_info.api_base.rstrip("/")
    encoded_path = quote(file_path, safe="/")
    encoded_ref = quote(ref, safe="")
    return f"{api_base}/repos/{owner}/{repo}/contents/{encoded_path}?ref={encoded_ref}"


def fetch_raw(
    host: str,
    owner: str,
    repo: str,
    file_path: str,
    ref: str,
    *,
    auth_resolver: object | None = None,
    port: int | None = None,
) -> bytes | None:
    """Fetch a file as raw bytes from a GitHub-compatible host.

    Used by ``apm marketplace audit`` to read plugin ``apm.yml`` files at
    their pinned refs while preserving the marketplace proxy and auth
    semantics. Returns ``None`` only for a confirmed 404.
    """
    proxy_bytes = _try_proxy_fetch_raw(owner, repo, file_path, ref)
    if proxy_bytes is not None:
        return proxy_bytes

    from ..deps.egress_route import EgressRoute, EgressSurface, route_for
    from ..deps.registry_proxy import RegistryConfig

    if route_for(EgressSurface.MARKETPLACE_FILE) is not EgressRoute.DIRECT:
        cfg = RegistryConfig.from_env()
        raise MarketplaceError(
            f"cannot verify {owner}/{repo}/{file_path}@{ref}: "
            "PROXY_REGISTRY_ONLY blocks the direct GitHub fetch"
            + (
                " after a proxy miss"
                if cfg is not None
                else "; set PROXY_REGISTRY_URL to route it through your proxy"
            )
        )

    from ..core.auth import AuthResolver

    host_info = AuthResolver.classify_host(host, port=port)
    if host_info.kind not in ("github", "ghe_cloud", "ghes"):
        raise MarketplaceError(
            f"cannot verify {owner}/{repo}/{file_path}@{ref}: "
            f"host {host!r} is not a supported plugin source. Only GitHub, "
            "GitHub Enterprise Cloud (*.ghe.com), and GHES (GITHUB_HOST) "
            "are supported; refusing to fetch to avoid forwarding GitHub "
            "credentials to a non-GitHub host."
        )

    url = _github_raw_contents_url(host_info, owner, repo, file_path, ref)

    def _do_fetch(token, _git_env):
        headers = _github_headers(token)
        resp = _http_get(url, headers=headers, timeout=30)
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        return resp.content

    if auth_resolver is None:
        auth_resolver = AuthResolver()

    try:
        return auth_resolver.try_with_fallback(
            host,
            _do_fetch,
            org=owner,
            port=port,
            unauth_first=False,
        )
    except Exception as exc:
        raise MarketplaceError(f"fetching {owner}/{repo}/{file_path}@{ref}: {exc}") from exc


def _refuse_direct_egress(source_name: str, what: str) -> None:
    """Refuse a direct catalog fetch when ``PROXY_REGISTRY_ONLY`` is set.

    Registry-only mode sanctions no direct egress. Only github/gitlab
    catalogs route through ``PROXY_REGISTRY_URL``; every other remote kind,
    and any kind without a configured proxy, would go direct.
    """
    from ..deps.egress_route import EgressRoute, EgressSurface, route_for

    if route_for(EgressSurface.MARKETPLACE_FILE) is not EgressRoute.DIRECT:
        # Drop any query string: a signed catalog URL must not reach CI logs.
        what = re.sub(r"\?\S*", "", what)
        raise MarketplaceEgressRefusedError(
            source_name,
            f"PROXY_REGISTRY_ONLY is set: refusing direct fetch of {what}",
            retry_hint=(
                "Register a GitHub or GitLab marketplace and set PROXY_REGISTRY_URL "
                "to route it through your proxy."
            ),
        )


def _fetch_file(
    source: MarketplaceSource,
    file_path: str,
    auth_resolver: object | None = None,
) -> dict | None:
    """Dispatch to the right fetcher based on ``source.kind``.

    Returns parsed JSON dict, or ``None`` when the file does not exist.
    Raises ``MarketplaceFetchError`` on unexpected failures.
    """
    from ..core.auth import AuthResolver

    if auth_resolver is None:
        auth_resolver = AuthResolver()

    kind = source.kind
    fetcher = _FETCHERS.get(kind)
    if fetcher is None:
        raise MarketplaceFetchError(source.name, f"Unsupported marketplace source kind: {kind!r}")
    if kind in ("github", "gitlab", "git", "ado"):
        from .catalog_ref_pins import require_origin_pin

        bound = require_origin_pin(source)
        if bound != (source.ref or ""):
            # Fetch by the verified commit, never by an ambiguous short name.
            source = dataclasses.replace(source, ref=bound)

    # Proxy-aware path for github/gitlab kinds: try registry proxy first, then
    # honour PROXY_REGISTRY_ONLY enforcement.
    if kind in ("github", "gitlab"):
        proxy_result = _try_proxy_fetch(source, file_path)
        if proxy_result is not None:
            return proxy_result
        from ..deps.egress_route import EgressSurface, is_proxy_only
        from ..deps.registry_proxy import RegistryConfig

        if RegistryConfig.from_env() is not None and is_proxy_only(EgressSurface.MARKETPLACE_FILE):
            # The proxy answered for this path: a miss is "not found".
            logger.debug(
                "PROXY_REGISTRY_ONLY blocks direct fetch for %s/%s %s",
                source.owner,
                source.repo,
                file_path,
            )
            return None
    if kind != "local":
        # No proxy route: git, ado and url kinds, or no PROXY_REGISTRY_URL.
        _refuse_direct_egress(source.name, f"{file_path} from {source.display_source}")

    host_info = None
    if kind in ("github", "gitlab"):
        host_info = AuthResolver.classify_host(source.host, port=source.port)
    elif kind in ("git", "ado"):
        # For ADO and generic git, classify the host extracted from the URL so
        # each gets a correctly-typed auth context (ADO PAT/bearer routing).
        host = source.host
        host_info = AuthResolver.classify_host(host, port=source.port) if host else None

    return fetcher(source, file_path, host_info=host_info, auth_resolver=auth_resolver)


def _auto_detect_path_with_payload(
    source: MarketplaceSource,
    auth_resolver: object | None = None,
) -> tuple[str | None, dict | None]:
    """Probe candidate locations and return the first that exists.

    Returns ``(path, data)`` where ``data`` is the successfully fetched
    catalog JSON for the winning candidate, so callers can reuse the
    response instead of immediately re-fetching the same URL
    (microsoft/apm#3283).  Returns ``(None, None)`` if no location
    contains a marketplace.json.  Raises ``MarketplaceFetchError`` on
    non-404 failures (auth errors, etc.).
    """
    for candidate in _MARKETPLACE_PATHS:
        data = _fetch_file(source, candidate, auth_resolver=auth_resolver)
        if data is not None:
            return candidate, data
    return None, None


def _auto_detect_path(
    source: MarketplaceSource,
    auth_resolver: object | None = None,
) -> str | None:
    """Probe candidate locations and return the first that exists.

    Returns ``None`` if no location contains a marketplace.json.
    Raises ``MarketplaceFetchError`` on non-404 failures (auth errors, etc.).
    """
    detected, _payload = _auto_detect_path_with_payload(source, auth_resolver=auth_resolver)
    return detected


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def is_local_authoring_source(source: MarketplaceSource) -> bool:
    """Only explicitly selected local apm.yml files use authoring semantics."""
    return source.kind == "local" and Path(source.local_path).name == "apm.yml"


def fetch_marketplace(
    source: MarketplaceSource,
    *,
    force_refresh: bool = False,
    require_fresh: bool = False,
    auth_resolver: object | None = None,
    discovery_payload: dict | None = None,
    offline: bool = False,
) -> MarketplaceManifest:
    """Fetch and parse a marketplace manifest.

    Uses the JSON sidecar cache for ``kind in ("github", "gitlab", "ado",
    "url")``. Generic-git fetches rely on ``GitCache`` + ``git ls-remote`` for
    freshness; local fetches read directly without caching.

    Args:
        source: Marketplace source to fetch.
        force_refresh: Skip the fresh cache and re-fetch from network. On a
            network error the last cached copy is still served (browse/view
            availability).
        require_fresh: Explicit freshness (#3279). Revalidate the catalog
            (conditional request where supported) and never serve cached
            data that could not be revalidated. Failure raises
            :class:`MarketplaceFreshnessError` and leaves the last valid
            cache untouched.
        auth_resolver: Optional ``AuthResolver`` instance (created if None).
        discovery_payload: Optional catalog JSON already fetched during
            path discovery in the same invocation (microsoft/apm#3283).
            When provided, the network fetch of ``source.path`` is skipped
            and the discovery response is parsed and cached instead.  The
            payload MUST come from the same source URL and ref; callers
            that cannot guarantee that must pass ``None``.
        offline: For an explicitly selected local apm.yml, forbid network ref
            resolution. Other source kinds reject this option.

    Returns:
        MarketplaceManifest: Parsed manifest.

    Raises:
        MarketplaceFetchError: If fetch fails and no cache is available.
        MarketplaceFreshnessError: If *require_fresh* and the catalog could
            not be revalidated.
    """
    from .catalog_policy import refuse_denied_catalog

    refuse_denied_catalog(source)  # before any request or cache read
    if is_local_authoring_source(source):
        from .authoring_source import load_authoring_catalog

        return load_authoring_catalog(source, offline=offline, auth_resolver=auth_resolver)
    if offline:
        raise MarketplaceFetchError(
            source.name,
            "--offline is supported here only for explicitly selected local apm.yml catalogs",
            retry_hint="Omit --offline to use the existing JSON or repository workflow.",
        )
    cache_name = _cache_key(source)
    use_sidecar_cache = source.kind in _SIDECAR_KINDS
    # Local catalogs stay ordinary local reads even under explicit refresh.
    strict = require_fresh and source.kind != "local"

    # Try fresh cache first (API kinds only)
    if use_sidecar_cache and not (force_refresh or require_fresh):
        cached = _manifest_from_cache(source, cache_name, stale=False)
        if cached is not None:
            logger.debug("Using cached marketplace data for '%s'", source.name)
            return cached

    # Fetch from source
    try:
        if source.kind == "url":
            _refuse_direct_egress(source.name, source.display_source)
            from .catalog_binding import catalog_credential

            stale_meta = _read_stale_meta(cache_name) or {}
            result = _fetch_url_direct(
                source.url,
                credential=catalog_credential(source),
                etag=stale_meta.get("etag", ""),
                last_modified=stale_meta.get("last_modified", ""),
            )
            if result is None:
                stale = _read_stale_cache(cache_name)
                if stale is None:
                    raise MarketplaceFetchError(
                        source.name, "got 304 Not Modified but no cached data is available"
                    )
                manifest = _parse_catalog(
                    stale,
                    source,
                    strict=strict,
                    source_url=source.url,
                    source_digest=stale_meta.get("index_digest", ""),
                )
                _write_cache(
                    cache_name,
                    stale,
                    index_digest=stale_meta.get("index_digest", ""),
                    etag=stale_meta.get("etag", ""),
                    last_modified=stale_meta.get("last_modified", ""),
                )
                return manifest
            manifest = _parse_catalog(
                result.data,
                source,
                source_url=source.url,
                source_digest=result.digest,
                strict=strict,
            )
            _write_cache(
                cache_name,
                result.data,
                index_digest=result.digest,
                etag=result.etag,
                last_modified=result.last_modified,
            )
            return manifest

        if discovery_payload is not None:
            # Reuse the catalog response already fetched by path discovery
            # in this same invocation instead of re-fetching the identical
            # URL (microsoft/apm#3283).  The payload is still written to
            # the sidecar cache below, so later invocations see the same
            # freshness behavior as a network fetch.
            data = discovery_payload
        else:
            data = _fetch_file(source, source.path, auth_resolver=auth_resolver)
        if data is None:
            raise MarketplaceFetchError(
                source.name,
                f"marketplace.json not found at '{source.path}' in {source.display_source}",
            )
        manifest = _parse_catalog(data, source, strict=strict)
        # Only a validated catalog replaces the last valid cache.
        if use_sidecar_cache:
            _write_cache(cache_name, data)
        return manifest
    except MarketplaceFetchError as exc:
        if isinstance(exc, (MarketplaceEgressRefusedError, MarketplaceAuthError)):
            # Refused egress and denied access are never a cached read or a
            # freshness retry; the last valid cache stays on disk untouched.
            raise
        if strict:
            raise MarketplaceFreshnessError(source.name, exc.reason or str(exc)) from exc
        # Stale-while-revalidate (API kinds only): serve expired cache on network error
        if use_sidecar_cache:
            stale = _manifest_from_cache(source, cache_name, stale=True)
            if stale is not None:
                logger.warning("Network error fetching '%s'; using stale cache", source.name)
                return stale
        raise


def _parse_catalog(
    data: object,
    source: MarketplaceSource,
    *,
    source_url: str = "",
    source_digest: str = "",
    strict: bool = False,
) -> MarketplaceManifest:
    """Parse fetched catalog JSON, rejecting a non-object root.

    Runs before any cache write so an invalid response never replaces the
    last valid cached catalog. Ordinary reads tolerate entry-level problems
    (the model parser records them as structural diagnostics). A *strict*
    (explicit-refresh) read rejects malformed entries, so a malformed catalog
    cannot pass as a successful refresh that silently drops entries. A
    well-formed entry whose source type apm cannot install is not malformed:
    it stays out of ``plugins`` and the caller reports it (#5886).
    """
    if not isinstance(data, dict):
        raise MarketplaceFetchError(source.name, "marketplace.json root must be an object")
    if source.kind != "url" and not source_digest:
        # Git-hosted catalogs arrive parsed, so their lock digest is the
        # canonical-JSON one. Hosted URLs only ever use the raw-bytes digest.
        source_digest = catalog_digest(data)
    manifest = parse_marketplace_json(
        data, source.name, source_url=source_url, source_digest=source_digest
    )
    if strict and manifest.malformed_errors:
        raise MarketplaceFetchError(
            source.name, "invalid catalog: " + "; ".join(manifest.malformed_errors[:3])
        )
    return manifest


@dataclass
class _CatalogInvocation:
    """Catalog answers shared by every resolution in one command invocation."""

    require_fresh: bool
    results: dict[str, MarketplaceManifest | MarketplaceFetchError]
    reported_unsupported: set[str] = field(default_factory=set)


_INVOCATION_LOCK = threading.RLock()
_invocation: _CatalogInvocation | None = None
_CACHE_READ_ONLY: ContextVar[bool] = ContextVar("marketplace_cache_read_only", default=False)
_CACHE_PENDING: ContextVar[list | None] = ContextVar("marketplace_cache_pending", default=None)


@contextlib.contextmanager
def catalog_cache_writes_on_success(commit: bool = True) -> Iterator[None]:
    """Hold catalog cache writes; persist them only if the scope completes.

    A scope that raises (a refused re-verification) leaves the cache as it
    was; one that completes persists what it fetched, validators included,
    unless *commit* is false (``--dry-run``).
    """
    pending: list = []
    token = _CACHE_PENDING.set(pending)
    try:
        yield
    finally:
        _CACHE_PENDING.reset(token)
    if commit:
        for name, data, validators in pending:
            _write_cache(name, data, **validators)


@contextlib.contextmanager
def catalog_cache_read_only(enabled: bool = True) -> Iterator[None]:
    """Read catalogs without persisting them to the cache (``--dry-run`` reads)."""
    token = _CACHE_READ_ONLY.set(enabled)
    try:
        yield
    finally:
        _CACHE_READ_ONLY.reset(token)


@contextlib.contextmanager
def catalog_freshness_scope(*, require_fresh: bool) -> Iterator[None]:
    """Bind one catalog answer per source to a single command invocation.

    The command owner (``apm install``, ``apm update``) opens this scope
    once. Inside it, :func:`fetch_or_cache` fetches each catalog at most
    once and reuses that answer -- success or failure -- for every plugin
    selected from the same source. With *require_fresh* (``--refresh`` /
    update intent) the first read revalidates the catalog and never falls
    back to cached data (#3279); otherwise ordinary cached reads apply.
    """
    global _invocation
    with _INVOCATION_LOCK:
        previous = _invocation
        _invocation = _CatalogInvocation(require_fresh=require_fresh, results={})
    try:
        yield
    finally:
        with _INVOCATION_LOCK:
            _invocation = previous


def _manifest_from_cache(
    source: MarketplaceSource, cache_name: str, *, stale: bool
) -> MarketplaceManifest | None:
    """Return the cached catalog (within TTL, or any age when *stale*), else ``None``.

    Single owner of cache-to-manifest projection: metadata lookup, url-kind
    provenance (source_url / index digest) and root validation. A cached
    payload that is not a catalog object counts as no cache.
    """
    data = _read_stale_cache(cache_name) if stale else _read_cache(cache_name)
    if data is None:
        return None
    meta = _read_stale_meta(cache_name) or {}
    source_url = source.url if source.kind == "url" else ""
    try:
        return _parse_catalog(
            data,
            source,
            source_url=source_url,
            source_digest=meta.get("index_digest", "") if source_url else "",
        )
    except MarketplaceFetchError:
        return None


def _cached_catalog(source: MarketplaceSource) -> MarketplaceManifest:
    """Return the last cached catalog for *source* without any network request.

    Raises :class:`MarketplaceNotCachedError` for generic-git sources (no
    sidecar cache) and for sources never cached: during an explicit refresh an
    advisory reader then checks fewer catalogs rather than spending requests.
    """
    from .catalog_policy import refuse_denied_catalog

    refuse_denied_catalog(source)  # a cache written before the rule is not served
    if source.kind == "local":
        return fetch_marketplace(source)
    cached = (
        _manifest_from_cache(source, _cache_key(source), stale=True)
        if source.kind in _SIDECAR_KINDS
        else None
    )
    if cached is None:
        raise MarketplaceNotCachedError(source.name)
    return cached


def cached_catalog(source: MarketplaceSource) -> MarketplaceManifest:
    """The catalog for *source* without any network request (#6406).

    The answer this invocation already read for *source*, else the last cached
    one (:func:`_cached_catalog`); raises :class:`MarketplaceNotCachedError`
    when neither exists.
    """
    invocation = _invocation
    if invocation is not None:
        known = invocation.results.get(f"{source.kind}:{_cache_key(source)}")
        if known is not None and not isinstance(known, MarketplaceFetchError):
            return known
    return _cached_catalog(source)


@contextlib.contextmanager
def catalog_reads_once() -> Iterator[None]:
    """Read each catalog at most once in this block, unless a command scope already does."""
    if _invocation is not None:
        yield
        return
    with catalog_freshness_scope(require_fresh=False):
        yield


def fetch_or_cache(
    source: MarketplaceSource,
    *,
    auth_resolver: object | None = None,
    advisory: bool = False,
) -> MarketplaceManifest:
    """Return the catalog used to resolve marketplace selections.

    Outside :func:`catalog_freshness_scope` this is an ordinary cached read.
    Inside it, each source is read once per invocation and, when the scope
    requires freshness, revalidated without stale fallback. *advisory* reads
    (shadow detection) reuse an answer already obtained in the scope but
    never trigger a required revalidation of an unrelated catalog.
    """
    invocation = _invocation
    if invocation is None:
        return fetch_marketplace(source, auth_resolver=auth_resolver)
    key = f"{source.kind}:{_cache_key(source)}"
    known = invocation.results.get(key)
    if known is None and advisory:
        if invocation.require_fresh:
            # Never spend a request on an unrelated catalog during an
            # explicit refresh; advisory readers fall back to what is cached.
            return _cached_catalog(source)
        return fetch_marketplace(source, auth_resolver=auth_resolver)
    if known is None:
        # Serialize first reads so concurrent selections from one source
        # share a single request and a single answer.
        with _INVOCATION_LOCK:
            known = invocation.results.get(key)
            if known is None:
                try:
                    known = fetch_marketplace(
                        source,
                        require_fresh=invocation.require_fresh,
                        auth_resolver=auth_resolver,
                    )
                except MarketplaceFetchError as exc:
                    known = exc
                invocation.results[key] = known
    if isinstance(known, MarketplaceFetchError):
        raise known
    return known


def claim_unsupported_plugin_warnings(
    source: MarketplaceSource, manifest: MarketplaceManifest
) -> tuple[str, ...]:
    """Return a revalidated catalog's skipped-entry reports once per invocation.

    Inside a :func:`catalog_freshness_scope` that requires freshness, the
    first caller for *source* receives one line per entry whose source type
    apm cannot install (#5886); later callers receive nothing. Ordinary
    cached reads report nothing.
    """
    invocation = _invocation
    if invocation is None or not invocation.require_fresh or not manifest.unsupported_plugins:
        return ()
    key = f"{source.kind}:{_cache_key(source)}"
    with _INVOCATION_LOCK:
        if key in invocation.reported_unsupported:
            return ()
        invocation.reported_unsupported.add(key)
    return tuple(plugin.warning(source.name) for plugin in manifest.unsupported_plugins)


def search_marketplace(
    query: str,
    source: MarketplaceSource,
    *,
    auth_resolver: object | None = None,
) -> list[MarketplacePlugin]:
    """Search a single marketplace for plugins matching *query*."""
    manifest = fetch_marketplace(source, auth_resolver=auth_resolver)
    return manifest.search(query)


def search_all_marketplaces(
    query: str,
    *,
    auth_resolver: object | None = None,
) -> list[MarketplacePlugin]:
    """Search across all registered marketplaces.

    Returns plugins matching the query, annotated with their source marketplace.
    """
    results: list[MarketplacePlugin] = []
    for source in get_registered_marketplaces():
        try:
            manifest = fetch_marketplace(source, auth_resolver=auth_resolver)
            results.extend(manifest.search(query))
        except MarketplaceFetchError as exc:
            logger.warning("Skipping marketplace '%s': %s", source.name, exc)
    return results


def clear_marketplace_cache(
    name: str | None = None,
    host: str = "github.com",
    source: MarketplaceSource | None = None,
) -> int:
    """Clear cached data for one or all marketplaces.

    Returns the number of caches cleared.
    """
    if source is not None:
        _clear_cache(_cache_key(source))
        return 1
    if name:
        # Build a minimal source to derive the cache key
        _src = MarketplaceSource(name=name, owner="", repo="", host=host)
        _clear_cache(_cache_key(_src))
        return 1
    count = 0
    for registered_source in get_registered_marketplaces():
        _clear_cache(_cache_key(registered_source))
        count += 1
    return count
