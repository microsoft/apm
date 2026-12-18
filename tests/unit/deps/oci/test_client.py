"""OCI distribution client (#6989): verified reads, scoped auth and bounded transport."""

from __future__ import annotations

import base64
import hashlib
import json
import socket
import subprocess
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from apm_cli.deps.oci.client import (
    MAX_REDIRECTS,
    Descriptor,
    FetchLimits,
    OciClient,
    RegistryEndpoint,
    parse_challenges,
)
from apm_cli.deps.oci.credentials import DockerConfigCredentials, MemoizedCredentials
from apm_cli.deps.oci.outcomes import OciError, OciOutcome

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-SPEC-oci-client-verified-reads"),
    pytest.mark.promise("P-SPEC-oci-client-credential-scope"),
]

REPO = "acme/skills"
MANIFEST = json.dumps({"schemaVersion": 2, "layers": []}).encode()
BLOB = b"skill bytes" * 10
INDEX_TYPE = "application/vnd.oci.image.index.v1+json"
SECRET = "s3cr3t-value"


def _digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


MANIFEST_DIGEST = _digest(MANIFEST)
BLOB_DESC = Descriptor("application/octet-stream", _digest(BLOB), len(BLOB))

Reply = tuple[int, dict[str, str], bytes]


class FakeRegistry:
    """In-process HTTP registry on 127.0.0.1 that records every request."""

    def __init__(self) -> None:
        self.routes: dict[tuple[str, str], Callable[[dict[str, str], dict], Reply]] = {}
        self.log: list[tuple[str, str, dict[str, str]]] = []
        registry = self

        class Handler(BaseHTTPRequestHandler):
            def _handle(self) -> None:
                parts = urlparse(self.path)
                headers = {k.lower(): v for k, v in self.headers.items()}
                registry.log.append((self.command, self.path, headers))
                route = registry.routes.get((self.command, parts.path))
                status, out, body = (
                    route(headers, parse_qs(parts.query)) if route else (404, {}, b"")
                )
                self.send_response(status)
                for name, value in out.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            do_GET = _handle
            do_HEAD = _handle

            def log_message(self, *args: object) -> None:
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        ).start()

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def static(self, method: str, path: str, status: int = 200, headers=None, body=b""):
        self.routes[(method, path)] = lambda _h, _q: (status, dict(headers or {}), body)

    def client(self, **kwargs) -> OciClient:
        return OciClient(RegistryEndpoint("127.0.0.1", self.port, "http"), REPO, **kwargs)

    def auth_headers(self, path: str) -> list[str | None]:
        return [h.get("authorization") for _m, p, h in self.log if urlparse(p).path == path]


def _serve():
    fake = FakeRegistry()
    yield fake
    fake.server.shutdown()
    fake.server.server_close()


@pytest.fixture
def registry():
    yield from _serve()


@pytest.fixture
def second_registry():
    yield from _serve()


class StaticCredentials:
    def __init__(self, pair: tuple[str, str] | None = ("robot", SECRET)) -> None:
        self.pair = pair
        self.calls: list[str] = []

    def get(self, registry: str) -> tuple[str, str] | None:
        self.calls.append(registry)
        return self.pair


def _manifest_path(ref: str) -> str:
    return f"/v2/{REPO}/manifests/{ref}"


def _blob_path(digest: str) -> str:
    return f"/v2/{REPO}/blobs/{digest}"


def _raises(outcome: OciOutcome, call: Callable[[], object]) -> OciError:
    with pytest.raises(OciError) as caught:
        call()
    assert caught.value.outcome is outcome, caught.value.detail
    return caught.value


# -- verified reads -------------------------------------------------------


def test_manifest_by_digest_is_verified_and_counted(registry):
    registry.static("GET", _manifest_path(MANIFEST_DIGEST), body=MANIFEST)
    client = registry.client()

    assert client.get_manifest(MANIFEST_DIGEST) == MANIFEST
    assert client.requests_made == 1


def test_manifest_with_other_bytes_is_a_digest_mismatch(registry):
    registry.static("GET", _manifest_path(MANIFEST_DIGEST), body=MANIFEST + b" ")

    _raises(OciOutcome.DIGEST_MISMATCH, lambda: registry.client().get_manifest(MANIFEST_DIGEST))


def test_manifest_over_the_limit_is_refused(registry):
    registry.static("GET", _manifest_path(MANIFEST_DIGEST), body=MANIFEST)
    client = registry.client(limits=FetchLimits(max_manifest_bytes=8))

    _raises(OciOutcome.LIMIT_EXCEEDED, lambda: client.get_manifest(MANIFEST_DIGEST))


def test_malformed_digest_is_refused_before_any_request(registry):
    client = registry.client()

    _raises(OciOutcome.INVALID_REFERENCE, lambda: client.get_manifest("sha256:ABC"))
    _raises(OciOutcome.INVALID_REFERENCE, lambda: client.resolve_tag("../x"))
    assert client.requests_made == 0


def test_resolve_tag_uses_the_digest_header(registry):
    registry.static(
        "HEAD", _manifest_path("1.0"), headers={"Docker-Content-Digest": MANIFEST_DIGEST}
    )

    assert registry.client().resolve_tag("1.0") == MANIFEST_DIGEST
    assert [m for m, _p, _h in registry.log] == ["HEAD"]


def test_resolve_tag_without_header_hashes_the_manifest(registry):
    registry.static("HEAD", _manifest_path("1.0"))
    registry.static("GET", _manifest_path("1.0"), body=MANIFEST)

    assert registry.client().resolve_tag("1.0") == MANIFEST_DIGEST


def test_blob_is_checked_against_digest_and_size(registry):
    registry.static("GET", _blob_path(BLOB_DESC.digest), body=BLOB)

    assert registry.client().get_blob(BLOB_DESC) == BLOB


@pytest.mark.parametrize("body", [BLOB[:-1], BLOB[:-1] + b"X", BLOB + b"extra"])
def test_blob_that_differs_from_its_descriptor_is_refused(registry, body):
    registry.static("GET", _blob_path(BLOB_DESC.digest), body=body)

    _raises(OciOutcome.DIGEST_MISMATCH, lambda: registry.client().get_blob(BLOB_DESC))


def test_blob_larger_than_the_limit_is_refused_without_a_request(registry):
    client = registry.client(limits=FetchLimits(max_blob_bytes=len(BLOB) - 1))

    _raises(OciOutcome.LIMIT_EXCEEDED, lambda: client.get_blob(BLOB_DESC))
    assert client.requests_made == 0


# -- auth -------------------------------------------------------------------


def _bearer_registry(registry: FakeRegistry, tokens: list[dict]) -> None:
    def manifest(headers, _query):
        if headers.get("authorization") == "Bearer tok-1":
            return 200, {}, MANIFEST
        realm = f"{registry.base}/token"
        challenge = f'Bearer realm="{realm}",service="fake",scope="repository:{REPO}:pull"'
        return 401, {"WWW-Authenticate": challenge}, b""

    def token(headers, query):
        tokens.append({"auth": headers.get("authorization"), **query})
        return 200, {}, json.dumps({"token": "tok-1"}).encode()

    registry.routes[("GET", _manifest_path(MANIFEST_DIGEST))] = manifest
    registry.routes[("GET", "/token")] = token


def test_bearer_challenge_uses_credentials_and_caches_the_token(registry):
    tokens: list[dict] = []
    _bearer_registry(registry, tokens)
    provider = StaticCredentials()
    client = registry.client(credentials=provider)

    assert client.get_manifest(MANIFEST_DIGEST) == MANIFEST
    assert client.get_manifest(MANIFEST_DIGEST) == MANIFEST

    basic = "Basic " + base64.b64encode(f"robot:{SECRET}".encode()).decode()
    assert tokens == [{"auth": basic, "service": ["fake"], "scope": [f"repository:{REPO}:pull"]}]
    assert provider.calls == [f"127.0.0.1:{registry.port}"]
    # Anonymous first, then the token; the second read reuses it up front.
    assert registry.auth_headers(_manifest_path(MANIFEST_DIGEST)) == [
        None,
        "Bearer tok-1",
        "Bearer tok-1",
    ]
    assert client.requests_made == 4


def test_bearer_challenge_without_credentials_fetches_an_anonymous_token(registry):
    tokens: list[dict] = []
    _bearer_registry(registry, tokens)

    assert registry.client().get_manifest(MANIFEST_DIGEST) == MANIFEST
    assert tokens[0]["auth"] is None


def test_refused_token_request_never_echoes_the_secret(registry):
    realm = f"{registry.base}/token"
    registry.static(
        "GET",
        _manifest_path(MANIFEST_DIGEST),
        401,
        {"WWW-Authenticate": f'Bearer realm="{realm}"'},
    )
    registry.static("GET", "/token", 401)

    error = _raises(
        OciOutcome.AUTH_REQUIRED,
        lambda: registry.client(credentials=StaticCredentials()).get_manifest(MANIFEST_DIGEST),
    )
    assert SECRET not in str(error)
    assert base64.b64encode(f"robot:{SECRET}".encode()).decode() not in str(error)


def test_plain_http_token_realm_off_loopback_is_insecure(registry):
    registry.static(
        "GET",
        _manifest_path(MANIFEST_DIGEST),
        401,
        {"WWW-Authenticate": 'Bearer realm="http://auth.example.com/token"'},
    )
    client = registry.client(credentials=StaticCredentials())

    _raises(OciOutcome.INSECURE_TRANSPORT, lambda: client.get_manifest(MANIFEST_DIGEST))
    assert client.requests_made == 1


def test_basic_challenge_sends_basic_credentials(registry):
    basic = "Basic " + base64.b64encode(f"robot:{SECRET}".encode()).decode()

    def manifest(headers, _query):
        if headers.get("authorization") == basic:
            return 200, {}, MANIFEST
        return 401, {"WWW-Authenticate": 'Basic realm="fake"'}, b""

    registry.routes[("GET", _manifest_path(MANIFEST_DIGEST))] = manifest

    client = registry.client(credentials=StaticCredentials())
    assert client.get_manifest(MANIFEST_DIGEST) == MANIFEST
    _raises(
        OciOutcome.AUTH_REQUIRED,
        lambda: registry.client(credentials=StaticCredentials(None)).get_manifest(MANIFEST_DIGEST),
    )


@pytest.mark.parametrize("status", [401, 403])
def test_refusal_after_auth_is_auth_required(registry, status):
    def manifest(headers, _query):
        if headers.get("authorization"):
            return status, {}, b""
        return 401, {"WWW-Authenticate": 'Basic realm="fake"'}, b""

    registry.routes[("GET", _manifest_path(MANIFEST_DIGEST))] = manifest
    client = registry.client(credentials=StaticCredentials())

    _raises(OciOutcome.AUTH_REQUIRED, lambda: client.get_manifest(MANIFEST_DIGEST))
    assert client.requests_made == 2


def test_challenge_parser_reads_bearer_and_basic():
    header = 'Basic realm="x", Bearer realm="https://a.example/t",service=reg,scope="r:a:pull,push"'

    assert parse_challenges(header) == {
        "basic": {"realm": "x"},
        "bearer": {"realm": "https://a.example/t", "service": "reg", "scope": "r:a:pull,push"},
    }


# -- redirects --------------------------------------------------------------


def _blob_redirect(registry: FakeRegistry, location: str) -> None:
    def blob(headers, _query):
        if not headers.get("authorization"):
            return 401, {"WWW-Authenticate": 'Basic realm="fake"'}, b""
        return 307, {"Location": location}, b""

    registry.routes[("GET", _blob_path(BLOB_DESC.digest))] = blob


def test_cross_origin_redirect_drops_credentials(registry, second_registry):
    _blob_redirect(registry, f"{second_registry.base}/cdn/blob?sig=abc")
    second_registry.static("GET", "/cdn/blob", body=BLOB)
    hosts: list[str] = []
    client = registry.client(
        credentials=StaticCredentials(), allow_host=lambda h: hosts.append(h) or True
    )

    assert client.get_blob(BLOB_DESC) == BLOB
    assert registry.auth_headers(_blob_path(BLOB_DESC.digest))[-1].startswith("Basic ")
    assert second_registry.auth_headers("/cdn/blob") == [None]
    assert hosts == ["127.0.0.1"]


def test_a_redirect_target_challenge_never_triggers_a_token_request(registry, second_registry):
    """SEC-1: a CDN answering 401 must not name a realm that receives the registry secret."""
    evil = next(_serve())
    try:
        evil.static("GET", "/token", body=json.dumps({"token": "stolen"}).encode())
        location = {"Location": f"{second_registry.base}/cdn/blob"}
        registry.static("GET", _blob_path(BLOB_DESC.digest), 307, location)
        challenge = f'Bearer realm="{evil.base}/token",service="x"'
        second_registry.static("GET", "/cdn/blob", 401, {"WWW-Authenticate": challenge})
        client = registry.client(credentials=StaticCredentials())

        with pytest.raises(OciError) as err:
            client.get_blob(BLOB_DESC)
    finally:
        evil.server.shutdown()
        evil.server.server_close()

    assert evil.log == []  # no token request, so the registry secret never left
    assert err.value.outcome is OciOutcome.AUTH_REQUIRED
    assert "redirected request" in err.value.detail
    assert second_registry.auth_headers("/cdn/blob") == [None]


def test_the_registry_own_challenge_may_name_a_realm_on_another_host(registry, second_registry):
    tokens: list[dict] = []

    def manifest(headers, _query):
        if headers.get("authorization") == "Bearer tok-2":
            return 200, {}, MANIFEST
        return 401, {"WWW-Authenticate": f'Bearer realm="{second_registry.base}/token"'}, b""

    def token(headers, query):
        tokens.append({"auth": headers.get("authorization")})
        return 200, {}, json.dumps({"token": "tok-2"}).encode()

    registry.routes[("GET", _manifest_path(MANIFEST_DIGEST))] = manifest
    second_registry.routes[("GET", "/token")] = token

    assert (
        registry.client(credentials=StaticCredentials()).get_manifest(MANIFEST_DIGEST) == MANIFEST
    )
    assert tokens[0]["auth"].startswith("Basic ")


def test_redirect_back_to_the_registry_origin_keeps_credentials(registry):
    _blob_redirect(registry, "/storage/blob")
    registry.static("GET", "/storage/blob", body=BLOB)

    assert registry.client(credentials=StaticCredentials()).get_blob(BLOB_DESC) == BLOB
    assert registry.auth_headers("/storage/blob")[0].startswith("Basic ")


def test_plain_http_redirect_off_loopback_is_refused_before_connecting(registry):
    registry.static(
        "GET", _blob_path(BLOB_DESC.digest), 302, {"Location": "http://cdn.example.com/b"}
    )
    client = registry.client()

    _raises(OciOutcome.INSECURE_TRANSPORT, lambda: client.get_blob(BLOB_DESC))
    assert client.requests_made == 1


def test_redirect_host_refused_by_policy_is_a_network_outcome(registry, second_registry):
    registry.static(
        "GET", _blob_path(BLOB_DESC.digest), 307, {"Location": f"{second_registry.base}/b"}
    )
    client = registry.client(allow_host=lambda _host: False)

    error = _raises(OciOutcome.NETWORK, lambda: client.get_blob(BLOB_DESC))
    assert "not allowed by policy" in error.detail
    assert second_registry.log == []


@pytest.mark.parametrize(("hops", "ok"), [(MAX_REDIRECTS, True), (MAX_REDIRECTS + 1, False)])
def test_redirect_chain_is_capped(registry, hops, ok):
    path = _blob_path(BLOB_DESC.digest)
    for hop in range(hops):
        registry.static(
            "GET", path if hop == 0 else f"/hop/{hop}", 302, {"Location": f"/hop/{hop + 1}"}
        )
    registry.static("GET", f"/hop/{hops}", body=BLOB)
    client = registry.client()

    if ok:
        assert client.get_blob(BLOB_DESC) == BLOB
    else:
        _raises(OciOutcome.NETWORK, lambda: client.get_blob(BLOB_DESC))
    assert client.requests_made == MAX_REDIRECTS + 1


# -- HTTP mapping -----------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "outcome"),
    [(404, OciOutcome.NOT_FOUND), (500, OciOutcome.NETWORK), (503, OciOutcome.NETWORK)],
)
def test_status_codes_map_to_outcomes(registry, status, outcome):
    registry.static("GET", _manifest_path(MANIFEST_DIGEST), status)

    _raises(outcome, lambda: registry.client().get_manifest(MANIFEST_DIGEST))


def test_throttle_honors_retry_after_then_succeeds(registry):
    replies = iter([(429, {"Retry-After": "3"}, b""), (200, {}, MANIFEST)])
    registry.routes[("GET", _manifest_path(MANIFEST_DIGEST))] = lambda _h, _q: next(replies)
    client = registry.client()
    slept: list[float] = []
    client._sleep = slept.append

    assert client.get_manifest(MANIFEST_DIGEST) == MANIFEST
    assert slept == [3.0]


def test_throttle_gives_up_after_two_retries(registry):
    registry.static("GET", _manifest_path(MANIFEST_DIGEST), 429)
    client = registry.client()
    slept: list[float] = []
    client._sleep = slept.append

    _raises(OciOutcome.THROTTLED, lambda: client.get_manifest(MANIFEST_DIGEST))
    assert (slept, client.requests_made) == ([1.0, 1.0], 3)


def test_connection_refused_is_network():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    client = OciClient(RegistryEndpoint("127.0.0.1", port, "http"), REPO)

    _raises(OciOutcome.NETWORK, lambda: client.get_manifest(MANIFEST_DIGEST))


def test_tls_failure_is_tls(registry):
    client = OciClient(RegistryEndpoint("127.0.0.1", registry.port), REPO)

    _raises(OciOutcome.TLS, lambda: client.get_manifest(MANIFEST_DIGEST))


def test_offline_never_connects(registry):
    client = registry.client(offline=True)

    error = _raises(OciOutcome.NETWORK, lambda: client.get_manifest(MANIFEST_DIGEST))
    assert error.detail.startswith("offline")
    assert (client.requests_made, registry.log) == (0, [])


def test_plain_http_endpoint_must_be_loopback():
    _raises(OciOutcome.INSECURE_TRANSPORT, lambda: RegistryEndpoint("ghcr.io", None, "http"))


# -- referrers and legacy signatures ----------------------------------------


def _index(*artifact_types: str) -> bytes:
    manifests = [
        {
            "mediaType": "application/vnd.oci.image.manifest.v1+json",
            "digest": _digest(kind.encode()),
            "size": 10,
            "artifactType": kind,
            "annotations": {"k": "v"},
        }
        for kind in artifact_types
    ]
    return json.dumps(
        {"schemaVersion": 2, "mediaType": INDEX_TYPE, "manifests": manifests}
    ).encode()


def test_referrers_are_filtered_by_artifact_type(registry):
    registry.static("GET", f"/v2/{REPO}/referrers/{MANIFEST_DIGEST}", body=_index("sig", "sbom"))

    found = registry.client().list_referrers(MANIFEST_DIGEST, artifact_type="sig")

    assert found == [Descriptor(found[0].media_type, _digest(b"sig"), 10, "sig", {"k": "v"})]
    assert parse_qs(urlparse(registry.log[0][1]).query) == {"artifactType": ["sig"]}


def test_referrers_follow_link_pagination(registry):
    path = f"/v2/{REPO}/referrers/{MANIFEST_DIGEST}"
    registry.static("GET", path, headers={"Link": '</page2>; rel="next"'}, body=_index("a"))
    registry.static("GET", "/page2", body=_index("b"))

    found = registry.client().list_referrers(MANIFEST_DIGEST)

    assert [d.artifact_type for d in found] == ["a", "b"]


def test_referrers_api_404_falls_back_to_the_digest_tag(registry):
    registry.static("GET", _manifest_path("sha256-" + MANIFEST_DIGEST[7:]), body=_index("sig"))

    found = registry.client().list_referrers(MANIFEST_DIGEST)

    assert [d.artifact_type for d in found] == ["sig"]


def test_no_referrers_anywhere_is_empty(registry):
    assert registry.client().list_referrers(MANIFEST_DIGEST) == []


def test_too_many_referrers_is_a_limit(registry):
    registry.static("GET", f"/v2/{REPO}/referrers/{MANIFEST_DIGEST}", body=_index("a", "b"))
    client = registry.client(limits=FetchLimits(max_referrers=1))

    _raises(OciOutcome.LIMIT_EXCEEDED, lambda: client.list_referrers(MANIFEST_DIGEST))


def test_legacy_cosign_signature_tag(registry):
    tag = "sha256-" + MANIFEST_DIGEST[7:] + ".sig"
    client = registry.client()

    assert client.get_legacy_cosign_signature_manifest(MANIFEST_DIGEST) is None
    registry.static("GET", _manifest_path(tag), body=MANIFEST)
    assert client.get_legacy_cosign_signature_manifest(MANIFEST_DIGEST) == MANIFEST


# -- docker config credentials ----------------------------------------------


def _config(tmp_path: Path, data: dict) -> Path:
    path = tmp_path / "config.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_docker_config_auths_entry_is_decoded(tmp_path):
    encoded = base64.b64encode(f"robot:{SECRET}".encode()).decode()
    path = _config(tmp_path, {"auths": {"https://index.docker.io/v1/": {"auth": encoded}}})

    assert DockerConfigCredentials(path).get("docker.io") == ("robot", SECRET)
    assert DockerConfigCredentials(path).get("ghcr.io") is None


def test_cred_helper_runs_with_registry_on_stdin_and_scrubbed_env(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_APM_PAT", "apm-token")
    calls: list[tuple[list[str], dict]] = []

    def runner(argv, **kwargs):
        calls.append((argv, kwargs))
        answer = {"ServerURL": kwargs["input"], "Username": "AWS", "Secret": SECRET}
        return subprocess.CompletedProcess(argv, 0, json.dumps(answer), "")

    path = _config(tmp_path, {"credHelpers": {"123.dkr.ecr.us-east-1.amazonaws.com": "ecr-login"}})
    provider = DockerConfigCredentials(path, runner=runner, locate=lambda name: f"/bin/{name}")

    assert provider.get("123.dkr.ecr.us-east-1.amazonaws.com") == ("AWS", SECRET)
    argv, kwargs = calls[0]
    assert argv == ["/bin/docker-credential-ecr-login", "get"]
    assert (kwargs["input"], kwargs["timeout"]) == ("123.dkr.ecr.us-east-1.amazonaws.com", 10)
    assert "GITHUB_APM_PAT" not in kwargs["env"]


def test_creds_store_miss_falls_back_to_auths(tmp_path):
    encoded = base64.b64encode(f"robot:{SECRET}".encode()).decode()
    path = _config(tmp_path, {"credsStore": "desktop", "auths": {"ghcr.io": {"auth": encoded}}})

    def runner(argv, **_kwargs):
        return subprocess.CompletedProcess(argv, 1, "", "credentials not found")

    provider = DockerConfigCredentials(path, runner=runner, locate=lambda name: f"/bin/{name}")
    assert provider.get("ghcr.io") == ("robot", SECRET)


def test_one_install_reads_and_spawns_at_most_once_per_registry(tmp_path):
    """SEC-3: the shared provider memoizes answers and refusals per registry."""
    spawns: list[str] = []

    def runner(argv, **kwargs):
        spawns.append(kwargs["input"])
        if kwargs["input"] == "bad.example":
            return subprocess.CompletedProcess(argv, 0, "not json", "")
        return subprocess.CompletedProcess(
            argv, 0, json.dumps({"Username": "u", "Secret": SECRET}), ""
        )

    path = _config(tmp_path, {"credsStore": "desktop"})
    provider = MemoizedCredentials(
        DockerConfigCredentials(path, runner=runner, locate=lambda name: f"/bin/{name}")
    )

    assert provider.get("ghcr.io") == provider.get("ghcr.io") == ("u", SECRET)
    for _ in range(2):
        with pytest.raises(OciError):
            provider.get("bad.example")
    assert spawns == ["ghcr.io", "bad.example"]


def test_oversized_helper_output_is_refused(tmp_path):
    def runner(argv, **_kwargs):
        return subprocess.CompletedProcess(argv, 0, " " * (1024 * 1024 + 1), "")

    path = _config(tmp_path, {"credsStore": "chatty"})
    provider = DockerConfigCredentials(path, runner=runner, locate=lambda name: f"/bin/{name}")

    with pytest.raises(OciError) as err:
        provider.get("ghcr.io")
    assert "too much output" in err.value.detail


def test_helper_timeout_or_absence_is_auth_required(tmp_path):
    path = _config(tmp_path, {"credsStore": "slow"})

    def runner(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    slow = DockerConfigCredentials(path, runner=runner, locate=lambda name: f"/bin/{name}")
    missing = DockerConfigCredentials(path, locate=lambda _name: None)

    _raises(OciOutcome.AUTH_REQUIRED, lambda: slow.get("ghcr.io"))
    _raises(OciOutcome.AUTH_REQUIRED, lambda: missing.get("ghcr.io"))
