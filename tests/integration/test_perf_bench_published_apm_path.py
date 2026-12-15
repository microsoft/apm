"""The perf bench's published-artifact install step (#6279) under bash."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = [pytest.mark.component, pytest.mark.promise("P-PERF-count-budgets")]

_WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "perf-bench.yml"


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
