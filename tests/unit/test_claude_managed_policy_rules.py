"""Claude Code's managed marketplace allowlist: pure matching and location rules (#6411)."""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.native_plugins import claude_managed_policy as policy
from apm_cli.native_plugins.claude_managed_policy import admits_directory

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-OWN-claude-native-plugin-registration"),
]


def test_an_exact_directory_entry_admits_only_the_exact_string() -> None:
    exact = str(Path("/work/proj/.agents/plugins"))
    assert admits_directory([{"source": "directory", "path": exact}], [exact])
    for near in (exact + "/", exact.upper(), exact.replace("plugins", "Plugins")):
        assert not admits_directory([{"source": "directory", "path": near}], [exact])
    host = [{"source": "hostPattern", "hostPattern": ".*"}, {"source": "github", "repo": "a/b"}]
    assert not admits_directory(host, [exact])
    assert not admits_directory([{"source": "pathPattern", "pathPattern": "("}], [exact])


def test_platform_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(policy.sys, "platform", "linux")
    assert policy.managed_settings_dir() == Path("/etc/claude-code")
    monkeypatch.setattr(policy.sys, "platform", "darwin")
    assert policy.managed_settings_dir() == Path("/Library/Application Support/ClaudeCode")
    monkeypatch.setattr(policy.sys, "platform", "win32")
    monkeypatch.setenv("PROGRAMFILES", "D:\\PF")
    assert policy.managed_settings_dir() == Path("D:\\PF/ClaudeCode")


def test_the_reader_inventory_uses_the_same_managed_roots() -> None:
    from apm_cli.lens.readers import records

    assert records._CL_MANAGED is policy.MANAGED_ROOTS
