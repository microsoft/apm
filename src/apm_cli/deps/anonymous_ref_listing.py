"""Anonymous ref listing for public github.com without a ``git ls-remote`` child.

``GitReferenceResolver`` lists a public github.com repository's refs with an
anonymous ``git ls-remote`` first (``AuthResolver.uses_public_github_anonymous_first``).
That attempt costs a git process, a TLS handshake and two requests per
dependency. This module answers the same anonymous attempt in process: one
smart-HTTP v0 ``info/refs`` request over a pooled keep-alive connection,
returning byte-identical ``git ls-remote`` output.

It answers only when it can prove git would make the same anonymous request
(same URL, proxy and CA, no rewrite or extra config) and the response is a
well-formed advertisement. Every other case returns ``None`` and the caller
runs ``git ls-remote`` exactly as before, so the auth chain, failure
classification and output are unchanged. No credential is ever sent.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import re
import socket
import ssl
import threading
import time
import urllib.parse
from collections.abc import Mapping

from ..core.host_providers import url_authority
from .git_remote_ops import _is_peeled_ref

_log = logging.getLogger(__name__)

_GITHUB_HOST = "github.com"
_NAME = re.compile(r"[A-Za-z0-9._-]{1,100}", re.ASCII)
_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}", re.ASCII)
_ADVERTISEMENT_TYPE = "application/x-git-upload-pack-advertisement"
_SERVICE_LINE = b"# service=git-upload-pack"
MAX_RESPONSE_BYTES = 32 * 1024 * 1024
MAX_PKT_LINES = 500_000
_TIMEOUT = (10.0, 10.0)
# Whole request + body, like git_remote_refs' 30 s subprocess timeout.
_DEADLINE_SECONDS = 30.0
# Git-config keys APM itself injects into the anonymous github.com env, with
# the only values under which git's request equals this module's.
_INJECTED_EMPTY = frozenset({"credential.helper", "http.extraheader"})
_CA_KEY = "http.sslcainfo"
_BACKEND_KEY = "http.sslbackend"
_FALLBACK_ENV = (
    "ALL_PROXY",
    "all_proxy",
    "GIT_SSL_NO_VERIFY",
    "GIT_SSL_CAPATH",
    "GIT_SSL_CERT",
    "GIT_SSL_KEY",
    "GIT_SSL_VERSION",
    "GIT_SSL_CIPHER_LIST",
    "GIT_CONFIG_PARAMETERS",
    "GIT_PROXY_COMMAND",
    "GIT_HTTP_LOW_SPEED_LIMIT",
    "GIT_HTTP_LOW_SPEED_TIME",
    "GIT_HTTP_USER_AGENT",
    "SSL_CERT_DIR",
)

# The trust source "git's schannel" (Windows certificate store, revocation checked),
# in place of a CA file; never a path.
OS_TRUST = "<os-trust:schannel>"
_OS_SESSION_MEMO = "anonymous-listing-os-trust-session"

_session_lock = threading.Lock()
_sessions: dict[str, object] = {}
_config_cache: dict[tuple, tuple[dict[str, str], dict[str, str], tuple[str, ...]] | None] = {}


class _Fallback(Exception):
    """This attempt cannot be proven equal to git's: run git instead."""


def _repository_path(url: str) -> str:
    """``/<owner>/<repo>`` of a plain https github.com URL, built from validated parts."""
    parsed = urllib.parse.urlsplit(url)
    if (
        parsed.scheme != "https"
        or parsed.hostname != _GITHUB_HOST
        or parsed.port is not None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.netloc != _GITHUB_HOST
    ):
        raise _Fallback("not a plain https github.com URL")
    parts = parsed.path.split("/")
    if len(parts) != 3 or parts[0] != "":
        raise _Fallback("not an owner/repo path")
    owner, repo = parts[1], parts[2]
    for name in (owner, repo):
        if not _NAME.fullmatch(name) or name.startswith(".") or ".." in name:
            raise _Fallback("owner or repo outside the plain name charset")
    return f"/{owner}/{repo}"


def _list_key(key: str) -> tuple[str, str] | None:
    """``(list, url scope)`` for ``credential[.<url>].helper`` / ``http[.<url>].extraheader``.

    Git lowercases only the section and variable names; the URL scope keeps
    its case (urlmatch compares paths case-sensitively), so it is kept as written.
    """
    lowered = key.lower()
    for prefix, suffix in (("credential.", ".helper"), ("http.", ".extraheader")):
        name = prefix + suffix[1:]
        if lowered == name:
            return name, ""
        if lowered.startswith(prefix) and lowered.endswith(suffix):
            return name, key[len(prefix) : -len(suffix)]
    return None


def _unfollowed_redirects(entry) -> bool:
    """Whether *entry* is git_env's redirect fence (#6024 D1), the redirect pin set to false.

    The in-process requests follow no redirect either (``max_hops=0``, a move
    falls back to git), so this pin cannot make git's request differ.
    """
    key = entry.key.lower()
    return (
        key.startswith("http.")
        and key.endswith(".followredirects")
        and entry.value.strip().lower() in ("false", "no", "off", "0")
    )


def _classify(entries) -> dict[str, str] | None:
    """CA/backend values when *entries* cannot change git's anonymous request, else ``None``.

    Other ``credential.*`` keys (``interactive``, ``useHttpPath``, ...) only
    shape the credential exchange after a 401, which always falls back to git;
    proactive auth needs ``http.*`` keys, which fall back here.

    ``credential.helper`` and ``http.extraHeader`` are multi-valued in git: an
    empty value resets the list. Resets apply only within one exact URL scope
    (unscoped is its own scope), and any scope left holding a value falls
    back, whether or not git would match it for this URL: stricter than git's
    longest-match, never looser.
    """
    values: dict[str, str] = {}
    lists: dict[tuple[str, str], list[str]] = {}
    for entry in entries:
        key = entry.key.lower()
        list_key = _list_key(entry.key)
        if list_key is not None:
            live = lists.get(list_key, [])
            lists[list_key] = [*live, entry.value] if entry.value else []
        elif key in (_CA_KEY, _BACKEND_KEY):
            values[key] = entry.value
        elif key.startswith("url.") and key.endswith((".insteadof", ".pushinsteadof")):
            continue  # judged per URL (_rewrite_prefixes); push rewrites never apply to a fetch
        elif _unfollowed_redirects(entry):
            continue
        elif key.startswith(("url.", "http.", "protocol.https.")) or key in (
            "protocol.allow",
            "core.gitproxy",
            "core.askpass",
        ):
            return None
    return None if any(lists.values()) else values


def _rewrite_prefixes(entries) -> tuple[str, ...]:
    """Every ``url.<base>.insteadOf`` value: a URL starting with one is rewritten by git."""
    return tuple(
        entry.value
        for entry in entries
        if entry.key.lower().startswith("url.") and entry.key.lower().endswith(".insteadof")
    )


def _effective_config(
    env: Mapping[str, str],
) -> tuple[dict[str, str], dict[str, str], tuple[str, ...]]:
    """``(config, child_env, insteadOf prefixes)`` for git's ls-remote under *env*, once per env.

    The child env comes from the same builder as ``git_remote_refs``. The
    verdict does not depend on the probe URL: rewrites are checked per URL by
    the caller, and every other URL-dependent key falls back.
    """
    from apm_cli.utils.git_env import _read_effective_git_config, git_network_env

    fingerprint = tuple(sorted(env.items()))
    if fingerprint not in _config_cache:
        try:
            child_env = git_network_env(
                f"https://{url_authority(_GITHUB_HOST)}/apm/probe", dict(env)
            )
            entries = _read_effective_git_config(child_env).entries
            config, prefixes = _classify(entries), _rewrite_prefixes(entries)
        except Exception:
            # A probe failure is git's to report: the caller runs git as today.
            config, child_env, prefixes = None, {}, ()
        _config_cache[fingerprint] = None if config is None else (config, child_env, prefixes)
    cached = _config_cache[fingerprint]
    if cached is None:
        raise _Fallback("git config changes how git would fetch this URL")
    return cached


def _bypasses_proxy(no_proxy: str) -> bool:
    """libcurl's NO_PROXY match for github.com.

    ``*`` bypasses only as the whole value. A ``*`` inside a list, whitespace
    within an entry, or a trailing dot falls back rather than guessing how
    a given libcurl reads it.
    """
    if no_proxy.strip() == "*":
        return True
    for raw in no_proxy.split(","):
        entry = raw.strip().lower()
        if "*" in entry or any(c.isspace() for c in entry) or entry.endswith("."):
            raise _Fallback("no_proxy entry libcurl versions read differently")
        entry = entry.lstrip(".")
        if entry and (entry == _GITHUB_HOST or _GITHUB_HOST.endswith("." + entry)):
            return True
    return False


def _curl_env(env: Mapping[str, str], lower: str, upper: str) -> str:
    """libcurl's lookup: an empty value counts as unset, lowercase first.

    Both names set to different values falls back rather than modelling
    precedence (stricter than libcurl, never looser).
    """
    low, up = env.get(lower) or "", env.get(upper) or ""
    if low and up and low != up:
        raise _Fallback(f"{lower} and {upper} disagree")
    return low or up


def _proxy(env: Mapping[str, str]) -> str | None:
    """The proxy libcurl would use for an https github.com URL, or ``None``."""
    proxy = _curl_env(env, "https_proxy", "HTTPS_PROXY")
    if not proxy:
        return None
    no_proxy = _curl_env(env, "no_proxy", "NO_PROXY")
    if no_proxy and _bypasses_proxy(no_proxy):
        return None
    parsed = urllib.parse.urlsplit(proxy if "://" in proxy else f"http://{proxy}")
    if parsed.scheme != "http" or parsed.username or parsed.password:
        # An https:// proxy hop would be verified with APM's process trust, not git's.
        raise _Fallback("proxy is not a plain http proxy")
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise _Fallback("proxy URL carries a path")
    try:
        host, port = parsed.hostname, parsed.port
    except ValueError:
        raise _Fallback("proxy port is not a number") from None
    if not host:
        raise _Fallback("proxy has no host")
    host = f"[{host}]" if ":" in host else host
    # libcurl's default proxy port is 1080; requests would assume the scheme's 80.
    return f"http://{host}:{port or 1080}"


def _verify(env: Mapping[str, str], config: Mapping[str, str]) -> str:
    """The CA file git would trust (GIT_SSL_CAINFO > http.sslCAInfo > SSL_CERT_FILE)."""
    raw_backend = config.get(_BACKEND_KEY, "")
    backend = raw_backend.lower()
    if backend == "schannel":
        # git tests strcmp("schannel") but curl matches any case: "Schannel" is
        # schannel verifying against the CA file, which is git's to decide.
        if raw_backend != "schannel":
            raise _Fallback("http.sslBackend is not spelled 'schannel'")
        return _schannel_trust()
    if backend not in ("", "openssl"):
        raise _Fallback("non-default TLS backend")
    for path in (env.get("GIT_SSL_CAINFO"), config.get(_CA_KEY), env.get("SSL_CERT_FILE")):
        if path:
            if not os.path.isfile(path):
                raise _Fallback("CA file is not a regular file")
            return path
    return _system_ca()


def _schannel_trust() -> str:
    """:data:`OS_TRUST`: git's schannel trusts exactly the Windows store (W3d SC2).

    Under schannel git clears curl's CA file unless ``http.schannelUseSSLCAInfo``
    is set (git http.c), so ``http.sslCAInfo``, ``GIT_SSL_CAINFO`` and
    ``SSL_CERT_FILE`` never apply and are never loaded here (SC1). Every other
    ``http.*`` key (``schannelUseSSLCAInfo``, ``schannelCheckRevoke``,
    ``sslCAPath``, ...) already falls back in ``_classify``.
    """
    if os.name != "nt":
        raise _Fallback("schannel outside Windows")
    _require_locked_truststore()
    return OS_TRUST


_TRUSTSTORE_FLOOR = (0, 10, 5)


def _require_locked_truststore() -> None:
    """W3d TS2: truststore < 0.10.5 can verify while a concurrent handshake has
    relaxed the shared context, so an older or unknown version is git's."""
    import truststore

    try:
        version = tuple(int(part) for part in str(truststore.__version__).split(".")[:3])
    except (AttributeError, ValueError):
        raise _Fallback("truststore version is unknown") from None
    if version < _TRUSTSTORE_FLOOR:
        raise _Fallback(f"truststore {truststore.__version__} predates the 0.10.5 lock")


def requests_verify(ca: str) -> str | bool:
    """The ``verify=`` for *ca*: the file, or ``True`` for the OS store context."""
    return True if ca == OS_TRUST else ca


def os_trust_context() -> ssl.SSLContext:
    """git schannel's trust: the Windows store only, hostname and revocation checked.

    W3d SC1/SC5: no extra anchors (urllib3's CA bundle load is a no-op), host
    name and certificate required, and revocation checked for the whole chain:
    curl's schannel default checks the chain except the root, so this rejects
    a superset of what git rejects, and any failure falls back to git.
    """
    import truststore

    class _WindowsStoreOnly(truststore.SSLContext):
        def load_verify_locations(self, *args, **kwargs) -> None:
            return None

        def load_default_certs(self, *args, **kwargs) -> None:
            return None

        def set_default_verify_paths(self) -> None:
            return None

    context = _WindowsStoreOnly(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED
    context.verify_flags |= ssl.VERIFY_CRL_CHECK_CHAIN
    return context


def _os_trust_session():
    """One keep-alive OS-trust session per command (SC8), dropped with its memos."""
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo(_OS_SESSION_MEMO)
    if memo is None:
        return _session_with_context(os_trust_context())
    with _session_lock:
        session = memo.get("session")
        if session is None:
            session = memo["session"] = _session_with_context(os_trust_context())
        return session


def _system_ca() -> str:
    """The platform OpenSSL CA store git's libcurl uses; certifi only when absent."""
    paths = ssl.get_default_verify_paths()
    if paths.cafile and os.path.isfile(paths.cafile):
        return paths.cafile
    if paths.capath and os.path.isdir(paths.capath):
        return paths.capath
    import certifi

    return certifi.where()


# ssl.SSLContext's Python setters for these call super(SSLContext, SSLContext)
# through the module global, which APM's truststore injection replaces, so a
# stdlib context recurses when urllib3 sets them. Write through _ssl instead.
_C_BACKED_SETTERS = ("options", "minimum_version", "maximum_version", "verify_flags", "verify_mode")
_context_class = None


def _git_context_class() -> type[ssl.SSLContext]:
    global _context_class
    if _context_class is None:
        import _ssl

        from apm_cli.core.tls_trust import _STDLIB_SSL_CONTEXT

        def _passthrough(name: str) -> property:
            stdlib = getattr(_STDLIB_SSL_CONTEXT, name)
            native = getattr(_ssl._SSLContext, name)
            return property(stdlib.fget, lambda self, value: native.__set__(self, value))

        _context_class = type(
            "_GitTrustContext",
            (_STDLIB_SSL_CONTEXT,),
            {name: _passthrough(name) for name in _C_BACKED_SETTERS},
        )
    return _context_class


def _git_trust_context(ca: str) -> ssl.SSLContext:
    """A stdlib TLS context trusting only *ca*, git's selected trust.

    Built from the stdlib class APM captured before installing OS or
    additive trust, so neither the OS store nor ``APM_EXTRA_CA_BUNDLE``
    widens what this request accepts beyond what git would; its setters stay
    safe while that injection replaces ``ssl.SSLContext``.
    """
    context = _git_context_class()(ssl.PROTOCOL_TLS_CLIENT)
    if os.path.isdir(ca):
        context.load_verify_locations(capath=ca)
    else:
        context.load_verify_locations(cafile=ca)
    return context


def _session_with_context(context):
    """A credential-free pooled session whose direct and proxied TLS use only *context*."""
    import http.cookiejar

    from requests.adapters import HTTPAdapter

    from apm_cli.utils.http_credentials import CredentialScopedSession
    from apm_cli.version import get_version

    class _PinnedTrustAdapter(HTTPAdapter):
        def init_poolmanager(self, *args, **kwargs):
            kwargs["ssl_context"] = context
            return super().init_poolmanager(*args, **kwargs)

        def proxy_manager_for(self, proxy, **proxy_kwargs):
            proxy_kwargs["ssl_context"] = context
            return super().proxy_manager_for(proxy, **proxy_kwargs)

    session = CredentialScopedSession(ambient_credentials=False)
    session.trust_env = False
    session.cookies.set_policy(http.cookiejar.DefaultCookiePolicy(allowed_domains=[]))
    session.headers.clear()
    session.headers.update(
        {
            "User-Agent": f"apm/{get_version()}",
            "Accept": "*/*",
            "Accept-Encoding": "identity",
            "Pragma": "no-cache",
        }
    )
    session.mount("https://", _PinnedTrustAdapter(pool_connections=4, pool_maxsize=16))
    return session


def _session_for_refs(ca: str):
    """One pooled session per CA, whose direct and proxied TLS use only *ca*."""
    if ca == OS_TRUST:
        return _os_trust_session()
    with _session_lock:
        session = _sessions.get(ca)
        if session is None:
            session = _session_with_context(_git_trust_context(ca))
            _sessions[ca] = session
        return session


def _read_body(response, deadline: float) -> bytes:
    """The raw body, one socket read per step, within the size cap and *deadline*.

    The deadline is checked before every read, so a trickling server costs at
    most the deadline plus one socket read timeout.
    """
    if response.headers.get("Content-Encoding", "identity").strip().lower() != "identity":
        raise _Fallback("encoded advertisement")
    read1 = getattr(response.raw, "read1", None)
    if not callable(read1):
        raise _Fallback("no single-read body access")
    chunks = []
    size = 0
    while True:
        if time.monotonic() > deadline:
            raise _Fallback("advertisement exceeds the time budget")
        chunk = read1(65536, decode_content=False)
        if not chunk:
            return b"".join(chunks)
        size += len(chunk)
        if size > MAX_RESPONSE_BYTES:
            raise _Fallback("advertisement exceeds the size cap")
        chunks.append(chunk)


def _valid_refname(name: str) -> bool:
    """git check-ref-format rules for an advertised ref (ASCII only)."""
    if not name.startswith("refs/") or not name.isascii():
        return False
    if any(ord(c) < 0x20 or ord(c) == 0x7F or c in " ~^:?*[\\\t\n" for c in name):
        return False
    if ".." in name or "@{" in name or name.endswith(("/", ".")) or "//" in name:
        return False
    return all(
        part and not part.startswith(".") and not part.endswith(".lock") for part in name.split("/")
    )


def parse_advertisement(data: bytes, prefixes: tuple[str, ...], *, head: bool = False) -> str:
    """``git ls-remote`` stdout for the refs under *prefixes* in a v0 advertisement.

    With *head*, the stdout of ``git ls-remote --symref <url> HEAD <prefix>*...``:
    ``HEAD`` and its symref target (the v0 ``symref=HEAD:`` capability) lead.
    Any other ref git's ``HEAD`` pattern would match falls back to git.
    """
    pos = 0
    lines: list[str] = []
    symrefs: list[str] = []
    # Framing: service header, flush, one or more ref lines, flush, end.
    phase = "service"
    first_ref = True
    last_tag: str | None = None
    count = 0
    while pos < len(data):
        count += 1
        if count > MAX_PKT_LINES or pos + 4 > len(data):
            raise _Fallback("malformed or oversized advertisement")
        try:
            size = int(data[pos : pos + 4], 16)
        except ValueError:
            raise _Fallback("bad pkt-line length") from None
        if size == 0:
            pos += 4
            if phase == "separator":
                phase = "refs"
            elif phase == "refs" and not first_ref:
                phase = "done"
            else:
                raise _Fallback("unexpected flush")
            continue
        if phase in ("separator", "done"):
            raise _Fallback("data outside the advertisement framing")
        if size < 4 or pos + size > len(data):
            raise _Fallback("bad pkt-line length")
        payload = data[pos + 4 : pos + size]
        pos += size
        if phase == "service":
            if payload.rstrip(b"\n") != _SERVICE_LINE:
                raise _Fallback("missing service header")
            phase = "separator"
            continue
        if first_ref:
            payload, _nul, capabilities = payload.partition(b"\0")
            symrefs = [
                cap.decode("ascii", "replace")[len("symref=") :]
                for cap in capabilities.split()
                if cap.startswith(b"symref=")
            ]
            first_ref = False
        elif b"\0" in payload:
            raise _Fallback("NUL outside the first ref line")
        if payload.endswith(b"\n"):
            payload = payload[:-1]
        try:
            text = payload.decode("ascii")
        except UnicodeDecodeError:
            raise _Fallback("non-ASCII ref line") from None
        sha, sep, ref = text.partition(" ")
        if not sep or not _SHA.fullmatch(sha):
            raise _Fallback("bad object id")
        if ref == "capabilities^{}":
            continue  # empty repository: no refs
        # The peeled-record predicate stays with the tag-to-commit owner;
        # this parser only checks framing and passes records through.
        peeled = _is_peeled_ref(ref)
        name = ref[:-3] if peeled else ref  # drop the 3-char peeled suffix
        if name == "HEAD":
            last_tag = None
            if head and not peeled:
                lines.extend(_head_lines(sha, symrefs))
            continue
        if head and name.endswith("/HEAD") and not name.startswith(prefixes):
            raise _Fallback("a ref outside the listing matches the HEAD pattern")
        if not _valid_refname(name):
            raise _Fallback("invalid refname")
        if peeled:
            if name != last_tag:
                raise _Fallback("peeled ref not after its tag")
            last_tag = None
        else:
            last_tag = name if name.startswith("refs/tags/") else None
        if name.startswith(prefixes):
            lines.append(f"{sha}\t{ref}\n")
    if phase != "done":
        raise _Fallback("truncated advertisement")
    return "".join(lines)


def _head_lines(sha: str, symrefs: list[str]) -> list[str]:
    """``git ls-remote --symref`` lines for ``HEAD``: its symref target, then its commit."""
    targets = [entry.partition(":")[2] for entry in symrefs if entry.startswith("HEAD:")]
    if len(targets) != len(symrefs) or len(targets) > 1:
        raise _Fallback("symref capability other than one HEAD")
    if targets and not _valid_refname(targets[0]):
        raise _Fallback("invalid HEAD symref target")
    return [*(f"ref: {target}\tHEAD\n" for target in targets), f"{sha}\tHEAD\n"]


def _fetch(
    refs_url: str, proxy: str | None, ca: str, holder: dict, credential: str | None = None
) -> bytes:
    from apm_cli.cache.inprocess_fetch import _rate_limited, trip_if_rate_limited
    from apm_cli.utils.http_credentials import (
        origin_bounded_request,
        per_request_credential_headers,
    )

    # Another listing or fetch may have tripped the breaker during this one's checks.
    if _rate_limited():
        raise _Fallback("rate limited earlier in this command")
    # Per request only (never session.headers), exact origin, no redirect hop.
    headers = per_request_credential_headers(credential) if credential else None

    deadline = time.monotonic() + _DEADLINE_SECONDS
    # max_hops=0: any redirect raises RedirectRefusedError and falls back.
    with origin_bounded_request(
        _session_for_refs(ca),
        "GET",
        refs_url,
        base_url=refs_url,
        max_hops=0,
        ambient_credentials=False,
        proxies={"https": proxy} if proxy else {},
        verify=requests_verify(ca),
        timeout=_TIMEOUT,
        stream=True,
        **({"headers": headers} if headers else {}),
    ) as response:
        holder["response"] = response
        if trip_if_rate_limited(response.status_code, response.headers):
            raise _Fallback(f"rate limited (HTTP {response.status_code})")
        if response.headers.get("WWW-Authenticate") is not None:
            raise _Fallback("auth challenge")
        if response.status_code != 200:
            raise _Fallback(f"HTTP {response.status_code}")
        content_type = response.headers.get("Content-Type", "").split(";")[0].strip()
        if content_type != _ADVERTISEMENT_TYPE:
            raise _Fallback("not a ref advertisement")
        return _read_body(response, deadline)


def _abort(response) -> None:
    """Best effort: unblock a read stuck past the budget by shutting its socket."""
    sock = getattr(getattr(getattr(response, "raw", None), "connection", None), "sock", None)
    if sock is not None:
        with contextlib.suppress(OSError):
            sock.shutdown(socket.SHUT_RDWR)


def _fetch_within_deadline(
    refs_url: str,
    proxy: str | None,
    ca: str,
    budget: float = _DEADLINE_SECONDS,
    credential: str | None = None,
) -> bytes:
    """The advertisement body, or ``_Fallback`` on any error or past the budget.

    The fetch runs on a worker joined with the budget, so no phase (connect,
    headers, chunk framing, body) can hold the caller past it. Any error,
    requests' or urllib3's, means "run git".
    """
    holder: dict = {}

    def run() -> None:
        try:
            holder["data"] = _fetch(refs_url, proxy, ca, holder, credential)
        except Exception as exc:
            holder["error"] = exc

    worker = threading.Thread(target=run, name="apm-anonymous-refs", daemon=True)
    worker.start()
    worker.join(budget)
    if worker.is_alive():
        _abort(holder.get("response"))
        raise _Fallback("advertisement exceeds the time budget")
    error = holder.get("error")
    if isinstance(error, _Fallback):
        raise error
    if error is not None:
        raise _Fallback(type(error).__name__)
    if "data" not in holder:
        raise _Fallback("worker ended without a result")
    return holder["data"]


def list_refs_anonymously(
    url: str, *, include_heads: bool, env: Mapping[str, str], head: bool = False
) -> str | None:
    """``git ls-remote --tags [--heads] <url>`` stdout for an anonymous attempt, or ``None``.

    With *head*, the ``git ls-remote --symref`` listing of HEAD, branches and tags.
    """
    return _list_refs(url, include_heads=include_heads, env=env, head=head)


def list_refs_authenticated(
    url: str, *, include_heads: bool, env: Mapping[str, str], head: bool = False
) -> str | None:
    """The same listing with AuthResolver's managed github-basic header, or ``None`` (run git).

    RESEARCH (lever 1): A''s ``_split_managed_auth`` takes only the header
    AuthResolver writes; the gates see the token-free env; the header goes on
    the request only and is dropped after it.
    """
    from apm_cli.cache.inprocess_fetch import _Refuse, _split_managed_auth

    try:
        line, stripped = _split_managed_auth(env)
    except _Refuse as reason:
        _log.debug("authenticated ref listing falls back to git: %s", reason)
        return None
    if line is None:
        return None
    from apm_cli.utils.http_credentials import credential_header_value

    value = credential_header_value(line)
    try:
        return _list_refs(
            url, include_heads=include_heads, env=stripped, credential=value, head=head
        )
    finally:
        del line, value


def _list_refs(
    url: str,
    *,
    include_heads: bool,
    env: Mapping[str, str],
    credential: str | None = None,
    head: bool = False,
) -> str | None:
    """``git ls-remote --tags [--heads] <url>`` stdout for an anonymous attempt, or ``None``.

    ``None`` means "run git": the caller's existing anonymous ``git ls-remote``
    then runs with *env* exactly as before.
    """
    from apm_cli.cache.inprocess_fetch import _rate_limited

    try:
        if _rate_limited():
            raise _Fallback("rate limited earlier in this command")
        path = _repository_path(url)
        for name in _FALLBACK_ENV:
            if env.get(name):
                raise _Fallback(f"{name} is set")
        config, child_env, prefixes = _effective_config(env)
        if any(url.lower().startswith(prefix.lower()) for prefix in prefixes):
            raise _Fallback("a url.insteadOf rewrite applies to this URL")
        allow = child_env.get("GIT_ALLOW_PROTOCOL")
        if allow is not None and "https" not in allow.split(":"):
            raise _Fallback("https is not an allowed git protocol")
        for name in _FALLBACK_ENV:
            if child_env.get(name):
                raise _Fallback(f"{name} is set for git")
        proxy = _proxy(child_env)
        verify = _verify(child_env, config)
        prefixes = ("refs/tags/", "refs/heads/") if include_heads else ("refs/tags/",)
        refs_url = f"https://{url_authority(_GITHUB_HOST)}{path}/info/refs?service=git-upload-pack"
        data = _fetch_within_deadline(refs_url, proxy, verify, credential=credential)
        return parse_advertisement(data, prefixes, head=head)
    except _Fallback as reason:
        _log.debug("anonymous ref listing falls back to git: %s", reason)
        return None


# ``-c`` keys whose values cannot change an https ref advertisement request
# (hooks, fsmonitor, submodules, checkout line endings and links).
_INERT_BASE_KEYS = ("core.hookspath", "core.fsmonitor", "submodule.recurse", "core.longpaths")


def _inert_git_arg_keys() -> frozenset[str]:
    from apm_cli.utils.git_env import git_line_ending_pin_entries, git_symlink_pin_entry

    pins = (key for key, _value in (*git_line_ending_pin_entries(), git_symlink_pin_entry()))
    return frozenset((*_INERT_BASE_KEYS, *(key.lower() for key in pins)))


_BRANCH_AND_TAG_PATTERNS = ("refs/heads/*", "refs/tags/*")
_listing_lock = threading.Lock()


def _inert(git_args) -> bool:
    args = list(git_args)
    if len(args) % 2:
        return False
    inert = _inert_git_arg_keys()
    for flag, value in zip(args[::2], args[1::2], strict=True):
        if flag != "-c" or value.partition("=")[0].lower() not in inert:
            return False
    return True


def _listing_key(url: str, env: Mapping[str, str] | None, git_args) -> str:
    """Digest of everything that can change the answer: the URL, the full git
    env (config, credentials, proxy, TLS) and the extra git args."""
    scope = sorted((os.environ if env is None else env).items())
    material = repr((url, env is None, scope, list(git_args)))
    return hashlib.sha256(material.encode("utf-8", "surrogateescape")).hexdigest()


def branch_and_tag_refs(
    url: str,
    *,
    env: Mapping[str, str] | None,
    timeout: int,
    git_args=(),
    memo: dict | None = None,
):
    """``git ls-remote <url> refs/heads/* refs/tags/*``, answered in process when possible.

    Answers from the in-process anonymous listing when git's request is
    provably identical, else runs ``git ls-remote`` exactly as before. With
    *memo* (the caller's one-attempt scope, never process-wide) a successful
    answer is reused for the same URL, env and git args; failures are never
    reused. Env and args are part of the key, so an answer obtained under one
    credential context never answers another.
    """
    import subprocess

    from apm_cli.utils.git_env import git_remote_refs

    key = _listing_key(url, env, git_args)
    if memo is not None:
        with _listing_lock:
            cached = memo.get(key)
        if cached is not None:
            return cached
    # env=None makes git build its env from the process; only an explicit
    # env can be judged for equivalence.
    eligible = env is not None and _inert(git_args)
    listed = list_refs_anonymously(url, include_heads=True, env=env) if eligible else None
    if listed is not None:
        result = subprocess.CompletedProcess(["git", "ls-remote", url], 0, listed, "")
    else:
        result = git_remote_refs(
            url,
            *_BRANCH_AND_TAG_PATTERNS,
            env=None if env is None else dict(env),
            timeout=timeout,
            git_args=git_args,
        )
    if memo is not None and result.returncode == 0:
        with _listing_lock:
            memo.setdefault(key, result)
    return result
