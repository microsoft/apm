"""``env_prompts_allowed`` decides every MCP environment prompt (#5822)."""

from __future__ import annotations

import io
import sys
from contextlib import redirect_stdout

import pytest

from apm_cli.adapters.client.base import MCPClientAdapter
from apm_cli.utils.env_prompt import (
    CI_ENV_MARKERS,
    env_prompts_allowed,
    pinned_stdout_terminal,
    stdout_is_interactive,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-mcp-env-prompt")]


class _Stream(io.StringIO):
    def __init__(self, tty: bool) -> None:
        super().__init__()
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty


class _Closed(io.StringIO):
    def isatty(self) -> bool:
        raise ValueError("I/O operation on closed file")


TTY, PIPE = _Stream(True), _Stream(False)


@pytest.mark.parametrize(
    ("environ", "stdin", "stdout", "require_stdout_tty", "allowed"),
    [
        ({}, TTY, TTY, False, True),
        ({}, PIPE, TTY, False, False),
        ({}, _Closed(), TTY, False, False),
        # `apm install | tee log` on a terminal still prompts the registry collector.
        ({}, TTY, PIPE, False, True),
        ({}, TTY, PIPE, True, False),
        ({"APM_E2E_TESTS": "true"}, TTY, TTY, False, False),
        ({"APM_E2E_TESTS": "0"}, TTY, TTY, False, True),
        *[({marker: "true"}, TTY, TTY, True, False) for marker in CI_ENV_MARKERS],
        ({"CI": ""}, TTY, TTY, False, True),
    ],
)
def test_env_prompts_allowed_table(environ, stdin, stdout, require_stdout_tty, allowed) -> None:
    result = env_prompts_allowed(
        require_stdout_tty=require_stdout_tty, environ=environ, stdin=stdin, stdout=stdout
    )
    assert result is allowed


@pytest.mark.parametrize("marker", ["CI", "GITHUB_ACTIONS", "BUILDKITE"])
def test_adapter_skips_prompts_for_ci_marker_on_a_terminal(monkeypatch, marker) -> None:
    """Behaviour change: the client adapters now honour every CI marker on a TTY."""
    for name in (*CI_ENV_MARKERS, "APM_E2E_TESTS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("sys.stdin", TTY)
    monkeypatch.setattr("sys.stdout", TTY)
    assert MCPClientAdapter._should_skip_env_prompts({}) is False
    monkeypatch.setenv(marker, "true")
    assert MCPClientAdapter._should_skip_env_prompts({}) is True


def test_non_interactive_run_refuses_prompts_even_on_a_terminal() -> None:
    """#2070: APM_NON_INTERACTIVE refuses the prompt but is not treated as CI."""

    class _Tty(io.StringIO):
        def isatty(self) -> bool:
            return True

    allowed = env_prompts_allowed(
        require_stdout_tty=True,
        environ={"APM_NON_INTERACTIVE": "1"},
        stdin=_Tty(),
        stdout=_Tty(),
    )
    assert allowed is False
    assert env_prompts_allowed(environ={}, stdin=_Tty(), stdout=_Tty()) is True


@pytest.mark.parametrize(("original", "redirected"), [(PIPE, TTY), (TTY, PIPE)])
def test_stdout_verdict_is_the_run_own_stdout_not_a_redirect(
    monkeypatch, original, redirected
) -> None:
    """JSON output points stdout at stderr; admission must still see the original."""
    monkeypatch.setattr(sys, "stdout", original)
    with pinned_stdout_terminal(), redirect_stdout(redirected):
        assert stdout_is_interactive(environ={}) is original.isatty()
    assert stdout_is_interactive(environ={}) is original.isatty()


def test_non_interactive_run_never_has_an_interactive_stdout(monkeypatch) -> None:
    monkeypatch.setattr(sys, "stdout", TTY)
    assert stdout_is_interactive(environ={"APM_NON_INTERACTIVE": "1"}) is False
    with pinned_stdout_terminal():
        assert stdout_is_interactive(environ={"APM_NON_INTERACTIVE": "1"}) is False
