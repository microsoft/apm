"""Tests for apm_cli.config module-level config file I/O.

These tests exercise the round-trip of non-ASCII content through the global
config file to guard against the cp1252/cp950 UnicodeDecodeError class of
bugs on Windows when ``open()`` is called without an explicit encoding.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from apm_cli import config as config_mod


def test_apm_home_selects_config_path_in_fresh_process(tmp_path):
    """Process-level APM_HOME redirects config without touching ~/.apm."""
    home = tmp_path / "home"
    apm_home = tmp_path / "isolated-metadata"
    home.mkdir()
    environment = os.environ.copy()
    environment.update(
        {
            "HOME": str(home),
            "USERPROFILE": str(home),
            "APM_HOME": str(apm_home),
        }
    )
    script = """\
import json
from apm_cli import config

config.ensure_config_exists()
print(json.dumps({"dir": config.CONFIG_DIR, "file": config.CONFIG_FILE}))
"""

    result = subprocess.run(
        (sys.executable, "-c", script),
        cwd=Path(__file__).resolve().parents[2],
        env=environment,
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )

    assert result.returncode == 0, result.stderr
    paths = json.loads(result.stdout)
    assert paths == {
        "dir": str(apm_home),
        "file": str(apm_home / "config.json"),
    }
    assert (apm_home / "config.json").is_file()
    assert not (home / ".apm").exists()


@pytest.fixture
def isolated_config(tmp_path, monkeypatch):
    """Point APM_HOME to a temp directory and clear cache."""
    config_dir = tmp_path / ".apm"
    config_file = config_dir / "config.json"
    monkeypatch.setenv("APM_HOME", str(config_dir))
    monkeypatch.setattr(config_mod, "_config_cache", {})
    return config_file


class TestConfigUtf8RoundTrip:
    """Round-trip non-ASCII content through the config file."""

    def test_update_config_preserves_non_ascii(self, isolated_config):
        non_ascii_value = "/Users/cafe/projets/\u958b\u59cb"
        config_mod.update_config({"copilot_cowork_skills_dir": non_ascii_value})

        # Force re-read from disk by invalidating the cache.
        config_mod._invalidate_config_cache()
        loaded = config_mod.get_config()

        assert loaded["copilot_cowork_skills_dir"] == non_ascii_value

    def test_config_file_is_utf8_on_disk(self, isolated_config):
        non_ascii_value = "# \u958b\u59cb -- cafe"
        config_mod.update_config({"note": non_ascii_value})

        # Read raw bytes and decode as UTF-8 to assert the on-disk encoding.
        raw = isolated_config.read_bytes()
        decoded = json.loads(raw.decode("utf-8"))
        assert decoded["note"] == non_ascii_value

    def test_ensure_config_exists_uses_utf8(self, isolated_config, monkeypatch):
        # Force ensure_config_exists() to create the file.
        config_mod.ensure_config_exists()
        assert isolated_config.exists()
        # File must be readable as UTF-8 JSON.
        json.loads(isolated_config.read_bytes().decode("utf-8"))


class TestAuditOnInstallConfig:
    """get/set/unset for the audit-on-install user default."""

    def test_default_is_off(self, isolated_config):
        assert config_mod.get_audit_on_install() == "off"

    def test_set_and_get_roundtrip(self, isolated_config):
        config_mod.set_audit_on_install("warn")
        assert config_mod.get_audit_on_install() == "warn"

    def test_set_normalizes_case(self, isolated_config):
        config_mod.set_audit_on_install("BLOCK")
        assert config_mod.get_audit_on_install() == "block"

    def test_set_rejects_invalid(self, isolated_config):
        with pytest.raises(ValueError, match="Invalid value"):
            config_mod.set_audit_on_install("nope")

    def test_unset_falls_back_to_default(self, isolated_config):
        config_mod.set_audit_on_install("block")
        config_mod.unset_audit_on_install()
        assert config_mod.get_audit_on_install() == "off"

    def test_unset_is_noop_when_absent(self, isolated_config):
        # Should not raise when the key was never set.
        config_mod.unset_audit_on_install()
        assert config_mod.get_audit_on_install() == "off"

    def test_corrupt_value_falls_back_to_default(self, isolated_config):
        config_mod.update_config({"audit_on_install": "garbage"})
        assert config_mod.get_audit_on_install() == "off"


class TestInstallTargetConfig:
    """get/set/unset for install default target."""

    def test_default_is_none(self, isolated_config):
        assert config_mod.get_install_target() is None

    def test_set_and_get_roundtrip(self, isolated_config):
        config_mod.set_install_target("claude")
        assert config_mod.get_install_target() == "claude"

    def test_set_rejects_invalid(self, isolated_config):
        with pytest.raises(ValueError, match="is not a valid target"):
            config_mod.set_install_target("MyAIProvider")

    def test_unset_removes_key(self, isolated_config):
        config_mod.set_install_target("claude")
        config_mod.unset_install_target()
        assert config_mod.get_install_target() is None

    def test_corrupt_value_falls_back_to_none(self, isolated_config):
        config_mod.update_config({"install_target": "not-a-target"})
        assert config_mod.get_install_target() is None

    def test_set_refuses_removed_agents_alias(self, isolated_config):
        from apm_cli.core.errors import UnknownTargetError

        with pytest.raises(UnknownTargetError) as caught:
            config_mod.set_install_target("agents")
        assert caught.value.message == (
            "'apm config set target agents' was removed in v1.0.0: it meant 'copilot' "
            "(.github/), not '.agents/'. Use 'apm config set target copilot' for .github/ "
            "or 'apm config set target agent-skills' for .agents/skills/."
        )
        assert config_mod.get_install_target() is None

    @pytest.mark.parametrize("stored", ["agents", ["claude", "agents"]])
    def test_stored_agents_alias_is_refused_not_dropped(self, isolated_config, stored):
        """A default saved before v1.0.0 names its fix instead of silently going away."""
        from apm_cli.core.errors import UnknownTargetError

        config_mod.update_config({"install_target": stored})
        with pytest.raises(UnknownTargetError, match=r"apm config set target copilot"):
            config_mod.get_install_target()

    def test_an_invalid_target_lists_only_values_config_accepts(self, isolated_config):
        """'Choose from:' never recommends the removed 'agents', and every listed
        choice is one `apm config set target <choice>` accepts."""
        with pytest.raises(ValueError) as caught:
            config_mod.set_install_target("oops")
        message = str(caught.value)
        choices = [c.strip() for c in message.split("Choose from:", 1)[1].split(",")]
        assert "agents" not in choices, message
        for choice in choices:
            config_mod.set_install_target(choice)


class TestSelfUpdateInstallerConfig:
    """get/set/unset for non-secret self-update installer preferences."""

    def test_defaults_are_none_or_stable(self, isolated_config):
        assert config_mod.get_self_update_install_dir() is None
        assert config_mod.get_self_update_channel() == "stable"

    def test_install_dir_roundtrip_normalizes_path(self, isolated_config, tmp_path):
        bin_dir = tmp_path / "bin"
        config_mod.set_self_update_install_dir(str(bin_dir))

        assert config_mod.get_self_update_install_dir() == str(bin_dir)

    @pytest.mark.parametrize(
        "bad_path",
        [
            "/some/path\x00evil",
            "/some\npath",
            "/some\rpath",
            "",
            "   ",
        ],
    )
    def test_install_dir_rejects_malformed_paths(self, isolated_config, bad_path):
        with pytest.raises(ValueError):
            config_mod.set_self_update_install_dir(bad_path)

    def test_update_channel_roundtrip(self, isolated_config):
        config_mod.set_self_update_channel("prerelease")

        assert config_mod.get_self_update_channel() == "prerelease"

    def test_update_channel_rejects_invalid(self, isolated_config):
        with pytest.raises(ValueError, match="Invalid self-update channel"):
            config_mod.set_self_update_channel("nightly")

    def test_unset_removes_self_update_keys(self, isolated_config, tmp_path):
        config_mod.set_self_update_install_dir(str(tmp_path / "bin"))
        config_mod.set_self_update_channel("prerelease")

        config_mod.unset_self_update_install_dir()
        config_mod.unset_self_update_channel()

        assert config_mod.get_self_update_install_dir() is None
        assert config_mod.get_self_update_channel() == "stable"


class TestExternalScannerOptions:
    """Round-trip the external_scanners config helpers."""

    def test_defaults_are_none(self, isolated_config):
        assert config_mod.get_scanner_config("skillspector") is None
        assert config_mod.get_scanner_options("skillspector") == (None, None)

    def test_set_and_get_llm(self, isolated_config):
        config_mod.set_scanner_llm("skillspector", True)
        llm, args = config_mod.get_scanner_options("skillspector")
        assert llm is True
        assert args is None

    def test_set_and_get_args(self, isolated_config):
        config_mod.set_scanner_args("skillspector", ["--model", "gpt-4o"])
        llm, args = config_mod.get_scanner_options("skillspector")
        assert llm is None
        assert args == ("--model", "gpt-4o")

    def test_set_both_fields_coexist(self, isolated_config):
        config_mod.set_scanner_llm("skillspector", False)
        config_mod.set_scanner_args("skillspector", ["--severity", "high"])
        assert config_mod.get_scanner_options("skillspector") == (
            False,
            ("--severity", "high"),
        )

    def test_unset_llm_keeps_args(self, isolated_config):
        config_mod.set_scanner_llm("skillspector", True)
        config_mod.set_scanner_args("skillspector", ["--model", "x"])
        config_mod.unset_scanner_llm("skillspector")
        assert config_mod.get_scanner_options("skillspector") == (None, ("--model", "x"))

    def test_unset_last_field_prunes_entry(self, isolated_config):
        config_mod.set_scanner_llm("skillspector", True)
        config_mod.unset_scanner_llm("skillspector")
        assert config_mod.get_scanner_config("skillspector") is None

    def test_unset_scanner_removes_entry(self, isolated_config):
        config_mod.set_scanner_llm("skillspector", True)
        config_mod.set_scanner_args("skillspector", ["--model", "x"])
        config_mod.unset_scanner("skillspector")
        assert config_mod.get_scanner_config("skillspector") is None

    def test_corrupt_llm_falls_back_to_none(self, isolated_config):
        config_mod.update_config({"external_scanners": {"skillspector": {"llm": "garbage"}}})
        llm, _ = config_mod.get_scanner_options("skillspector")
        assert llm is None

    def test_corrupt_args_falls_back_to_none(self, isolated_config):
        config_mod.update_config({"external_scanners": {"skillspector": {"args": "not-a-list"}}})
        _, args = config_mod.get_scanner_options("skillspector")
        assert args is None


class TestMcpRegistryUrlConfig:
    """get/set/unset for the mcp-registry-url user config -- issue #818."""

    def test_get_returns_none_when_absent(self, isolated_config):
        assert config_mod.get_mcp_registry_url() is None
        assert not isolated_config.exists()

    def test_set_and_get_round_trip(self, isolated_config):
        config_mod.set_mcp_registry_url("https://corp.mcp.example.com")
        config_mod._invalidate_config_cache()
        assert config_mod.get_mcp_registry_url() == "https://corp.mcp.example.com"

    @pytest.mark.parametrize(
        "url",
        (
            "https://corp.mcp.example.com?token=secret",
            "https://corp.mcp.example.com#token=secret",
        ),
    )
    def test_set_rejects_query_and_fragment(self, isolated_config, url):
        with pytest.raises(ValueError, match="must not contain a query or fragment"):
            config_mod.set_mcp_registry_url(url)

    def test_set_strips_trailing_slash(self, isolated_config):
        config_mod.set_mcp_registry_url("https://corp.mcp.example.com/")
        assert config_mod.get_mcp_registry_url() == "https://corp.mcp.example.com"

    def test_set_allows_http_url(self, isolated_config):
        config_mod.set_mcp_registry_url("http://internal.corp/mcp")
        assert config_mod.get_mcp_registry_url() == "http://internal.corp/mcp"

    def test_set_rejects_empty_url(self, isolated_config):
        with pytest.raises(ValueError, match="cannot be empty"):
            config_mod.set_mcp_registry_url("   ")

    def test_set_rejects_file_scheme(self, isolated_config):
        with pytest.raises(ValueError, match="not supported"):
            config_mod.set_mcp_registry_url("file:///etc/hosts")

    def test_set_rejects_ws_scheme(self, isolated_config):
        with pytest.raises(ValueError, match="not supported"):
            config_mod.set_mcp_registry_url("ws://example.com/mcp")

    def test_set_rejects_missing_netloc(self, isolated_config):
        with pytest.raises(ValueError, match="Invalid URL"):
            config_mod.set_mcp_registry_url("https://")

    @pytest.mark.parametrize(
        "url",
        [
            "https://mcp.example.com/path?token=query-value",
            "https://mcp.example.com/path#fragment-value",
        ],
    )
    def test_set_rejects_query_and_fragment_without_leaking_values(self, isolated_config, url):
        with pytest.raises(ValueError, match="query strings and fragments"):
            config_mod.set_mcp_registry_url(url)

    def test_set_rejects_embedded_credentials(self, isolated_config):
        with pytest.raises(ValueError, match="embedded credentials are not supported"):
            config_mod.set_mcp_registry_url("https://user:token@corp.mcp.example.com")

    def test_unset_removes_key(self, isolated_config):
        config_mod.set_mcp_registry_url("https://corp.mcp.example.com")
        config_mod.unset_mcp_registry_url()
        assert config_mod.get_mcp_registry_url() is None

    def test_unset_is_noop_when_absent(self, isolated_config):
        config_mod.unset_mcp_registry_url()
        assert config_mod.get_mcp_registry_url() is None

    def test_set_redacts_credentials_from_missing_scheme_error(self, isolated_config):
        secret = "REGISTRY_SECRET_SENTINEL"
        with pytest.raises(ValueError) as raised:
            config_mod.set_mcp_registry_url(f"//user:{secret}@corp.mcp.example.com")
        assert secret not in str(raised.value)
        assert "<redacted-invalid-registry-url>" in str(raised.value)

    def test_set_rejects_invalid_port_without_echoing_value(self, isolated_config):
        secret = "config-port-secret"
        with pytest.raises(ValueError) as raised:
            config_mod.set_mcp_registry_url(f"https://corp.mcp.example.com:{secret}")
        assert secret not in str(raised.value)


def test_changing_apm_home_after_import_uses_new_location(tmp_path, monkeypatch):
    """Reading and writing config after changing APM_HOME uses the new directory (#5420)."""
    dir1 = tmp_path / "home1"
    dir2 = tmp_path / "home2"
    dir1.mkdir()
    dir2.mkdir()

    monkeypatch.setenv("APM_HOME", str(dir1))
    config_mod._invalidate_config_cache()
    config_mod.update_config({"test_key": "val1"})
    assert (dir1 / "config.json").is_file()
    assert not (dir2 / "config.json").exists()
    assert config_mod.get_config()["test_key"] == "val1"
    assert str(dir1) == config_mod.CONFIG_DIR
    assert str(dir1 / "config.json") == config_mod.CONFIG_FILE

    # Now change APM_HOME after import without monkeypatching CONFIG_DIR
    monkeypatch.setenv("APM_HOME", str(dir2))
    config_mod.update_config({"test_key": "val2"})
    assert (dir2 / "config.json").is_file()
    assert config_mod.get_config()["test_key"] == "val2"
    assert str(dir2) == config_mod.CONFIG_DIR
    assert str(dir2 / "config.json") == config_mod.CONFIG_FILE


def test_cli_run_with_pre_set_apm_home_resolves_same_paths(tmp_path):
    """CLI run with APM_HOME set before start resolves expected config.json and approvals paths (#5420)."""
    apm_home = tmp_path / "cli_apm_home"
    apm_home.mkdir()
    script = """\
import json
import os
from apm_cli import config
from apm_cli.security.executables import _legacy_approvals_path

config.ensure_config_exists()
data = {
    "config_dir": config.CONFIG_DIR,
    "config_file": config.CONFIG_FILE,
    "approvals_path": str(_legacy_approvals_path()),
}
print(json.dumps(data))
"""
    repo_root = Path(__file__).resolve().parents[2]
    pythonpath = str(repo_root / "src")
    if "PYTHONPATH" in os.environ:
        pythonpath = f"{pythonpath}{os.pathsep}{os.environ['PYTHONPATH']}"
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=repo_root,
        env={**os.environ, "APM_HOME": str(apm_home), "PYTHONPATH": pythonpath},
        capture_output=True,
        text=True,
        check=True,
    )
    data = json.loads(result.stdout)
    assert data["config_dir"] == str(apm_home)
    assert data["config_file"] == str(apm_home / "config.json")
    assert data["approvals_path"] == str(apm_home / "approvals.yml")


def test_config_cache_keyed_by_resolved_path(tmp_path, monkeypatch):
    """Config cache does not return a value read under a previous APM home (#5420)."""
    dir1 = tmp_path / "cache_home1"
    dir2 = tmp_path / "cache_home2"
    dir1.mkdir()
    dir2.mkdir()
    (dir1 / "config.json").write_text(json.dumps({"env_name": "first"}), encoding="utf-8")
    (dir2 / "config.json").write_text(json.dumps({"env_name": "second"}), encoding="utf-8")

    monkeypatch.setenv("APM_HOME", str(dir1))
    config_mod._invalidate_config_cache()
    assert config_mod.get_config()["env_name"] == "first"

    # Switch to dir2 WITHOUT invalidating the cache explicitly
    monkeypatch.setenv("APM_HOME", str(dir2))
    assert config_mod.get_config()["env_name"] == "second"


def test_autouse_apm_home_isolation_and_override(tmp_path, monkeypatch):
    """Root autouse fixture isolates APM_HOME per test while allowing overrides (#5420)."""
    from tests.conftest import _TMP_HOME

    default_dir = Path(config_mod.CONFIG_DIR)
    assert default_dir.parent != _TMP_HOME
    assert default_dir.name == ".apm"
    config_mod.update_config({"isolated": True})
    assert (default_dir / "config.json").is_file()

    custom = tmp_path / "custom_home"
    monkeypatch.setenv("APM_HOME", str(custom))
    assert Path(config_mod.CONFIG_DIR) == custom
    assert config_mod.get_config() == {}

    monkeypatch.delenv("APM_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    assert Path(config_mod.CONFIG_DIR) == tmp_path / ".apm"


def test_a_cached_value_from_another_apm_home_is_never_served(tmp_path, monkeypatch):
    """Values cached for one APM home, in any cache shape, never answer for another (#5420)."""
    first, second = tmp_path / "first-home", tmp_path / "second-home"
    first.mkdir()
    second.mkdir()
    (first / "config.json").write_text(json.dumps({"env_name": "first"}), encoding="utf-8")
    monkeypatch.setenv("APM_HOME", str(first))
    assert config_mod.get_config_if_exists() == {"env_name": "first"}

    monkeypatch.setenv("APM_HOME", str(second))
    assert config_mod.get_config_if_exists() == {}

    # A cache holding config values rather than per-path entries is not served either.
    config_mod._config_cache.clear()
    config_mod._config_cache.update({"env_name": "first"})
    assert config_mod.get_config_if_exists() == {}
    assert not (second / "config.json").exists()


def test_a_legacy_config_dir_override_still_selects_the_file(tmp_path, monkeypatch):
    """Tests that patch CONFIG_DIR directly keep writing there (#5420, out of scope to migrate)."""
    legacy_dir = tmp_path / "legacy_dir"
    legacy_dir.mkdir()
    monkeypatch.setattr(config_mod, "_config_cache", {})
    monkeypatch.setattr(config_mod, "CONFIG_DIR", str(legacy_dir))
    config_mod.update_config({"legacy": 1})
    assert json.loads((legacy_dir / "config.json").read_text(encoding="utf-8"))["legacy"] == 1
