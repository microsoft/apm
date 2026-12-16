"""``apm list`` names the package of a native plugin APM enabled (#6764).

After ``apm install`` deploys a Claude Code plugin package, the lock records the
plugin (``native_plugin``) and ``.claude/settings.json`` enables it. ``apm
list`` read that entry as untracked, with no APM package, although APM wrote it.
A plugin enabled by hand, with no lock record, stays untracked.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from apm_cli.cli import cli
from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.models.dependency.reference import DependencyReference
from apm_cli.native_plugins.record import NativePluginRecord
from apm_cli.native_plugins.scopes import PROJECT_MARKETPLACE_PATH

pytestmark = [
    pytest.mark.integration,
    pytest.mark.component,
    pytest.mark.promise("P-LAW-outcome.status_matches_state"),
]

_PATCH_UPDATES = "apm_cli.commands._helpers.check_for_updates"
_MARKETPLACE = "apm-p-2f4bb778"


def _project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    project = tmp_path / "project"
    (project / ".claude").mkdir(parents=True)
    # What install deployed for the record: the plugin root the lock names.
    (project / ".agents" / "plugins" / "commit-commands").mkdir(parents=True)
    (project / "apm.yml").write_text(
        "name: consumer\nversion: 1.0.0\ntargets: [claude]\n"
        "dependencies:\n  apm:\n    - acme/commit-commands\n",
        "utf-8",
    )
    row = LockedDependency.from_dependency_ref(
        DependencyReference.parse("acme/commit-commands"),
        resolved_commit="a" * 40,
        depth=1,
        resolved_by=None,
    )
    row.native_plugin = NativePluginRecord(
        "commit-commands", "sha256:" + "0" * 64, _MARKETPLACE, PROJECT_MARKETPLACE_PATH
    )
    lock = LockFile()
    lock.add_dependency(row)
    lock.write(project / "apm.lock.yaml")
    enabled = {f"commit-commands@{_MARKETPLACE}": True, "hand-made@users-market": True}
    (project / ".claude" / "settings.json").write_text(
        json.dumps({"enabledPlugins": enabled}, indent=2), "utf-8"
    )
    # Another harness's entry for the same id is out of scope: its row is unchanged.
    (project / ".github" / "copilot").mkdir(parents=True)
    (project / ".github" / "copilot" / "settings.json").write_text(
        json.dumps({"enabledPlugins": {f"commit-commands@{_MARKETPLACE}": True}}), "utf-8"
    )
    monkeypatch.chdir(project)
    return project


def _list(*args: str):
    with patch(_PATCH_UPDATES, return_value=None):
        return CliRunner().invoke(cli, ["list", *args], catch_exceptions=False)


def _plugin(items: list[dict], name: str, where: str = ".claude/settings.json") -> dict:
    (item,) = [
        item
        for item in items
        if item["kind"] == "plugin" and item["name"] == name and item["source"]["where"] == where
    ]
    return item


def test_list_names_the_package_of_a_plugin_apm_enabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _project(tmp_path, monkeypatch)

    listed = _list("-f", "json")
    assert listed.exit_code == 0, listed.output
    items = json.loads(listed.stdout)["items"]
    tracked = _plugin(items, "commit-commands")
    (location,) = tracked["locations"]
    # APM recorded the entry but cannot byte-verify it: the word every claimed
    # entry APM cannot verify gets (an MCP entry included), never "locked".
    assert location["status"] == "edits not tracked", tracked
    assert location["package"] == "commit-commands@aaaaaaa", tracked
    assert tracked["source"]["package"] == "acme/commit-commands", tracked

    copilot = _plugin(items, "commit-commands", ".github/copilot/settings.json")
    (copilot_location,) = copilot["locations"]
    assert copilot_location["status"] == "untracked", copilot
    assert copilot["source"]["layer"] == "harness-plugin", copilot

    hand = _plugin(items, "hand-made")
    (hand_location,) = hand["locations"]
    assert hand_location["status"] == "untracked", hand
    assert hand_location["package"] is None, hand

    shown = _list()
    assert shown.exit_code == 0, shown.output
    text = shown.stdout
    claude_row, copilot_row = sorted(
        (line for line in text.splitlines() if line.split()[:1] == ["commit-commands"]),
        key=lambda line: "no APM package" in line,
    )
    assert "commit-commands@aaaaaaa" in claude_row and "edits not tracked" in claude_row, text
    assert "untracked" in copilot_row and "no APM package" in copilot_row, text
    (hand_row,) = [line for line in text.splitlines() if line.split()[:1] == ["hand-made"]]
    assert "untracked" in hand_row and "no APM package" in hand_row, text
