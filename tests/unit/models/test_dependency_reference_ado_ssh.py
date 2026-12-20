"""Azure DevOps SSH v3 URLs: error echoes input, names working form (#7291).

The echo is credential-safe: conventional ``git@`` stays, any other
userinfo is redacted, and the input's original spelling (port, ``.git``,
``#ref``) is preserved. The same rendering must survive the install
error path, which re-redacts the reason before reporting it.
"""

from urllib.parse import urlparse

import pytest

from apm_cli.install.reference_support import _reject
from apm_cli.models.dependency.reference import DependencyReference

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-OWN-credential-value-rendering"),
]

_TOKEN = "abc123456789"


def _message(raw: str) -> str:
    with pytest.raises(ValueError) as exc:
        DependencyReference.parse(raw)
    return str(exc.value)


def _echo_and_recovery(message: str) -> tuple[str, str]:
    prefix = "Invalid Azure DevOps repository format: "
    assert message.startswith(prefix)
    echo, sep, rest = message[len(prefix) :].partition(". Use '")
    assert sep
    recovery, sep, tail = rest.partition("' with --ssh instead")
    assert sep and tail == ""
    return echo, recovery


@pytest.mark.parametrize(
    "raw",
    [
        "git@ssh.dev.azure.com:v3/org/proj/repo",
        "ssh://git@ssh.dev.azure.com/v3/org/proj/repo",
        "ssh://git@ssh.dev.azure.com:2222/v3/org/proj/repo.git#main",
    ],
)
def test_ado_ssh_v3_error_echoes_input_exactly_and_names_working_form(raw):
    echo, recovery = _echo_and_recovery(_message(raw))
    assert echo == raw
    parsed = urlparse(f"//{recovery}")
    assert parsed.hostname == "dev.azure.com"
    assert parsed.path == "/org/proj/_git/repo"


def test_ado_ssh_v3_error_redacts_non_git_userinfo():
    raw = f"ssh://{_TOKEN}@ssh.dev.azure.com/v3/org/proj/repo"
    message = _message(raw)
    echo, _recovery = _echo_and_recovery(message)
    assert _TOKEN not in message
    assert echo == "ssh://ssh.dev.azure.com/v3/org/proj/repo"


@pytest.mark.parametrize(
    ("raw", "expected_echo"),
    [
        (
            "ssh://git@ssh.dev.azure.com/v3/org/proj/repo",
            "ssh://git@ssh.dev.azure.com/v3/org/proj/repo",
        ),
        (
            f"ssh://{_TOKEN}@ssh.dev.azure.com/v3/org/proj/repo",
            "ssh://ssh.dev.azure.com/v3/org/proj/repo",
        ),
    ],
)
def test_install_rendering_keeps_git_and_redacts_other_userinfo(raw, expected_echo):
    outcomes: list = []
    reported: list = []

    class _Logger:
        def validation_fail(self, package, reason):
            reported.append((package, reason))

    _reject(outcomes, _Logger(), raw, _message(raw))
    assert len(outcomes) == 1 and len(reported) == 1
    for _package, reason in (outcomes[0], reported[0]):
        echo, _recovery = _echo_and_recovery(reason)
        assert echo == expected_echo
        assert _TOKEN not in reason
