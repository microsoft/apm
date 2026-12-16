"""``apm list`` names the package of a native plugin APM enabled (#6764).

After ``apm install`` deploys a Claude Code plugin package, the lock records the
plugin (``native_plugin``) and ``.claude/settings.json`` enables it. ``apm
list`` read that entry as untracked, with no APM package, although APM wrote it.
A plugin enabled by hand, with no lock record, stays untracked.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from apm_cli.cli import cli
from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.lens.ci_scope import CI_ENV_VARS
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

    hand = _plugin(items, "hand-made")
    (hand_location,) = hand["locations"]
    assert hand_location["status"] == "untracked", hand
    assert hand_location["package"] is None, hand

    shown = _list()
    assert shown.exit_code == 0, shown.output
    text = shown.stdout
    (row,) = [line for line in text.splitlines() if line.split()[:1] == ["commit-commands"]]
    assert "commit-commands@aaaaaaa" in row and "edits not tracked" in row, text
    assert "untracked" not in row and "no APM package" not in row, text
    (hand_row,) = [line for line in text.splitlines() if line.split()[:1] == ["hand-made"]]
    assert "untracked" in hand_row and "no APM package" in hand_row, text


@pytest.mark.parametrize(
    ("declared", "targets"),
    [(["copilot"], []), (None, ["copilot"])],
    ids=["declared-copilot", "legacy-targets-copilot"],
)
def test_a_record_apm_enabled_only_in_copilot_never_claims_the_claude_entry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    declared: list[str] | None,
    targets: list[str],
) -> None:
    """A lock record APM enabled only for Copilot (``native_declared``, or an older row's
    targets) claims no Claude entry: a hand-added Claude settings entry with the same id
    stays untracked (#6764 review)."""
    project = _project(tmp_path, monkeypatch)
    lock = LockFile.read(project / "apm.lock.yaml")
    (row,) = lock.dependencies.values()
    row.native_declared = declared
    row.target_subset = targets
    lock.write(project / "apm.lock.yaml")

    listed = _list("-f", "json")

    assert listed.exit_code == 0, listed.output
    claude = _plugin(json.loads(listed.stdout)["items"], "commit-commands")
    (location,) = claude["locations"]
    assert location["status"] == "untracked", claude
    assert location["package"] is None, claude
    assert "package" not in claude["source"], claude


@pytest.mark.skipif(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="POSIX search permission; root bypasses it",
)
def test_an_unsearchable_plugin_root_keeps_the_claim_and_the_listing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A deployed plugin root apm list cannot probe (a parent without search permission)
    leaves the claim with unknown presence; the listing still succeeds (#6764 review)."""
    project = _project(tmp_path, monkeypatch)
    plugins = project / ".agents" / "plugins"
    plugins.chmod(0o000)
    try:
        listed = _list("-f", "json")
    finally:
        plugins.chmod(0o755)

    assert listed.exit_code == 0, listed.output
    tracked = _plugin(json.loads(listed.stdout)["items"], "commit-commands")
    assert tracked["source"]["package"] == "acme/commit-commands", tracked
    (location,) = tracked["locations"]
    assert location["evidence"]["present"] == "unknown", tracked


def test_list_names_the_package_after_claude_cached_the_plugin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After a Claude Code session, its user install record lists the same plugin id;
    the reader folds the project settings entry into that record. The plugin is still
    the project lock's package, not untracked (#6764 review)."""
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    _project(tmp_path, monkeypatch)
    installed = tmp_path / "home" / ".claude" / "plugins" / "installed_plugins.json"
    installed.parent.mkdir(parents=True)
    installed.write_text(
        json.dumps({"version": 2, "plugins": {f"commit-commands@{_MARKETPLACE}": []}}), "utf-8"
    )

    listed = _list("-f", "json")
    assert listed.exit_code == 0, listed.output
    items = json.loads(listed.stdout)["items"]
    (plugin,) = [
        item for item in items if item["kind"] == "plugin" and item["name"] == "commit-commands"
    ]
    (location,) = plugin["locations"]
    assert location["status"] == "edits not tracked", plugin
    assert location["package"] == "commit-commands@aaaaaaa", plugin
    assert plugin["source"]["package"] == "acme/commit-commands", plugin


def _outside_ci(monkeypatch: pytest.MonkeyPatch) -> None:
    """``apm list`` reads only the project scope under CI; these cells need the user scope."""
    for name in CI_ENV_VARS:
        monkeypatch.delenv(name, raising=False)


def _cache_in_claude(tmp_path: Path, plugin_id: str) -> None:
    """Claude Code's user install record lists *plugin_id* (it ran a session)."""
    installed = tmp_path / "home" / ".claude" / "plugins" / "installed_plugins.json"
    installed.parent.mkdir(parents=True, exist_ok=True)
    installed.write_text(json.dumps({"version": 2, "plugins": {plugin_id: []}}), "utf-8")


def _named_plugin(items: list[dict], name: str) -> dict:
    (plugin,) = [item for item in items if item["kind"] == "plugin" and item["name"] == name]
    return plugin


def test_an_unreadable_user_lock_keeps_the_project_lock_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The folded entry is judged on its activating (project) scope first: a broken user
    lock cannot hide the readable project lock's claim (#6764 review)."""
    _outside_ci(monkeypatch)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    _project(tmp_path, monkeypatch)
    apm_home = tmp_path / "home" / ".apm"
    apm_home.mkdir(parents=True)
    monkeypatch.setenv("APM_HOME", str(apm_home))
    (apm_home / "apm.lock.yaml").write_text("lockfile_version: [\n", "utf-8")
    _cache_in_claude(tmp_path, f"commit-commands@{_MARKETPLACE}")

    listed = _list("-f", "json")

    assert listed.exit_code == 0, listed.output
    plugin = _named_plugin(json.loads(listed.stdout)["items"], "commit-commands")

    (location,) = plugin["locations"]
    assert location["status"] == "edits not tracked", plugin
    assert location["package"] == "commit-commands@aaaaaaa", plugin
    assert plugin["source"]["package"] == "acme/commit-commands", plugin


def _user_installed_plugin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A user-installed APM plugin (user lock + Claude install record) a project overrides."""
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    apm_home = home / ".apm"
    marketplace = "apm-u-2f4bb778"
    (apm_home / "plugins" / "commit-commands").mkdir(parents=True)
    monkeypatch.setenv("APM_HOME", str(apm_home))
    row = LockedDependency.from_dependency_ref(
        DependencyReference.parse("acme/commit-commands"),
        resolved_commit="a" * 40,
        depth=1,
        resolved_by=None,
    )
    row.native_plugin = NativePluginRecord(
        "commit-commands", "sha256:" + "0" * 64, marketplace, str(apm_home / "plugins")
    )
    lock = LockFile()
    lock.add_dependency(row)
    lock.write(apm_home / "apm.lock.yaml")
    project = tmp_path / "project"
    (project / ".claude").mkdir(parents=True)
    (project / "apm.yml").write_text("name: consumer\nversion: 1.0.0\ntargets: [claude]\n", "utf-8")
    plugin_id = f"commit-commands@{marketplace}"
    (project / ".claude" / "settings.json").write_text(
        json.dumps({"enabledPlugins": {plugin_id: False}}), "utf-8"
    )
    _cache_in_claude(tmp_path, plugin_id)
    monkeypatch.chdir(project)


def test_a_project_override_keeps_the_user_lock_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A project settings entry overriding a user-installed APM plugin falls back to the
    user lock's claim instead of reading as untracked (#6764 review)."""
    _outside_ci(monkeypatch)
    _user_installed_plugin(tmp_path, monkeypatch)

    listed = _list("-f", "json")

    assert listed.exit_code == 0, listed.output
    plugin = _named_plugin(json.loads(listed.stdout)["items"], "commit-commands")

    (location,) = plugin["locations"]
    assert plugin["source"]["package"] == "acme/commit-commands", plugin
    assert location["package"] == "commit-commands@aaaaaaa", plugin
    assert location["status"] != "untracked", plugin


def test_a_same_id_entry_of_another_harness_never_folds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Claude project declaration never folds into a Codex user cache entry with the same
    id: each keeps its own row and scope, so the project lock never judges the Codex entry
    (#6764 review)."""
    _outside_ci(monkeypatch)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("APM_HOME", str(home / ".apm"))
    (home / ".codex" / "plugins" / "cache" / "shared-market" / "kit").mkdir(parents=True)
    project = tmp_path / "project"
    (project / ".claude").mkdir(parents=True)
    (project / "apm.yml").write_text(
        "name: consumer\nversion: 1.0.0\ntargets: [claude, codex]\n", "utf-8"
    )
    (project / "apm.lock.yaml").write_text("lockfile_version: [\n", "utf-8")
    (project / ".claude" / "settings.json").write_text(
        json.dumps({"enabledPlugins": {"kit@shared-market": True}}), "utf-8"
    )
    monkeypatch.chdir(project)

    listed = _list("-f", "json")

    assert listed.exit_code == 0, listed.output
    rows = [
        item
        for item in json.loads(listed.stdout)["items"]
        if item["kind"] == "plugin" and item["name"] == "kit"
    ]
    codex = [row for row in rows if ".codex" in row["source"]["where"]]
    claude = [row for row in rows if ".claude" in row["source"]["where"]]
    assert len(codex) == 1 and len(claude) == 1, rows
    assert codex[0]["scope"] == "user", codex
    assert codex[0]["source"]["layer"] != "not-checked", codex
    (location,) = codex[0]["locations"]
    assert location["status"] == "untracked", codex
    assert claude[0]["scope"] == "project", claude


def test_a_ci_list_never_reads_the_user_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control for the cells above: under CI, apm list reads only the project scope, so the
    user lock and the user install record are never listed (report 2.2)."""
    _user_installed_plugin(tmp_path, monkeypatch)
    monkeypatch.setenv("CI", "true")

    listed = _list("-f", "json")

    assert listed.exit_code == 0, listed.output
    report = json.loads(listed.stdout)
    assert {"scope": "user", "reason": "ci"} in report["context"]["scopes_not_read"], report
    plugins = [item for item in report["items"] if item["kind"] == "plugin"]
    assert all(item["scope"] == "project" for item in plugins), plugins
    assert all(item["source"].get("layer") != "apm-user" for item in plugins), plugins
