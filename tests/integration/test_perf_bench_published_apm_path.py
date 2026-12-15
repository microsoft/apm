"""The perf bench's published-artifact install step (#6279) under bash."""

from __future__ import annotations

import http.server
import importlib.util
import os
import shutil
import ssl
import subprocess
import sys
import threading
from pathlib import Path
from urllib.parse import urlsplit

import pytest

pytestmark = [pytest.mark.component, pytest.mark.promise("P-PERF-count-budgets")]

_ROOT = Path(__file__).resolve().parents[2]
_WORKFLOW = _ROOT / ".github" / "workflows" / "perf-bench.yml"
_SPEC = importlib.util.spec_from_file_location(
    "fetch_release_apm_redirects", _ROOT / "scripts" / "perf" / "fetch_release_apm.py"
)
fetch_release_apm = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = fetch_release_apm
_SPEC.loader.exec_module(fetch_release_apm)


@pytest.mark.skipif(shutil.which("bash") is None, reason="the bench job runs under bash")
def test_the_published_apm_path_drops_a_windows_carriage_return() -> None:
    fetch = next(
        line.strip()
        for line in _WORKFLOW.read_text(encoding="utf-8").splitlines()
        if "fetch_release_apm.py" in line and line.strip().startswith("apm=")
    )
    # The helper's print() ends each line with CRLF on Windows.
    script = (
        "python() { printf '[+] verified\\r\\nC:/w/base/apm.exe\\r\\n'; }\n"
        f"{fetch}\n"
        'printf %s "$apm"\n'
    )

    result = subprocess.run(
        ["bash", "-c", script],
        env={**os.environ, "INSTALL": "binary", "ref": "v0.40.3"},
        capture_output=True,
        check=True,
    )

    assert result.stdout == b"C:/w/base/apm.exe"


class _Redirect(http.server.BaseHTTPRequestHandler):
    seen: list[str]
    routes: dict[str, str]

    def do_GET(self) -> None:
        self.seen.append(self.path)
        target = self.routes.get(self.path)
        self.send_response(302 if target else 200)
        if target:
            self.send_header("Location", target)
        self.send_header("Content-Length", "0" if target else "8")
        self.end_headers()
        if not target:
            self.wfile.write(b"artifact")

    def log_message(self, *_args) -> None:
        return None


class _Server(http.server.ThreadingHTTPServer):
    tls: ssl.SSLContext | None = None

    def get_request(self):
        sock, address = super().get_request()
        return (self.tls.wrap_socket(sock, server_side=True) if self.tls else sock), address


def _serve(handler: type, tls: ssl.SSLContext | None = None) -> _Server:
    server = _Server(("127.0.0.1", 0), handler)
    server.tls = tls
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.mark.skipif(shutil.which("openssl") is None, reason="needs openssl for a local cert")
def test_a_redirect_through_cleartext_http_is_refused_before_it_is_followed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cert, key = tmp_path / "cert.pem", tmp_path / "key.pem"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
         "-keyout", str(key), "-out", str(cert), "-subj", "/CN=127.0.0.1",
         "-addext", "subjectAltName=IP:127.0.0.1"],
        capture_output=True, check=True,
    )  # fmt: skip
    monkeypatch.setenv("SSL_CERT_FILE", str(cert))
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert, key)
    secure_seen: list[str] = []
    clear_seen: list[str] = []
    secure_cls = type("Secure", (_Redirect,), {"seen": secure_seen, "routes": {}})
    clear_cls = type("Clear", (_Redirect,), {"seen": clear_seen, "routes": {}})
    secure, clear = _serve(secure_cls, tls), _serve(clear_cls)
    https_base = f"https://127.0.0.1:{secure.server_address[1]}"
    http_base = f"http://127.0.0.1:{clear.server_address[1]}"
    secure_cls.routes["/start"] = f"{http_base}/hop"
    clear_cls.routes["/hop"] = f"{https_base}/final"
    try:
        with pytest.raises(fetch_release_apm.ArtifactError) as raised:
            fetch_release_apm.fetch_url(f"{https_base}/start")
    finally:
        secure.shutdown()
        clear.shutdown()

    refused = urlsplit(str(raised.value).rsplit(" ", 1)[-1])
    assert (refused.scheme, refused.hostname, refused.port, refused.path) == (
        "http",
        "127.0.0.1",
        clear.server_address[1],
        "/hop",
    )
    assert (secure_seen, clear_seen) == (["/start"], [])
