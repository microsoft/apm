"""Connection reset for the scripted HTTPS proxy, kept inside the network worlds.

``ScriptedResponse(RESET_STATUS)`` makes the origin close the TLS connection
abortively (SO_LINGER 0) without writing a response, so the client sees a
reset. ``install`` swaps the proxy module's origin handler for a subclass that
honours it; every other status behaves exactly as before.
"""

from __future__ import annotations

import contextlib
import socket
import struct

from tests.utils import local_scripted_https_proxy as proxy_module

RESET_STATUS = -1


class _Reset(Exception):
    pass


class _ResettingOriginHandler(proxy_module._OriginHandler):
    def send_response(self, code: int, message: str | None = None) -> None:
        if code == RESET_STATUS:
            with contextlib.suppress(OSError):
                self.connection.setsockopt(
                    socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0)
                )
            self.close_connection = True
            raise _Reset
        super().send_response(code, message)

    def _answer(self) -> None:
        with contextlib.suppress(_Reset):
            super()._answer()

    do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = _answer


def install() -> None:
    if proxy_module._OriginHandler is not _ResettingOriginHandler:
        proxy_module._OriginHandler = _ResettingOriginHandler
