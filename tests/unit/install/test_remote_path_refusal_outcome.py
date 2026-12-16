"""A refused remote-declared path fails an update before its plan (#2818 G5)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from apm_cli.install.context import InstallContext
from apm_cli.install.errors import DirectDependencyError
from apm_cli.install.helpers.plan_inputs import confirm_update_plan

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-install-outcome")]


def _ctx(project_root: Path, refused: set[str]) -> InstallContext:
    ctx = InstallContext(
        project_root=project_root,
        apm_dir=project_root,
        logger=MagicMock(),
        diagnostics=MagicMock(),
    )
    ctx.refused_remote_local_keys = refused
    ctx.callback_failures = set(refused)
    return ctx


def test_an_unchanged_update_with_a_refused_remote_path_fails_before_its_plan(
    tmp_path: Path,
) -> None:
    """With a lockfile an earlier APM wrote while skipping the refusal, the update's
    plan is unchanged and would be reported as current; the refusal fails it first."""
    plans: list[object] = []

    with pytest.raises(DirectDependencyError, match="nothing was changed"):
        confirm_update_plan(_ctx(tmp_path, {"../escape.prompt.md"}), None, plans.append)

    assert plans == []


def test_an_update_without_a_refusal_reaches_its_plan(tmp_path: Path) -> None:
    """Negative control: no refusal, so the plan is built and offered."""
    plans: list[object] = []

    assert confirm_update_plan(_ctx(tmp_path, set()), None, plans.append) is False
    assert len(plans) == 1
