"""Save-File in scripts/runtime/setup-common.ps1 retries only transient failures."""

from __future__ import annotations

import shutil
import subprocess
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
