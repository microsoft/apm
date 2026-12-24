"""The first-approval hint quotes each package for the platform's shell (5047455834)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from apm_cli.commands.approve import _confirm_first_approval

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-outcome.printed_remedy_converges")]


def _parked(key: str) -> tuple[SimpleNamespace, list[str]]:
    return SimpleNamespace(package_key=key, content_verified=True), ["hooks"]


@pytest.mark.parametrize(
    ("windows", "word"),
    [(True, '"./pkgs/{profile}"'), (False, "'./pkgs/{profile}'")],
    ids=["windows-shell", "posix-shell"],
)
def test_the_approve_step_quotes_a_path_for_the_shell_that_runs_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], windows: bool, word: str
) -> None:
    """cmd.exe keeps single quotes literally, and approve refuses a quoted spec, so a
    Windows hint double-quotes the path. Red on f561b74f: shlex.join single-quotes it
    on every platform."""
    platform = SimpleNamespace(name="nt" if windows else "posix")
    monkeypatch.setattr("apm_cli.utils.credential_rendering.os", platform)
    monkeypatch.setenv("CI", "1")  # non-interactive: the hint prints, no question

    assert _confirm_first_approval([_parked("./pkgs/{profile}"), _parked("acme/pkg")]) is True

    printed = " ".join(capsys.readouterr().out.split())
    assert f"Approve them: apm approve {word} acme/pkg" in printed, printed
