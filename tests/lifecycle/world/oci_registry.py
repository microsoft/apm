"""In-process OCI distribution registry for the OCI source cells (#6989).

A stdlib HTTP server on 127.0.0.1 that speaks the read side of the OCI
distribution spec v1.1, so the lifecycle cells need no docker, no zot and no
network. It is seeded from the committed fixtures
(``tests/fixtures/oci/ngc-openfold3-nim``: the unmodified NGC skill artifact)
and records every request it answers (method, path, headers), which is the
egress oracle of the cells: "blocked before any config or layer request" and
"the token never left its origin" are read from :attr:`OciRegistry.requests`.

Routes (``<repo>`` may hold slashes):

- ``GET|HEAD /v2/`` -- the API ping;
- ``GET|HEAD /v2/<repo>/manifests/<tag|digest>`` -- ``Docker-Content-Digest``
  and the manifest media type, by tag or digest;
- ``GET /v2/<repo>/blobs/<digest>`` -- the blob, or a 307 to a second loopback
  port (:class:`BlobHost`) or to any URL (:meth:`OciRegistry.redirect_blobs`);
- ``GET /v2/<repo>/referrers/<digest>`` -- an image index of the manifests
  whose ``subject`` is the digest (OCI 1.1). With ``referrers_api=False`` the
  route answers 404 and the referrers live under the fallback tag
  ``sha256-<hex>`` instead, as distribution 3.x serves them;
- ``GET /v2/<repo>/tags/list``;
- ``GET /token`` -- the bearer token realm (:meth:`OciRegistry.require_bearer`);
- ``GET /apm/status/v1/<digest>`` -- APM's provisional signed status envelope
  (``src/apm_cli/deps/oci/status.py``), :meth:`OciRegistry.serve_status`.

Content helpers model what operators do to registries: :meth:`OciRegistry.copy`
is ``oras cp`` with or without ``-r`` (a promotion or a mirror),
:meth:`OciRegistry.tamper` flips one byte of a stored blob or manifest,
:meth:`OciRegistry.move_tag` re-points a tag and :meth:`OciRegistry.drop_referrers`
strips the signatures. :class:`Signer` makes cosign simple-signing referrers
(the envelope ``verify_manifest_evidence`` accepts; the verifier itself is pinned
to the real cosign and notation CLIs by ``tests/fixtures/oci/trust/cli``) and
signs status records. Nothing here knows the APM CLI.
"""

from __future__ import annotations

import base64
import contextlib
import copy
import hashlib
import json
import re
import threading
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from apm_cli.deps.oci.trust_manifest import (
    COSIGN_SIG_ANNOTATION,
    COSIGN_SIG_ARTIFACT,
    SIMPLESIGNING,
)

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "oci"
NGC_FIXTURE = FIXTURES / "ngc-openfold3-nim"
NGC_DIGEST = "sha256:00a7cce11baaea7b0153285d570aac4462117cda21b35a073b1a6901ab6f6a81"
NGC_REPOSITORY = "nvidia/skills/openfold3-nim"
NGC_TAG = "0.1.0"
NGC_SKILL = "openfold3-nim"
# OCI image layouts signed by the real cosign and notation CLIs over NGC_DIGEST.
CLI_SIGNED = FIXTURES / "trust" / "cli"

MANIFEST_V1 = "application/vnd.oci.image.manifest.v1+json"
INDEX_V1 = "application/vnd.oci.image.index.v1+json"
EMPTY_JSON = "application/vnd.oci.empty.v1+json"
STATUS_PATH = "/apm/status/v1/"
TOKEN_PATH = "/token"

_V2 = re.compile(r"^/v2/(?P<repo>.+)/(?P<kind>manifests|blobs|referrers)/(?P<ref>[^/]+)$")
_TAGS = re.compile(r"^/v2/(?P<repo>.+)/tags/list$")
_EMPTY = b"{}"


def sha256_digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _canonical(document: Mapping) -> bytes:
    return json.dumps(document, separators=(",", ":"), sort_keys=True).encode("utf-8")


@dataclass(frozen=True)
class Artifact:
    """One manifest and the blobs it names (config and layers), by digest."""

    manifest: bytes
    blobs: Mapping[str, bytes]

    @property
    def digest(self) -> str:
        return sha256_digest(self.manifest)

    @property
    def document(self) -> dict:
        return json.loads(self.manifest)

    @property
    def media_type(self) -> str:
        return self.document.get("mediaType", MANIFEST_V1)

    @property
    def config_digest(self) -> str:
        return self.document["config"]["digest"]

    @property
    def layer_digests(self) -> tuple[str, ...]:
        return tuple(layer["digest"] for layer in self.document.get("layers") or ())

    @property
    def content_digests(self) -> frozenset[str]:
        """Config and layers: what a refused artifact must never download."""
        return frozenset({self.config_digest, *self.layer_digests})

    @property
    def subject(self) -> str | None:
        return (self.document.get("subject") or {}).get("digest")

    @classmethod
    def ngc(cls) -> Artifact:
        """The unmodified NGC openfold3-nim skill (manifest, config, payload layer)."""
        manifest = (NGC_FIXTURE / "manifest.json").read_bytes()
        assert sha256_digest(manifest) == NGC_DIGEST, "NGC fixture manifest bytes changed"
        blobs = {}
        for name in ("config.json", "payload.tar.gz"):
            data = (NGC_FIXTURE / name).read_bytes()
            blobs[sha256_digest(data)] = data
        artifact = cls(manifest, blobs)
        assert artifact.content_digests == frozenset(blobs), "NGC fixture blobs drifted"
        return artifact

    def payload_files(self) -> dict[str, bytes]:
        """Payload-relative files of the layer, as APS ``payload.root`` strips them."""
        import io
        import tarfile

        root = json.loads(self.blobs[self.config_digest])["payload"]["root"].rstrip("/") + "/"
        files = {}
        with tarfile.open(fileobj=io.BytesIO(self.blobs[self.layer_digests[0]])) as tar:
            for member in tar.getmembers():
                if member.isfile() and member.name.startswith(root):
                    files[member.name[len(root) :]] = tar.extractfile(member).read()
        return files

    def with_config(self, mutate: Callable[[dict], None]) -> Artifact:
        """A new artifact (new manifest digest) whose config *mutate* edited."""
        config = json.loads(self.blobs[self.config_digest])
        mutate(config)
        config_bytes = json.dumps(config, indent=2).encode("utf-8")
        manifest = copy.deepcopy(self.document)
        manifest["config"]["digest"] = sha256_digest(config_bytes)
        manifest["config"]["size"] = len(config_bytes)
        blobs = {d: b for d, b in self.blobs.items() if d != self.config_digest}
        blobs[manifest["config"]["digest"]] = config_bytes
        return Artifact(_canonical(manifest), blobs)


class Signer:
    """An ECDSA P-256 key that signs manifests (cosign) and status records.

    The key is made fresh per instance; only its public PEM and fingerprint
    (``sha256:`` of the DER SubjectPublicKeyInfo, as ``TrustRule.keys`` pins
    it) leave the test.
    """

    def __init__(self, name: str = "publisher") -> None:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec

        self.name = name
        self._key = ec.generate_private_key(ec.SECP256R1())
        public = self._key.public_key()
        self.public_pem = public.public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        der = public.public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        self.fingerprint = sha256_digest(der)

    def sign(self, data: bytes) -> bytes:
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import ec

        return self._key.sign(data, ec.ECDSA(hashes.SHA256()))

    def verify(self, data: bytes, signature: bytes) -> bool:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import ec

        try:
            self._key.public_key().verify(signature, data, ec.ECDSA(hashes.SHA256()))
        except InvalidSignature:
            return False
        return True

    def write_public_key(self, directory: Path) -> Path:
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{self.name}.pub"
        path.write_bytes(self.public_pem)
        return path

    def cosign_referrer(
        self, subject: Artifact, docker_reference: str, *, forged: bool = False
    ) -> Artifact:
        """A cosign simple-signing signature over *subject*, as an OCI 1.1 referrer.

        *forged* signs other bytes: well-formed, but it verifies under no key.
        """
        payload = _canonical(
            {
                "critical": {
                    "identity": {"docker-reference": docker_reference},
                    "image": {"docker-manifest-digest": subject.digest},
                    "type": "cosign container image signature",
                },
                "optional": None,
            }
        )
        signed = payload + b" " if forged else payload
        signature = base64.b64encode(self.sign(signed)).decode("ascii")
        manifest = {
            "schemaVersion": 2,
            "mediaType": MANIFEST_V1,
            "artifactType": COSIGN_SIG_ARTIFACT,
            "config": {"mediaType": EMPTY_JSON, "digest": sha256_digest(_EMPTY), "size": 2},
            "layers": [
                {
                    "mediaType": SIMPLESIGNING,
                    "digest": sha256_digest(payload),
                    "size": len(payload),
                    "annotations": {COSIGN_SIG_ANNOTATION: signature},
                }
            ],
            "subject": {
                "mediaType": subject.media_type,
                "digest": subject.digest,
                "size": len(subject.manifest),
            },
        }
        return Artifact(
            _canonical(manifest), {sha256_digest(_EMPTY): _EMPTY, sha256_digest(payload): payload}
        )

    def status_entry(
        self,
        subject: str,
        status: str,
        sequence: int,
        *,
        authority: str | None = None,
        claimed: str | None = None,
        issued_at: datetime | None = None,
        max_age: int = 86400,
    ) -> dict[str, str]:
        """One envelope entry in APM's provisional status test format (status.py).

        *authority* goes in the signed payload (default: this signer's name);
        *claimed* is the envelope's unsigned authority label (default: the same).
        """
        authority = authority or self.name
        moment = issued_at or datetime.now(UTC)
        payload = _canonical(
            {
                "subject": subject,
                "status": status,
                "sequence": sequence,
                "issued_at": moment.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "max_age": max_age,
                "authority": authority,
            }
        )
        return {
            "payload": base64.b64encode(payload).decode("ascii"),
            "signature": base64.b64encode(self.sign(payload)).decode("ascii"),
            "authority": claimed or authority,
        }


def expired(hours: int = 48) -> datetime:
    """An ``issued_at`` well past a one-hour ``max_age``."""
    return datetime.now(UTC) - timedelta(hours=hours)


def status_envelope(*entries: Mapping[str, str]) -> bytes:
    return json.dumps({"records": list(entries)}).encode("utf-8")


@dataclass(frozen=True)
class Request:
    """One request a loopback server answered."""

    method: str
    path: str
    headers: Mapping[str, str]
    status: int

    @property
    def authorization(self) -> str | None:
        return self.headers.get("authorization")


@dataclass
class _Repository:
    manifests: dict[str, bytes] = field(default_factory=dict)
    tags: dict[str, str] = field(default_factory=dict)
    # subject digest -> referrer manifest digests
    referrers: dict[str, list[str]] = field(default_factory=dict)


Reply = tuple[int, dict[str, str], bytes]


class _LoopbackServer:
    """A threaded HTTP server on 127.0.0.1 that logs every request."""

    def __init__(self) -> None:
        self.requests: list[Request] = []
        self._lock = threading.RLock()
        server = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _handle(self) -> None:
                headers = {k.lower(): v for k, v in self.headers.items()}
                status, out, body = server.answer(self.command, self.path, headers)
                with server._lock:
                    server.requests.append(Request(self.command, self.path, headers, status))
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

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        self._thread.start()

    @property
    def authority(self) -> str:
        return f"127.0.0.1:{self.port}"

    @property
    def base_url(self) -> str:
        return f"http://{self.authority}"

    def answer(self, method: str, raw_path: str, headers: Mapping[str, str]) -> Reply:
        raise NotImplementedError

    def reset_log(self) -> None:
        with self._lock:
            self.requests.clear()

    def paths(self) -> list[str]:
        with self._lock:
            return [urlsplit(r.path).path for r in self.requests]

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)


class BlobHost(_LoopbackServer):
    """A second loopback origin (other port) that serves a registry's blobs after a 307."""

    def __init__(self, registry: OciRegistry) -> None:
        self._registry = registry
        super().__init__()

    def answer(self, method: str, raw_path: str, headers: Mapping[str, str]) -> Reply:
        path = urlsplit(raw_path).path
        if path.startswith("/blobs/"):
            data = self._registry.blob_bytes(unquote(path[len("/blobs/") :]))
            if data is not None:
                return 200, {"Content-Type": "application/octet-stream"}, data
        return 404, {}, b""


class OciRegistry(_LoopbackServer):
    """One OCI registry on 127.0.0.1:<port>, seeded per cell."""

    def __init__(self, name: str = "origin", *, referrers_api: bool = True) -> None:
        self.name = name
        self.referrers_api = referrers_api
        self._repositories: dict[str, _Repository] = {}
        self._blobs: dict[str, bytes] = {}
        self._tampered: dict[str, bytes] = {}
        self._blob_redirect: str | None = None
        self._bearer: tuple[str, str, str] | None = None
        self._down = False
        self._status: dict[str, bytes] = {}
        self._status_down = False
        super().__init__()

    # -- content -------------------------------------------------------------

    def _repo(self, repository: str) -> _Repository:
        return self._repositories.setdefault(repository, _Repository())

    def push(self, repository: str, artifact: Artifact, *, tag: str | None = None) -> str:
        """Store *artifact* (and index it as a referrer when it has a subject)."""
        with self._lock:
            repo = self._repo(repository)
            repo.manifests[artifact.digest] = artifact.manifest
            self._blobs.update(artifact.blobs)
            if tag is not None:
                repo.tags[tag] = artifact.digest
            if artifact.subject is not None:
                found = repo.referrers.setdefault(artifact.subject, [])
                if artifact.digest not in found:
                    found.append(artifact.digest)
        return artifact.digest

    def artifact(self, repository: str, digest: str) -> Artifact:
        with self._lock:
            manifest = self._repositories[repository].manifests[digest]
            document = json.loads(manifest)
            names = [document["config"]["digest"], *(x["digest"] for x in document["layers"])]
            return Artifact(manifest, {d: self._blobs[d] for d in names})

    def tagged(self, repository: str, tag: str) -> str | None:
        with self._lock:
            return self._repo(repository).tags.get(tag)

    def referrer_digests(self, repository: str, digest: str) -> list[str]:
        with self._lock:
            return list(self._repo(repository).referrers.get(digest, ()))

    def load_layout(self, repository: str, layout: Path, *, tag: str | None = NGC_TAG) -> str:
        """Serve an OCI image layout exported with ``oras cp -r``: its ``subject``
        manifest (at *tag*), every referrer, and a cosign ``sha256-<hex>.sig`` tag."""
        index = json.loads((layout / "index.json").read_text(encoding="utf-8"))
        subject = None

        def blob(digest: str) -> bytes:
            return (layout / "blobs" / "sha256" / digest.split(":", 1)[1]).read_bytes()

        for descriptor in index["manifests"]:
            manifest = blob(descriptor["digest"])
            document = json.loads(manifest)
            names = [document["config"]["digest"], *(x["digest"] for x in document["layers"])]
            artifact = Artifact(manifest, {d: blob(d) for d in names})
            name = (descriptor.get("annotations") or {}).get("org.opencontainers.image.ref.name")
            if name == "subject":
                subject = self.push(repository, artifact, tag=tag)
            else:
                self.push(
                    repository, artifact, tag=name if name and name.endswith(".sig") else None
                )
        assert subject is not None, f"{layout} has no subject manifest"
        return subject

    def copy(
        self,
        source: OciRegistry,
        repository: str,
        digest: str,
        *,
        tag: str | None = None,
        referrers: bool = True,
    ) -> None:
        """``oras cp [-r]``: the artifact, and its referrers only with ``-r``."""
        self.push(repository, source.artifact(repository, digest), tag=tag)
        if referrers:
            for referrer in source.referrer_digests(repository, digest):
                self.push(repository, source.artifact(repository, referrer))
            legacy = "sha256-" + digest.split(":", 1)[1] + ".sig"
            signature = source.tagged(repository, legacy)
            if signature is not None:
                self.push(repository, source.artifact(repository, signature), tag=legacy)

    def move_tag(self, repository: str, tag: str, digest: str) -> None:
        with self._lock:
            self._repo(repository).tags[tag] = digest

    def drop_referrers(self, repository: str, digest: str) -> None:
        """Forget every signature of *digest* (a copy made without ``-r``)."""
        with self._lock:
            self._repo(repository).referrers.pop(digest, None)

    def tamper(self, digest: str, *, offset: int = -1) -> None:
        """Serve *digest* (a blob or a manifest) with one byte flipped."""
        with self._lock:
            original = self._blobs.get(digest)
            if original is None:
                original = next(
                    r.manifests[digest]
                    for r in self._repositories.values()
                    if digest in r.manifests
                )
            data = bytearray(original)
            data[offset] ^= 0x01
            self._tampered[digest] = bytes(data)

    def blob_bytes(self, digest: str) -> bytes | None:
        with self._lock:
            return self._tampered.get(digest, self._blobs.get(digest))

    # -- behaviour -------------------------------------------------------------

    def redirect_blobs(self, to: str | BlobHost | None) -> None:
        """307 every blob GET to ``<to>/blobs/<digest>`` (another origin)."""
        with self._lock:
            self._blob_redirect = to.base_url if isinstance(to, BlobHost) else to

    def require_bearer(self, user: str, secret: str, token: str) -> None:
        """Answer 401 with a Bearer challenge; ``/token`` trades Basic *user*:*secret* for *token*."""
        with self._lock:
            self._bearer = (user, secret, token)

    def set_down(self, down: bool = True) -> None:
        """503 for every request (an origin outage)."""
        with self._lock:
            self._down = down

    # -- status ------------------------------------------------------------------

    @property
    def status_url_template(self) -> str:
        return f"{self.base_url}{STATUS_PATH}{{digest}}"

    def serve_status(self, digest: str, *entries: Mapping[str, str]) -> None:
        with self._lock:
            self._status[digest] = status_envelope(*entries)

    def status_body(self, digest: str) -> bytes | None:
        """The envelope the status route serves for *digest* now (None when down or absent)."""
        with self._lock:
            return None if self._status_down else self._status.get(digest)

    def clear_status(self, digest: str) -> None:
        with self._lock:
            self._status.pop(digest, None)

    def set_status_down(self, down: bool = True) -> None:
        """503 on the status route only (status source unreachable)."""
        with self._lock:
            self._status_down = down

    # -- observations -------------------------------------------------------------

    def blob_requests(self, digests: frozenset[str] | set[str]) -> list[str]:
        """Paths of blob GETs for any of *digests* (here and after a redirect)."""
        return [p for p in self.paths() if "/blobs/" in p and p.rsplit("/", 1)[-1] in digests]

    def tag_requests(self, tag: str) -> list[str]:
        return [p for p in self.paths() if p.endswith(f"/manifests/{tag}")]

    # -- HTTP --------------------------------------------------------------------

    def answer(self, method: str, raw_path: str, headers: Mapping[str, str]) -> Reply:
        parts = urlsplit(raw_path)
        path = unquote(parts.path)
        with self._lock:
            if self._down:
                return 503, {}, b""
            if path == TOKEN_PATH:
                return self._token(headers)
            if path.startswith(STATUS_PATH):
                return self._status_reply(path[len(STATUS_PATH) :])
            if not path.startswith("/v2/"):
                return 404, {}, b""
            if self._bearer is not None and headers.get("authorization") != (
                f"Bearer {self._bearer[2]}"
            ):
                return self._challenge(path)
            return self._distribution(path, parse_qs(parts.query))

    def _distribution(self, path: str, query: Mapping) -> Reply:
        if path == "/v2/":
            return 200, {"Docker-Distribution-API-Version": "registry/2.0"}, b"{}"
        tags = _TAGS.match(path)
        match = tags or _V2.match(path)
        repo = self._repositories.get(match["repo"]) if match else None
        if repo is None:
            return 404, {}, b""
        if tags:
            body = json.dumps({"name": tags["repo"], "tags": sorted(repo.tags)}).encode()
            return 200, {"Content-Type": "application/json"}, body
        kind, ref = match["kind"], match["ref"]
        if kind == "manifests":
            return self._manifest(repo, ref)
        if kind == "blobs":
            return self._blob(ref)
        return self._referrers(repo, ref, query)

    def _challenge(self, path: str) -> Reply:
        match = _V2.match(path) or _TAGS.match(path)
        scope = f',scope="repository:{match["repo"]}:pull"' if match else ""
        realm = f'Bearer realm="{self.base_url}{TOKEN_PATH}",service="apm-lifecycle"{scope}'
        return 401, {"WWW-Authenticate": realm}, b""

    def _token(self, headers: Mapping[str, str]) -> Reply:
        if self._bearer is None:
            return 404, {}, b""
        user, secret, token = self._bearer
        basic = "Basic " + base64.b64encode(f"{user}:{secret}".encode()).decode("ascii")
        if headers.get("authorization") != basic:
            return 401, {}, b""
        return 200, {"Content-Type": "application/json"}, json.dumps({"token": token}).encode()

    def _status_reply(self, digest: str) -> Reply:
        if self._status_down:
            return 503, {}, b""
        body = self._status.get(digest)
        if body is None:
            return 404, {}, b""
        return 200, {"Content-Type": "application/json"}, body

    def _manifest(self, repo: _Repository, ref: str) -> Reply:
        digest = ref if ref.startswith("sha256:") else repo.tags.get(ref)
        if digest is None and not self.referrers_api and ref.startswith("sha256-"):
            return self._fallback_index(repo, "sha256:" + ref[len("sha256-") :])
        if digest is None or digest not in repo.manifests:
            return 404, {}, b""
        body = self._tampered.get(digest, repo.manifests[digest])
        media = json.loads(repo.manifests[digest]).get("mediaType", MANIFEST_V1)
        return 200, {"Content-Type": media, "Docker-Content-Digest": digest}, body

    def _blob(self, digest: str) -> Reply:
        if digest not in self._blobs:
            return 404, {}, b""
        if self._blob_redirect is not None:
            return 307, {"Location": f"{self._blob_redirect}/blobs/{digest}"}, b""
        return 200, {"Content-Type": "application/octet-stream"}, self.blob_bytes(digest)

    def _index(self, repo: _Repository, subject: str, artifact_type: str | None) -> bytes:
        manifests = []
        for digest in repo.referrers.get(subject, ()):
            raw = repo.manifests[digest]
            document = json.loads(raw)
            kind = document.get("artifactType") or document["config"]["mediaType"]
            if artifact_type and kind != artifact_type:
                continue
            manifests.append(
                {
                    "mediaType": document.get("mediaType", MANIFEST_V1),
                    "digest": digest,
                    "size": len(raw),
                    "artifactType": kind,
                }
            )
        return _canonical({"schemaVersion": 2, "mediaType": INDEX_V1, "manifests": manifests})

    def _referrers(self, repo: _Repository, subject: str, query: Mapping) -> Reply:
        if not self.referrers_api:
            return 404, {}, b""
        artifact_type = (query.get("artifactType") or [None])[0]
        return 200, {"Content-Type": INDEX_V1}, self._index(repo, subject, artifact_type)

    def _fallback_index(self, repo: _Repository, subject: str) -> Reply:
        if not repo.referrers.get(subject):
            return 404, {}, b""
        body = self._index(repo, subject, None)
        return 200, {"Content-Type": INDEX_V1, "Docker-Content-Digest": sha256_digest(body)}, body


@contextlib.contextmanager
def running(*servers: _LoopbackServer) -> Iterator[tuple[_LoopbackServer, ...]]:
    try:
        yield servers
    finally:
        for server in servers:
            server.close()
