"""I9 / outcome.diagnostics_once: a warning prints once per command (#6368).

Before #6373 an install printed the same unset-variable warning once per
target. I9 then flagged only consecutive lines and repeated 'integrated' lines
in one package block, so that per-target repeat passed. These negative
controls keep the widened law red on the #6368 output and silent on distinct
warnings.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.lifecycle import oracles
from tests.utils.apm_lifecycle_runner import CommandResult

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I9")]

_WARNING = (
    "[!] Required environment variables have no default value and cannot be "
    "prompted in non-interactive mode: ['API_KEY']."
)


def _i9(stdout: str, stderr: str = "") -> list[str]:
    result = CommandResult(("apm", "install"), 0, stdout, stderr, Path("."))
    return [
        violation.message for violation in oracles._CHECKS["I9"](None, None, result, None, None)
    ]


def test_a_warning_repeated_per_target_is_reported_once() -> None:
    """The #6368 shape: one warning per target, other lines in between."""
    stdout = "\n".join(
        ["[*] Configuring MCP for copilot", _WARNING, "[*] Configuring MCP for codex", _WARNING]
    )

    assert _i9(stdout) == [f"repeated warning: {_WARNING!r}"]


def test_one_warning_per_condition_is_silent() -> None:
    stdout = "\n".join(
        [
            "[*] Configuring MCP for copilot",
            _WARNING,
            "[*] Configuring MCP for codex",
            "[!] Another condition",
        ]
    )

    assert _i9(stdout) == []


def test_a_warning_repeated_on_stderr_is_reported() -> None:
    stderr = "\n".join([_WARNING, "[*] Configuring MCP for codex", _WARNING])

    assert _i9("[*] Configuring MCP for copilot", stderr) == [f"repeated warning: {_WARNING!r}"]


def test_a_warning_once_on_each_stream_is_reported() -> None:
    assert _i9(_WARNING, _WARNING) == [f"repeated warning: {_WARNING!r}"]


def test_the_law_maps_to_its_ledger_property() -> None:
    assert oracles.ORACLE_LAWS["I9"].ledger_properties == ("outcome.diagnostics_once",)
