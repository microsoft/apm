"""THROWAWAY mutant cells for #6135; never merged.

Each case runs the real #6135 cell with APM_MUTANT_6135 selecting one
mutant in src. The assertions are the real cell's, so each case is
expected to FAIL (RED). The real cells in the same run stay green.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.integration.test_mcp_setting_errors_e2e import (
    _CREDENTIAL_VARS,
    _ROWS,
    _VALUE,
    _project,
    _run,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-OWN-credential-value-rendering", "P-INV-I6"),
]


def test_mutant_l9_header_name_not_escaped(tmp_path: Path, apm_binary_path: Path) -> None:
    entry, named = _ROWS["header-name-control-characters"]
    _project(tmp_path, entry)

    result = _run(apm_binary_path, tmp_path, ["install"], {"APM_MUTANT_6135": "L9"})

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert named in output, output
    assert _VALUE not in output, output
    assert "\r" not in output, output


@pytest.mark.parametrize("name", _CREDENTIAL_VARS)
def test_mutant_backstop_dropped(tmp_path: Path, apm_binary_path: Path, name: str) -> None:
    _project(tmp_path)

    result = _run(
        apm_binary_path,
        tmp_path,
        ["install", "--target", _VALUE],
        {name: _VALUE, "APM_MUTANT_6135": "BACKSTOP"},
    )

    output = result.stdout + result.stderr
    assert result.returncode == 2, output
    assert "Unknown target '[REDACTED]'" in output, output
    assert _VALUE not in output, output
