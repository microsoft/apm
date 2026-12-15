"""A loopback smart-HTTP git server (``git http-backend``) for vendor-route controls.

Claude Code adds a git marketplace only from an ``https://...``-style URL and
clones it shallow, which the dumb HTTP transport cannot serve. This serves the
bare repositories under one folder on ``127.0.0.1`` through the CGI
``git http-backend``, so a vendor-route positive control installs from a
non-directory marketplace source without leaving the machine.
"""

from __future__ import annotations

import http.server
import shutil
import subprocess
import threading
from pathlib import Path


class _Backend(http.server.BaseHTTPRequestHandler):
    root: Path
    git: str

    def _serve(self) -> None:
        path, _, query = self.path.partition("?")
        length = int(self.headers.get("content-length") or 0)
        body = self.rfile.read(length) if length else b""
        env = {
            "GIT_PROJECT_ROOT": str(self.root),
            "GIT_HTTP_EXPORT_ALL": "1",
            "PATH_INFO": path,
            "QUERY_STRING": query,
            "REQUEST_METHOD": self.command,
            "CONTENT_TYPE": self.headers.get("content-type", ""),
            "CONTENT_LENGTH": str(len(body)),
            "REMOTE_ADDR": "127.0.0.1",
            "GIT_CONFIG_NOSYSTEM": "1",
            "HOME": str(self.root),
            "PATH": "/usr/local/bin:/usr/bin:/bin",
        }
        if self.headers.get("git-protocol"):
            env["GIT_PROTOCOL"] = self.headers["git-protocol"]
        proc = subprocess.run(  # noqa: S603 -- resolved git, fixed argv, loopback fixture
            [self.git, "http-backend"], input=body, env=env, capture_output=True, check=False
        )
        head, _, payload = proc.stdout.partition(b"\r\n\r\n")
        status, headers = 200, []
        for line in head.decode("latin-1").split("\r\n"):
            name, _, value = line.partition(":")
            if name.lower() == "status":
                status = int(value.split()[0])
            elif name:
                headers.append((name, value.strip()))
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("content-length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    do_GET = do_POST = _serve

    def log_message(self, *_args: object) -> None:
        return


class GitHttpServer:
    """Serve the bare repositories under *root* on loopback (context manager)."""

    def __init__(self, root: Path) -> None:
        git = shutil.which("git")
        if git is None:
            raise FileNotFoundError("git is required for the vendor-route git server")
        handler = type("Handler", (_Backend,), {"root": root, "git": git})
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self) -> GitHttpServer:
        self.thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.server.shutdown()
        self.server.server_close()
