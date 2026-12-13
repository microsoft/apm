"""A repository path enters a printed remedy command only when it stays literal."""

from __future__ import annotations

import pytest

from apm_cli.policy._remote import command_path_argument

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-policy-remote-origin-reader")]

_UNUSUAL_NAMES = (
    "C:/w/$(New-Item pwned)",
    "C:/w/$HOME",
    "C:/w/$env:TEMP",
    "C:/w/a`whoami`",
    "C:/w/%USERNAME%",
    "C:/w/a&calc",
    'C:/w/a"b',
    "C:/w/a'b",
    "C:/w/a!b",
    "C:/w/a|b",
    "C:/w/a^b",
    "C:/w/a;b",
    "C:/w/a<b>",
    "C:/w/r\u00e9p",
    "C:/w/a\tb",
)


@pytest.mark.parametrize("path", _UNUSUAL_NAMES)
def test_windows_prints_no_command_for_an_unusual_path(path: str) -> None:
    assert command_path_argument(path, windows=True) is None


@pytest.mark.parametrize(
    "path",
    ["C:/Users/a b/repo", "C:\\Users\\a b\\repo", "D:/a/_temp/x-1.2/repo"],
)
def test_windows_double_quotes_a_plain_path(path: str) -> None:
    assert command_path_argument(path, windows=True) == f'"{path}"'


@pytest.mark.parametrize(
    ("path", "quoted"),
    [
        ("/tmp/r with space", "'/tmp/r with space'"),
        ("/tmp/repo", "/tmp/repo"),
        ("/tmp/a'b", "'/tmp/a'\"'\"'b'"),
        ("/tmp/r\u00e9p", None),
    ],
)
def test_posix_shell_quotes_a_printable_path(path: str, quoted: str | None) -> None:
    assert command_path_argument(path, windows=False) == quoted
