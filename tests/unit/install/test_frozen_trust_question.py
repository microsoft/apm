"""A --frozen install never asks the trust question, so it saves no approval (#6802, #6825 review).

PROMISE (I7): a frozen replay cannot record a new trust decision. A frozen run that
asked and saved an approval would then refuse the replay (the approval no longer
matches the lockfile), leaving a personal approval on disk for a failed command.
owner: install/trust_question.py asks_trust, reading InstallService.frozen_disposition
"""

from __future__ import annotations

import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from apm_cli.install.phases.integrate import _run_executable_approval_prompt
from apm_cli.install.trust_question import ask_trust_before_deploying

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-executable-item-admission")]

_DECL = SimpleNamespace(
    package_name="acme/hooks", package_key="acme/hooks#1.0.0", exec_types=("hooks",)
)
_APPROVED = {"acme/hooks": {"hooks": True}}


@pytest.fixture
def a_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    # The frozen disposition is noted for the run: keep it to this test.
    monkeypatch.setattr("apm_cli.install.helpers.gitattributes._FROZEN_RUN", [])
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("APM_NON_INTERACTIVE", raising=False)
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))


def _frozen_ctx() -> SimpleNamespace:
    return SimpleNamespace(
        frozen=True,
        dry_run=False,
        trust_asked=set(),
        blocked_executables=[],
        logger=MagicMock(),
        policy_fetch=None,
        scope=None,
        exec_trust_ctx=None,
        exec_allow_map=None,
    )


def test_a_frozen_install_never_asks_the_trust_question_while_planning(a_terminal) -> None:
    """FY0K6: the question at the gate is never asked under --frozen, so a "yes"
    can never be saved for a run that then refuses the replay."""
    ctx = _frozen_ctx()
    saved = MagicMock()
    with (
        patch(
            "apm_cli.install.exec_gate.check_executable_approval",
            side_effect=lambda *a, **k: ctx.blocked_executables.append(_DECL),
        ),
        patch("apm_cli.security.executables.load_user_executables", return_value=({}, {})),
        patch("apm_cli.security.executables.prompt_executable_approval", return_value=_APPROVED),
        patch("apm_cli.security.executables.save_user_executables", saved),
        patch("apm_cli.install.template.effective_allow_map", return_value=_APPROVED),
    ):
        ask_trust_before_deploying(ctx, "acme/hooks", SimpleNamespace(), {}, read_only=False)

    assert saved.call_count == 0
    assert ctx.trust_asked == set()


def test_a_frozen_install_never_prompts_after_the_loop(a_terminal) -> None:
    """FY0K6: the post-loop prompt is skipped under --frozen too; the parked
    executables are named with a remedy instead, and nothing is saved."""
    ctx = _frozen_ctx()
    ctx.blocked_executables.append(_DECL)
    saved = MagicMock()
    with (
        patch("apm_cli.security.executables.load_user_executables", return_value=({}, {})),
        patch("apm_cli.security.executables.prompt_executable_approval", return_value=_APPROVED),
        patch("apm_cli.security.executables.save_user_executables", saved),
    ):
        _run_executable_approval_prompt(ctx)

    assert saved.call_count == 0
    assert ctx.logger.warning.call_count == 1
