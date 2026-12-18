"""Read-only OCI distribution client for the OCI source (#6989).

Pulls manifests, blobs and referrers from an OCI distribution-spec v1.1
registry and verifies what it reads:

* Every byte stream is capped (:class:`FetchLimits`) and every content-
  addressed read is checked against its sha256 digest (and descriptor size).
* Auth is anonymous first. A 401 challenge (``WWW-Authenticate``) is answered
  with a Bearer token from the challenge realm, or Basic credentials, taken
  from a :class:`~apm_cli.deps.oci.credentials.CredentialProvider`. Tokens are
  cached per (registry origin, scope) for the life of the client.
* Redirects (blob storage often lives on a CDN) are followed hop by hop, at
  most :data:`MAX_REDIRECTS`. Each hop is sent through the origin-bounded HTTP
  owner (``utils/http_credentials.origin_bounded_request``) with no automatic
  follow; a hop must be HTTPS (plain HTTP only for loopback) and pass the
  optional ``allow_host`` hook. Credentials go only to the registry origin,
  compared with the owner's :func:`origin_key`.

Every failure raises :class:`~apm_cli.deps.oci.outcomes.OciError`. Nothing is
printed, and no credential, token or redirect query ever reaches a message.
"""

from __future__ import annotations

import base64
import contextlib
import email.utils
import hashlib
import json
import re
import time
import urllib.parse
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime

import requests

from ...utils.http_credentials import (
    REDIRECT_STATUS_CODES,
    CredentialScopedSession,
    RedirectRefusedError,
    origin_bounded_request,
    origin_key,
    origin_label,
    origin_root,
    per_request_credential_headers,
)
from ...utils.net import is_loopback_host
from .credentials import CredentialProvider
from .outcomes import OciError, OciOutcome

MiB = 1024 * 1024
MAX_REDIRECTS = 5
MAX_THROTTLE_RETRIES = 2
MAX_RETRY_AFTER_SECONDS = 60.0
REQUEST_TIMEOUT_SECONDS = 30
_MAX_TOKEN_RESPONSE_BYTES = 256 * 1024
_MAX_REFERRER_PAGES = 16
_CHUNK = 64 * 1024
# OCI registry throttling (distribution-spec), not a GitHub API signal.
_RETRY_AFTER = "Retry-After"  # architecture-authority-exempt: oci-registry-throttle

OCI_INDEX = "application/vnd.oci.image.index.v1+json"
MANIFEST_ACCEPT = ", ".join(
    (
        "application/vnd.oci.image.manifest.v1+json",
        OCI_INDEX,
        "application/vnd.docker.distribution.manifest.v2+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
    )
)
_DIGEST_RE = re.compile(r"^sha256:[a-f0-9]{64}$")
_TAG_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$")
_SCHEME_RE = re.compile(r"(?:^|,)\s*([A-Za-z][A-Za-z0-9_-]*)(?:\s+(?=[A-Za-z_]+=)|\s*(?=,|$))")
_PARAM_RE = re.compile(r"([A-Za-z_]+)=(?:\"([^\"]*)\"|([^,\s\"]*))")
_LINK_NEXT_RE = re.compile(r"<([^>]+)>\s*;\s*rel=\"?next\"?")


@dataclass(frozen=True)
class Descriptor:
    """An OCI content descriptor."""

    media_type: str
    digest: str
    size: int
    artifact_type: str | None = None
    annotations: dict[str, str] = field(default_factory=dict, hash=False)


@dataclass(frozen=True)
class FetchLimits:
    """Upper bounds on what one client reads from a registry."""

    max_manifest_bytes: int = 4 * MiB
    max_blob_bytes: int = 64 * MiB
    max_referrers: int = 256


@dataclass(frozen=True)
class RegistryEndpoint:
    """Where a registry lives: HTTPS, or plain HTTP only on a loopback host."""

    host: str
    port: int | None = None
    scheme: str = "https"

    def __post_init__(self) -> None:
        if self.scheme not in ("https", "http"):
            raise OciError(OciOutcome.INSECURE_TRANSPORT, f"unsupported scheme {self.scheme!r}")
        if self.scheme == "http" and not is_loopback_host(self.host):
            raise OciError(
                OciOutcome.INSECURE_TRANSPORT,
                f"plain HTTP is allowed only for loopback registries, not {self.host}",
            )

    @property
    def authority(self) -> str:
        """``host[:port]``, the key credential stores use."""
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{host}:{self.port}" if self.port is not None else host

    @property
    def base_url(self) -> str:
        return f"{self.scheme}://{self.authority}"


def require_digest(digest: str) -> str:
    """Return *digest* when it is ``sha256:<64 lowercase hex>``."""
    if not isinstance(digest, str) or not _DIGEST_RE.match(digest):
        raise OciError(OciOutcome.INVALID_REFERENCE, "expected a sha256:<64 hex> digest")
    return digest


def _sha256(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _check_transport(url: str) -> None:
    parts = urllib.parse.urlsplit(url)
    scheme = parts.scheme.lower()
    if scheme == "https" or (scheme == "http" and is_loopback_host(parts.hostname)):
        return
    raise OciError(
        OciOutcome.INSECURE_TRANSPORT,
        f"refusing a non-HTTPS hop to {origin_label(url) if scheme else 'a relative URL'}",
    )


def parse_challenges(header: str) -> dict[str, dict[str, str]]:
    """Parse ``WWW-Authenticate`` into ``{scheme-lowercase: {param: value}}``."""
    text = header or ""
    starts = list(_SCHEME_RE.finditer(text))
    challenges: dict[str, dict[str, str]] = {}
    for position, match in enumerate(starts):
        end = starts[position + 1].start() if position + 1 < len(starts) else len(text)
        params = {
            key.lower(): quoted or bare
            for key, quoted, bare in _PARAM_RE.findall(text[match.end() : end])
        }
        challenges.setdefault(match.group(1).lower(), params)
    return challenges


def _parse_descriptor(entry: object) -> Descriptor:
    if not isinstance(entry, dict):
        raise OciError(OciOutcome.PROFILE_INVALID, "descriptor is not an object")
    media_type, digest, size = entry.get("mediaType"), entry.get("digest"), entry.get("size")
    artifact_type, annotations = entry.get("artifactType"), entry.get("annotations") or {}
    if (
        not isinstance(media_type, str)
        or not isinstance(digest, str)
        or not _DIGEST_RE.match(digest)
        or not isinstance(size, int)
        or isinstance(size, bool)
        or size < 0
        or (artifact_type is not None and not isinstance(artifact_type, str))
        or not isinstance(annotations, dict)
        or not all(isinstance(k, str) and isinstance(v, str) for k, v in annotations.items())
    ):
        raise OciError(OciOutcome.PROFILE_INVALID, "descriptor is malformed")
    return Descriptor(media_type, digest, size, artifact_type, dict(annotations))


def _close(response: requests.Response) -> None:
    with contextlib.suppress(Exception):
        response.close()


class OciClient:
    """Verified, read-only access to one repository of one OCI registry."""

    def __init__(
        self,
        endpoint: RegistryEndpoint,
        repository: str,
        *,
        credentials: CredentialProvider | None = None,
        limits: FetchLimits = FetchLimits(),  # noqa: B008 - frozen value object
        session: requests.Session | None = None,
        offline: bool = False,
        allow_host: Callable[[str], bool] | None = None,
    ) -> None:
        self.endpoint = endpoint
        self.repository = repository
        self.limits = limits
        self.requests_made = 0
        self._credentials = credentials
        self._session = session or CredentialScopedSession(ambient_credentials=False)
        self._offline = offline
        self._allow_host = allow_host
        self._origin = origin_key(endpoint.base_url)
        self._tokens: dict[tuple[object, str], str] = {}
        self._auth: dict[str, str] = {}
        self._secret: tuple[str, str] | None = None
        self._secret_loaded = False
        self._sleep: Callable[[float], None] = time.sleep

    # -- transport ---------------------------------------------------------

    def _hop(
        self, method: str, url: str, headers: Mapping[str, str], stream: bool
    ) -> requests.Response:
        """Send exactly one HTTP request; never follow a redirect."""
        if self._offline:
            raise OciError(OciOutcome.NETWORK, f"offline: refusing to contact {origin_label(url)}")
        self.requests_made += 1
        try:
            return origin_bounded_request(
                self._session,
                method,
                url,
                base_url=origin_root(url),
                headers=headers,
                max_hops=0,
                ambient_credentials=False,
                timeout=REQUEST_TIMEOUT_SECONDS,
                stream=stream,
            )
        except RedirectRefusedError as refused:
            if refused.response is None:
                raise OciError(OciOutcome.NETWORK, str(refused)) from None
            return refused.response
        except requests.exceptions.SSLError:
            raise OciError(OciOutcome.TLS, f"TLS failure talking to {origin_label(url)}") from None
        except (requests.RequestException, ValueError):
            raise OciError(OciOutcome.NETWORK, f"cannot reach {origin_label(url)}") from None

    def _follow(
        self,
        method: str,
        url: str,
        headers: Mapping[str, str],
        auth: Mapping[str, str],
        auth_origin: object,
        stream: bool = False,
    ) -> requests.Response:
        """Follow redirects manually; *auth* goes only to *auth_origin* hops."""
        return self._follow_final(method, url, headers, auth, auth_origin, stream)[0]

    def _follow_final(
        self,
        method: str,
        url: str,
        headers: Mapping[str, str],
        auth: Mapping[str, str],
        auth_origin: object,
        stream: bool = False,
    ) -> tuple[requests.Response, str]:
        """:meth:`_follow`, also returning the URL that answered (the last hop)."""
        current = url
        _check_transport(current)
        for hop in range(MAX_REDIRECTS + 1):
            send = dict(headers)
            if auth and origin_key(current) == auth_origin:
                send.update(auth)
            response = self._hop(method, current, send, stream)
            location = response.headers.get("Location")
            if response.status_code not in REDIRECT_STATUS_CODES or not location:
                return response, current
            _close(response)
            if hop == MAX_REDIRECTS:
                break
            target = urllib.parse.urljoin(current, location)
            _check_transport(target)
            parts = urllib.parse.urlsplit(target)
            if parts.username is not None or parts.password is not None:
                raise OciError(OciOutcome.NETWORK, "a redirect target embeds credentials")
            self._check_allowed(parts.hostname or "", "redirect")
            current = target
        raise OciError(
            OciOutcome.NETWORK, f"more than {MAX_REDIRECTS} redirects from {origin_label(url)}"
        )

    def _check_allowed(self, host: str, what: str) -> None:
        if self._allow_host is not None and not self._allow_host(host):
            raise OciError(OciOutcome.NETWORK, f"{what} to host {host} is not allowed by policy")

    @staticmethod
    def _raise_for_status(response: requests.Response, what: str) -> None:
        status = response.status_code
        if 200 <= status < 300:
            return
        _close(response)
        if status == 404:
            raise OciError(OciOutcome.NOT_FOUND, f"{what} not found")
        if status in (401, 403):
            raise OciError(
                OciOutcome.AUTH_REQUIRED, f"{what}: registry refused access (HTTP {status})"
            )
        if status == 429:
            raise OciError(OciOutcome.THROTTLED, f"{what}: registry is throttling requests")
        raise OciError(OciOutcome.NETWORK, f"{what}: unexpected HTTP {status}")

    def _retry_delay(self, response: requests.Response) -> float:
        value = (response.headers.get(_RETRY_AFTER) or "").strip()
        delay = 1.0
        if value.isdigit():
            delay = float(value)
        elif value:
            try:
                when = email.utils.parsedate_to_datetime(value)
                delay = max(0.0, (when - datetime.now(UTC)).total_seconds())
            except (TypeError, ValueError):
                delay = 1.0
        if delay > MAX_RETRY_AFTER_SECONDS:
            raise OciError(
                OciOutcome.THROTTLED, f"registry asked to retry after {int(delay)}s; giving up"
            )
        return delay

    def _request(
        self, method: str, url: str, accept: str, what: str, *, stream: bool = False
    ) -> requests.Response | None:
        """Registry request with auth, throttle retries and status mapping.

        Returns ``None`` for 404 so callers can choose a fallback.
        """
        challenged = False
        throttled = 0
        while True:
            response, answered = self._follow_final(
                method, url, {"Accept": accept}, self._auth, self._origin, stream
            )
            status = response.status_code
            if status == 401 and origin_key(answered) != self._origin:
                # A redirect target (CDN, bucket) never gets to name a token realm:
                # its challenge would send the registry's credentials elsewhere.
                _close(response)
                raise OciError(
                    OciOutcome.AUTH_REQUIRED,
                    f"{what}: {origin_label(answered)} refused a redirected request (HTTP 401); "
                    "APM answers challenges only from the registry itself",
                )
            if status == 401 and not challenged:
                challenged = True
                header = response.headers.get("WWW-Authenticate", "")
                _close(response)
                self._authenticate(header)
                continue
            if status == 429 and throttled < MAX_THROTTLE_RETRIES:
                throttled += 1
                delay = self._retry_delay(response)
                _close(response)
                self._sleep(delay)
                continue
            if status == 404:
                _close(response)
                return None
            self._raise_for_status(response, what)
            return response

    # -- auth --------------------------------------------------------------

    def _secret_for_registry(self) -> tuple[str, str] | None:
        if not self._secret_loaded:
            self._secret_loaded = True
            if self._credentials is not None:
                self._secret = self._credentials.get(self.endpoint.authority)
        return self._secret

    def _basic(self) -> dict[str, str]:
        secret = self._secret_for_registry()
        if secret is None:
            return {}
        raw = f"{secret[0]}:{secret[1]}".encode()
        return per_request_credential_headers("Basic " + base64.b64encode(raw).decode("ascii"))

    def _authenticate(self, header: str) -> None:
        challenges = parse_challenges(header)
        bearer = challenges.get("bearer")
        if bearer is not None and bearer.get("realm"):
            scope = bearer.get("scope") or f"repository:{self.repository}:pull"
            key = (self._origin, scope)
            token = self._tokens.get(key)
            sent = self._auth
            if token is None or sent == per_request_credential_headers(f"Bearer {token}"):
                token = self._fetch_token(bearer["realm"], bearer.get("service"), scope)
                self._tokens[key] = token
            self._auth = per_request_credential_headers(f"Bearer {token}")
            return
        if "basic" in challenges:
            basic = self._basic()
            if not basic:
                raise OciError(
                    OciOutcome.AUTH_REQUIRED,
                    f"{self.endpoint.authority} requires credentials; run 'docker login "
                    f"{self.endpoint.authority}' or configure a credential helper",
                )
            self._auth = basic
            return
        raise OciError(
            OciOutcome.AUTH_REQUIRED,
            f"{self.endpoint.authority} answered 401 without a usable challenge",
        )

    def _fetch_token(self, realm: str, service: str | None, scope: str) -> str:
        _check_transport(realm)
        realm_parts = urllib.parse.urlsplit(realm)
        if realm_parts.username is not None or realm_parts.password is not None:
            raise OciError(OciOutcome.AUTH_REQUIRED, "token realm embeds credentials")
        self._check_allowed(realm_parts.hostname or "", "token realm")
        params = [("service", service)] if service else []
        params.extend(("scope", part) for part in scope.split() if part)
        query = urllib.parse.urlencode(params)
        url = realm + (("&" if realm_parts.query else "?") + query if query else "")
        response = self._follow(
            "GET", url, {"Accept": "application/json"}, self._basic(), origin_key(realm)
        )
        what = f"token from {origin_label(realm)}"
        if response.status_code in (401, 403):
            _close(response)
            raise OciError(OciOutcome.AUTH_REQUIRED, f"{what}: credentials were refused")
        self._raise_for_status(response, what)
        body = self._read(response, _MAX_TOKEN_RESPONSE_BYTES, what)
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            payload = None
        token = None
        if isinstance(payload, dict):
            token = payload.get("token") or payload.get("access_token")
        if not isinstance(token, str) or not token:
            raise OciError(OciOutcome.AUTH_REQUIRED, f"{what}: response carried no token")
        return token

    # -- reads -------------------------------------------------------------

    def _url(self, kind: str, ref: str) -> str:
        return f"{self.endpoint.base_url}/v2/{self.repository}/{kind}/{ref}"

    @staticmethod
    def _read(response: requests.Response, cap: int, what: str) -> bytes:
        """Read at most *cap* bytes, failing closed on anything larger."""
        try:
            declared = int(response.headers.get("Content-Length", "-1"))
        except ValueError:
            declared = -1
        if declared > cap:
            _close(response)
            raise OciError(OciOutcome.LIMIT_EXCEEDED, f"{what} is {declared} bytes; limit {cap}")
        chunks: list[bytes] = []
        total = 0
        try:
            for chunk in response.iter_content(_CHUNK):
                total += len(chunk)
                if total > cap:
                    raise OciError(OciOutcome.LIMIT_EXCEEDED, f"{what} exceeds {cap} bytes")
                chunks.append(chunk)
        except requests.RequestException:
            raise OciError(OciOutcome.NETWORK, f"{what}: connection lost while reading") from None
        finally:
            _close(response)
        return b"".join(chunks)

    def _get_manifest_bytes(self, ref: str, what: str) -> tuple[bytes, str | None] | None:
        response = self._request(
            "GET", self._url("manifests", ref), MANIFEST_ACCEPT, what, stream=True
        )
        if response is None:
            return None
        header = response.headers.get("Docker-Content-Digest")
        return self._read(response, self.limits.max_manifest_bytes, what), header

    def resolve_tag(self, tag: str) -> str:
        """Return the manifest digest *tag* points at now."""
        if not isinstance(tag, str) or not _TAG_RE.match(tag):
            raise OciError(OciOutcome.INVALID_REFERENCE, "tag is malformed")
        what = f"tag {tag} of {self.repository}"
        response = self._request("HEAD", self._url("manifests", tag), MANIFEST_ACCEPT, what)
        if response is None:
            raise OciError(OciOutcome.NOT_FOUND, f"{what} not found")
        header = (response.headers.get("Docker-Content-Digest") or "").strip()
        _close(response)
        if _DIGEST_RE.match(header):
            return header
        fetched = self._get_manifest_bytes(tag, what)
        if fetched is None:
            raise OciError(OciOutcome.NOT_FOUND, f"{what} not found")
        return _sha256(fetched[0])

    def get_manifest(self, digest: str) -> bytes:
        """Return the manifest bytes whose sha256 is *digest*."""
        require_digest(digest)
        what = f"manifest {digest}"
        fetched = self._get_manifest_bytes(digest, what)
        if fetched is None:
            raise OciError(OciOutcome.NOT_FOUND, f"{what} not found")
        if _sha256(fetched[0]) != digest:
            raise OciError(OciOutcome.DIGEST_MISMATCH, f"{what}: registry returned other bytes")
        return fetched[0]

    def get_blob(self, desc: Descriptor) -> bytes:
        """Return the blob of *desc*, checked against its size and digest."""
        require_digest(desc.digest)
        what = f"blob {desc.digest}"
        if desc.size > self.limits.max_blob_bytes:
            raise OciError(
                OciOutcome.LIMIT_EXCEEDED,
                f"{what} is {desc.size} bytes; limit {self.limits.max_blob_bytes}",
            )
        response = self._request("GET", self._url("blobs", desc.digest), "*/*", what, stream=True)
        if response is None:
            raise OciError(OciOutcome.NOT_FOUND, f"{what} not found")
        try:
            data = self._read(response, desc.size, what)
        except OciError as error:
            if error.outcome is OciOutcome.LIMIT_EXCEEDED:
                raise OciError(
                    OciOutcome.DIGEST_MISMATCH, f"{what} is larger than its descriptor"
                ) from None
            raise
        if len(data) != desc.size or _sha256(data) != desc.digest:
            raise OciError(
                OciOutcome.DIGEST_MISMATCH, f"{what}: content does not match its descriptor"
            )
        return data

    def _index_page(self, url: str, what: str) -> tuple[list[Descriptor], str | None] | None:
        response = self._request("GET", url, OCI_INDEX, what, stream=True)
        if response is None:
            return None
        link = response.headers.get("Link", "")
        body = self._read(response, self.limits.max_manifest_bytes, what)
        try:
            index = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise OciError(OciOutcome.PROFILE_INVALID, f"{what} is not JSON") from None
        manifests = index.get("manifests") if isinstance(index, dict) else None
        if manifests is None:
            manifests = []
        if not isinstance(manifests, list):
            raise OciError(OciOutcome.PROFILE_INVALID, f"{what} has no manifests list")
        if len(manifests) > self.limits.max_referrers:
            raise OciError(
                OciOutcome.LIMIT_EXCEEDED,
                f"{what} lists more than {self.limits.max_referrers} referrers",
            )
        next_url = None
        match = _LINK_NEXT_RE.search(link)
        if match:
            next_url = urllib.parse.urljoin(url, match.group(1))
            if origin_key(next_url) != self._origin:
                raise OciError(OciOutcome.NETWORK, f"{what}: next page leaves the registry")
        return [_parse_descriptor(entry) for entry in manifests], next_url

    def list_referrers(self, digest: str, artifact_type: str | None = None) -> list[Descriptor]:
        """Return the descriptors that refer to *digest*, filtered by artifact type."""
        require_digest(digest)
        what = f"referrers of {digest}"
        query = (
            "?" + urllib.parse.urlencode({"artifactType": artifact_type}) if artifact_type else ""
        )
        url: str | None = self._url("referrers", digest) + query
        found: list[Descriptor] = []
        pages = 0
        while url is not None and pages < _MAX_REFERRER_PAGES:
            page = self._index_page(url, what)
            pages += 1
            if page is None:
                if pages > 1:
                    raise OciError(OciOutcome.NOT_FOUND, f"{what}: next page not found")
                # Registries without the referrers API: the distribution-spec
                # fallback tag sha256-<hex> holds an index of referrers.
                fallback = self._index_page(self._url("manifests", "sha256-" + digest[7:]), what)
                found = fallback[0] if fallback is not None else []
                break
            found.extend(page[0])
            if len(found) > self.limits.max_referrers:
                raise OciError(
                    OciOutcome.LIMIT_EXCEEDED,
                    f"{what} lists more than {self.limits.max_referrers} referrers",
                )
            url = page[1]
        if artifact_type is not None:
            found = [desc for desc in found if desc.artifact_type == artifact_type]
        return found

    def get_document(self, url: str, cap: int = 256 * 1024) -> bytes | None:
        """GET *url* with no credentials under the same per-hop rules; None on 404."""
        response = self._follow("GET", url, {"Accept": "application/json"}, {}, None, True)
        if response.status_code == 404:
            _close(response)
            return None
        self._raise_for_status(response, f"status document at {origin_label(url)}")
        return self._read(response, cap, "status document")

    def get_legacy_cosign_signature_manifest(self, digest: str) -> bytes | None:
        """Return the manifest at cosign's ``sha256-<hex>.sig`` tag, or ``None``."""
        require_digest(digest)
        tag = "sha256-" + digest[7:] + ".sig"
        fetched = self._get_manifest_bytes(tag, f"cosign signature tag {tag}")
        if fetched is None:
            return None
        body, header = fetched
        if header and _DIGEST_RE.match(header.strip()) and _sha256(body) != header.strip():
            raise OciError(
                OciOutcome.DIGEST_MISMATCH,
                f"cosign signature tag {tag}: digest header does not match the bytes",
            )
        return body
