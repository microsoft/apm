"""A git child APM starts never answers a 401 with prompt text as credentials (R177).

GIT_ASKPASS=echo made git send its own prompt ("Username for ...") as Basic
credentials; an empty value is dropped on Windows, where git falls back to
``core.askPass``. The non-answering askpass sends nothing and never runs the
user's ``core.askPass``.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from apm_cli.utils.git_env import set_non_answering_prompts

_GIT = shutil.which("git")

pytestmark = [
    pytest.mark.component,
    pytest.mark.windows_compat,
    pytest.mark.promise("P-LAW-auth.credentials_isolated"),
    pytest.mark.skipif(_GIT is None, reason="git is required"),
]


def _challenging_server(seen: list[str | None]) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args: object) -> None:
            """Quiet."""

        def do_GET(self) -> None:
            seen.append(self.headers.get("Authorization"))
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="private"')
            self.send_header("Content-Length", "0")
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def test_a_401_is_never_answered_and_core_askpass_never_runs(tmp_path: Path) -> None:
    marker = tmp_path / "askpass-ran"
    script = tmp_path / ("askpass.cmd" if sys.platform == "win32" else "askpass.sh")
    if sys.platform == "win32":
        script.write_text(f'@echo off\r\ntype nul > "{marker}"\r\necho secret\r\n')
    else:
        script.write_text(f"#!/bin/sh\ntouch '{marker}'\necho secret\n")
        script.chmod(0o755)
    env = {
        **os.environ,
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_COUNT": "2",
        "GIT_CONFIG_KEY_0": "core.askPass",
        "GIT_CONFIG_VALUE_0": str(script),
        "GIT_CONFIG_KEY_1": "credential.helper",
        "GIT_CONFIG_VALUE_1": "",
    }
    set_non_answering_prompts(env)
    seen: list[str | None] = []
    server = _challenging_server(seen)
    try:
        result = subprocess.run(
            [_GIT, "ls-remote", f"http://127.0.0.1:{server.server_port}/private.git"],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
    finally:
        server.shutdown()
        server.server_close()

    assert result.returncode != 0
    assert seen, "the server was asked"
    assert [value for value in seen if value] == []
    assert not marker.exists()
