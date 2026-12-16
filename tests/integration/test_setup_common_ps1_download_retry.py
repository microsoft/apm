"""Save-File in scripts/runtime/setup-common.ps1 retries only transient failures."""

from __future__ import annotations

import http.server
import shutil
import socket
import subprocess
import threading
from contextlib import contextmanager
from pathlib import Path

import pytest

pytestmark = [
    pytest.mark.component,
    pytest.mark.windows_compat,
    pytest.mark.promise("P-OWN-runtime-descriptors"),
]

_COMMON = Path(__file__).resolve().parents[2] / "scripts" / "runtime" / "setup-common.ps1"

_HARNESS = r"""
. '{common}'
function Start-Sleep {{ param([int]$Seconds) }}
$global:calls = 0
$global:sawPartial = $false
function global:Invoke-WebRequest {{
    param($Uri, $OutFile, [switch]$UseBasicParsing, $Headers)
    $global:calls++
    if (Test-Path -LiteralPath $OutFile) {{ $global:sawPartial = $true }}
    {fail}
    Set-Content -Path $OutFile -Value 'ok'
}}
$threw = $false
try {{ Save-File -Url 'https://example.invalid/codex.tar.gz' -Output '{out}' -Description 'Codex binary archive' 6>$null }} catch {{ $threw = $true }}
Write-Output "$global:calls $threw $global:sawPartial $(Test-Path -LiteralPath '{out}')"
"""

_RESET = "throw [System.Net.Http.HttpRequestException]::new('Connection reset by peer')"
_PARTIAL = f"Set-Content -Path $OutFile -Value 'partial'; {_RESET}"


def _http_error(code: int) -> str:
    return (
        "throw (New-Object Microsoft.PowerShell.Commands.HttpResponseException "
        f"('HTTP {code}', (New-Object System.Net.Http.HttpResponseMessage "
        f"([System.Net.HttpStatusCode]{code}))))"
    )


@pytest.mark.parametrize(
    ("fail", "expected"),
    [
        (f"if ($global:calls -lt 2) {{ {_RESET} }}", "2 False False True"),
        (_RESET, "3 True False False"),
        (f"if ($global:calls -lt 3) {{ {_http_error(503)} }}", "3 False False True"),
        (_http_error(404), "1 True False False"),
        (f"if ($global:calls -lt 2) {{ {_PARTIAL} }}", "2 False False True"),
        (_PARTIAL, "3 True False False"),
    ],
    ids=[
        "reset-then-ok",
        "reset-exhausts-3",
        "503-then-ok",
        "404-no-retry",
        "partial-removed-before-retry",
        "partial-removed-on-exhaustion",
    ],
)
def test_save_file_retries_only_transient_download_failures(tmp_path, fail, expected):
    """A reset or 5xx is retried up to 3 attempts, a 404 fails at once, and no
    partial download survives into the next attempt or after exhaustion."""
    host = shutil.which("pwsh")
    if host is None:
        pytest.skip("pwsh not available")
    script = _HARNESS.format(common=_COMMON, fail=fail, out=tmp_path / "out.bin")
    result = subprocess.run(
        [host, "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().splitlines()[-1] == expected


_SERVER_HARNESS = r"""
. '{common}'
function Start-Sleep {{ param([int]$Seconds) }}
$threw = $false
try {{ Save-File -Url '{url}' -Output '{out}' -Description 'Codex binary archive' }} catch {{ $threw = $true }}
Write-Output "RESULT $threw"
"""


@contextmanager
def _stub_server(statuses: list[str]):
    """A local HTTP server answering each GET with the next status; ``trunc`` sends a
    200 whose body ends early, so the client keeps a partial download."""
    requests: list[str] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args: object) -> None:
            pass

        def do_GET(self) -> None:
            status = statuses[min(len(requests), len(statuses) - 1)]
            requests.append(self.path)
            if status == "trunc":
                self.send_response(200)
                self.send_header("Content-Length", "1000")
                self.end_headers()
                self.wfile.write(b"partial")
                self.wfile.flush()
                self.connection.shutdown(socket.SHUT_RDWR)
                return
            body = b"ok" if status == "200" else b"error"
            self.send_response(int(status))
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/codex.tar.gz", requests
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize(
    ("statuses", "attempts", "succeeds", "error"),
    [
        (["503", "503", "200"], 3, True, None),
        (["trunc", "200"], 2, True, None),
        (["404"], 1, False, "[ERROR] Download of Codex binary archive failed (not retried): "),
        (["503"], 3, False, "[ERROR] Download of Codex binary archive failed after 3 attempts: "),
    ],
    ids=["503-503-200", "partial-then-200", "404-fails-at-once", "5xx-exhausts-3"],
)
def test_save_file_against_a_stub_server_matches_curl_retry(
    tmp_path, statuses, attempts, succeeds, error
):
    """#6540: Windows runtime setup survives a transient download failure, at parity
    with setup-common.sh's ``curl --retry``; a 404 fails at once, and an exhausted
    retry names the download in one error line. No partial file survives."""
    host = shutil.which("pwsh")
    if host is None:
        pytest.skip("pwsh not available")
    out = tmp_path / "out.bin"
    with _stub_server(statuses) as (url, requests):
        script = _SERVER_HARNESS.format(common=_COMMON, url=url, out=out)
        result = subprocess.run(
            [host, "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    lines = result.stdout.splitlines()
    assert result.returncode == 0, result.stderr
    assert len(requests) == attempts, lines
    assert lines[-1] == f"RESULT {not succeeds}", lines
    retries = [line for line in lines if "Retrying..." in line]
    assert len(retries) == (attempts - 1 if succeeds or attempts > 1 else 0), lines
    assert not any(".. Retrying" in line for line in retries), lines
    errors = [line for line in lines if line.startswith("[ERROR]")]
    if succeeds:
        assert out.read_text(encoding="utf-8").strip() == "ok"
        assert errors == [], lines
    else:
        assert not out.exists()
        assert len(errors) == 1 and errors[0].startswith(error), lines
