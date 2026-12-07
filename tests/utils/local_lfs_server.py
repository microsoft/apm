"""Loopback HTTPS dumb-Git server with a Git LFS batch API, for #5828 cells.

Serves the repositories below *root* as dumb HTTP and answers
``<repo>.git/info/lfs/objects/batch`` from an in-memory object map. Every
request is recorded with its Authorization header, so a cell can prove where
credentials went. ``mode`` makes the LFS endpoint misbehave on purpose:
``throttle`` (403 rate limit), ``redirect`` (302 to *redirect_to*) or
``missing`` (the object is unknown); ``href_base`` points download actions at
another server.
"""

from __future__ import annotations

import base64
import contextlib
import functools
import json
import ssl
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

from tests.utils.local_git_http_server import _stdlib_server_tls

_REDIRECT_PATH = "/redirected.git/info/lfs/objects/batch"


@dataclass(frozen=True)
class LfsObservation:
    """One request seen by the LFS fixture."""

    method: str
    path: str
    authorization: str | None


@dataclass
class LfsServerState:
    """Mutable fixture policy shared with request handlers."""

    objects: dict[str, bytes] = field(default_factory=dict)
    mode: str = "serve"
    href_base: str | None = None
    redirect_to: str | None = None
    private_prefixes: tuple[str, ...] = ()
    expected_authorization: str | None = None
    observations: list[LfsObservation] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    state: LfsServerState
    base_url: str


class _Handler(SimpleHTTPRequestHandler):
    server: _Server

    def log_message(self, _format: str, *_args: object) -> None:
        """Keep test output quiet."""

    def _record(self) -> None:
        observation = LfsObservation(
            self.command, urlparse(self.path).path, self.headers.get("Authorization")
        )
        with self.server.state.lock:
            self.server.state.observations.append(observation)

    def _denied(self) -> bool:
        state = self.server.state
        path = unquote(urlparse(self.path).path).lstrip("/")
        private = any(path.startswith(prefix) for prefix in state.private_prefixes)
        if not private or self.headers.get("Authorization") == state.expected_authorization:
            return False
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="fixture-lfs"')
        self.send_header("Content-Length", "0")
        self.end_headers()
        return True

    def do_GET(self) -> None:
        self._record()
        path = urlparse(self.path).path
        if path.startswith("/lfs-objects/"):
            data = self.server.state.objects.get(path.rsplit("/", 1)[-1])
            if data is None:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if self._denied():
            return
        super().do_GET()

    def do_HEAD(self) -> None:
        self._record()
        if self._denied():
            return
        super().do_HEAD()

    def do_POST(self) -> None:
        self._record()
        state = self.server.state
        length = int(self.headers.get("Content-Length") or 0)
        request = json.loads(self.rfile.read(length) or b"{}")
        if not urlparse(self.path).path.endswith("/info/lfs/objects/batch"):
            self.send_error(404)
            return
        if self._denied():
            return
        if state.mode == "throttle":
            self._json(403, {"message": "API rate limit exceeded"}, {"X-RateLimit-Remaining": "0"})
            return
        if state.mode == "redirect" and state.redirect_to:
            self.send_response(302)
            # A fixed path: the request line never reaches a response header.
            self.send_header("Location", state.redirect_to + _REDIRECT_PATH)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        base = state.href_base or self.server.base_url
        objects = []
        for item in request.get("objects", []):
            oid = item.get("oid", "")
            if state.mode == "missing" or oid not in state.objects:
                objects.append({**item, "error": {"code": 404, "message": "not found"}})
            else:
                href = f"{base}/lfs-objects/{oid}"
                objects.append({**item, "actions": {"download": {"href": href}}})
        self._json(200, {"transfer": "basic", "objects": objects})

    def _json(self, status: int, payload: dict, headers: dict[str, str] | None = None) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/vnd.git-lfs+json")
        self.send_header("Content-Length", str(len(body)))
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)


@contextlib.contextmanager
def lfs_git_server(
    root: Path,
    state: LfsServerState,
    *,
    certfile: Path,
    keyfile: Path,
    host: str = "127.0.0.1",
) -> Iterator[_Server]:
    """Serve *root* over loopback HTTPS with the LFS batch API until exit."""
    handler = functools.partial(_Handler, directory=str(root))
    server = _Server(("127.0.0.1", 0), handler)
    server.state = state
    with _stdlib_server_tls():
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(certfile=certfile, keyfile=keyfile)
        server.socket = context.wrap_socket(server.socket, server_side=True)
    server.base_url = f"https://{host}:{server.server_port}"
    thread = threading.Thread(target=server.serve_forever, name="local-lfs", daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=10)


def basic_authorization(username: str, password: str) -> str:
    """The Basic Authorization header value for one credential."""
    return "Basic " + base64.b64encode(f"{username}:{password}".encode()).decode()
