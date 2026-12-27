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


@pytest.mark.parametrize(
    ("windows", "word"),
    [(True, '"<your-package>"'), (False, "'./$HOME/demo'")],
    ids=["windows-shell", "posix-shell"],
)
def test_a_path_a_shell_would_expand_never_prints_as_a_quoted_word_powershell_reads(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], windows: bool, word: str
) -> None:
    """5049858570: PowerShell expands "$HOME" inside double quotes, so on Windows the
    package prints as <your-package> with what to type there (#7887's rule, the package
    noun); POSIX single quotes keep it literal. Red at 9836424b: the Windows hint
    double-quoted it."""
    platform = SimpleNamespace(name="nt" if windows else "posix")
    monkeypatch.setattr("apm_cli.utils.credential_rendering.os", platform)
    monkeypatch.setenv("CI", "1")
    assert _confirm_first_approval([_parked("./$HOME/demo"), _parked("acme/pkg")]) is True
    printed = " ".join(capsys.readouterr().out.split())
    assert f"Approve them: apm approve {word} acme/pkg" in printed, printed
    typed = "Type the package you gave in place of <your-package>."
    assert (typed in printed) is windows, printed


@pytest.mark.parametrize(
    ("windows", "word"),
    [(True, '"<your-package>"'), (False, "'<your-package>'")],
    ids=["windows-shell", "posix-shell"],
)
def test_a_parked_key_holding_a_credential_prints_as_the_placeholder(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], windows: bool, word: str
) -> None:
    """5053946119: a parked local key carrying a query value is never repeated, neither in
    the list of parked packages nor in the approve step; the step says what to type."""
    platform = SimpleNamespace(name="nt" if windows else "posix")
    monkeypatch.setattr("apm_cli.utils.credential_rendering.os", platform)
    monkeypatch.setenv("CI", "1")
    assert _confirm_first_approval([_parked("./hooks?sig=FAKE0secret"), _parked("acme/pkg")])
    printed = " ".join(capsys.readouterr().out.split())
    assert "FAKE0secret" not in printed, printed
    assert "<your-package> (hooks)" in printed, printed
    assert f"Approve them: apm approve {word} acme/pkg" in printed, printed
    assert "Type the package you gave in place of <your-package>." in printed, printed
