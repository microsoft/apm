"""The Claude park for a skills: selection keeps its text (#7513).

#7513 shares this reason and remedy with the Agent Plugin native-route notice,
so the Claude park text is pinned byte for byte as main printed it. A component
test: the park reads a real plugin tree.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from apm_cli.claude_plugins.admission import _intact_source

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-OWN-claude-native-plugin-registration"),
]


def test_claude_park_for_a_skills_selection_keeps_main_text(tmp_path: Path) -> None:
    root = tmp_path / "kit"
    (root / ".claude-plugin").mkdir(parents=True)
    manifest = root / ".claude-plugin/plugin.json"
    manifest.write_text(json.dumps({"name": "kit"}), "utf-8")

    parked = _intact_source(root, ("alpha",))

    # The park judged the plugin tree without touching it.
    assert manifest.read_text(encoding="utf-8") == '{"name": "kit"}'

    assert parked.why == "Claude loads whole plugins, so its skills: selection cannot be honored"
    assert parked.step == (
        "Remove the skills: selection to install the complete plugin, "
        "or exclude Claude from this dependency's targets"
    )
