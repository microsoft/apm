"""One interactivity owner for every trust prompt (#6825 review, QL).

owner: utils/env_prompt.py trust_prompt_allowed, read by install/trust_question.py
asks_trust and security/executables.py prompt_executable_approval.
"""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from apm_cli.install.trust_question import asks_trust
from apm_cli.security.executables import ExecutableDeclaration, prompt_executable_approval

pytestmark = [pytest.mark.unit, pytest.mark.promise("req-sc-014")]


def _session(monkeypatch: pytest.MonkeyPatch, *, stdout_tty: bool, env: dict[str, str]) -> None:
    """A terminal stdin; stdout a terminal or a pipe; *env* set over a clean CI state."""
    monkeypatch.setattr("apm_cli.install.helpers.gitattributes._FROZEN_RUN", [])
    for name in ("CI", "GITHUB_ACTIONS", "TRAVIS", "JENKINS_URL", "BUILDKITE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("APM_NON_INTERACTIVE", raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr("apm_cli.utils.env_prompt._STDOUT_TTY_PINS", [stdout_tty])


@pytest.mark.parametrize(
    ("stdout_tty", "env", "asked"),
    [
        (True, {}, True),
        (False, {}, False),
        (True, {"CI": "1"}, False),
        (True, {"APM_NON_INTERACTIVE": "1"}, False),
        (True, {"GITHUB_ACTIONS": "true"}, False),
        (True, {"TRAVIS": "true"}, False),
        (True, {"JENKINS_URL": "https://ci.example/"}, False),
        (True, {"BUILDKITE": "true"}, False),
        (True, {"APM_E2E_TESTS": "1"}, True),
    ],
    ids=[
        "terminal-control",
        "stdout-piped",
        "ci-on-a-terminal",
        "non-interactive",
        "github-actions-on-a-terminal",
        "travis-on-a-terminal",
        "jenkins-on-a-terminal",
        "buildkite-on-a-terminal",
        "e2e-switch-still-asks",
    ],
)
def test_the_trust_question_asks_only_when_both_ends_are_a_terminal(
    monkeypatch: pytest.MonkeyPatch, stdout_tty: bool, env: dict[str, str], asked: bool
) -> None:
    """A piped stdout would hide the question while the run waits on stdin (an apparent
    hang, OpenAPM req-sc-014); CI and APM_NON_INTERACTIVE never ask either."""
    _session(monkeypatch, stdout_tty=stdout_tty, env=env)

    assert asks_trust(SimpleNamespace(frozen=False)) is asked


def test_the_approval_prompt_never_asks_into_a_piped_stdout(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The post-install approval prompt reads the same owner: with stdout piped it asks
    nothing and takes the non-interactive path (lists the packages, exits 1)."""
    _session(monkeypatch, stdout_tty=False, env={})
    asked: list[str] = []
    monkeypatch.setattr("click.confirm", lambda text, **_: asked.append(text) or True)
    decl = ExecutableDeclaration(package_key="a#1.0", package_name="a", hook_count=1)

    with pytest.raises(SystemExit) as exited:
        prompt_executable_approval([decl])

    assert exited.value.code == 1
    assert asked == []
    assert "not trusted yet" in capsys.readouterr().out
