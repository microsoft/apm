"""A local proxy that holds one host silent and tunnels every other host onward (#7222).

A child routed through it (``HTTPS_PROXY`` and friends) reaches every host
through *upstream* (the lifecycle world's recording proxy), except *silent_host*:
a CONNECT to that host is accepted, counted and never answered, as a black-holed
route does. :attr:`silent_connections` counts the attempts on the silent host.
"""

from __future__ import annotations

import contextlib
import socket
import threading
from collections.abc import Mapping
from urllib.parse import urlsplit

_PROXY_VARIABLES = (
    "HTTPS_PROXY",
    "https_proxy",
    "HTTP_PROXY",
    "http_proxy",
    "ALL_PROXY",
    "all_proxy",
)


class HostSplitProxy:
    def __init__(self, upstream: str, silent_host: str) -> None:
        parts = urlsplit(upstream)
        self._upstream = (parts.hostname or "127.0.0.1", parts.port or 80)
        self.silent_host = silent_host.lower()
        self._server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._server.bind(("127.0.0.1", 0))
        self._server.listen(64)
        self._server.settimeout(0.1)
        self.port = self._server.getsockname()[1]
        self._lock = threading.Lock()
        self._held: list[socket.socket] = []
        self._silent = 0
        self._stopped = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def silent_connections(self) -> int:
        with self._lock:
            return self._silent

    def _serve(self) -> None:
        while not self._stopped.is_set():
            try:
                conn, _ = self._server.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn: socket.socket) -> None:
        head = b""
        try:
            while b"\r\n\r\n" not in head and len(head) < 65536:
                chunk = conn.recv(4096)
                if not chunk:
                    conn.close()
                    return
                head += chunk
        except OSError:
            conn.close()
            return
        target = head.split(b"\r\n", 1)[0].split(b" ")
        host = target[1].decode("latin-1").rsplit(":", 1)[0].lower() if len(target) > 1 else ""
        if host == self.silent_host:
            with self._lock:
                self._silent += 1
                self._held.append(conn)
            return
        try:
            upstream = socket.create_connection(self._upstream, timeout=10)
            upstream.settimeout(None)
            upstream.sendall(head)
        except OSError:
            conn.close()
            return
        for source, sink in ((conn, upstream), (upstream, conn)):
            threading.Thread(target=_pipe, args=(source, sink), daemon=True).start()

    def child_environment(self, environment: Mapping[str, str]) -> dict[str, str]:
        """*environment* with every proxy variable pointing here and no proxy bypass."""
        child = dict(environment)
        for name in _PROXY_VARIABLES:
            child[name] = self.url
        child.pop("NO_PROXY", None)
        child.pop("no_proxy", None)
        ports = [p for p in child.get("APM_TEST_LOOPBACK_PORTS", "").split(",") if p]
        child["APM_TEST_LOOPBACK_PORTS"] = ",".join([*ports, str(self.port)])
        return child

    def close(self) -> None:
        self._stopped.set()
        self._thread.join(timeout=5)
        self._server.close()
        with self._lock:
            for conn in self._held:
                conn.close()
            self._held.clear()


def _pipe(source: socket.socket, sink: socket.socket) -> None:
    try:
        while data := source.recv(65536):
            sink.sendall(data)
    except OSError:
        pass
    finally:
        for end in (source, sink):
            with contextlib.suppress(OSError):
                end.shutdown(socket.SHUT_RDWR)
