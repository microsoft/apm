"""The kept verdict's dropped runtimes come from the effective target decision (#4864)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from apm_cli.core.target_detection import EffectiveTargetDecision
from apm_cli.install.mcp.kept_verdict import deselected_runtimes

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I3")]


def _package(targets):
    return SimpleNamespace(targets=targets, target=None)


def test_a_vscode_claim_stays_selected_under_targets_copilot() -> None:
    """``vscode`` is copilot's alias: only the claude claim is dropped."""
    assert deselected_runtimes(["vscode", "claude"], _package(["copilot"])) == {"claude"}


def test_a_target_flag_overrides_the_manifest() -> None:
    claimed = ["intellij", "claude", "copilot"]
    assert deselected_runtimes(claimed, _package(["claude"])) == {"intellij", "copilot"}
    assert (
        deselected_runtimes(claimed, _package(["claude"]), ["intellij", "claude", "copilot"])
        == set()
    )
    decision = EffectiveTargetDecision(["intellij", "claude", "copilot"], "--target flag")
    assert deselected_runtimes(claimed, _package(["claude"]), decision) == set()


def test_nothing_is_dropped_without_a_selection_or_for_an_unmapped_runtime() -> None:
    assert deselected_runtimes(["claude", "codex"], _package(None)) == set()
    assert deselected_runtimes(["not-a-target"], _package(["claude"])) == set()
