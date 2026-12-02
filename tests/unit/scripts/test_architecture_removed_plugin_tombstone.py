"""The removed native Agent Plugin lifecycle tombstone keeps its teeth.

The tombstone lets exactly one vendor file name through: Claude Code's
documented ``installed_plugins.json`` install record, which ``lens/readers``
reads. Every real form of the removed ``installed_plugins`` symbol is still
flagged.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.architecture_linter.models import Violation
from scripts.architecture_linter.runner import run_selected_rules

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-agent-plugin-v1-contract")]

ROOT = Path(__file__).resolve().parents[3]
RULE = "marketplace-integrations-removed-plugin-lifecycle"
CONSUMER = "src/apm_cli/utils/paths.py"


def _run(snippet: str | None = None) -> list[Violation]:
    overrides = None
    if snippet is not None:
        text = (ROOT / CONSUMER).read_text(encoding="utf-8")
        overrides = {CONSUMER: text + "\n\n" + snippet}
    report = run_selected_rules(ROOT, (RULE,), source_overrides=overrides)
    assert report.failures == ()
    return [v for v in report.violations if v.rule_id == RULE and v.path == CONSUMER]


def test_repository_is_clean() -> None:
    report = run_selected_rules(ROOT, (RULE,))
    assert [v for v in report.violations if v.rule_id == RULE] == []


@pytest.mark.parametrize(
    "snippet",
    [
        "from apm_cli.agent_plugins import installed_plugins\n",
        "def _revive(root):\n    return installed_plugins(root)\n",
        "def _revive(state):\n    return state.installed_plugins\n",
        "def _revive(state):\n    return getattr(state, 'installed_plugins')\n",
        "_LOG = 'installed_plugins.jsonl'\n",
        "def _revive(state):\n    return state.installed_plugins.json_x\n",
    ],
)
def test_removed_symbol_is_still_flagged(snippet: str) -> None:
    assert len(_run(snippet)) == 1


def test_documented_install_record_file_name_passes() -> None:
    snippet = "_RECORD = '~/.claude/plugins/installed_plugins.json'\n"
    assert _run(snippet) == []
