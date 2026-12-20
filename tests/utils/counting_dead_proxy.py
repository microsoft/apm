"""A local proxy that counts every connection and serves none (#7192).

A child process routed through it (``HTTPS_PROXY``, ``HTTP_PROXY`` and
``ALL_PROXY``) cannot reach any host. Each accepted connection is one network
attempt by the child, whatever host it wanted. ``mode="closed"`` closes each
connection at once, as a refusing proxy does; ``mode="silent"`` accepts and
never answers, as a black-holed route does, until :meth:`close`.
"""

from __future__ import annotations

import socket
import threading
from collections.abc import Mapping

_PROXY_VARIABLES = (
    "HTTPS_PROXY",
    "https_proxy",
    "HTTP_PROXY",
    "http_proxy",
    "ALL_PROXY",
    "all_proxy",
)


class CountingDeadProxy:
    def __init__(self, mode: str = "closed") -> None:
        if mode not in ("closed", "silent"):
            raise ValueError(f"unknown mode {mode!r}")
        self.mode = mode
        self._server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._server.bind(("127.0.0.1", 0))
        self._server.listen(64)
        # A short timeout lets the loop see the stop event; closing the socket from
        # another thread does not interrupt accept() on Linux.
        self._server.settimeout(0.1)
        self.port = self._server.getsockname()[1]
        self._held: list[socket.socket] = []
        self._count = 0
        self._lock = threading.Lock()
        self._stopped = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def connections(self) -> int:
        with self._lock:
            return self._count

    def _serve(self) -> None:
        while not self._stopped.is_set():
            try:
                conn, _ = self._server.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            with self._lock:
                self._count += 1
                if self.mode == "silent":
                    self._held.append(conn)
                    continue
            conn.close()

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
