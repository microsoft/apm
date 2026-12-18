"""I7: 'apm audit' exits 2 on warning-only findings and says so (#6462).

reference/cli/audit.md documents exit 2 for warning-only findings; the summary
line ``[!] N warning(s) in N file(s)`` names why. I7 accepts exactly that line,
for exactly that command and exit code. These negative controls keep it narrow.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from tests.lifecycle import oracles

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I7")]

_TABLE = "| WARNING    | AGENTS.md | 4:9      | U+200B     | Zero-width space |\n"
_SUMMARY = "[!] 1 warning(s) in 1 file(s) -- hidden characters detected\n"
_HINT = "[i]   Review the file contents, then run 'apm audit --strip' to remove them.\n"


def _announced(name: str, returncode: int, stdout: str) -> bool:
    op = SimpleNamespace(name=name, command="")
    result = SimpleNamespace(returncode=returncode, stdout=stdout, stderr="")
    return oracles._announced(op, result)


def test_an_audit_warning_exit_with_its_summary_line_is_announced() -> None:
    assert _announced("audit", 2, _TABLE + _SUMMARY + _HINT)


def test_an_audit_warning_exit_without_its_summary_line_is_silent() -> None:
    assert not _announced("audit", 2, _TABLE + _HINT)


@pytest.mark.parametrize(("name", "returncode"), [("compile", 2), ("install", 1), ("audit", 1)])
def test_the_summary_line_announces_nothing_for_another_command_or_exit(
    name: str, returncode: int
) -> None:
    assert not _announced(name, returncode, _TABLE + _SUMMARY + _HINT)
