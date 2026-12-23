"""The one kept-file line, and its shared-config variant (R143, R143a).

PROMISE: P-LAW-ownership.preserve_unowned -- a kept file is named once with a
non-destructive next step; in a config another install scope also uses, the
step is about the entry, never moving or deleting the file (owner:
integration/cleanup_verdict.py kept_file_line).
"""

from __future__ import annotations

import pytest

from apm_cli.integration.cleanup_verdict import (
    KEPT_FILE_NEXT_STEP,
    kept_file_line,
    kept_twin_entry_line,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-ownership.preserve_unowned")]


def test_a_kept_file_gets_the_non_destructive_next_step() -> None:
    line = kept_file_line(".claude/rules/a.md", "edited")

    assert line == f"Kept .claude/rules/a.md: edited since APM deployed it. {KEPT_FILE_NEXT_STEP}"


def test_a_shared_config_names_the_entry_and_never_the_file() -> None:
    line = kept_file_line(".codex/hooks.json", "edited", shared_entry="_local/p")

    assert line.startswith("Kept .codex/hooks.json: edited since APM deployed it. ")
    assert "Remove or restore the entry _local/p in .codex/hooks.json yourself" in line
    assert "Move it aside" not in line and "delete it" not in line


def test_a_shared_dry_run_prediction_uses_the_same_step() -> None:
    line = kept_file_line(".codex/hooks.json", "edited", predicted=True, shared_entry="_local/p")

    assert line.startswith("Would keep .codex/hooks.json: ")
    assert "Remove or restore the entry _local/p in .codex/hooks.json yourself" in line


def test_an_unrecorded_twin_is_counted_and_never_called_edited() -> None:
    one = kept_twin_entry_line(".claude/settings.json", "hookpkg", 1)
    two = kept_twin_entry_line(".claude/settings.json", "hookpkg", 2, other_scope=True)

    assert one == (
        "Kept an entry in .claude/settings.json: it matches hookpkg's hook, but APM cannot "
        "show who wrote this copy (it may be yours), and it still runs. If you do not want it "
        "to run, remove the matching entry from .claude/settings.json."
    )
    assert two.startswith("Kept 2 entries in .claude/settings.json: they match hookpkg's hook")
    assert "(they may be yours), and they still run. If you do not want them to run, " in two
    assert two.endswith("The other install scope still uses this file, so keep the file.")
    assert "edited" not in one + two and "other install scope" not in one


def test_a_kept_entry_names_the_other_scope_only_when_asked() -> None:
    line = kept_file_line(".claude/settings.json", "edited", shared_entry="p", other_scope=False)

    assert line.endswith("Remove or restore the entry p in .claude/settings.json yourself.")


def test_antigravity_hook_scripts_are_attributed_to_antigravity() -> None:
    """A lock row for .agents/hooks/ belongs to antigravity, not the unattributed legacy target."""
    from apm_cli.core.deployment_ledger import UNATTRIBUTED_TARGET, DeploymentLedgerCodec

    locator = DeploymentLedgerCodec._legacy_locator(".agents/hooks/p/scripts/a.sh")
    shared = DeploymentLedgerCodec._legacy_locator(".agents/skills/s/SKILL.md")

    assert locator.target == "antigravity"
    assert shared.target == UNATTRIBUTED_TARGET  # the rest of .agents/ stays shared
